"""Selected benchmark cases through the current console workflow, with compact progress."""
from __future__ import annotations

import json
import re
import sys
from contextlib import redirect_stdout
from dataclasses import asdict, replace
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from rtlforge import console
from rtlforge.benchmarks.preflight import preflight_references
from rtlforge.benchmarks.rtllm import adapt_rtllm_reference, load_rtllm
from rtlforge.benchmarks.verilogeval import load_human_v2
from rtlforge.console_reporting import token_text
from rtlforge.providers.usage import batch_usage, summarize_calls

DATASETS = {"human-v2": "verilog-eval-human-v2", "rtllm-2.1": "rtllm-2.1"}
UNFINISHED = {"NOT_RUN", "RUNNING", "INTERRUPTED"}
STEPS = {"planner": "planning", "coder": "generating",
         "static_evaluator": "static", "verifier": "simulating",
         "synthesizer": "synthesizing", "debug_decision": "debug",
         "debug_tool": "debug/tool", "debugger": "debug/repair"}


def load_cases(dataset: str, root: Path):
    if dataset not in DATASETS:
        raise ValueError("测试集只能是 human-v2 或 rtllm-2.1")
    return (load_human_v2 if dataset == "human-v2" else load_rtllm)(root)


def historical_failures(runs_root: Path, dataset: str, batch_root: Path | None = None) -> set[str]:
    failed = set()
    batch_root = batch_root or runs_root / "console" / "batch"
    paths = [*(runs_root / dataset).glob("*/reports/*.json"),
             *batch_root.glob(f"*_{dataset}/report.json")]
    for path in sorted(paths):
        try:
            report = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for row in report.get("results", []):
            if row.get("status") in {"FAIL", "FAILED", "PIPELINE_ERROR", "ERROR"}:
                failed.add(row["problem_id"])
    return failed


def select_cases(expression: str, cases, failed: set[str]) -> list[int]:
    """Return stable one-based catalog numbers, never a renumbered subset."""
    expression = expression.strip()
    if expression.lower() == "all":
        return list(range(1, len(cases) + 1))
    if expression.lower() == "failed":
        selected = [i for i, case in enumerate(cases, 1) if case.problem_id in failed]
    else:
        selected = []
        ids = {case.problem_id: i for i, case in enumerate(cases, 1)}
        for token in re.split(r"[,，\s]+", expression):
            if token in ids:
                selected.append(ids[token])
            elif token.isdecimal():
                selected.append(int(token))
            elif match := re.fullmatch(r"(\d+)-(\d+)", token):
                start, end = map(int, match.groups())
                if not 1 <= start <= end <= len(cases):
                    raise ValueError(f"题号范围无效：{token}")
                selected.extend(range(start, end + 1))
            else:
                raise ValueError(f"无法识别题号：{token}")
    if not selected or any(n < 1 or n > len(cases) for n in selected):
        raise ValueError(f"请选择 1-{len(cases)} 的题号；failed 只选择已记录的历史失败题")
    return sorted(set(selected))


def candidate_results(context: dict) -> list[dict]:
    history = context.get("metadata", {}).get("verification_history", [])
    results = []
    for candidate in context.get("candidates", []):
        metadata = candidate.get("metadata", {})
        static = metadata.get("static_evaluation")
        functional = "NOT_RUN"
        for cycle in history:
            for attempt in cycle.get("attempts", []):
                if attempt["candidate_id"] == candidate["candidate_id"]:
                    functional = attempt["status"]
        synthesis = metadata.get("synthesis_result", {})
        results.append({"candidate_id": candidate["candidate_id"],
                        "parent_id": candidate.get("parent_id"),
                        "rtl_path": candidate["artifact_path"],
                        "rtl_sha256": candidate["code_hash"],
                        "static": ("PASS" if static["accepted"] else "FAIL")
                        if static is not None else "NOT_RUN",
                        "static_score": static.get("quality_score") if static else None,
                        "functional": functional,
                        "synthesis": synthesis.get("synthesis_status", "NOT_RUN"),
                        "synthesis_acceptance": synthesis.get("status", "NOT_RUN"),
                        "timing": synthesis.get("timing_status", "NOT_EVALUATED"),
                        "resources": synthesis.get("resources", {}),
                        "wns_ns": synthesis.get("wns_ns"),
                        "resource_status": synthesis.get("resource_status", "NOT_EVALUATED")})
    return results


