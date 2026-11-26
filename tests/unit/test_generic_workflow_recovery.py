from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from rtlforge import console
from rtlforge.agents import RealDebugger, RealPlanner
from rtlforge.benchmarks import console_batch as batch
from rtlforge.domain import Budget, Candidate, PortDirection, PortSpec, RTLTaskContext, SpecIR
from rtlforge.domain.synthesis import SynthesisConstraints, SynthesisResult
from rtlforge.orchestration.operations import Outcome
from rtlforge.providers import OpenAIResponsesProvider, ProviderSettings
from rtlforge.providers.base import StructuredOutputError
from rtlforge.providers.usage import RecordingProvider, model_call_task, summarize_calls
from rtlforge.services.interface_check import check_rtl_interface
from rtlforge.services.vivado_mcp import parse_reports
from rtlforge.testing import FakeVerifier, ScriptedProvider, counter_plan_payload
from tests.integration.test_graph_runtime import make_graph
from tests.integration.test_langgraph_workflow import PassingRunner
from tests.unit.test_console_batch import make_cases, read_report, responses, setup_run
from tests.unit.test_synthesis import constraints, reports


def json_provider(*outputs):
    responses_iter = iter(outputs)
    requests = []

    def create(**kwargs):
        requests.append(kwargs)
        return SimpleNamespace(output_text=next(responses_iter), status="completed",
                               usage={"input_tokens": 10, "output_tokens": 20})

    native = OpenAIResponsesProvider(ProviderSettings(api_key="test", model="scripted"),
                                    client=SimpleNamespace(responses=SimpleNamespace(create=create)))
    return RecordingProvider(native, role="debugger"), requests


def request(provider):
    return provider.generate_structured(instructions="Return action JSON", input_text="public RTL",
                                        schema_name="action", schema={"type": "object"})


def test_format_correction_is_one_per_task_and_every_attempt_is_accounted():
    provider, requests = json_provider("I would inspect the RTL", '{"action":"repair"}', "bad")
    task = RTLTaskContext("format_retry", "public task")
    with model_call_task(task):
        assert request(provider) == {"action": "repair"}
        with pytest.raises(StructuredOutputError):
            request(provider)
    assert len(requests) == 3  # The next bad response cannot obtain a second task retry.
    assert task.metadata["format_corrections_used"] == 1
    assert task.budget.repair_attempts == 0
    assert [call["format_attempt"] for call in provider.calls] == [0, 1, 0]
    assert provider.calls[0]["error_category"] == "PROVIDER_FORMAT_ERROR"
    assert "FORMAT CORRECTION" in requests[1]["instructions"]
    usage = summarize_calls(provider.calls)
    assert usage["call_count"] == 3 and usage["input_tokens"] == 30


def test_exhausted_format_retry_is_independent_of_rtl_failure(tmp_path):
    provider, _ = json_provider("not JSON", "still not JSON")
    graph = make_graph(tmp_path, verifier=FakeVerifier(always_fail=True),
                       debugger=RealDebugger(provider))
    try:
        task = graph.create_task("public counter", budget=Budget(max_repairs=2))
        result = graph.run_task(task.task_id)
        assert result.failure_category == "PROVIDER_FORMAT_ERROR"
        assert result.budget.repair_attempts == 0
        assert len(result.metadata["model_calls"]) == 2
    finally:
        graph.close()


def test_planner_reviews_missing_fields_from_requirement_before_asking_user():
    incomplete, complete = counter_plan_payload(), counter_plan_payload()
    incomplete["signal_timing"] = []
    provider = ScriptedProvider(incomplete, complete)
    context = RTLTaskContext("review", "q is updated on each rising edge; no extra output cycle")
    plan = RealPlanner(provider).plan(context)
    assert plan.spec_ir.missing_semantics() == []
    second = json.loads(provider.requests[1]["input_text"])
    assert second["requirement"] == context.raw_spec
    assert second["missing_semantics"][0]["field"] == "signal_timing.q"
    assert len(context.metadata["planner_semantic_reviews"]) == 1


def test_dual_edge_contract_round_trip_and_illegal_process_validation(tmp_path):
    payload = counter_plan_payload()
    payload["clock_edge"] = "both"
    spec = RealPlanner._parse(payload, "capture on both edges").spec_ir
    assert SpecIR.from_dict(spec.to_dict()).clock_edge == "both"
    assert not spec.missing_semantics()
    source = tmp_path / "counter.v"
    source.write_text("module counter(input clk,rst,output reg [3:0] q); "
                      "always @(posedge clk or negedge clk) q<=q+1; endmodule")
    result = check_rtl_interface(source, spec)
    assert result["status"] == "FAIL"
    assert "dual-edge" in str(result)


