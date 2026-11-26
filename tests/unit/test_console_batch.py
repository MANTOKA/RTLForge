from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from rtlforge import console, providers, services
from rtlforge.benchmarks import console_batch as batch
from rtlforge.benchmarks.rtllm import RTLLMCase
from rtlforge.benchmarks.verilogeval import VerilogEvalCase
from rtlforge.domain.synthesis import SynthesisResult
from rtlforge.providers.base import OutputLimitError
from rtlforge.providers.usage import capture_response
from rtlforge.testing import (
    OFFLINE_COUNTER_SPEC,
    ScriptedProvider,
    counter_candidate_payload,
    counter_plan_payload,
)
from tests.integration.test_langgraph_workflow import PassingRunner


def make_cases(root, dataset="rtllm-2.1", count=2):
    cases = []
    for number in range(1, count + 1):
        directory = root / "dataset" / f"case_{number}"
        directory.mkdir(parents=True)
        prompt, tb, reference = (directory / name for name in
                                 ("design_description.txt", "testbench.v", "verified.v"))
        prompt.write_text(OFFLINE_COUNTER_SPEC, encoding="utf-8")
        tb.write_text("// SECRET_GOLDEN\nmodule tb; endmodule", encoding="utf-8")
        module = "RefModule" if dataset == "human-v2" else "verified_counter"
        reference.write_text(f"// SECRET_REFERENCE\nmodule {module}; endmodule", encoding="utf-8")
        if dataset == "human-v2":
            cases.append(VerilogEvalCase(directory.name, prompt, tb, reference))
        else:
            cases.append(RTLLMCase(directory.name, "control", prompt, tb, reference,
                                   "counter", "verified_counter"))
    return cases


def responses(dataset="rtllm-2.1"):
    plan = counter_plan_payload()
    code = counter_candidate_payload()["candidates"][:1]
    if dataset == "human-v2":
        plan["module_name"] = "TopModule"
        code[0]["rtl"] = code[0]["rtl"].replace("module counter", "module TopModule")
    return plan, {"candidates": code}


def setup_run(tmp_path, monkeypatch, *payloads, runner=None):
    monkeypatch.setattr(console, "ROOT", tmp_path)
    env = tmp_path / ".env.test"
    env.write_text("OPENAI_API_KEY=test-only\nRTLFORGE_MODEL=scripted\n", encoding="utf-8")

    class Metered(ScriptedProvider):
        def generate_structured(self, **kwargs):
            capture_response({"usage": {"input_tokens": 100, "output_tokens": 20,
                                       "input_tokens_details": {"cached_tokens": 10}}})
            return super().generate_structured(**kwargs)

    provider = Metered(*payloads)

    def factory(settings):
        provider.settings = settings
        return provider

    monkeypatch.setattr(providers, "OpenAIResponsesProvider", factory)
    if runner is not None:
        monkeypatch.setattr(services, "DockerEDARunner", lambda *a, **kw: runner)
    settings = console.Settings(env_file=str(env), candidates=1, max_repairs=0, memory_mode="off")
    return settings, provider


def read_report(root):
    return json.loads((root / "report.json").read_text(encoding="utf-8"))


def test_selection_uses_stable_catalog_numbers_and_rejects_invalid_input(tmp_path):
    cases = make_cases(tmp_path, count=4)
    assert batch.select_cases("4, 1-2，case_2", cases, set()) == [1, 2, 4]
    assert batch.select_cases("failed", cases, {"case_3"}) == [3]
    assert batch.select_cases("all", cases, set()) == [1, 2, 3, 4]
    for value in ("0", "5", "3-1", "1-999999999", "", "unknown", "failed"):
        with pytest.raises(ValueError):
            batch.select_cases(value, cases, set())


def test_history_reads_old_and_new_reports_without_changing_them(tmp_path):
    old = tmp_path / "human-v2/model/reports/report.json"
    new = tmp_path / "custom/20261105_human-v2/report.json"
    for path, rows in ((old, [{"problem_id": "old", "status": "FAIL"},
                             {"problem_id": "good", "status": "PASS"}]),
                       (new, [{"problem_id": "new", "status": "ERROR"}])):
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"results": rows}), encoding="utf-8")
    before = old.read_bytes()
    assert batch.historical_failures(tmp_path, "human-v2", tmp_path / "custom") == {"old", "new"}
    assert old.read_bytes() == before


