from __future__ import annotations

import json
import os
from pathlib import Path

from rtlforge import console, providers, services
from rtlforge.console_reporting import ConsoleReporter, print_activity, token_text
from rtlforge.domain import RTLTaskContext, TaskStage
from rtlforge.domain.models import Event, EventType
from rtlforge.testing import ScriptedProvider, counter_candidate_payload, counter_plan_payload
from tests.integration.test_langgraph_workflow import PassingRunner


def test_live_retrieval_summary_and_disabled_memory(tmp_path, capsys):
    print_activity({"kind": "knowledge_begin", "role": "generator", "remaining": 8})
    print_activity({"kind": "knowledge_result", "role": "generator",
                    "action": "search_skills", "query": "Vivado reset", "hits": 0,
                    "status": "OK", "duration_ms": 250})
    print_activity({"kind": "knowledge_result", "role": "planner",
                    "action": "search_docs", "query": "", "hits": None,
                    "status": "UNAVAILABLE", "duration_ms": 1000})
    print_activity({"kind": "knowledge_done", "role": "debugger", "remaining": 8, "calls": 0})
    reporter = ConsoleReporter(tmp_path, tmp_path / "requirement.txt")
    context = RTLTaskContext("task", "requirement")
    reporter.show_events([Event("task", EventType.MEMORY_RETRIEVED, TaskStage.GENERATING, {
        "role": "generator", "mode": "off", "types": ["DESIGN_PATTERN"],
        "hits": 0, "memory_ids": [], "duration_ms": 0,
    })], context)
    out = capsys.readouterr().out
    assert "返回 0 条" in out and "UNAVAILABLE" in out
    assert "本轮未调用检索工具" in out and "DESIGN_PATTERN：已关闭" in out
    assert "Vivado reset" in out and "0.25s" in out


def test_artifacts_change_by_content_not_mtime_or_json_format(tmp_path, capsys):
    reporter = ConsoleReporter(tmp_path, tmp_path / "input.txt")
    path = tmp_path / "spec_ir.json"
    console.save_json(path, {"clock": "clk", "reset_kind": "synchronous"})
    stamp = path.stat().st_mtime_ns
    console.save_json(path, {"clock": "clk", "reset_kind": "synchronous"})
    assert path.stat().st_mtime_ns == stamp
    reporter.show_files()
    assert str(path) in capsys.readouterr().out
    os.utime(path, ns=(stamp + 1000, stamp + 1000))
    path.write_text('{"reset_kind":"synchronous","clock":"clk"}', encoding="utf-8")
    reporter.show_files()
    assert capsys.readouterr().out == ""
    console.save_json(path, {"clock": "clk", "reset_kind": "asynchronous"})
    reporter.show_files()
    assert str(path) in capsys.readouterr().out
    console.save_json(tmp_path / "knowledge/decisions.json", [{"action": "none"}])
    console.save_json(tmp_path / "cost_summary.json", {"wall_seconds": 20})
    reporter.show_files()
    assert capsys.readouterr().out == ""


def test_requirement_and_clarification_display_keep_full_evidence_private(tmp_path, capsys):
    reporter = ConsoleReporter(tmp_path, tmp_path / "requirement.txt")
    context = RTLTaskContext("task", "PRIVATE_REQUIREMENT_BODY")
    events = [Event("task", EventType.TASK_CREATED, TaskStage.CREATED,
                    {"raw_spec": context.raw_spec}),
              Event("task", EventType.CLARIFICATION_ANSWERED, TaskStage.SPECIFYING,
                    {"message": "PRIVATE_ANSWER", "questions": ["DUPLICATE_QUESTION"]})]
    reporter.show_events(events, context)
    out = capsys.readouterr().out
    assert str(tmp_path / "requirement.txt") in out
    assert "补充说明已记录" in out
    assert not any(s in out for s in (
        "PRIVATE_REQUIREMENT_BODY", "PRIVATE_ANSWER", "DUPLICATE_QUESTION",
    ))
    assert events[0].payload["raw_spec"] == "PRIVATE_REQUIREMENT_BODY"
    reporter.show_events(events, context)
    assert capsys.readouterr().out == ""


def test_confirm_hides_internal_paths_and_shows_output_directory(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda _: "n")
    settings = console.Settings(
        env_file=str(tmp_path / "absent.env"), vivado_mcp_server="INTERNAL_MCP_PATH",
        vivado_path="INTERNAL_VIVADO", amd_doc_search_url="INTERNAL_AMD_URL",
        output_dir=str(tmp_path / "tasks"),
    )
    assert not console.confirm(settings, None)
    out = capsys.readouterr().out
    assert str(tmp_path / "tasks") in out
    assert not any(s in out for s in ("INTERNAL_MCP_PATH", "INTERNAL_VIVADO", "INTERNAL_AMD_URL",
                                      "vivado_mcp_server", "vivado_path", "amd_doc_search_url"))