def case_synthesis(case, settings, overrides):
    from rtlforge.domain.synthesis import SynthesisConstraints

    synthesis = settings.synthesis
    if case.problem_id in overrides:
        custom = overrides[case.problem_id]
        synthesis = None if custom is None else {**(synthesis or {}), **custom}
    if synthesis is None:
        return None
    if not isinstance(synthesis.get("resource_limits", {}), dict):
        raise ValueError("资源上限必须是lut/ff/bram/dsp的JSON对象")
    return SynthesisConstraints.from_dict({
        **synthesis, "top": getattr(case, "module_name", "TopModule"),
    }).to_dict()


def batch_settings_form(settings, environment):
    from rtlforge.configuration import RUNTIME, effective_settings
    from rtlforge.domain.synthesis import SynthesisConstraints

    print("\n批量测试前设置：Enter保留；明确输入仅覆盖本批次，不改写env或单题默认设置。")
    raw = input(f"模型配置文件 [{settings.env_file}]：").strip()
    if raw:
        settings, environment = console.resolve_configuration(
            replace(settings, env_file=str(console.file_path(raw))))
    values = {}
    for suffix, label in (
        ("DOCKER_IMAGE", "Docker镜像（tag或digest，决定EDA工具链版本）"),
        ("DOCKER_BIN", "Docker程序路径（-自动发现）"),
        ("MEMORY_MODE", "Memory模式（off/read_only/read_write）"),
        ("MEMORY_PATH", "Memory目录"),
        ("CANDIDATES", "候选上限（1-3）"), ("MAX_REPAIRS", "修复上限（0-3）"),
        ("EDA_TIMEOUT_SECONDS", "EDA总超时秒"),
        ("SIMULATION_TIMEOUT_SECONDS", "单次仿真超时秒"),
        ("OUTPUT_DIR", "批量结果输出根目录"),
    ):
        name, parser = RUNTIME[suffix]
        raw = input(f"{label} [{getattr(settings, name)}]：").strip()
        if raw:
            values[name] = "" if name == "docker_bin" and raw == "-" else parser(raw)
    settings = replace(settings, **values)
    if settings.memory_mode not in {"off", "read_only", "read_write"}:
        raise ValueError("Memory模式必须是off/read_only/read_write")
    if settings.eda_timeout_seconds <= settings.simulation_timeout_seconds:
        raise ValueError("EDA总超时需大于单次仿真超时，并为编译及诊断预留时间")
    raw = input(f"Ross 知识检索 [{'Y' if settings.ross_enabled else 'N'}]（Y/N）：").strip().lower()
    if raw not in {"", "y", "n"}:
        raise ValueError("Ross 知识检索开关请输入Y或N")
    if raw:
        settings = replace(settings, ross_enabled=raw == "y")
    print("综合开关即工作模式：关闭=A静态/功能；开启=B加入综合反馈闭环。通过口径随启用检查变化。")
    raw = input(f"启用Vivado综合 [{'Y' if settings.synthesis is not None else 'N'}]（Y/N）：")
    if raw.strip().lower() not in {"", "y", "n"}:
        raise ValueError("综合开关请输入Y或N")
    enabled = raw.strip().lower() == "y" or (not raw.strip() and settings.synthesis is not None)
    if not enabled:
        return replace(settings, synthesis=None), environment
    else:
        synthesis = dict(settings.synthesis or effective_settings(settings, {
            **environment, "RTLFORGE_SYNTHESIS_ENABLED": "true",
        }).synthesis)
        print("顶层按每题接口固定：Human v2为TopModule；RTLLM取需求中的Module name。")
        print("综合模式固定out_of_context；时钟/XDC可输入-清空；资源上限输入{}清空。")
        for key, label in (("part", "FPGA器件"), ("clock_port", "时钟端口"),
                           ("clock_period_ns", "时钟周期ns"), ("xdc_path", "XDC文件路径")):
            raw = input(f"{label} [{synthesis.get(key) or '待定'}]：").strip()
            if raw:
                synthesis[key] = None if raw == "-" else (
                    float(raw) if key == "clock_period_ns" else
                    str(console.file_path(raw)) if key == "xdc_path" else raw)
        timing = "Y" if synthesis.get("require_timing", True) else "N"
        raw = input(f"要求时序达标 [{timing}]（Y/N）：")
        if raw.strip().lower() not in {"", "y", "n"}:
            raise ValueError("时序达标开关请输入Y或N")
        if raw.strip():
            synthesis["require_timing"] = raw.strip().lower() == "y"
        scope = synthesis.get("timing_scope", "core")
        raw = input(f"时序范围（core内部路径/io含输入输出路径）[{scope}]：")
        if raw.strip():
            synthesis["timing_scope"] = raw.strip()
        limits = json.dumps(synthesis.get("resource_limits", {}))
        raw = input(f"资源上限JSON（lut/ff/bram/dsp）[{limits}]：")
        if raw.strip():
            synthesis["resource_limits"] = json.loads(raw)
        if not isinstance(synthesis.get("resource_limits", {}), dict):
            raise ValueError("资源上限必须是JSON对象")
        synthesis.pop("top", None)  # A shared saved top cannot rename benchmark interfaces.
        settings = replace(settings, synthesis=SynthesisConstraints.from_dict(synthesis).to_dict())
    paths = {}
    for name, label in (("vivado_mcp_server", "Vivado MCP Server路径"),
                        ("vivado_path", "Vivado程序路径")):
        raw = input(f"{label} [{getattr(settings, name) or '未配置'}]：").strip()
        if raw:
            paths[name] = str(console.file_path(raw))
    raw = input(f"Vivado单次综合超时秒 [{settings.vivado_timeout_seconds}]：").strip()
    if raw:
        paths["vivado_timeout_seconds"] = RUNTIME["VIVADO_TIMEOUT_SECONDS"][1](raw)
    return replace(settings, **paths), environment