@pytest.mark.parametrize("dataset", ["human-v2", "rtllm-2.1"])
def test_selected_batch_runs_current_graph_hides_oracles_and_accounts_all_calls(
    tmp_path, monkeypatch, capsys, dataset,
):
    cases = make_cases(tmp_path, dataset)
    settings, provider = setup_run(tmp_path, monkeypatch, *responses(dataset),
                                   *responses(dataset), runner=PassingRunner())
    root = batch.run_batch(dataset, cases, [1, 2], settings)
    report = read_report(root)
    assert [r["status"] for r in report["results"]] == ["PASS", "PASS"]
    assert report["metrics"]["model_usage"]["input_tokens"] == 400
    assert report["metrics"]["model_usage"]["output_tokens"] == 80
    assert "model_cost" not in report["metrics"] and "pricing" not in report
    assert report["metrics"]["model_usage"]["by_role"]["planner"]["call_count"] == 2
    output = capsys.readouterr().out
    assert "----planning" in output and "----generating" in output
    assert "----static" in output and "----simulating" in output
    for number in (1, 2):
        prefix = f"[{number:03d}] case_{number}----"
        progress_lines = [line for line in output.splitlines() if line.startswith(prefix)]
        assert progress_lines == [prefix + "preflight----planning----generating"
                                  "----static----simulating"]
        assert output.index(progress_lines[0] + "\n") < output.index(
            f"[{number:03d}] case_{number} / cand_01：static=PASS")
    assert "SpecIR" not in output and "[本段模型成本]" not in output
    assert output.count("case_1 成本：") == output.count("case_2 成本：") == 1
    assert output.count("token输入 200 / 输出 40") == 2
    assert "token输入 400" not in output
    assert "费用" not in output
    assert "## 逐题成本" in (root / "report.md").read_text(encoding="utf-8")
    assert "SECRET_GOLDEN" not in str(provider.requests)
    assert "SECRET_REFERENCE" not in str(provider.requests)
    assert "contract_testbench" not in str(provider.requests)
    for row in report["results"]:
        candidate = row["candidates"][0]
        assert candidate["static"] == candidate["functional"] == "PASS"
        assert candidate["synthesis"] == candidate["synthesis_acceptance"] == "NOT_RUN"
        assert Path(row["selected_rtl"]).is_file()
        assert Path(row["result_file"]).is_file()
        assert Path(row["context_file"]).with_name("events.json").is_file()
        assert Path(row["context_file"]).with_name("model_calls.jsonl").is_file()
        assert report["roles"]["generator"]["model"] == "scripted"


def test_reference_failure_skips_model_calls(tmp_path, monkeypatch):
    class BrokenReference(PassingRunner):
        def run_files(self, action, paths):
            return {"status": "FAIL", "category": "ASSERTION_FAILURE", "errors": []}

    cases = make_cases(tmp_path, count=1)
    settings, provider = setup_run(tmp_path, monkeypatch, runner=BrokenReference())
    report = read_report(batch.run_batch("rtllm-2.1", cases, [1], settings))
    assert report["results"][0]["status"] == "SKIPPED_REFERENCE"
    output = (Path(report["results"][0]["result_file"]).parent / "console.log").read_text(
        encoding="utf-8")
    assert "----preflight" not in output
    assert not provider.requests
    assert report["metrics"]["model_usage"]["call_count"] == 0


