from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path

from rtlforge.domain import Candidate, PortDirection, PortSpec, RTLTaskContext, SpecIR
from rtlforge.services import DockerToolError, GoldenTestbenchVerificationService


def _result(*, status: str, category: str, stdout: str = "") -> dict:
    return {
        "schema_version": 1,
        "action": "simulate",
        "stage": "SIMULATION",
        "status": status,
        "category": category,
        "tool": "vvp",
        "returncode": 0 if status == "PASS" else 1,
        "duration_ms": 5,
        "errors": [],
        "metrics": {},
        "stdout": stdout,
        "stderr": "",
    }


class SimulationRunner:
    def __init__(self, results: dict[str, dict]) -> None:
        self.results = results
        self.calls: list[str] = []
        self.input_calls: list[list[str]] = []

    def run(self, action: str, candidate_path: Path) -> dict:
        return self.run_files(action, [candidate_path])

    def run_files(self, action: str, input_paths: list[Path]) -> dict:
        assert action == "simulate"
        candidate_id = input_paths[-1].parent.name
        self.calls.append(candidate_id)
        self.input_calls.append([path.name for path in input_paths])
        return self.results[candidate_id]


class BrokenRunner(SimulationRunner):
    def run_files(self, action: str, input_paths: list[Path]) -> dict:
        raise DockerToolError("Docker engine unavailable")


def _context(tmp_path: Path) -> tuple[RTLTaskContext, Path, Path]:
    runs_root = tmp_path / "runs"
    context = RTLTaskContext(task_id="task_verify", raw_spec="counter")
    for candidate_id in ("cand_01", "cand_02"):
        rtl = runs_root / context.task_id / "candidates" / candidate_id / "counter.v"
        rtl.parent.mkdir(parents=True, exist_ok=True)
        rtl.write_text("module counter; endmodule\n", encoding="utf-8")
        context.candidates.append(
            Candidate(candidate_id, str(rtl), sha256(rtl.read_bytes()).hexdigest())
        )
    context.selected_candidate_id = "cand_01"
    context.metadata["verification_order"] = ["cand_01", "cand_02"]
    testbench = tmp_path / "benchmark" / "counter_test.sv"
    testbench.parent.mkdir()
    testbench.write_text("module tb; endmodule\n", encoding="utf-8")
    return context, runs_root, testbench


def test_verification_falls_back_to_next_ranked_candidate(tmp_path: Path) -> None:
    context, runs_root, testbench = _context(tmp_path)
    runner = SimulationRunner(
        {
            "cand_01": _result(
                status="FAIL", category="ASSERTION_FAILURE", stdout="secret oracle output"
            ),
            "cand_02": _result(status="PASS", category="OK"),
        }
    )
    service = GoldenTestbenchVerificationService(
        runner,
        runs_root,
        lambda _context: testbench,
        reference_resolver=lambda _context: _reference(tmp_path),
    )

    outcome = service.verify(context, context.candidate())

    assert outcome.passed is True
    assert context.selected_candidate_id == "cand_02"
    assert runner.calls == ["cand_01", "cand_02"]
    assert outcome.details["attempted_candidate_ids"] == ["cand_01", "cand_02"]
    assert "secret oracle output" not in json.dumps(outcome.details)
    report = json.loads((runs_root / context.task_id / "verification.json").read_text())
    assert report["testbench"]["content_exposed_to_agents"] is False
    assert report["testbench"]["confidence"] == "HIGH"
    assert report["reference"]["usage"] == "simulator_black_box"
    assert report["reference"]["content_exposed_to_agents"] is False
    assert runner.input_calls[0] == ["counter_test.sv", "counter_ref.sv", "counter.v"]


