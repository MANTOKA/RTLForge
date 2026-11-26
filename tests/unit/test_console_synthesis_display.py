from __future__ import annotations

import json

import pytest

from rtlforge.console_reporting import ConsoleReporter
from rtlforge.domain import Candidate, EventType, RTLTaskContext, TaskStage
from rtlforge.domain.models import Event


def test_synthesis_event_is_linewise_deduplicated_and_leaves_evidence_unchanged(tmp_path, capsys):
    directory = tmp_path / "candidates/cand_02/synthesis/attempt_001"
    directory.mkdir(parents=True)
    evidence = {"directory": str(directory), "result": str(directory / "result.json"),
                "utilization.rpt": str(directory / "utilization.rpt"),
                "timing.rpt": str(directory / "timing.rpt")}
    result = {
        "candidate_id": "cand_02", "rtl_sha256": "a" * 64, "status": "PASS",
        "resource_status": "NOT_REQUESTED", "constraints_status": "OOC_CORE_ONLY",
        "timing_status": "PASS", "wns_ns": 3.106, "resources": {
            "lut": 4649.0, "ff": 3985.0, "bram": 0.0, "dsp": 0.0,
        }, "constraints": {"top": "decoder", "part": "xc7a12ticsg325-1L",
                           "clock_port": "clk", "clock_period_ns": 10.0,
                           "mode": "out_of_context", "resource_limits": {}},
        "critical_path_summary": "RAW_TIMING_BODY\n" + "PATH_ROWS\n" * 100,
        "evidence": evidence,
    }
    path = directory / "result.json"
    path.write_text(json.dumps(result, indent=2), encoding="utf-8")
    before = path.read_bytes()
    (directory / "mcp_tools.json").write_text('{"tools": ["RAW_MCP_TOOLS"]}', encoding="utf-8")
    context = RTLTaskContext("task", "decoder", candidates=[
        Candidate("cand_02", "decoder.v", "a" * 64, metadata={"synthesis_result": result}),
    ], selected_candidate_id="cand_02")
    reporter = ConsoleReporter(tmp_path, tmp_path / "input.txt")
    reporter.activity({"kind": "tool_start", "action": "vivado_mcp_synthesize",
                       "candidate": "cand_02"})
    reporter.activity({"kind": "tool_end", "action": "vivado_mcp_synthesize", "status": "PASS",
                       "category": "OK", "duration_ms": 208090})
    payload = {k: v for k, v in result.items() if k != "evidence"}
    events = [Event("task", EventType.SYNTHESIS_CHECKED, TaskStage.SYNTHESIZING, payload)]
    reporter.show_events(events, context)
    reporter.show_files()
    reporter.show_synthesis(result)
    out = capsys.readouterr().out
    assert out.count("[综合结果]") == 1
    for line in ("  综合验收：通过", "  时钟周期：10 ns", "  LUT：4649", "  FF：3985",
                 "  BRAM：0", "  DSP：0", "  WNS：+3.106 ns", "  综合耗时：208.09 秒",
                 "  资源上限：未设置", "  资源验收：未设置",
                 "  约束覆盖：OOC核心时钟与内部端点", f"  结果JSON：{path}"):
        assert line in out.splitlines()
    assert not any(s in out for s in ("RAW_TIMING_BODY", "PATH_ROWS", "rtl_sha256", "\\n",
                                      "RAW_MCP_TOOLS", "EVENT_SYNTHESIS_CHECKED", "{\""))
    assert path.read_bytes() == before
    reporter.show_events(events, context)
    reporter.show_files()
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("status,label", [("FAIL", "未通过"), ("ERROR", "工具错误")])
def test_synthesis_failure_keeps_category_and_unknown_metrics(tmp_path, capsys, status, label):
    reporter = ConsoleReporter(tmp_path, tmp_path / "input.txt")
    reporter.show_synthesis({"candidate_id": "cand_01", "status": status,
                             "category": "TIMING_VIOLATION", "timing_status": "FAIL",
                             "diagnostics": ["first reason\nlarge report body", ""]})
    out = capsys.readouterr().out
    assert f"综合验收：{label}" in out
    assert "LUT：未报告" in out and "WNS：未报告" in out and "综合耗时：未记录" in out
    assert "失败类别：TIMING_VIOLATION" in out and "诊断1：first reason" in out
    assert "large report body" not in out