def test_functional_failure_does_not_stop_next_case(tmp_path, monkeypatch):
    class FirstCaseFails(PassingRunner):
        def run_files(self, action, paths):
            result = super().run_files(action, paths)
            if (action == "simulate" and paths[-1].name == "counter.v"
                    and "001_case_1" in str(paths[-1])):
                result.update(status="FAIL", category="ASSERTION_FAILURE")
            return result

    cases = make_cases(tmp_path)
    settings, _ = setup_run(tmp_path, monkeypatch, *responses(), *responses(),
                            runner=FirstCaseFails())
    report = read_report(batch.run_batch("rtllm-2.1", cases, [1, 2], settings))
    assert [r["status"] for r in report["results"]] == ["FAIL", "PASS"]
    assert report["results"][0]["candidates"][0]["functional"] == "FAIL"


def test_unresolved_contract_fails_without_prompting_and_continues(tmp_path, monkeypatch):
    cases = make_cases(tmp_path)
    partial = counter_plan_payload()
    partial["clock_edge"] = None
    settings, _ = setup_run(tmp_path, monkeypatch, partial, partial, *responses(),
                            runner=PassingRunner())
    monkeypatch.setattr("builtins.input", lambda _: pytest.fail("batch must not ask a question"))
    report = read_report(batch.run_batch("rtllm-2.1", cases, [1, 2], settings))
    first, second = report["results"]
    assert (first["status"], first["stage"], first["failure_category"]) == (
        "FAIL", "FAILED", "UNRESOLVED_CONTRACT")
    assert first["autonomous_blocker"]["questions"][0]["field"] == "clock_edge"
    assert not first["candidates"] and second["status"] == "PASS"


def test_case_evidence_error_is_recorded_without_stopping_queue(tmp_path, monkeypatch):
    cases = make_cases(tmp_path)
    settings, _ = setup_run(tmp_path, monkeypatch, *responses(), *responses(),
                            runner=PassingRunner())
    get_candidates = batch.candidate_results

    def collect(context):
        if context["metadata"]["benchmark_problem_id"] == "case_1":
            raise json.JSONDecodeError("bad checkpoint", "", 0)
        return get_candidates(context)

    monkeypatch.setattr(batch, "candidate_results", collect)
    root = batch.run_batch("rtllm-2.1", cases, [1, 2], settings)
    report = read_report(root)
    first, second = report["results"]
    assert (first["status"], first["failure_category"], first["error_type"]) == (
        "ERROR", "CASE_EVIDENCE_ERROR", "JSONDecodeError")
    assert second["status"] == "PASS"
    assert report["status"] == "FINISHED" and report["metrics"]["completed"] == 2
    assert "CASE_EVIDENCE_ERROR" in (root / "report.md").read_text(encoding="utf-8")


def test_synthesis_feedback_repairs_and_rechecks_functionality(tmp_path, monkeypatch, capsys):
    cases = make_cases(tmp_path, count=1)
    plan, candidate = responses()
    patched = candidate["candidates"][0]["rtl"].replace("q + 4'b0001", "4'b0001 + q")
    assert patched != candidate["candidates"][0]["rtl"]
    settings, provider = setup_run(
        tmp_path, monkeypatch, plan, candidate,
        {"action": "read_diagnostics", "reason": "inspect timing failure"},
        {"action": "repair", "reason": "address timing"},
        {"patched_rtl": patched, "rationale": "equivalent counter expression",
         "expected_impact": "Timing retested", "risks": []}, runner=PassingRunner(),
    )
    seen = []

    class Synthesizer:
        def synthesize(self, context, rtl):
            assert context.metadata["functional_verified_candidate"] == rtl.candidate_id
            seen.append(rtl.candidate_id)
            passed = len(seen) > 1
            return SynthesisResult(
                rtl.candidate_id, rtl.code_hash, context.synthesis_constraints.to_dict(),
                status="PASS" if passed else "FAIL",
                category="OK" if passed else "SYNTHESIS_TIMING_FAILED", synthesis_status="PASS",
                timing_status="PASS" if passed else "FAIL", wns_ns=1 if passed else -1,
                resources={"lut": 4}, resource_status="PASS", constraints_status="OOC_CORE_ONLY",
            )

    monkeypatch.setattr(console, "make_synthesis_runner", lambda *args: Synthesizer())
    settings = replace(settings, max_repairs=1, synthesis={
        "part": "xc7a12ticsg325-1L", "clock_port": "clk", "clock_period_ns": 10,
    })
    report = read_report(batch.run_batch("rtllm-2.1", cases, [1], settings))
    row = report["results"][0]
    assert row["status"] == "PASS" and len(seen) == 2
    assert row["candidates"][0]["synthesis"] == "PASS"
    assert row["candidates"][0]["synthesis_acceptance"] == "FAIL"
    assert row["candidates"][1]["functional"] == "PASS"
    assert row["candidates"][1]["synthesis_acceptance"] == "PASS"
    output = capsys.readouterr().out
    assert "----debug" in output and "----synthesizing" in output
    assert "----debug/read_diagnostics" in output and "----debug/tool" not in output
    assert "SECRET_GOLDEN" not in str(provider.requests)
    assert "SECRET_REFERENCE" not in str(provider.requests)