def preview_batch(settings, environment, cases, numbers, overrides):
    from rtlforge.configuration import public_model_settings, role_settings
    from rtlforge.domain.synthesis import SynthesisConstraints

    print("\n本批次最终运行配置（本批次显式填写 > env > 已保存设置 > 默认值）：")
    print(f"  配置文件：{settings.env_file}；Docker镜像：{settings.docker_image}")
    print(f"  Docker程序：{settings.docker_bin or '自动发现'}")
    print(f"  Memory模式：{settings.memory_mode}；目录：{settings.memory_path}")
    print(f"  候选上限：{settings.candidates}；修复上限：{settings.max_repairs}")
    print(f"  EDA/仿真超时：{settings.eda_timeout_seconds}/{settings.simulation_timeout_seconds}s")
    print(f"  输出目录：{console.output_directory(settings)}；"
          f"Ross：{'开启' if settings.ross_enabled else '关闭'}")
    for role, model in role_settings(environment, output_limit=settings.max_output_tokens).items():
        print(f"  {role}: " + json.dumps(public_model_settings(model), ensure_ascii=False))
    if not any(case_synthesis(cases[number - 1], settings, overrides) is not None
               for number in numbers):
        print("  Vivado综合：关闭")
        return
    print(f"  Vivado单次综合超时：{settings.vivado_timeout_seconds}s")
    print("逐题最终综合约束（逐题JSON覆盖公共综合设置；顶层由题目固定）：")
    for number in numbers:
        case = cases[number - 1]
        synthesis = case_synthesis(case, settings, overrides)
        top = getattr(case, "module_name", "TopModule")
        label = f"  [{number:03d}] {case.problem_id}；top={top}"
        if synthesis is None:
            print(label + "；综合关闭")
            continue
        print(label + f"；器件={synthesis['part'] or '待补充'}；模式={synthesis['mode']}")
        print(f"    时钟={synthesis['clock_port']}；周期={synthesis['clock_period_ns']}ns；"
              f"XDC={synthesis['xdc_path']}；要求时序达标={synthesis['require_timing']}")
        print(f"    资源上限={synthesis['resource_limits'] or '未设'}")
        print(f"    时序范围={synthesis['timing_scope']}")
        missing = SynthesisConstraints.from_dict(synthesis).missing()
        if missing:
            print("    待补充：" + "；".join(missing))
        for path in (settings.vivado_mcp_server, settings.vivado_path):
            if not path or not console.file_path(path).is_file():
                raise ValueError("启用综合需配置实际存在的Vivado MCP Server及Vivado程序路径")
        if synthesis["xdc_path"] and not console.file_path(synthesis["xdc_path"]).is_file():
            raise ValueError(f"找不到XDC文件：{synthesis['xdc_path']}")