def test_edit_settings_prompts_for_output_but_not_internal_executables(tmp_path, monkeypatch):
    prompts = []
    monkeypatch.setattr(console, "SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr("builtins.input", lambda prompt: prompts.append(prompt) or "")
    console.edit_settings(console.Settings(synthesis={}))
    assert any("任务输出目录" in p for p in prompts)
    assert not any("exe 路径" in p or "可执行文件路径" in p for p in prompts)


def test_requirement_source_is_explicit_and_multiline_uses_snapshot(tmp_path, monkeypatch):
    path = tmp_path / "需求.txt"
    path.write_text("内容", encoding="utf-8")
    monkeypatch.setattr("builtins.input", lambda _: str(path))
    assert console.read_requirement(with_source=True) == ("内容", path)
    answers = iter(["直接输入", "/run"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    assert console.read_requirement(with_source=True) == ("直接输入", None)


def test_costs_include_partial_usage_failed_attempts_wait_and_roles(tmp_path, monkeypatch, capsys):
    import rtlforge.console_reporting as reporting

    moments = iter([0.0, 5.0])
    monkeypatch.setattr(reporting, "perf_counter", lambda: next(moments))
    reporter = ConsoleReporter(tmp_path, tmp_path / "input.txt")
    reporter.step("GENERATING", "EVALUATING", 2.5)
    reporter.user_wait_seconds = 1.0
    context = RTLTaskContext("task", "req")
    context.metadata["model_calls"] = [
        {"role": "generator", "status": "ERROR", "latency_ms": 1200,
         "usage_status": "NOT_REPORTED", "input_tokens": None, "output_tokens": None,
         "cached_input_tokens": None},
        {"role": "generator", "status": "SUCCESS", "latency_ms": 1300,
         "usage_status": "REPORTED", "input_tokens": 10, "output_tokens": 20,
         "cached_input_tokens": 3},
    ]
    reporter.costs(context, final=True)
    summary = json.loads((tmp_path / "cost_summary.json").read_text(encoding="utf-8"))
    assert summary["wall_seconds"] == 5 and summary["processing_seconds"] == 2.5
    assert summary["user_wait_seconds"] == 1
    assert summary["model_usage"]["failed_calls"] == 1
    assert summary["model_usage"]["input_tokens"] == 10
    out = capsys.readouterr().out
    assert "部分报告" in out and "generator" in out
    assert token_text({"output_tokens": 0, "output_tokens_reported_calls": 1,
                       "call_count": 1}, "output_tokens") == "0"
    assert token_text({"output_tokens": None}, "output_tokens") == "未报告"


def test_console_reveals_blocker_rejection_and_uses_configured_task_root(
    tmp_path, monkeypatch, capsys,
):
    monkeypatch.setattr(console, "ROOT", tmp_path)
    profile = tmp_path / ".env.test"
    target = tmp_path / "chosen-output"
    profile.write_text("OPENAI_API_KEY=test\nRTLFORGE_MODEL=scripted\n"
                       f"RTLFORGE_OUTPUT_DIR={target.as_posix()}\n", encoding="utf-8")
    payloads = counter_candidate_payload()["candidates"]
    provider = ScriptedProvider(counter_plan_payload(), {"candidates": payloads[:1]},
                                {"candidates": payloads[1:2]})
    monkeypatch.setattr(providers, "OpenAIResponsesProvider", lambda _: provider)

    class LowFirstScore(PassingRunner):
        def run(self, action, candidate_path):
            result = super().run(action, candidate_path)
            if action == "eval_quality" and Path(candidate_path).parent.name == "cand_01":
                result["errors"] = [{"severity": "WARNING", "type": "LATCH",
                                     "file": str(candidate_path), "line": 5,
                                     "message": "Latch inferred"}]
            return result

    monkeypatch.setattr(services, "DockerEDARunner", lambda *a, **kw: LowFirstScore())
    golden = tmp_path / "golden.sv"
    golden.write_text("PRIVATE_GOLDEN", encoding="utf-8")
    source = tmp_path / "requirement.txt"
    source.write_text("PRIVATE_REQUIREMENT_BODY", encoding="utf-8")
    settings = console.Settings(env_file=str(profile), memory_mode="off",
                                candidates=2, max_repairs=0)
    console.run_requirement(source.read_text(), settings, golden, requirement_source=source)
    out = capsys.readouterr().out
    task = next(target.glob("*/task_*/context.json")).parent
    context = json.loads((task / "context.json").read_text(encoding="utf-8"))
    assert context["current_stage"] == "COMPLETED"
    assert context["selected_candidate_id"] == "cand_02"
    assert "70.0/100" in out and "参考线 75" in out and "[策略] cand_01" in out
    assert "重新生成下一候选" in out
    assert str(source) in out and "PRIVATE_REQUIREMENT_BODY" not in out
    assert "Ross知识能力" not in out
    for name in ("spec_ir.json", "task_tree.json"):
        assert out.count(f"  输出：{task / name}") == 1
    assert "正在执行下一阶段" not in out
    assert "[成本汇总]" in out and "未报告" in out
    cost = json.loads((task / "cost_summary.json").read_text(encoding="utf-8"))
    assert cost["model_usage"]["call_count"] == 3
    events = json.loads((task / "events.json").read_text(encoding="utf-8"))
    assert events[0]["payload"]["raw_spec"] == source.read_text()
    assert task / "context.json" in console.recent_tasks(settings, 10)


def test_menu4_has_zero_llm_cost_and_uses_output_directory(tmp_path, monkeypatch, capsys):
    import rtlforge.continuation as continuation
    import rtlforge.synthesize as synthesize
    from rtlforge.domain import Candidate

    monkeypatch.setattr(console, "ROOT", tmp_path)
    profile = tmp_path / ".env"
    profile.write_text("", encoding="utf-8")
    rtl = tmp_path / "candidate.v"
    rtl.write_text("module dut; endmodule", encoding="utf-8")
    source_path = tmp_path / "old/task_old/context.json"
    source_path.parent.mkdir(parents=True)
    (source_path.parent.parent / "provided_tb.sv").write_text("TB", encoding="utf-8")
    previous = RTLTaskContext("task_old", "old requirement", candidates=[
        Candidate("cand_01", str(rtl), "hash"),
    ], selected_candidate_id="cand_01")
    monkeypatch.setattr(continuation, "read_source", lambda _: (source_path, previous))
    answers = iter([str(source_path), "", "", "y"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    calls = []

    def fake_synthesis(*args, **kwargs):
        output = kwargs["output"]
        calls.append(output)
        context = RTLTaskContext("task_old", "old requirement", current_stage=TaskStage.COMPLETED)
        console.save_json(output / "task_old/context.json", context.to_dict())
        return {"static_passed": True, "functional_passed": True,
                "synthesis": {"status": "PASS", "timing_status": "PASS", "wns_ns": 1.0}}

    monkeypatch.setattr(synthesize, "synthesize_existing", fake_synthesis)
    console.continue_prompt(console.Settings(
        env_file=str(profile), output_dir="chosen", synthesis={"part": "part"},
        vivado_mcp_server="INTERNAL_MCP", vivado_path="INTERNAL_VIVADO",
    ), synthesis_only=True)
    assert calls[0].is_relative_to(tmp_path / "chosen/synthesis")
    summary = json.loads((calls[0] / "task_old/cost_summary.json").read_text(encoding="utf-8"))
    assert summary["model_usage"]["call_count"] == 0
    out = capsys.readouterr().out
    assert "输入 0，输出 0" in out
    assert "INTERNAL_MCP" not in out and "INTERNAL_VIVADO" not in out


def test_console_shows_research_before_rtl_and_records_sources(tmp_path, monkeypatch, capsys):
    from tests.unit.test_ross_knowledge import action, catalog_fixture

    catalog = catalog_fixture(tmp_path)
    monkeypatch.setattr(console, "ROOT", tmp_path)
    profile = tmp_path / ".env.test"
    profile.write_text("OPENAI_API_KEY=test\nRTLFORGE_MODEL=scripted\n", encoding="utf-8")
    provider = ScriptedProvider(
        action("search_skills", query="lint"), action(), counter_plan_payload(),
        action("search_examples", query="FPGA"),
        action("read_example", entry="example:hls-intro-matmul"), action(),
        {"candidates": counter_candidate_payload()["candidates"][:1]},
    )
    monkeypatch.setattr(providers, "OpenAIResponsesProvider", lambda _: provider)
    monkeypatch.setattr(services, "DockerEDARunner", lambda *a, **kw: PassingRunner())
    tb = tmp_path / "golden.sv"
    tb.write_text("SECRET_GOLDEN", encoding="utf-8")
    console.run_requirement("counter", console.Settings(
        env_file=str(profile), memory_mode="off", candidates=1, max_repairs=0,
        ross_enabled=True, ross_catalog=str(catalog.database), amd_doc_search_enabled=False,
    ), tb)
    out = capsys.readouterr().out
    assert "[检索调查] planner" in out and "[检索调查] generator" in out
    assert "[Memory 检索] generator / DESIGN_PATTERN：已关闭" in out
    assert out.index("[检索调查] generator") < out.index("EVENT_CANDIDATES_GENERATED")
    assert "example:hls-intro-matmul" in out
    assert "SECRET_GOLDEN" not in out and "# FPGA design reference" not in out
    task = next((tmp_path / "runs/console").glob("*/task_*/context.json")).parent
    context = json.loads((task / "context.json").read_text(encoding="utf-8"))
    assert context["current_stage"] == "COMPLETED"
    assert len(list((task / "knowledge").glob("call_*.json"))) == 3
    (task / "console.log").write_text(out, encoding="utf-8")