def test_interrupt_and_resume_preserve_evidence_and_only_run_unfinished_cases(tmp_path, monkeypatch):
    cases = make_cases(tmp_path, count=3)

    class Interrupt(PassingRunner):
        def run_files(self, action, paths):
            if "002_case_2" in str(paths[-1]):
                raise KeyboardInterrupt
            return super().run_files(action, paths)

    settings, _ = setup_run(tmp_path, monkeypatch, *responses(), runner=Interrupt())
    with pytest.raises(KeyboardInterrupt):
        batch.run_batch("rtllm-2.1", cases, [1, 2, 3], settings)
    original = next((tmp_path / "runs/console/batch").iterdir())
    checkpoint = original / "report.json"
    report = read_report(original)
    assert report["status"] == "INTERRUPTED"
    assert [r["status"] for r in report["results"]] == ["PASS", "INTERRUPTED", "NOT_RUN"]
    assert report["metrics"]["completed"] == 1
    assert report["metrics"]["model_usage"]["call_count"] == 2
    old_report = checkpoint.read_bytes()
    finished_file = Path(report["results"][0]["result_file"])
    old_result = finished_file.read_bytes()
    settings, provider = setup_run(tmp_path, monkeypatch, *responses(), *responses(),
                                   runner=PassingRunner())
    original_prompt = cases[1].prompt_path.read_bytes()
    cases[1].prompt_path.write_bytes(original_prompt + b"\n")
    with pytest.raises(ValueError, match="输入哈希"):
        batch.run_batch("rtllm-2.1", cases, [1, 2, 3], settings, resume_from=checkpoint)
    assert not provider.requests
    cases[1].prompt_path.write_bytes(original_prompt)
    resumed = batch.run_batch("rtllm-2.1", cases, [1, 2, 3], settings, resume_from=checkpoint)
    later = read_report(resumed)
    assert later["resumed_from"] == str(checkpoint)
    assert [r["status"] for r in later["results"]] == ["PASS", "PASS", "PASS"]
    assert later["metrics"]["completed"] == 3
    assert len(provider.requests) == 4 and not (resumed / "cases/001_case_1").exists()
    assert checkpoint.read_bytes() == old_report and finished_file.read_bytes() == old_result


def test_output_limit_never_prompts_or_accepts_partial_rtl(tmp_path, monkeypatch):
    cases = make_cases(tmp_path, count=1)
    settings, _ = setup_run(tmp_path, monkeypatch, runner=PassingRunner())

    class Truncated:
        def generate_structured(self, **kwargs):
            raise OutputLimitError(10, "partial")

    monkeypatch.setattr(providers, "OpenAIResponsesProvider", lambda _: Truncated())
    monkeypatch.setattr("builtins.input", lambda _: pytest.fail("must not retry interactively"))
    row = read_report(batch.run_batch("rtllm-2.1", cases, [1], settings))["results"][0]
    assert row["status"] == "FAIL" and not row["candidates"]
    assert row["model_calls"][0]["status"] == "ERROR"
    assert "model_cost" not in row