def test_batch_no_timing_paths_keeps_constraints_and_continues(tmp_path, monkeypatch):
    cases = make_cases(tmp_path)
    settings, provider = setup_run(tmp_path, monkeypatch, *responses(), *responses(),
                                   runner=PassingRunner())
    settings = replace(settings, synthesis={"part": "part", "clock_port": "clk",
                                           "clock_period_ns": 10})
    seen = []

    class Synthesizer:
        def synthesize(self, context, candidate):
            assert context.synthesis_constraints.require_timing
            seen.append(candidate.candidate_id)
            return SynthesisResult(
                candidate.candidate_id, candidate.code_hash,
                context.synthesis_constraints.to_dict(),
                status="FAIL",
                category="SYNTHESIS_NO_TIMING_PATHS",
                synthesis_status="PASS", timing_status="NO_APPLICABLE_PATHS",
                diagnostics=["No applicable timed path in core scope"],
            )

    monkeypatch.setattr(console, "make_synthesis_runner", lambda *args: Synthesizer())

    monkeypatch.setattr("builtins.input", lambda _: pytest.fail("batch must not ask for constraints"))
    root = batch.run_batch("rtllm-2.1", cases, [1, 2], settings,
                           synthesis_overrides={"case_2": None})
    first, second = read_report(root)["results"]
    assert (first["status"], first["stage"], first["failure_category"]) == (
        "FAIL", "FAILED", "SYNTHESIS_NO_TIMING_PATHS")
    assert first["candidates"][0]["functional"] == "PASS"
    assert first["candidates"][0]["synthesis"] == "PASS"
    assert first["candidates"][0]["synthesis_acceptance"] == "FAIL"
    assert first["candidates"][0]["timing"] == "NO_APPLICABLE_PATHS"
    assert first["final_synthesis_constraints"]["require_timing"] is True
    assert "No applicable timed path" in first["autonomous_blocker"]["message"]
    assert second["status"] == "PASS" and len(seen) == 1 and len(provider.requests) == 4


@pytest.mark.parametrize("paths,wns,status,category", [
    (0, "", "NO_APPLICABLE_PATHS", "SYNTHESIS_NO_TIMING_PATHS"),
    (1, "", "MISSING_MEASUREMENT", "SYNTHESIS_TOOL_ERROR"),
    (1, "inf", "MISSING_MEASUREMENT", "SYNTHESIS_TOOL_ERROR"),
    (1, "nan", "MISSING_MEASUREMENT", "SYNTHESIS_TOOL_ERROR"),
    (1, "-1.5", "FAIL", "SYNTHESIS_TIMING_FAILED"),
])
def test_missing_measurement_empty_scope_and_real_violation_are_distinct(
    tmp_path, paths, wns, status, category,
):
    reports(tmp_path, wns=wns)
    with (tmp_path / "metrics.tsv").open("a") as stream:
        stream.write(f"timing_path_count\t{paths}\n")
    result = parse_reports(tmp_path, SynthesisResult("c", "hash", constraints().to_dict()))
    assert result.timing_status == status and result.category == category
    assert result.status != "PASS"


def test_no_paths_is_not_timing_pass_when_synthesis_only_is_explicit(tmp_path):
    reports(tmp_path, wns="", clock_count=0)
    with (tmp_path / "metrics.tsv").open("a") as stream:
        stream.write("timing_path_count\t0\nregister_count\t0\n")
    result = parse_reports(tmp_path, SynthesisResult(
        "c", "hash", constraints(require_timing=False).to_dict()))
    assert result.status == "PASS" and result.timing_status == "NO_APPLICABLE_PATHS"


@pytest.mark.parametrize("output_kind", ["output ", ""])
def test_io_scope_requires_xdc_and_coverage_of_io_delays(tmp_path, output_kind):
    constraint = constraints(timing_scope="io", top="generic")
    assert any("I/O" in question for question in constraint.missing())
    reports(tmp_path)
    constraint.xdc_path = str(tmp_path / "io.xdc")
    result = parse_reports(tmp_path, SynthesisResult("c", "hash", constraint.to_dict()))
    assert result.status != "PASS"  # A positive WNS alone does not cover I/O.
    with (tmp_path / "check_timing.rpt").open("a") as stream:
        stream.write("6. checking no_input_delay\nThere are 0 input ports with no input delay.\n"
                     "7. checking no_output_delay\n"
                     f"There are 0 {output_kind}ports with no output delay.\n")
    result = parse_reports(tmp_path, SynthesisResult("c", "hash", constraint.to_dict()))
    assert result.status == "PASS" and result.constraints_status == "OOC_IO"


def test_clockless_design_requests_scope_correction_without_changing_contract(tmp_path):
    graph = make_graph(tmp_path)
    try:
        task = graph.create_task("combinational x to z")
        task.spec_ir = SpecIR("generic", task.raw_spec, [PortSpec("x", PortDirection.INPUT),
                                                     PortSpec("z", PortDirection.OUTPUT)])
        task.candidates = [Candidate("c", "generic.v", "hash")]
        task.selected_candidate_id = "c"
        task.metadata["functional_verified_candidate"] = "c"
        task.synthesis_constraints = SynthesisConstraints(part="part", top="generic",
                                                          clock_port="clk", clock_period_ns=10)
        before = task.spec_ir.to_dict()
        result = graph.operations._synthesize(task)
        assert result.outcome is Outcome.WAIT
        assert task.metadata["pause_reason"] == "synthesis_constraints"
        assert task.spec_ir.to_dict() == before
    finally:
        graph.close()
