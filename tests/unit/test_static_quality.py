import json
from pathlib import Path

import pytest

from rtlforge.static_quality import assess_diagnostics, load_score_config


def diagnostic(rule, *, file="top.v", line=1, message="warning"):
    return {"type": rule, "severity": "WARNING", "file": file,
            "line": line, "message": message}


def test_style_is_deduplicated_capped_and_does_not_create_blockers():
    warnings = [diagnostic("UNUSED", line=line) for line in range(20)]
    result = assess_diagnostics(warnings * 2, load_score_config(), top_file="top.v")
    assert result["score"] == 90
    assert result["advisory_count"] == 20
    assert result["blocking_count"] == 0
    assert result["threshold_mode"] == "advisory"


def test_structural_risks_block_even_when_score_reaches_reference():
    result = assess_diagnostics([diagnostic("MULTIDRIVEN")], load_score_config())
    assert result["score"] == 75
    assert result["blocking_count"] == 1


def test_contract_controls_and_outputs_are_checked_without_guessing_internal_names():
    result = assess_diagnostics([
        diagnostic("UNUSEDSIGNAL", message="Signal is not used: 'rst_n'"),
        diagnostic("UNDRIVEN", line=2, message="Signal is not driven: 'valid'"),
        diagnostic("UNDRIVEN", line=3, message="Signal is not driven: 'optional_debug'"),
    ], load_score_config(), top_file="top.v", critical_signals={"top.v": ["rst_n"]},
        output_signals={"top.v": ["valid"]})
    assert [item["blocking"] for item in result["diagnostics"]] == [True, True, False]


def test_dependency_evidence_is_retained_without_charging_top_score():
    result = assess_diagnostics([
        diagnostic("WIDTH", file="deps/top.v"),
        diagnostic("MULTIDRIVEN", file="deps/top.v", line=2),
        diagnostic("UNUSED"),
    ], load_score_config(), top_file="top.v", dependency_files=["deps/top.v"])
    assert result["score"] == 98
    assert result["blocking_count"] == 1
    assert [item["scope"] for item in result["diagnostics"]] == ["dependency", "dependency", "top"]
    assert [item["penalty"] for item in result["deductions"]] == [0, 0, 2]


def test_explicit_review_is_evidence_specific():
    warnings = [diagnostic("LATCH"), diagnostic("LATCH", line=2)]
    result = assess_diagnostics(warnings, load_score_config())
    result = assess_diagnostics(warnings, load_score_config(),
                                reviewed_ids={result["diagnostics"][0]["diagnostic_id"]})
    assert result["blocking_count"] == 1
    assert result["diagnostics"][0]["reviewed"] is True


def test_unknown_warning_stays_visible_as_a_risk():
    result = assess_diagnostics([diagnostic("NEW_VERILATOR_RULE")], load_score_config())
    assert result["risk_count"] == 1
    assert result["score"] == 98


def test_invalid_explicit_config_fails_instead_of_silently_relaxing_policy(tmp_path, monkeypatch):
    config = tmp_path / "invalid.json"
    config.write_text("{}")
    monkeypatch.setenv("RTLFORGE_SCORE_CONFIG", str(config))
    with pytest.raises(ValueError, match="penalties"):
        load_score_config()


@pytest.mark.parametrize("origin, line", [("/inputs/top.v:1", 1),
                                         ("/inputs/top.v:2.1-2.20", 2)])
def test_yosys_latch_evidence_supports_old_and_new_source_formats(monkeypatch, origin, line):
    import tool_wrapper

    def run(command, **kwargs):
        (Path(command[-1]).parent / "latches.json").write_text(json.dumps({
            "modules": {"top": {"cells": {"latch": {
                "type": "$dlatch", "attributes": {"src": origin},
            }}}},
        }))
        return {"returncode": 0, "stdout": "", "stderr": "", "duration_ms": 1,
                "timed_out": False, "system_error": None}

    monkeypatch.setattr(tool_wrapper, "run_command", run)
    diagnostics, result = tool_wrapper._yosys_latch_diagnostics(["top.v"])
    assert result["status"] == "PASS"
    assert diagnostics[0]["file"] == "/inputs/top.v"
    assert diagnostics[0]["line"] == line


def test_unavailable_yosys_check_is_explicit_and_does_not_claim_latch_absence(monkeypatch):
    import tool_wrapper

    monkeypatch.setattr(tool_wrapper, "run_command", lambda *a, **kw: {
        "returncode": 1, "stdout": "", "stderr": "unsupported SystemVerilog",
        "duration_ms": 1, "timed_out": False, "system_error": None,
    })
    diagnostics, result = tool_wrapper._yosys_latch_diagnostics(["top.sv"])
    assert diagnostics == []
    assert result["status"] == "UNAVAILABLE"


def test_yosys_frontend_is_explicit_and_rejects_command_injection(monkeypatch, tmp_path):
    from tool_wrapper import _yosys_read_command

    monkeypatch.setenv("RTLFORGE_YOSYS_FRONTEND", "slang")
    command = _yosys_read_command(["/inputs/rtl with spaces.sv"], tmp_path)
    assert command.startswith("read_slang -f ")
    assert (tmp_path / "inputs.f").read_text() == '"/inputs/rtl with spaces.sv"\n'
    monkeypatch.setenv("RTLFORGE_YOSYS_FRONTEND", "verilog")
    assert _yosys_read_command(["top.v"]) == 'read_verilog -sv "top.v"'
    monkeypatch.setenv("RTLFORGE_YOSYS_FRONTEND", "slang; shell arbitrary")
    with pytest.raises(ValueError, match="FRONTEND"):
        _yosys_read_command(["top.v"])