def test_batch_form_values_survive_env_and_reach_actual_tools(tmp_path, monkeypatch, capsys):
    cases = make_cases(tmp_path, count=1)
    settings, _ = setup_run(tmp_path, monkeypatch, *responses())
    profile = Path(settings.env_file)
    profile.write_text(profile.read_text(encoding="utf-8") +
                       "RTLFORGE_DOCKER_IMAGE=env-image\nRTLFORGE_MEMORY_MODE=read_write\n"
                       "RTLFORGE_ROSS_ENABLED=true\nRTLFORGE_SYNTHESIS_ENABLED=false\n",
                       encoding="utf-8")
    before = profile.read_bytes()
    mcp, vivado = tmp_path / "mcp.exe", tmp_path / "vivado.exe"
    mcp.touch()
    vivado.touch()
    answers = {"Docker镜像": "batch-image", "Memory模式": "off", "启用Vivado综合": "y",
               "Ross 知识检索": "n",
               "FPGA器件": "xc7a12ticsg325-1L", "时钟端口": "clk", "时钟周期ns": "5",
               "资源上限JSON": '{"lut":12}', "Vivado MCP Server路径": str(mcp),
               "Vivado程序路径": str(vivado), "EDA总超时秒": "180",
               "单次仿真超时秒": "90"}
    monkeypatch.setattr("builtins.input", lambda prompt: next(
        (value for key, value in answers.items() if prompt.startswith(key)), ""))
    resolved, environment = console.resolve_configuration(settings)
    assert resolved.ross_enabled
    chosen, frozen = batch.batch_settings_form(resolved, environment)
    batch.preview_batch(chosen, frozen, cases, [1], {})
    options, constraints = [], []

    def runner(*args, **kwargs):
        options.append(kwargs)
        return PassingRunner()

    class Synthesizer:
        def synthesize(self, context, candidate):
            constraints.append(context.synthesis_constraints.to_dict())
            return SynthesisResult(candidate.candidate_id, candidate.code_hash, constraints[-1],
                                   status="PASS", category="OK", synthesis_status="PASS")

    monkeypatch.setattr(services, "DockerEDARunner", runner)
    monkeypatch.setattr(console, "make_synthesis_runner", lambda *args: Synthesizer())
    import rtlforge.memory as memory

    monkeypatch.setattr(memory, "SQLiteMemoryStore",
                        lambda *a, **kw: pytest.fail("Memory must be off"))
    report = read_report(batch.run_batch("rtllm-2.1", cases, [1], chosen,
                                         resolved_environment=frozen))
    assert report["results"][0]["status"] == "PASS"
    assert all(item["image"] == "batch-image" for item in options)
    assert all(item["timeout_seconds"] == 180 for item in options)
    assert constraints[0]["clock_period_ns"] == 5
    assert constraints[0]["resource_limits"] == {"lut": 12}
    assert constraints[0]["top"] == "counter"
    assert report["configuration"]["memory_mode"] == "off"
    assert report["configuration"]["ross_enabled"] is False
    assert report["configuration_source"] == "frozen_batch_settings"
    assert profile.read_bytes() == before
    assert settings.docker_image == "rtlforge-sandbox:latest" and settings.synthesis is None
    output = capsys.readouterr().out
    assert "Docker镜像：batch-image" in output and "Memory模式：off" in output
    assert "Ross：关闭" in output
    assert "周期=5.0ns" in output and "top=counter" in output


def test_preview_and_execution_share_per_case_overrides_and_locked_top(
    tmp_path, monkeypatch, capsys,
):
    cases = make_cases(tmp_path, "human-v2")
    settings, _ = setup_run(tmp_path, monkeypatch)
    executable = tmp_path / "tool.exe"
    executable.touch()
    settings = replace(settings, vivado_mcp_server=str(executable), vivado_path=str(executable),
                       synthesis={"part": "xc7a12ticsg325-1L", "clock_port": "clk",
                                  "clock_period_ns": 10, "resource_limits": {"lut": 100}})
    settings, environment = console.resolve_configuration(settings)
    overrides = {"case_1": {"top": "wrong_saved_top", "clock_period_ns": 7,
                             "resource_limits": {"lut": 20}}, "case_2": None}
    batch.preview_batch(settings, environment, cases, [1, 2], overrides)
    first = batch.case_synthesis(cases[0], settings, overrides)
    assert first["top"] == "TopModule" and first["resource_limits"] == {"lut": 20}
    assert batch.case_synthesis(cases[1], settings, overrides) is None
    output = capsys.readouterr().out
    assert "周期=7ns" in output and "{'lut': 20}" in output
    assert "wrong_saved_top" not in output
    assert "case_2；top=TopModule；综合关闭" in output


