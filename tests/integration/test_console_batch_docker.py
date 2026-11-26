"""Scripted model, real Docker tools, and independent checks for both adapters."""
from __future__ import annotations

import pytest

from rtlforge import console
from rtlforge.benchmarks.console_batch import batch_settings_form, run_batch
from rtlforge.testing import counter_candidate_payload
from tests.unit.test_console_batch import make_cases, read_report, responses, setup_run


@pytest.mark.integration
@pytest.mark.parametrize("dataset", ["human-v2", "rtllm-2.1"])
def test_batch_uses_real_docker_and_dataset_specific_simulation_inputs(
    tmp_path, monkeypatch, dataset,
):
    cases = make_cases(tmp_path, dataset, count=1)
    case = cases[0]
    rtl = counter_candidate_payload()["candidates"][0]["rtl"]
    ref_name = "RefModule" if dataset == "human-v2" else "verified_counter"
    case.reference_path.write_text(rtl.replace("module counter", f"module {ref_name}"),
                                    encoding="utf-8")
    top = "TopModule" if dataset == "human-v2" else "counter"
    reference = ("wire [3:0] ref_q; RefModule reference_dut(clk, rst, ref_q);"
                 if dataset == "human-v2" else "")
    compare = 'if (q !== ref_q) $fatal(1, "reference mismatch");' if reference else ""
    case.testbench_path.write_text(
        f"module tb; reg clk=0; reg rst=1; wire [3:0] q; integer i;\n"
        f"{top} dut(clk,rst,q); {reference}\n"
        "always #5 clk=~clk;\n"
        "initial begin repeat(2) @(negedge clk); rst=0;\n"
        "for(i=1;i<=20;i=i+1) begin @(negedge clk);\n"
        'if(q !== (i % 16)) $fatal(1,"count mismatch");\n'
        f"{compare} end\n"
        '$display("BATCH_COUNTER_PASS"); $finish; end endmodule\n', encoding="utf-8",
    )
    settings, provider = setup_run(tmp_path, monkeypatch, *responses(dataset))
    settings, environment = console.resolve_configuration(settings)
    monkeypatch.setattr("builtins.input", lambda _: "")
    settings, environment = batch_settings_form(settings, environment)
    root = run_batch(dataset, cases, [1], settings, resolved_environment=environment)
    row = read_report(root)["results"][0]
    assert row["reference_preflight"]["status"] == "PASS"
    assert row["status"] == "PASS"
    assert row["candidates"][0]["static"] == row["candidates"][0]["functional"] == "PASS"
    assert len(provider.requests) == 2
    assert read_report(root)["configuration_source"] == "frozen_batch_settings"


@pytest.mark.integration
def test_docker_interface_elaboration_exposes_default_width_and_preserves_wrong_width_gate(tmp_path):
    import os
    from dataclasses import replace

    from rtlforge.domain import PortDirection, PortSpec, SpecIR
    from rtlforge.services.candidate_evaluation import DockerEDARunner
    from rtlforge.services.interface_check import check_rtl_interface

    candidate = tmp_path / "counter.sv"
    candidate.write_text(
        "module counter #(parameter N=4)(input clk, output [2*N-1:0] count); "
        "assign count = 0; endmodule\n", encoding="utf-8",
    )
    spec = SpecIR(module_name="counter", raw_spec="counter",
                  ports=[PortSpec("clk", PortDirection.INPUT),
                         PortSpec("count", PortDirection.OUTPUT, 8)])
    assert check_rtl_interface(candidate, spec)["status"] == "UNRESOLVED"
    runner = DockerEDARunner(tmp_path, image=os.getenv("RTLFORGE_DOCKER_IMAGE",
                                                       "rtlforge-sandbox:latest"))
    expanded = runner.run_files("interface", [candidate], top="counter")
    assert expanded["status"] == "PASS"
    ports = expanded["metrics"]["ports"]
    assert check_rtl_interface(candidate, spec, elaborated_ports=ports)["status"] == "PASS"
    wrong = replace(spec, ports=[*spec.ports[:1], PortSpec("count", PortDirection.OUTPUT, 7)])
    failure = check_rtl_interface(candidate, wrong, elaborated_ports=ports)
    assert failure["errors"] == ["port count width is 8, expected 7"]
