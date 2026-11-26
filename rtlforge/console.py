"""Interactive local RTL workbench, independent of benchmark/demo entrypoints."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
SETTINGS_PATH = ROOT / "work" / "console_settings.json"


@dataclass
class Settings:
    candidates: int = 2
    max_repairs: int = 3
    memory_mode: str = "read_write"
    env_file: str = ".env"
    docker_image: str = "rtlforge-sandbox:latest"
    max_output_tokens: int | None = None
    output_limit_override: int | None = None
    synthesis: dict | None = None
    vivado_mcp_server: str = ""
    vivado_path: str = ""
    ross_enabled: bool = False
    ross_catalog: str = "work/ross_catalog.sqlite"
    amd_doc_search_enabled: bool = True
    amd_doc_search_url: str = "https://ross.amd.com/mcp/doc-search"
    memory_path: str = "memory_data"
    docker_bin: str = ""
    eda_timeout_seconds: int = 120
    vivado_timeout_seconds: int = 1800
    ross_calls_per_role: int = 6
    ross_calls_per_task: int = 18
    amd_doc_timeout_seconds: int = 45
    amd_doc_top_k: int = 5
    amd_doc_alpha: float = 0.8
    output_dir: str = "runs/console"
    simulation_timeout_seconds: int = 60


def file_path(value: str) -> Path:
    return Path(value.strip().strip('"').strip("'")).expanduser().resolve()


def output_directory(settings: Settings) -> Path:
    path = Path(settings.output_dir).expanduser()
    return (path if path.is_absolute() else ROOT / path).resolve()


def read_requirement(*, with_source=False):
    print("\n请输入 RTL 需求：可粘贴 txt 路径；文本可多行，单独输入 /run 开始。")
    print("输入 /back 返回菜单。")
    first = input("> ").strip()
    if first == "/back":
        return ("", None) if with_source else ""
    candidate = file_path(first) if first else None
    if candidate is not None and candidate.is_file():
        if candidate.suffix.lower() != ".txt":
            raise ValueError("需求文件必须是 txt 文件")
        text = candidate.read_text(encoding="utf-8-sig").strip()
        print(f"已读取需求文件：{candidate}")
    else:
        if first.lower().strip('"').endswith(".txt"):
            raise ValueError("找不到需求文件，请检查路径")
        lines = [first]
        while (line := input("... ")).strip() != "/run":
            if line.strip() == "/back":
                return ("", None) if with_source else ""
            lines.append(line)
        text = "\n".join(lines).strip()
    if not text:
        raise ValueError("RTL 需求不能为空")
    source = candidate if candidate is not None and candidate.is_file() else None
    return (text, source) if with_source else text


def load_settings() -> Settings:
    if SETTINGS_PATH.exists():
        return Settings(**json.loads(SETTINGS_PATH.read_text(encoding="utf-8")))
    return Settings()


def save_json(path: Path, value: object) -> None:
    from rtlforge.console_reporting import write_json_if_changed

    write_json_if_changed(path, value)


def edit_settings(settings: Settings) -> None:
    print("单次输出上限输入数值后覆盖所有角色；输入 env 恢复配置文件。")
    print("其他参数仍按选中env的非空值优先；完整参数请直接编辑env文件。")
    profiles = sorted(path.name for path in ROOT.glob(".env*")
                      if path.is_file() and path.name != ".env.example")
    print("本机配置文件：" + ("、".join(profiles) or "尚无配置文件"))
    for label, name, choices in (
        ("候选上限", "candidates", (1, 2, 3)),
        ("修复上限", "max_repairs", (0, 1, 2, 3)),
        ("Memory", "memory_mode", ("off", "read_only", "read_write")),
    ):
        while True:
            raw = input(f"{label} {choices} [{getattr(settings, name)}]：").strip()
            if not raw:
                break
            value = int(raw) if raw.isdecimal() else raw
            if value in choices:
                setattr(settings, name, value)
                break
            print("请输入列出的值。")
    for label, name in (("模型配置文件", "env_file"), ("Docker 镜像", "docker_image"),
                        ("任务输出目录", "output_dir")):
        raw = input(f"{label} [{getattr(settings, name)}]：").strip()
        if raw:
            setattr(settings, name, raw.strip('"'))
    while True:
        raw = input(
            f"单次输出上限 [{settings.max_output_tokens or 'env/default=32768'}] "
            "（数值覆盖所有角色；Enter 保留，env 恢复配置文件）："
        ).strip()
        if not raw:
            break
        if raw == "env" or (raw.isdecimal() and int(raw) > 0):
            settings.max_output_tokens = None if raw == "env" else int(raw)
            settings.output_limit_override = settings.max_output_tokens
            break
        print("请输入正整数或 env。")
    enabled = input(
        f"Vivado MCP 综合 [{'Y' if settings.synthesis is not None else 'N'}] (Y/N)："
    ).strip().lower()
    if enabled == "n":
        settings.synthesis = None
    elif enabled == "y" or settings.synthesis is not None:
        settings.synthesis = synthesis_form(settings.synthesis or {}, optional=True)
    raw = input(f"Ross Skills/示例/文档检索 [{'Y' if settings.ross_enabled else 'N'}] (Y/N)：")
    if raw.strip().lower() in {"y", "n"}:
        settings.ross_enabled = raw.strip().lower() == "y"
    if settings.ross_enabled:
        path = input(f"Ross目录索引 [{settings.ross_catalog}]：").strip()
        if path:
            settings.ross_catalog = str(file_path(path))
        raw = input(
            f"AMD在线文档检索 [{'Y' if settings.amd_doc_search_enabled else 'N'}] (Y/N)："
        ).strip().lower()
        if raw in {"y", "n"}:
            settings.amd_doc_search_enabled = raw == "y"
    save_json(SETTINGS_PATH, asdict(settings))


def synthesis_form(previous: dict, *, optional=False) -> dict:
    from rtlforge.domain.synthesis import SynthesisConstraints

    values = dict(previous)
    print("综合设置：留空保留；新任务未指定的器件/周期可由 Planner 提取，仍缺少时再补问。")
    for key, label in (("part", "FPGA 器件"), ("clock_port", "时钟端口"),
                       ("clock_period_ns", "时钟周期 ns"), ("xdc_path", "XDC 文件路径")):
        raw = input(f"{label} [{values.get(key) or '待定'}]：").strip()
        if raw:
            values[key] = None if raw == "-" else float(raw) if key == "clock_period_ns" else (
                str(file_path(raw)) if key == "xdc_path" else raw
            )
    raw = input("资源上限 JSON（如 {\"lut\":1000}；Enter 保留，无则不设）：").strip()
    if raw:
        values["resource_limits"] = json.loads(raw)
    timing = "Y" if values.get("require_timing", True) else "N"
    raw = input(f"要求时序达标 [{timing}]（Y/N）：").strip().lower()
    if raw not in {"", "y", "n"}:
        raise ValueError("请输入Y或N")
    if raw:
        values["require_timing"] = raw == "y"
    raw = input(f"时序范围（core/io）[{values.get('timing_scope', 'core')}]：").strip()
    if raw:
        values["timing_scope"] = raw
    checked = SynthesisConstraints.from_dict(values)
    if not optional and checked.missing():
        # Top is filled from the frozen SpecIR, so do not request it in this form.
        questions = [q for q in checked.missing() if "top" not in q]
        if questions:
            raise ValueError("；".join(questions))
    return checked.to_dict()


def resolve_configuration(settings: Settings):
    from rtlforge.configuration import ROLES, effective_settings, integer, read_environment

    environment = read_environment(file_path(settings.env_file))
    if settings.output_limit_override is not None:
        limit = str(integer(1)(str(settings.output_limit_override)))
        environment["RTLFORGE_MAX_OUTPUT_TOKENS"] = limit
        for role in ROLES:
            environment[f"RTLFORGE_{role.upper()}_MAX_OUTPUT_TOKENS"] = limit
    # A previously displayed env value is not a saved explicit override.
    return effective_settings(replace(settings, max_output_tokens=None), environment), environment


def confirm(settings: Settings, tb: Path | None, *, uses_model=True, continuation=False) -> bool:
    from rtlforge.configuration import public_model_settings, role_settings

    while True:
        if file_path(settings.env_file).is_file():
            resolved, environment = resolve_configuration(settings)
            if continuation:
                resolved = replace(resolved, candidates=1)
            for key, value in asdict(resolved).items():
                setattr(settings, key, value)
        else:
            environment = {}
        print("\n运行配置：")
        print("其他参数优先级：选中env文件的非空值 > 进程环境 > 窗口保存值 > 默认值。")
        source = ("窗口覆盖（所有角色）" if settings.output_limit_override is not None else
                  "env/默认（保留角色独立配置）")
        print(f"单次输出上限来源：{source}；菜单2输入 env 可取消窗口覆盖。")
        for key, value in asdict(settings).items():
            if key in {"vivado_mcp_server", "vivado_path", "amd_doc_search_url",
                       "output_limit_override"}:
                continue
            if key == "output_dir":
                print(f"  任务输出目录：{output_directory(settings)}")
                continue
            if key == "max_output_tokens" and value is None:
                value = "使用 env 配置；未配置时默认 32768"
            print(f"  {key}: {value}")
        if uses_model and environment:
            models = role_settings(environment, output_limit=settings.max_output_tokens)
            for role, model in models.items():
                print(f"  {role}: " + json.dumps(public_model_settings(model), ensure_ascii=False))
        print(f"  TB: {tb or 'TB Agent 生成（未经独立验证）'}")
        label = "消耗模型额度" if uses_model else "不调用 LLM，重新检查并综合现有 RTL"
        choice = input(f"[Enter/Y] 确认运行（{label}）  [E] 修改设置  [N] 返回：").lower()
        if choice in {"", "y"}:
            return True
        if choice == "n":
            return False
        if choice == "e":
            edit_settings(settings)


def run_requirement(
    spec: str, settings: Settings, tb: Path | None,
    continuation: tuple[Path, str] | None = None,
    modules: list[dict] | None = None,
    requirement_source: Path | None = None,
    *,
    run_root: Path | None = None,
    reference: Path | None = None,
    task_metadata: dict | None = None,
    node_observer=None,
    interactive: bool = True,
    resolved_environment: dict | None = None,
) -> Path:
    from rtlforge.agents import ArtifactRepository, RealDebugger, RealGenerator, RealPlanner
    from rtlforge.agents.testbench import RealTestbenchGenerator
    from rtlforge.configuration import public_model_settings, role_settings
    from rtlforge.console_reporting import ConsoleReporter, print_activity
    from rtlforge.domain import Budget, TaskStage
    from rtlforge.domain.synthesis import SynthesisConstraints
    from rtlforge.memory import SQLiteMemoryStore
    from rtlforge.orchestration.graph import LangGraphOrchestrator
    from rtlforge.orchestration.storage import SQLiteTaskStore
    from rtlforge.providers import OpenAIResponsesProvider
    from rtlforge.providers.interactive import InteractiveProvider
    from rtlforge.providers.usage import RecordingProvider
    from rtlforge.services import (
        DockerEDARunner,
        GoldenTestbenchVerificationService,
        StaticCandidateEvaluator,
    )

    if resolved_environment is None:
        settings, environment = resolve_configuration(settings)
    else:
        environment = resolved_environment
    if continuation is not None:
        settings = replace(settings, candidates=1)  # One imported seed, no new independent draft.
    models = role_settings(environment, output_limit=settings.max_output_tokens)
    provider_settings = models["generator"]
    run_root = run_root or (
        output_directory(settings) / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    )
    run_root.mkdir(parents=True)
    providers = {
        role: (InteractiveProvider(OpenAIResponsesProvider(model), run_root, role=role)
               if interactive else RecordingProvider(OpenAIResponsesProvider(model), role=role))
        for role, model in models.items()
    }
    knowledge = None
    if settings.ross_enabled:
        from rtlforge.knowledge import AMDDocSearch, KnowledgeService, RossCatalog

        catalog_path = file_path(settings.ross_catalog)
        if not catalog_path.is_file():
            raise ValueError("先运行 python -m rtlforge.knowledge install 建立Ross目录索引")
        knowledge = KnowledgeService(
            RossCatalog(catalog_path), evidence_root=run_root,
            max_calls_per_role=settings.ross_calls_per_role,
            max_calls_per_task=settings.ross_calls_per_task,
            emit=print_activity,
            doc_search=(AMDDocSearch(
                url=settings.amd_doc_search_url,
                token=environment.get("RTLFORGE_AMD_DOC_TOKEN", ""),
                timeout_seconds=settings.amd_doc_timeout_seconds,
                top_k=settings.amd_doc_top_k, alpha=settings.amd_doc_alpha,
            ) if settings.amd_doc_search_enabled else None),
        )
        save_json(run_root / "knowledge_config.json", knowledge.status())
    else:
        print("[检索设置] Ross 调查已关闭；不执行 AMD 文档、Skills 或示例检索。")
    if tb:
        source = tb
        tb = run_root / "provided_tb.sv"
        tb.write_bytes(source.read_bytes())
    reference_source = reference
    if reference is not None:
        reference = run_root / "provided_reference.sv"
        reference.write_bytes(reference_source.read_bytes())
    save_json(run_root / "run_config.json", {
        **asdict(settings), "provided_tb_source": str(source) if tb else None,
        "provided_reference_source": str(reference_source) if reference_source else None,
        "requirement_source": str(requirement_source) if requirement_source else None,
        "model": provider_settings.model,
        "effective_max_output_tokens": provider_settings.max_output_tokens,
        "roles": {role: public_model_settings(model) for role, model in models.items()},
    })
    runner = DockerEDARunner(
        run_root, image=settings.docker_image,
        docker_bin=settings.docker_bin or None, timeout_seconds=settings.eda_timeout_seconds,
        simulation_timeout_seconds=settings.simulation_timeout_seconds,
        emit=print_activity,
        readonly_roots=((run_root,) if tb else ()),
    )
    memory = (SQLiteMemoryStore(
        file_path(settings.memory_path), toolchain_version=settings.docker_image,
    ) if settings.memory_mode != "off" else None)
    orchestrator = LangGraphOrchestrator(
        planner=RealPlanner(providers["planner"], knowledge=knowledge),
        generator=RealGenerator(
            providers["generator"], artifacts=ArtifactRepository(run_root), knowledge=knowledge,
        ),
        debugger=RealDebugger(
            providers["debugger"], artifacts=ArtifactRepository(run_root), knowledge=knowledge,
        ),
        testbench_agent=RealTestbenchGenerator(providers["testbench"]),
        evaluator=StaticCandidateEvaluator(runner, run_root),
        verifier=(GoldenTestbenchVerificationService(
            runner, run_root, lambda _: tb, testbench_source="user_provided",
            reference_resolver=(lambda _: reference) if reference is not None else None,
        ) if tb else None),
        generated_tb_runner=runner, has_golden_testbench=tb is not None,
        skip_generated_testbench=tb is not None, runs_root=run_root,
        store=SQLiteTaskStore(run_root / "tasks.sqlite"),
        memory_store=memory, memory_mode=settings.memory_mode,
        node_observer=node_observer,
        synthesis_runner=(make_synthesis_runner(settings, run_root)
                          if settings.synthesis is not None else None),
    )
    budget = Budget(
        max_candidates=settings.candidates, max_repairs=settings.max_repairs,
    )
    if continuation is not None:
        from rtlforge.continuation import read_source, seed_continuation

        try:
            source_path, prior = read_source(continuation[0])
            context = seed_continuation(orchestrator, source_path, prior, continuation[1], budget)
        except BaseException:
            orchestrator.close()
            raise
        print(f"从 {prior.task_id}/{continuation[1]} 续跑；本轮修复预算 {budget.max_repairs}。")
    else:
        context = orchestrator.create_task(
            spec, budget=budget,
            metadata=task_metadata,
            synthesis_constraints=(SynthesisConstraints.from_dict(settings.synthesis)
                                   if settings.synthesis is not None else None),
        )
    if continuation is not None:
        context.synthesis_constraints = (SynthesisConstraints.from_dict(settings.synthesis)
                                         if settings.synthesis is not None else None)
    task_root = run_root / context.task_id
    task_root.mkdir(exist_ok=True)
    if modules:
        from rtlforge.integration import attach_modules

        attach_modules(context, task_root, modules)
    (task_root / "input.txt").write_text(spec + "\n", encoding="utf-8")
    requirement_source = (Path(requirement_source).resolve() if requirement_source else
                          task_root / "input.txt")
    context.metadata["requirement_source"] = str(requirement_source)
    config = json.loads((run_root / "run_config.json").read_text(encoding="utf-8"))
    config["requirement_source"] = str(requirement_source)
    save_json(run_root / "run_config.json", config)
    context.metadata["model_calls_path"] = str(task_root / "model_calls.jsonl")
    orchestrator.store.save_checkpoint(context)
    print(f"\n模型：{provider_settings.model}\n输出上限：{provider_settings.max_output_tokens}")
    print(f"任务：{context.task_id}\n证据目录：{run_root}")
    reporter = ConsoleReporter(task_root, requirement_source)
    if orchestrator.operations.synthesis_runner is not None:
        orchestrator.operations.synthesis_runner.emit = reporter.activity
    stops = ["planner", "testbench", "coder", "static_evaluator", "static_policy",
             "advisory_verifier", "verifier", "synthesizer", "router", "debug_decision",
             "debug_tool", "debugger"]

    def report() -> None:
        save_json(task_root / "context.json", context.to_dict())
        if context.metadata.get("planner_validation_failures"):
            save_json(task_root / "planner_validation_failures.json",
                      context.metadata["planner_validation_failures"])
        if context.spec_ir:
            save_json(task_root / "spec_ir.json", context.spec_ir.to_dict())
        if context.task_tree_root:
            save_json(task_root / "task_tree.json", context.task_tree_root.to_dict())
        if context.synthesis_constraints is not None:
            save_json(task_root / "synthesis_constraints.json",
                      context.synthesis_constraints.to_dict())
        events = orchestrator.store.list_events(context.task_id)
        save_json(task_root / "events.json", [event.to_dict() for event in events])
        reporter.show_static(context)
        reporter.show_budget(context)
        reporter.show_events(events, context)
        reporter.show_files()
        reporter.costs(context)
        print(end="", flush=True)

    def execute(function, *args, **kwargs):
        before, started, result = context.current_stage.value, perf_counter(), None
        try:
            result = function(*args, **kwargs)
            return result
        finally:
            after = result.current_stage.value if result is not None else before
            reporter.step(before, after, perf_counter() - started, operation=function.__name__)

    try:
        while True:
            context = execute(orchestrator.run_task, context.task_id, interrupt_after=stops)
            report()
            if context.current_stage.is_terminal:
                break
            if context.current_stage is TaskStage.WAITING_FOR_USER:
                if not interactive:
                    raise RuntimeError("Non-interactive task unexpectedly requested user input")
                if context.metadata.get("pause_reason") == "generated_tb_review":
                    print("\n生成测试通过，未经独立验证。结果与证据已保存。")
                    break
                questions = context.metadata.get("pending_clarifications", [])
                if questions:
                    for index, question in enumerate(questions, 1):
                        text = (question.get("question", "")
                                if isinstance(question, dict) else question)
                        print(f"{index}. {text}")
                else:
                    print(context.metadata.get("clarification_question") or "请补充需求：")
                waiting = perf_counter()
                try:
                    if context.metadata.get("pause_reason") == "synthesis_constraints":
                        answer = json.dumps(synthesis_form(context.synthesis_constraints.to_dict()))
                    else:
                        answer = input("请输入补充说明（/pause 保留暂停状态）：").strip()
                finally:
                    reporter.user_wait_seconds += perf_counter() - waiting
                if answer == "/pause":
                    break
                if not answer:
                    continue
                # A stage breakpoint can precede LangGraph's actual human interrupt.
                execute(orchestrator.run_task, context.task_id)
                context = execute(orchestrator.resume_task,
                    context.task_id, {"action": "answer", "message": answer},
                    interrupt_after=stops,
                )
                report()
                if context.current_stage.is_terminal:
                    break
        if context.current_stage is TaskStage.FAILED:
            print(f"\n运行失败：{context.failure_category}，请查看上述证据。")
        elif context.metadata.get("golden_tb_pass"):
            print("\n已通过用户提供的 TB。验证范围以该 TB 为准。")
        if context.selected_candidate_id and context.candidate().metadata.get("synthesis_result"):
            reporter.show_synthesis(context.candidate().metadata["synthesis_result"])
    finally:
        try:
            report()
            reporter.costs(context, final=True)
        finally:
            orchestrator.close()
        print(f"\n本次证据：{task_root}")
    return task_root


def make_synthesis_runner(settings: Settings, run_root: Path):
    from rtlforge.console_reporting import print_activity
    from rtlforge.services.vivado_mcp import VivadoMCPRunner

    if not settings.vivado_mcp_server or not settings.vivado_path:
        raise ValueError("启用综合需要在设置中提供 Ross MCP Server 和 Vivado 路径")
    return VivadoMCPRunner(file_path(settings.vivado_mcp_server),
                           file_path(settings.vivado_path), run_root,
                           timeout=settings.vivado_timeout_seconds, emit=print_activity)


def continue_prompt(settings: Settings, *, synthesis_only=False) -> None:
    from rtlforge.continuation import read_source

    settings, _ = resolve_configuration(settings)
    recent = recent_tasks(settings, 10)
    for number, path in enumerate(recent, 1):
        print(f"[{number}] {path.parent}")
    raw = input("选择任务编号，或输入任务目录/context.json/候选 RTL 路径：").strip()
    if raw.isdecimal() and 1 <= int(raw) <= len(recent):
        path = recent[int(raw) - 1]
    else:
        path = file_path(raw)
    source_path, source = read_source(path)
    candidates = [c for c in source.candidates if Path(c.artifact_path).is_file()]
    if not candidates:
        raise ValueError("历史任务没有完整的候选 RTL，无法从候选续跑")
    for candidate in candidates:
        print(f"  {candidate.candidate_id}: {candidate.artifact_path}")
    default = next(
        (c.candidate_id for c in candidates if Path(c.artifact_path).resolve() == path.resolve()),
        candidates[-1].candidate_id,
    )
    candidate_id = input(f"续跑候选 [{default}]：").strip() or default
    source.candidate(candidate_id)
    prior_tb = source_path.parent.parent / "provided_tb.sv"
    print("续跑复用需求合同与候选，重新静态检查/仿真；不调用 Planner/Generator。")
    tb_hint = '复用 ' + str(prior_tb) if prior_tb.is_file() else '复用历史 Agent TB'
    raw_tb = input(f"TB 路径（Enter={tb_hint}）：").strip()
    tb = file_path(raw_tb) if raw_tb else (prior_tb if prior_tb.is_file() else None)
    if tb and not tb.is_file():
        raise ValueError(f"找不到 TB：{tb}")
    if synthesis_only:
        from rtlforge.domain.synthesis import SynthesisConstraints
        from rtlforge.synthesize import synthesize_existing

        if settings.synthesis is None:
            settings.synthesis = synthesis_form({}, optional=True)
        if confirm(settings, tb, uses_model=False):
            if settings.synthesis is None:
                raise ValueError("综合已被env关闭；请将RTLFORGE_SYNTHESIS_ENABLED设为true")
            if not settings.vivado_mcp_server or not settings.vivado_path:
                raise ValueError("请在env中配置RTLFORGE_VIVADO_MCP_SERVER及RTLFORGE_VIVADO_PATH")
            output = (output_directory(settings) / "synthesis" /
                      datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
            from rtlforge.console_reporting import ConsoleReporter
            from rtlforge.domain import RTLTaskContext

            reporter = ConsoleReporter(output / source.task_id, source_path.parent / "input.txt")
            started = perf_counter()
            summary = synthesize_existing(
                source_path, candidate_id, SynthesisConstraints.from_dict(settings.synthesis),
                file_path(settings.vivado_mcp_server), file_path(settings.vivado_path),
                output=output, testbench=tb, image=settings.docker_image,
                docker_bin=settings.docker_bin or None,
                eda_timeout=settings.eda_timeout_seconds,
                simulation_timeout=settings.simulation_timeout_seconds,
                vivado_timeout=settings.vivado_timeout_seconds,
                emit=reporter.activity,
            )
            task = RTLTaskContext.from_dict(json.loads(
                (output / source.task_id / "context.json").read_text(encoding="utf-8"),
            ))
            reporter.step("EVALUATING", task.current_stage.value, perf_counter() - started,
                          operation="synthesize_existing")
            print(f"静态验收：{summary.get('static_passed')}；"
                  f"独立测试：{summary.get('functional_passed', '未执行')}")
            synth = summary.get("synthesis", {})
            if synth:
                reporter.show_synthesis(synth)
            else:
                print("综合结果：未执行")
            reporter.costs(task, final=True)
            print(f"本次综合证据：{output}")
        return
    branch_settings = replace(settings, candidates=1)
    if confirm(branch_settings, tb, continuation=True):
        run_requirement(source.raw_spec, branch_settings, tb, (source_path, candidate_id),
                        requirement_source=source_path.parent / "input.txt")


def recent_tasks(settings: Settings, limit: int) -> list[Path]:
    if file_path(settings.env_file).is_file():
        settings, _ = resolve_configuration(settings)
    roots = {ROOT / "runs/console", output_directory(settings),
             output_directory(settings) / "synthesis"}
    paths = {p for root in roots for p in root.glob("*/task_*/context.json")}
    return sorted(paths, key=lambda p: p.stat().st_mtime_ns, reverse=True)[:limit]


def select_module(settings: Settings) -> dict:
    from rtlforge.continuation import read_source
    from rtlforge.integration import load_module

    recent = recent_tasks(settings, 20)
    for number, path in enumerate(recent, 1):
        print(f"[{number}] {path.parent}")
    raw = input("选择已有模块任务编号，或输入任务/context.json/候选 RTL 路径：").strip()
    path = recent[int(raw) - 1] if raw.isdecimal() and 1 <= int(raw) <= len(recent) else (
        file_path(raw)
    )
    source_path, context = read_source(path)
    for candidate in context.candidates:
        report = candidate.metadata.get("static_evaluation", {})
        print(f"  {candidate.candidate_id}: 静态分数 {report.get('quality_score')}；"
              f"{candidate.artifact_path}")
    default = next((c.candidate_id for c in context.candidates
                    if Path(c.artifact_path).resolve() == path.resolve()),
                   context.selected_candidate_id)
    candidate_id = input(f"选择候选 [{default}]：").strip() or default
    return load_module(source_path, candidate_id)


def integration_prompt(settings: Settings) -> None:
    from rtlforge.integration import load_module_list

    spec, requirement_source = read_requirement(with_source=True)
    if not spec:
        return
    raw_tb = input("请输入本次顶层的独立 TB 文件路径（必填）：").strip()
    if not raw_tb:
        raise ValueError("集成入口需要独立 TB 文件")
    tb = file_path(raw_tb)
    if not tb.is_file():
        raise ValueError(f"找不到 TB 文件：{tb}")
    raw = input("已有模块清单 JSON 路径（Enter 逐个选择已有候选）：").strip()
    if raw:
        modules = load_module_list(file_path(raw))
    else:
        modules = [select_module(settings)]
        while input("继续添加模块？[Y/N，默认 N]：").strip().lower() == "y":
            modules.append(select_module(settings))
    names = [module["module_name"] for module in modules]
    if len(names) != len(set(names)):
        raise ValueError("重复模块名：请选择互不重名的已有模块")
    print("\n本次冻结模块（仅生成顶层，独立 TB 不交给 Agent）：")
    for module in modules:
        print(f"  {module['module_name']} / {module['candidate_id']}")
        print(f"    来源：{module['source_context']}\n    RTL SHA256：{module['rtl_sha256']}")
        contract = module["spec_ir"]
        print("    接口：" + "; ".join(
            f"{p['direction']} {p['name']}[{p['width']}]" for p in contract["ports"]
        ))
        print(f"    时钟：{contract['clock']} / {contract.get('clock_edge')}；"
              f"复位：{contract['reset']} / {contract.get('reset_kind')} / "
              f"{contract.get('reset_polarity')}")
        print("    TaskTree：" + str(module["task_tree"].get("title", "")))
        print("    完整 SpecIR/TaskTree 将复制到新任务 dependencies/模块名/ 下。")
    if confirm(settings, tb):
        save_json(SETTINGS_PATH, asdict(settings))
        run_requirement(spec, settings, tb, modules=modules, requirement_source=requirement_source)


def main() -> None:
    os.chdir(ROOT)
    settings = load_settings()
    while True:
        print("\nRTLForge — RTL 生成与验证\n[1] 输入需求并运行  [2] 修改设置")
        print("[3] 从已有候选续跑（追加修复预算）  [0] 退出")
        print("[4] 综合已有候选（不调用 LLM）")
        print("[5] 复用已有模块生成顶层（通用集成）")
        print("[6] 批量测试（Human v2 / RTLLM 2.1）")
        try:
            choice = input("请选择 [1]：").strip()
            if choice == "0":
                return
            if choice == "2":
                edit_settings(settings)
                continue
            if choice == "3":
                continue_prompt(settings)
                continue
            if choice == "4":
                continue_prompt(settings, synthesis_only=True)
                continue
            if choice == "5":
                integration_prompt(settings)
                continue
            if choice == "6":
                from rtlforge.benchmarks.console_batch import batch_prompt

                batch_prompt(settings)
                continue
            if choice not in {"", "1"}:
                continue
            spec, requirement_source = read_requirement(with_source=True)
            if not spec:
                continue
            raw_tb = input("请输入 TB 文件路径（留空则由 TB Agent 生成）：").strip()
            tb = file_path(raw_tb) if raw_tb else None
            if tb and not tb.is_file():
                raise ValueError(f"找不到 TB 文件：{tb}")
            if confirm(settings, tb):
                save_json(SETTINGS_PATH, asdict(settings))
                run_requirement(spec, settings, tb, requirement_source=requirement_source)
        except (EOFError, KeyboardInterrupt):
            print("\n已退出；已产生的任务证据保留。")
            return
        except Exception as error:
            # Provider exceptions can include sensitive request contents.
            if isinstance(error, (ValueError, FileNotFoundError, ImportError)):
                print(f"无法运行：{error}")
            else:
                print(f"运行中断：{type(error).__name__}。请查看任务目录中的证据。")


if __name__ == "__main__":
    main()