def test_batch_prompt_exposes_settings_before_confirmation_and_can_cancel(
    tmp_path, monkeypatch, capsys,
):
    cases = make_cases(tmp_path, "human-v2", count=1)
    settings, provider = setup_run(tmp_path, monkeypatch)
    monkeypatch.setattr(batch, "load_cases", lambda *args: cases)
    monkeypatch.setattr(batch, "historical_failures", lambda *args: {"case_1"})
    monkeypatch.setattr(batch, "run_batch",
                        lambda *a, **kw: pytest.fail("cancelled batch must not run"))
    prompts = []

    def answer(prompt):
        prompts.append(prompt)
        if prompt.startswith("选择题号"):
            return "1"
        if prompt.startswith("[Enter/Y]"):
            return "n"
        return ""

    monkeypatch.setattr("builtins.input", answer)
    batch.batch_prompt(settings)
    assert any(p.startswith("Docker镜像") for p in prompts)
    assert any(p.startswith("Memory模式") for p in prompts)
    assert any(p.startswith("Ross 知识检索") for p in prompts)
    assert any(p.startswith("启用Vivado综合") for p in prompts)
    assert not any(p.startswith(("逐题综合约束", "FPGA器件", "时钟", "XDC", "资源上限",
                                 "Vivado MCP", "Vivado程序", "Vivado单次综合")) for p in prompts)
    assert prompts[-1].startswith("[Enter/Y]")
    assert not provider.requests
    output = capsys.readouterr().out
    assert "Vivado综合：关闭" in output
    assert "逐题最终综合约束" not in output and "Vivado单次综合超时" not in output
    assert "[001] case_1\n" in output and "[历史失败]" not in output
    assert not any("单价" in p for p in prompts)
    assert not (tmp_path / "runs").exists()


def test_menu_runs_all_with_assumptions_and_no_interactive_wait(tmp_path, monkeypatch):
    cases = make_cases(tmp_path, "human-v2")
    cases[0].prompt_path.write_text(
        "Create a 4-bit wraparound counter with clk, an active-high synchronous rst, and q.",
        encoding="utf-8",
    )
    partial, _ = responses("human-v2")
    partial["clock_edge"] = None
    complete, candidate = responses("human-v2")
    assumption = "Assume clk samples on its rising edge."
    complete["assumptions"].append(assumption)
    settings, provider = setup_run(tmp_path, monkeypatch, partial, complete, candidate,
                                   *responses("human-v2"), runner=PassingRunner())
    monkeypatch.setattr(batch, "load_cases", lambda *args: cases)
    monkeypatch.setattr(batch, "batch_settings_form", lambda s, env: (s, env))
    answers = iter(["", "", "all", ""])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    batch.batch_prompt(settings)
    report = read_report(next((tmp_path / "runs/console/batch").iterdir()))
    assert report["wait_policy"] == "autonomous_assumptions"
    assert [r["status"] for r in report["results"]] == ["PASS", "PASS"]
    assert assumption in report["results"][0]["planner_assumptions"]
    assert "select consistent engineering behavior yourself" in provider.requests[0]["instructions"]
    retry = json.loads(provider.requests[1]["input_text"])
    assert retry["missing_semantics"][0]["field"] == "clock_edge"
    assert "no user input is available" in retry["validation_error"]
    assert assumption in provider.requests[2]["input_text"]
    assert report["metrics"]["completed"] == 2 and report["metrics"]["autonomous_passed"] == 2