def _run_case(case, row, dataset, settings, environment, case_root, emit):
    from rtlforge.services import DockerEDARunner

    started = perf_counter()
    case_root.mkdir(parents=True)
    row.update(status="RUNNING", result_file=str(case_root / "result.json"), model_calls=[])
    label = f"[{row['number']:03d}] {case.problem_id}"
    emit(label, end="")
    try:
        with (case_root / "console.log").open("w", encoding="utf-8", buffering=1) as log:
            with redirect_stdout(log):
                emit("----preflight", end="")
                runner = DockerEDARunner(
                    case_root / "preflight", image=settings.docker_image,
                    docker_bin=settings.docker_bin or None,
                    timeout_seconds=settings.eda_timeout_seconds,
                    simulation_timeout_seconds=settings.simulation_timeout_seconds,
                    readonly_roots=(case.prompt_path.parent.resolve(),),
                )
                reference = preflight_references(
                    [case], runner, case_root / "preflight.json",
                    artifact_root=case_root / "preflight" / "reference_adapters",
                    reference_adapter=adapt_rtllm_reference if dataset == "rtllm-2.1" else None,
                    include_original_reference=dataset == "human-v2", dataset_name=dataset,
                )["results"][0]
                row["reference_preflight"] = reference
                if reference["status"] != "PASS":
                    row.update(status=("ERROR" if reference["category"] == "SYSTEM_ERROR"
                                       else "SKIPPED_REFERENCE"),
                               failure_category=reference["category"])
                    return
                synthesis = row["synthesis_constraints"]
                row["synthesis_requested"] = synthesis is not None
                previous_step = None

                def progress(node, context):
                    nonlocal previous_step
                    step = STEPS.get(node)
                    if node == "debug_tool":
                        action = context.metadata.get("pending_debug_action", {}).get("action")
                        if action:
                            step = f"debug/{action}"
                    if step and step != previous_step:
                        emit(f"----{step}", end="")
                        previous_step = step

                console.run_requirement(
                    case.read_agent_spec(), replace(settings, synthesis=synthesis),
                    case.testbench_path,
                    run_root=case_root / "run",
                    reference=case.reference_path if dataset == "human-v2" else None,
                    requirement_source=case.prompt_path,
                    task_metadata={
                        "autonomous_benchmark": True,
                        "benchmark_problem_id": case.problem_id,
                        "required_module_name": getattr(case, "module_name", "TopModule"),
                    },
                    node_observer=progress, interactive=False, resolved_environment=environment,
                )
    except KeyboardInterrupt:
        row["status"] = "INTERRUPTED"
        raise
    except Exception as error:
        row.update(status="ERROR", failure_category=type(error).__name__)
        if isinstance(error, (ValueError, OSError)):
            row["error_message"] = str(error)
    finally:
        emit("")  # End this question's live line, including skips, pauses and interrupts.
        contexts = list((case_root / "run").glob("task_*/context.json"))
        if contexts:
            path = contexts[0]
            context = json.loads(path.read_text(encoding="utf-8"))
            row.update(task_id=context["task_id"], context_file=str(path),
                       model_calls=context.get("metadata", {}).get("model_calls", []),
                       candidates=candidate_results(context), stage=context["current_stage"],
                       selected_candidate_id=context.get("selected_candidate_id"))
            row["planner_assumptions"] = (context.get("spec_ir") or {}).get("assumptions", [])
            row["autonomous_blocker"] = context.get("metadata", {}).get("autonomous_blocker")
            row["final_synthesis_constraints"] = context.get("synthesis_constraints")
            row["format_corrections_used"] = context.get("metadata", {}).get(
                "format_corrections_used", 0)
            calls_path = path.with_name("model_calls.jsonl")
            if calls_path.is_file():
                # Telemetry can be written before an interrupted node checkpoints.
                row["model_calls"] = [json.loads(line) for line in
                                      calls_path.read_text(encoding="utf-8").splitlines() if line]
            if row["status"] == "RUNNING":
                row.update(status={"COMPLETED": "PASS",
                                   "CANCELLED": "CANCELLED"}.get(context["current_stage"], "FAIL"),
                           failure_category=context.get("failure_category"))
        elif row["status"] == "RUNNING":
            row.update(status="ERROR", failure_category="MISSING_TASK_CHECKPOINT")
        row["wall_seconds"] = round(perf_counter() - started, 6)