def test_verification_returns_best_ranked_failure_for_debugger(tmp_path: Path) -> None:
    context, runs_root, testbench = _context(tmp_path)
    runner = SimulationRunner(
        {
            "cand_01": _result(status="FAIL", category="ASSERTION_FAILURE"),
            "cand_02": _result(status="FAIL", category="TIMEOUT"),
        }
    )
    service = GoldenTestbenchVerificationService(
        runner, runs_root, lambda _context: testbench
    )

    outcome = service.verify(context, context.candidate())

    assert outcome.passed is False
    assert outcome.category == "FUNCTIONAL_MISMATCH"
    assert context.selected_candidate_id == "cand_01"
    assert outcome.details["debugger_feedback"]["category"] == "FUNCTIONAL_MISMATCH"


def test_debugger_feedback_includes_sanitized_mismatch_summary(tmp_path: Path) -> None:
    context, runs_root, testbench = _context(tmp_path)
    stdout = (
        "Hint: Output 'done' has 12 mismatches. "
        "First mismatch occurred at time 210.\n"
        "Hint: Total mismatched samples is 12 out of 100 samples\n"
        "private oracle transcript that must not be copied\n"
    )
    runner = SimulationRunner(
        {
            "cand_01": _result(status="FAIL", category="ASSERTION_FAILURE", stdout=stdout),
            "cand_02": _result(status="FAIL", category="ASSERTION_FAILURE", stdout=stdout),
        }
    )
    service = GoldenTestbenchVerificationService(
        runner, runs_root, lambda _context: testbench
    )

    outcome = service.verify(context, context.candidate())

    feedback = outcome.details["debugger_feedback"]
    assert feedback["mismatch_summary"] == {
        "outputs": [
            {"output": "done", "mismatches": 12, "first_mismatch_time": 210}
        ],
        "total_mismatched_samples": 12,
        "total_samples": 100,
    }
    assert "private oracle transcript" not in json.dumps(feedback)


def test_debugger_feedback_identifies_completion_timeout_without_oracle_text(
    tmp_path: Path,
) -> None:
    context, runs_root, testbench = _context(tmp_path)
    stdout = (
        "FATAL: /private/golden_tb.sv:20: completion timeout/protocol\n"
        "private oracle transcript that must not be copied\n"
    )
    runner = SimulationRunner(
        {
            "cand_01": _result(status="FAIL", category="SIMULATION_ERROR", stdout=stdout),
            "cand_02": _result(status="FAIL", category="SIMULATION_ERROR", stdout=stdout),
        }
    )
    outcome = GoldenTestbenchVerificationService(
        runner, runs_root, lambda _context: testbench
    ).verify(context, context.candidate())

    feedback = outcome.details["debugger_feedback"]
    assert feedback["protocol_failure"] == "completion_timeout"
    assert "counter width" in feedback["diagnostic_focus"]
    assert "private" not in json.dumps(feedback)


def test_debugger_feedback_uses_output_count_when_total_is_inconsistent(
    tmp_path: Path,
) -> None:
    context, runs_root, testbench = _context(tmp_path)
    stdout = (
        "Hint: Output 'q' has 93 mismatches. First mismatch occurred at time 10.\n"
        "Hint: Total mismatched samples is 0 out of 224 samples\n"
        "Mismatches: 0 in 224 samples\n"
    )
    runner = SimulationRunner(
        {
            "cand_01": _result(status="FAIL", category="ASSERTION_FAILURE", stdout=stdout),
            "cand_02": _result(status="FAIL", category="ASSERTION_FAILURE", stdout=stdout),
        }
    )
    service = GoldenTestbenchVerificationService(
        runner, runs_root, lambda _context: testbench
    )

    outcome = service.verify(context, context.candidate())

    summary = outcome.details["debugger_feedback"]["mismatch_summary"]
    assert summary["total_mismatched_samples"] == 93
    assert summary["reported_total_mismatched_samples"] == 0
    assert summary["total_source"] == "sum_of_output_mismatches"