def test_enabling_synthesis_inherits_disabled_env_fields_and_can_clear_them(tmp_path, monkeypatch):
    settings, _ = setup_run(tmp_path, monkeypatch)
    profile = Path(settings.env_file)
    profile.write_text(profile.read_text(encoding="utf-8") +
                       "RTLFORGE_SYNTHESIS_ENABLED=false\nRTLFORGE_SYNTHESIS_PART=xc7a12ticsg325-1L\n"
                       "RTLFORGE_SYNTHESIS_CLOCK_PORT=old_clk\n"
                       "RTLFORGE_SYNTHESIS_CLOCK_PERIOD_NS=20\n"
                       "RTLFORGE_SYNTHESIS_XDC_PATH=old.xdc\n", encoding="utf-8")
    settings, environment = console.resolve_configuration(settings)
    assert settings.synthesis is None
    answers = {"启用Vivado综合": "y", "时钟端口": "clk", "XDC文件路径": "-"}
    monkeypatch.setattr("builtins.input", lambda prompt: next(
        (value for key, value in answers.items() if prompt.startswith(key)), ""))
    chosen, _ = batch.batch_settings_form(settings, environment)
    assert chosen.synthesis["part"] == "xc7a12ticsg325-1L"
    assert chosen.synthesis["clock_period_ns"] == 20
    assert chosen.synthesis["clock_port"] == "clk"
    assert chosen.synthesis["xdc_path"] is None


def test_per_case_synthesis_prompt_follows_enable_and_clears_when_disabled(
    tmp_path, monkeypatch,
):
    cases = make_cases(tmp_path, count=1)
    settings, _ = setup_run(tmp_path, monkeypatch)
    tool = tmp_path / "tool.exe"
    tool.touch()
    override = tmp_path / "synthesis.json"
    override.write_text('{"case_1": {"clock_period_ns": 7}}', encoding="utf-8")
    monkeypatch.setattr(batch, "load_cases", lambda *args: cases)
    prompts, previews, launches = [], [], []
    monkeypatch.setattr(batch, "preview_batch",
                        lambda s, env, cases, numbers, overrides: previews.append((s, overrides)))
    monkeypatch.setattr(batch, "run_batch", lambda *a, **kw: launches.append(kw["synthesis_overrides"]))
    enable = iter(["y", "n"])
    confirm = iter(["e", "y"])

    def answer(prompt):
        prompts.append(prompt)
        if prompt.startswith("选择题号"):
            return "1"
        if prompt.startswith("启用Vivado综合"):
            return next(enable)
        if prompt.startswith(("Vivado MCP Server路径", "Vivado程序路径")):
            return str(tool)
        if prompt.startswith("逐题综合约束"):
            return str(override)
        if prompt.startswith("[Enter/Y]"):
            return next(confirm)
        return ""

    monkeypatch.setattr("builtins.input", answer)
    batch.batch_prompt(settings)
    assert previews[0][1] == {"case_1": {"clock_period_ns": 7}}
    assert previews[0][0].vivado_mcp_server == previews[0][0].vivado_path == str(tool)
    assert previews[1][0].synthesis is None and previews[1][1] == {}
    assert launches == [{}]
    switches = [i for i, p in enumerate(prompts) if p.startswith("启用Vivado综合")]
    extra = [i for i, p in enumerate(prompts) if p.startswith(("逐题综合约束", "FPGA器件", "Vivado MCP"))]
    assert len(extra) == 3 and all(switches[0] < i < switches[1] for i in extra)


@pytest.mark.parametrize("answers", [
    {"Memory模式": "invalid"}, {"EDA总超时秒": "10"},
    {"Ross 知识检索": "invalid"},
    {"启用Vivado综合": "y", "资源上限JSON": "[]"},
])
def test_invalid_batch_form_is_rejected_before_model_calls(tmp_path, monkeypatch, answers):
    settings, provider = setup_run(tmp_path, monkeypatch)
    settings, environment = console.resolve_configuration(settings)
    monkeypatch.setattr("builtins.input", lambda prompt: next(
        (value for key, value in answers.items() if prompt.startswith(key)), ""))
    with pytest.raises(ValueError):
        batch.batch_settings_form(settings, environment)
    assert not provider.requests