def write_reports(root: Path, report: dict, started: float, case_row=None) -> None:
    rows = report["results"]
    calls = [call for row in rows for call in row.get("model_calls", [])]
    final_candidates = [next((c for c in row.get("candidates", [])
                              if c["candidate_id"] == row.get("selected_candidate_id")), {})
                        for row in rows]
    report["updated_at"] = datetime.now(timezone.utc).isoformat()
    report["metrics"] = {
        "requested": len(rows),
        "completed": sum(r["status"] not in UNFINISHED for r in rows),
        "passed": sum(r["status"] == "PASS" for r in rows),
        "autonomous_passed": sum(r["status"] == "PASS" for r in rows),
        "reference_passed": sum(r.get("reference_preflight", {}).get("status") == "PASS"
                                for r in rows),
        "statuses": {s: sum(r["status"] == s for r in rows)
                     for s in sorted({r["status"] for r in rows})},
        "wall_seconds": round(perf_counter() - started, 6), "model_usage": batch_usage(rows),
        "model_usage_by_model": {
            model: summarize_calls([c for c in calls if (c.get("model") or "UNKNOWN") == model])
            for model in sorted({c.get("model") or "UNKNOWN" for c in calls})},
        "final_candidate_pass_counts": {
            key: sum(c.get(key) == "PASS" for c in final_candidates)
            for key in ("static", "functional", "synthesis", "synthesis_acceptance")},
    }
    metrics = report["metrics"]
    lines = [f"# {report['dataset']} 批量测试", "", f"状态：{report['status']}",
             f"运行方式：{report['wait_policy']}；已结算：{metrics['completed']}/{len(rows)}；"
             f"参考预检通过：{metrics['reference_passed']}/{len(rows)}",
             "状态分布：" + "；".join(f"{s}={n}" for s, n in metrics["statuses"].items()),
             f"自主通过：{metrics['autonomous_passed']}/{len(rows)}", "",
             f"模式：{report['evaluation_mode']}（A=功能流程；B=增加综合反馈；MIXED=逐题不同）",
             "PASS按各题启用的检查统计；跨模式比较时同时查看四项验收状态。", "",
             "| 题号 | 名称 | 状态 | 原因 | 静态 / 仿真 / 综合执行 / 综合验收 | RTL | 结果文件 |",
             "|---|---|---|---|---|---|---|"]
    for row in rows:
        row["model_usage"] = summarize_calls(row.get("model_calls", []))
        selected = next((c for c in row.get("candidates", [])
                         if c["candidate_id"] == row.get("selected_candidate_id")), {})
        row["selected_rtl"] = selected.get("rtl_path")
        checks = " / ".join(selected.get(k, "NOT_RUN") for k in
                            ("static", "functional", "synthesis", "synthesis_acceptance"))
        reason = " / ".join(filter(None, (row.get("failure_category"), row.get("error_type"))))
        lines.append(f"| {row['number']} | {row['problem_id']} | {row['status']} | {reason or '—'} | {checks} | "
                     f"{row.get('selected_rtl') or '—'} | {row.get('result_file') or '—'} |")
    if case_row and case_row.get("result_file"):
        try:
            console.save_json(Path(case_row["result_file"]), case_row)
        except OSError as error:
            # The aggregate checkpoint still contains the outcome and its evidence paths.
            case_row["result_write_error"] = type(error).__name__
    lines += ["", f"完整流程通过：{report['metrics']['passed']} / {len(rows)}"
              "（分母含未运行/跳过题目）",
              "", "## 逐题成本", "",
              "| 题号 | 名称 | 总耗时s | 模型耗时s | 调用数 | "
              "输入token | 输出token | 缓存 |",
              "|---|---|---|---|---|---|---|---|"]
    for row in rows:
        usage = row["model_usage"]
        duration = row.get("wall_seconds", "未运行")
        lines.append(f"| {row['number']} | {row['problem_id']} | {duration} | "
                     f"{usage['latency_ms']/1000:.2f} | {usage['call_count']} | "
                     f"{token_text(usage, 'input_tokens')} | "
                     f"{token_text(usage, 'output_tokens')} | "
                     f"{token_text(usage, 'cached_input_tokens')} |")
    lines += ["",
              "NOT_RUN/NOT_EVALUATED 不是 PASS；综合执行与资源/时序验收分别记录。",
              "Golden TB/参考 RTL 只供确定性检查；本协议为 oracle_assisted_closed_loop。"]
    checkpoint = root / "report.json.tmp"
    checkpoint.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    checkpoint.replace(root / "report.json")
    (root / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def show_case_cost(row, emit):
    usage = row["model_usage"]
    emit(f"[{row['number']:03d}] {row['problem_id']} 成本："
         f"总耗时 {row['wall_seconds']:.2f}s；模型 {usage['latency_ms']/1000:.2f}s / "
         f"{usage['call_count']} 次")
    emit(f"  token输入 {token_text(usage, 'input_tokens')} / "
         f"输出 {token_text(usage, 'output_tokens')} / "
         f"缓存输入 {token_text(usage, 'cached_input_tokens')}")


def _restore_batch_rows(report, source):
    previous = json.loads(source.read_text(encoding="utf-8"))
    if previous.get("schema_version") != report["schema_version"]:
        raise ValueError("只能续跑新版菜单6生成的批次报告")
    for key in ("dataset", "configuration", "roles", "static_quality_policy",
                "wait_policy", "synthesis_overrides"):
        if previous.get(key) != report[key]:
            raise ValueError(f"续跑配置与原报告不同：{key}")
    prior_rows = previous["results"]
    keys = ("number", "problem_id", "inputs", "evaluation_mode", "synthesis_constraints")
    if ([tuple(row.get(key) for key in keys) for row in prior_rows] !=
            [tuple(row.get(key) for key in keys) for row in report["results"]]):
        raise ValueError("续跑题单、输入哈希或逐题综合约束与原报告不同")
    if not any(row["status"] in UNFINISHED for row in prior_rows):
        raise ValueError("该批次已全部结算，没有未完成题")
    for index, row in enumerate(prior_rows):
        if row["status"] not in UNFINISHED:
            report["results"][index] = row
    report["resumed_from"] = str(source.resolve())


def run_batch(dataset, cases, numbers, settings, *, synthesis_overrides=None,
              emit=None, resolved_environment=None, resume_from=None):
    from rtlforge.configuration import public_model_settings, role_settings
    from rtlforge.static_quality import load_score_config

    if emit is None:
        terminal = sys.stdout

        def emit(text, *, end="\n"):
            print(text, end=end, file=terminal, flush=True)
    if resolved_environment is None:
        settings, environment = console.resolve_configuration(settings)
    else:
        environment = resolved_environment
    if dataset not in DATASETS:
        raise ValueError("测试集只能是 human-v2 或 rtllm-2.1")
    if not numbers or len(numbers) != len(set(numbers)) or any(
        type(n) is not int or not 1 <= n <= len(cases) for n in numbers
    ):
        raise ValueError("批量题号必须是有效且不重复的目录序号")
    models = role_settings(environment, output_limit=settings.max_output_tokens)
    overrides = synthesis_overrides or {}
    unknown = overrides.keys() - {case.problem_id for case in cases}
    if unknown:
        raise ValueError(f"逐题综合配置有未知题目：{', '.join(sorted(unknown))}")
    root = console.output_directory(settings) / "batch" / (
        datetime.now().strftime("%Y%m%d_%H%M%S_%f") + "_" + dataset
    )
    report = {"schema_version": 2, "dataset": dataset, "status": "RUNNING",
              "protocol": "oracle_assisted_closed_loop", "orchestrator": "langgraph",
              "created_at": datetime.now(timezone.utc).isoformat(),
              "wait_policy": "autonomous_assumptions",
              "configuration": asdict(settings),
              "configuration_source": ("frozen_batch_settings" if resolved_environment is not None
                                       else "env_and_saved_settings"),
              "roles": {role: public_model_settings(model) for role, model in models.items()},
              "static_quality_policy": load_score_config(),
              "synthesis_overrides": overrides, "results": []}
    for number in numbers:
        case = cases[number - 1]
        row = {"number": number, "problem_id": case.problem_id, "evaluation_mode": "UNKNOWN",
               "status": "NOT_RUN", "model_calls": []}
        try:
            synthesis = case_synthesis(case, settings, overrides)
            paths = {"prompt": case.prompt_path, "testbench": case.testbench_path,
                     "reference": case.reference_path}
            if synthesis and synthesis.get("xdc_path"):
                paths["xdc"] = console.file_path(synthesis["xdc_path"])
            row.update(evaluation_mode="B" if synthesis is not None else "A",
                       synthesis_constraints=synthesis)
            row["inputs"] = {key: {"path": str(path.resolve()),
                                   "sha256": sha256(path.read_bytes()).hexdigest()}
                             for key, path in paths.items()}
        except (ValueError, TypeError, OSError) as error:
            row.update(status="ERROR", failure_category="CASE_INPUT_ERROR",
                       error_type=type(error).__name__, error_message=str(error))
        report["results"].append(row)
    modes = {row["evaluation_mode"] for row in report["results"]}
    report["evaluation_mode"] = next(iter(modes)) if len(modes) == 1 else "MIXED"
    if resume_from is not None:
        _restore_batch_rows(report, resume_from)
    root.mkdir(parents=True)
    started = perf_counter()
    emit(f"批量证据：{root}")
    write_reports(root, report, started)
    try:
        for row in report["results"]:
            if row["status"] != "NOT_RUN":
                if row.get("failure_category") == "CASE_INPUT_ERROR":
                    emit(f"[{row['number']:03d}] {row['problem_id']} ERROR：{row['error_message']}")
                continue
            case = cases[row["number"] - 1]
            case_started = perf_counter()
            try:
                _run_case(case, row, dataset, settings, environment,
                          root / "cases" / f"{row['number']:03d}_{case.problem_id}",
                          emit)
            except KeyboardInterrupt:
                row["status"] = "INTERRUPTED"
                raise
            except Exception as error:
                row.update(status="ERROR", failure_category="CASE_EVIDENCE_ERROR",
                           error_type=type(error).__name__)
            finally:
                row.setdefault("wall_seconds", round(perf_counter() - case_started, 6))
                write_reports(root, report, started, case_row=row)
                show_case_cost(row, emit)
            for candidate in row.get("candidates", []):
                emit(f"[{row['number']:03d}] {case.problem_id} / {candidate['candidate_id']}："
                     f"static={candidate['static']} simulation={candidate['functional']} "
                     f"synthesis={candidate['synthesis']} "
                     f"acceptance={candidate['synthesis_acceptance']}")
                emit(f"  .v：{candidate['rtl_path']}")
            reason = row.get("failure_category")
            emit(f"  {row['status']}" + (f"（{reason}）" if reason else "") +
                 f"；结果：{row.get('result_file') or root / 'report.json'}")
        report["status"] = "FINISHED"
    except KeyboardInterrupt:
        report["status"] = "INTERRUPTED"
        raise
    except Exception:
        report["status"] = "ERROR"
        raise
    finally:
        write_reports(root, report, started)
        metrics = report["metrics"]
        emit(f"批量结束：{metrics['completed']}/{metrics['requested']} 已结算；"
             f"{metrics['passed']}/{metrics['requested']} PASS；成本已逐题保存。")
        emit(f"汇总：{root / 'report.md'}\n原始结果：{root / 'report.json'}")
    return root


def batch_prompt(settings):
    print("\n[1] Human v2  [2] RTLLM 2.1  [/resume] 续跑批次  [/back] 返回")
    choice = input("测试集 [1]：").strip()
    if choice == "/back":
        return
    if choice == "/resume":
        source = console.file_path(input("待续跑的 report.json 路径："))
        previous = json.loads(source.read_text(encoding="utf-8-sig"))
        if previous.get("schema_version") != 2 or previous.get("dataset") not in DATASETS:
            raise ValueError("只能续跑新版菜单6生成的批次报告")
        if previous.get("wait_policy") != "autonomous_assumptions":
            raise ValueError("旧批次使用了不同的澄清策略，请另开自主批次，避免混合结果")
        dataset = previous["dataset"]
        default_root = console.ROOT / "data" / "benchmarks" / DATASETS[dataset]
        raw = input(f"原数据目录 [{default_root}]：").strip()
        cases = load_cases(dataset, console.file_path(raw) if raw else default_root)
        batch_settings = console.Settings(**previous["configuration"])
        _, environment = console.resolve_configuration(batch_settings)
        numbers = [row["number"] for row in previous["results"]]
        pending = sum(row["status"] in UNFINISHED for row in previous["results"])
        if not pending:
            print("该批次已全部结算，没有未完成题。")
            return
        if input(f"按原设置补跑 {pending} 题（消耗模型额度）；输入 Y 继续：").strip().lower() != "y":
            return
        run_batch(dataset, cases, numbers, batch_settings,
                  synthesis_overrides=previous["synthesis_overrides"], resolved_environment=environment,
                  resume_from=source)
        return
    dataset = {"": "human-v2", "1": "human-v2", "2": "rtllm-2.1"}.get(choice)
    if dataset is None:
        raise ValueError("请选择 1 或 2")
    default_root = console.ROOT / "data" / "benchmarks" / DATASETS[dataset]
    raw = input(f"数据目录 [{default_root}]：").strip()
    cases = load_cases(dataset, console.file_path(raw) if raw else default_root)
    resolved, _ = console.resolve_configuration(settings)
    failed = historical_failures(console.ROOT / "runs", dataset,
                                 console.output_directory(resolved) / "batch")
    for number, case in enumerate(cases, 1):
        print(f"[{number:03d}] {case.problem_id}")
    print("支持 1,3,8-12、题目名称、all 或 failed（按历史记录筛选）。")
    expression = input("选择题号（/back 返回）：").strip()
    if expression == "/back":
        return
    numbers = select_cases(expression, cases, failed)
    print(f"已选 {len(numbers)} 题：" + ", ".join(f"{n}:{cases[n-1].problem_id}" for n in numbers))
    print("批量无人值守：模型自行补齐并记录设计假设；无法满足验收时记录原因并继续。")
    batch_settings = replace(settings)
    batch_settings, environment = console.resolve_configuration(batch_settings)
    overrides = {}
    while True:
        batch_settings, environment = batch_settings_form(batch_settings, environment)
        if batch_settings.synthesis is None:
            overrides = {}
        else:
            default = "保留逐题约束" if overrides else "共用当前设置"
            raw = input(f"逐题综合约束 JSON 文件（Enter={default}；- 清除）：").strip()
            if raw == "-":
                overrides = {}
            elif raw:
                overrides = json.loads(console.file_path(raw).read_text(encoding="utf-8-sig"))
                if not isinstance(overrides, dict) or any(v is not None and not isinstance(v, dict)
                                                          for v in overrides.values()):
                    raise ValueError("逐题综合配置应为 {题目名称: 约束对象或null}")
                unknown = overrides.keys() - {case.problem_id for case in cases}
                if unknown:
                    raise ValueError(f"逐题综合配置有未知题目：{', '.join(sorted(unknown))}")
        preview_batch(batch_settings, environment, cases, numbers, overrides)
        choice = input("[Enter/Y] 自主运行（消耗模型额度） [E] 修改设置 [N] 返回：")
        if choice.strip().lower() == "n":
            return
        if choice.strip().lower() in {"", "y"}:
            run_batch(dataset, cases, numbers, batch_settings,
                      synthesis_overrides=overrides, resolved_environment=environment)
            return