def test_single_sample_mismatch_focuses_debugger_on_initial_timing(
    tmp_path: Path,
) -> None:
    context, runs_root, testbench = _context(tmp_path)
    stdout = (
        "Hint: Output 'Q' has 1 mismatches. First mismatch occurred at time 5.\n"
        "Hint: Total mismatched samples is 1 out of 199 samples\n"
    )
    runner = SimulationRunner(
        {
            "cand_01": _result(status="FAIL", category="ASSERTION_FAILURE", stdout=stdout),
            "cand_02": _result(status="FAIL", category="ASSERTION_FAILURE", stdout=stdout),
        }
    )
    service = GoldenTestbenchVerificationService(
        runner, runs_root, lambda _context: testbench
    )

    outcome = service.verify(context, context.candidate())

    summary = outcome.details["debugger_feedback"]["mismatch_summary"]
    assert summary["temporal_pattern"] == "isolated_single_sample"
    assert "initial state" in summary["diagnostic_focus"]


def test_verification_stops_on_infrastructure_failure(tmp_path: Path) -> None:
    context, runs_root, testbench = _context(tmp_path)
    service = GoldenTestbenchVerificationService(
        BrokenRunner({}), runs_root, lambda _context: testbench
    )

    outcome = service.verify(context, context.candidate())

    assert outcome.passed is False
    assert outcome.category == "SYSTEM_ERROR"
    assert outcome.details["attempted_candidate_ids"] == ["cand_01"]


def test_testbench_compile_error_is_infrastructure_not_candidate_syntax(tmp_path: Path) -> None:
    context, runs_root, testbench = _context(tmp_path)
    syntax_result = _result(status="FAIL", category="SYNTAX_ERROR")
    syntax_result["errors"] = [
        {
            "tool": "iverilog",
            "severity": "ERROR",
            "type": "ERROR",
            "file": str(testbench),
            "line": 7,
            "message": "Unknown module type: RefModule",
        }
    ]
    runner = SimulationRunner({"cand_01": syntax_result, "cand_02": syntax_result})
    service = GoldenTestbenchVerificationService(
        runner, runs_root, lambda _context: testbench
    )

    outcome = service.verify(context, context.candidate())

    assert outcome.category == "SYSTEM_ERROR"
    assert runner.calls == ["cand_01"]


def test_missing_expected_dut_is_interface_mismatch(tmp_path: Path) -> None:
    context, runs_root, testbench = _context(tmp_path)
    assert context.spec_ir is None
    context.spec_ir = SpecIR(
        module_name="counter",
        raw_spec="counter",
        ports=[PortSpec("clk", PortDirection.INPUT)],
    )
    syntax_result = _result(status="FAIL", category="SYNTAX_ERROR")
    syntax_result["errors"] = [
        {
            "tool": "iverilog",
            "severity": "ERROR",
            "type": "ERROR",
            "file": str(testbench),
            "line": 7,
            "message": "Unknown module type: counter",
        }
    ]
    runner = SimulationRunner({"cand_01": syntax_result, "cand_02": syntax_result})
    service = GoldenTestbenchVerificationService(
        runner, runs_root, lambda _context: testbench
    )

    outcome = service.verify(context, context.candidate())

    assert outcome.category == "INTERFACE_MISMATCH"
    assert runner.calls == ["cand_01", "cand_02"]


def _reference(tmp_path: Path) -> Path:
    reference = tmp_path / "benchmark" / "counter_ref.sv"
    reference.write_text("module RefModule; endmodule\n", encoding="utf-8")
    return reference
def test_ribm_first_output_mismatch_is_extracted_without_transcript():
    from rtlforge.services.verification import _debugger_feedback

    result = _debugger_feedback({
        "category": "ASSERTION_FAILURE",
        "stdout": "FATAL: /hidden/provided_tb.sv:35: "
                  "output mismatch case 1 output 0 got 000 expected 3ff\n"
                  "private transcript\n",
    }, "FUNCTIONAL_MISMATCH")
    assert result["first_frame_mismatch"] == {
        "case_index": 1, "output_position": 0, "got": "000", "expected": "3ff",
    }
    assert "/hidden" not in str(result) and "private transcript" not in str(result)
