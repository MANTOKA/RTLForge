"""Concise console results backed by complete on-disk evidence."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from rtlforge.providers.usage import summarize_calls


def print_activity(event):
    """Only controlled summaries; reference bodies, tool stdout and secrets stay in evidence."""
    kind = event["kind"]
    if kind == "knowledge_begin":
        print(f"[检索调查] {event['role']}；剩余调查决策 {event['remaining']} 次", flush=True)
    elif kind == "knowledge_start":
        print(f"[检索开始] {event['role']} / {event['action']}", flush=True)
    elif kind == "knowledge_result":
        from rtlforge.knowledge.doc_search import validate_query

        query = event.get("query", "")
        try:
            query = validate_query(query)[:160] if query else ""
        except ValueError:
            query = "查询摘要已省略"
        hits = f"；返回 {event['hits']} 条" if event.get("hits") is not None else ""
        print(f"[检索结果] {event['role']} / {event['action']}：{event['status']}"
              f"{hits}；{event['duration_ms']/1000:.2f}s", flush=True)
        if query:
            print(f"  查询：{query}")
        selected = event.get("selected")
        if selected:
            print(f"  选用：{selected}；资源：{event.get('resource')}")
        for source in [*event.get("entries", []), *event.get("sources", [])]:
            print(f"  参考：{source}")
    elif kind == "knowledge_done":
        state = f"本轮 {event['calls']} 次参考调用" if event["calls"] else "本轮未调用检索工具"
        print(f"[检索结束] {event['role']}：{state}；"
              f"剩余调查决策 {event['remaining']} 次", flush=True)
    elif kind == "tool_start":
        print(f"[工具开始] {event['action']}；{event.get('candidate', '')}", flush=True)
    elif kind == "tool_end":
        print(f"[工具结束] {event['action']}：{event['status']} / {event['category']}；"
              f"{event.get('duration_ms', 0)/1000:.2f}s", flush=True)


def write_json_if_changed(path: Path, value) -> None:
    text = json.dumps(value, ensure_ascii=False, indent=2) + "\n"
    if not path.exists() or path.read_text(encoding="utf-8") != text:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def token_text(usage: dict, key: str) -> str:
    if usage.get("call_count") == 0:
        return "0"
    value = usage.get(key)
    if value is None:
        return "未报告"
    incomplete = usage.get(key + "_reported_calls", 0) < usage.get("call_count", 0)
    return f"{value:,}" + ("（部分报告）" if incomplete else "")


class ConsoleReporter:
    def __init__(self, task_root: Path, requirement_source: Path):
        self.task_root, self.requirement_source = task_root, requirement_source
        self.files, self.static_reports = {}, {}
        self.events_seen = self.calls_seen = 0
        self.budget_seen = None
        self.started = perf_counter()
        self.started_at = datetime.now(timezone.utc).isoformat()
        self.steps = []
        self.user_wait_seconds = 0.0
        self.synthesis_seen = None
        self.synthesis_durations = {}
        self.synthesizing_candidate = None

    def activity(self, event):
        if event.get("action") == "vivado_mcp_synthesize":
            if event["kind"] == "tool_start":
                self.synthesizing_candidate = event.get("candidate")
            elif event["kind"] == "tool_end":
                self.synthesis_durations[self.synthesizing_candidate] = event["duration_ms"] / 1000
        print_activity(event)

    def show_synthesis(self, result):
        digest = sha256(json.dumps(result, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        if self.synthesis_seen == digest:
            return
        self.synthesis_seen = digest
        status = {"PASS": "通过", "FAIL": "未通过", "ERROR": "工具错误",
                  "NO_APPLICABLE_PATHS": "选定范围无适用时序路径",
                  "MISSING_MEASUREMENT": "报告缺少时序测量",
                  "NOT_RUN": "未执行", "NOT_EVALUATED": "未评估",
                  "NOT_REQUESTED": "未设置", "UNCONSTRAINED": "约束不完整"}
        constraints = result.get("constraints", {})
        resources = result.get("resources", {})
        evidence = result.get("evidence", {})
        duration = self.synthesis_durations.get(result.get("candidate_id"))
        wns = result.get("wns_ns")
        print("\n[综合结果]")
        for label, value in (
            ("综合验收", status.get(result.get("status"), result.get("status", "未执行"))),
            ("候选", result.get("candidate_id", "未知")),
            ("顶层模块", constraints.get("top") or "未知"),
            ("器件", constraints.get("part") or "未知"),
            ("时钟端口", constraints.get("clock_port") or "由XDC指定/未记录"),
            ("时钟周期", f"{constraints['clock_period_ns']:g} ns"
             if constraints.get("clock_period_ns") is not None else "由XDC指定/未记录"),
            ("综合模式", "模块级 OOC" if constraints.get("mode") == "out_of_context" else "未记录"),
            ("时序范围", constraints.get("timing_scope", "core")),
            ("XDC约束", constraints.get("xdc_path") or evidence.get("xdc") or "未记录"),
            ("约束覆盖", {"OOC_CORE_ONLY": "OOC核心时钟与内部端点",
                        "OOC_IO": "OOC含输入/输出延迟覆盖", "NOT_REQUESTED": "未要求时序验收",
                        "INCOMPLETE": "不完整", "UNKNOWN": "未知"}.get(
                            result.get("constraints_status"), "未记录")),
        ):
            print(f"  {label}：{value}")
        for resource in ("lut", "ff", "bram", "dsp"):
            value = resources.get(resource)
            print(f"  {resource.upper()}：{value:g}" if value is not None
                  else f"  {resource.upper()}：未报告")
        limits = constraints.get("resource_limits", {})
        if not limits:
            print("  资源上限：未设置")
        for resource, limit in limits.items():
            print(f"  {resource.upper()}上限：{limit}")
        print(f"  资源验收：{status.get(result.get('resource_status'), '未评估')}")
        print(f"  时序验收：{status.get(result.get('timing_status'), '未评估')}")
        print(f"  WNS：{wns:+.3f} ns" if wns is not None else "  WNS：未报告")
        print(f"  综合耗时：{duration:.2f} 秒" if duration is not None else "  综合耗时：未记录")
        print("  结果范围：综合后估算，未布局布线")
        if result.get("status") in {"FAIL", "ERROR"}:
            print(f"  失败类别：{result.get('category', '未知')}")
            for index, diagnostic in enumerate(result.get("diagnostics", [])[:3], 1):
                first_line = str(diagnostic).partition("\n")[0]
                print(f"  诊断{index}：{first_line[:180]}")
        for key, label in (("directory", "证据目录"), ("result", "结果JSON"),
                           ("utilization.rpt", "资源报告"), ("timing.rpt", "时序报告"),
                           ("check_timing.rpt", "约束检查报告")):
            if evidence.get(key):
                print(f"  {label}：{evidence[key]}")

    def step(self, before: str, after: str, seconds: float, *, operation="run"):
        self.steps.append({"entry_stage": before, "exit_stage": after,
                           "operation": operation, "duration_seconds": round(seconds, 6)})

    def show_static(self, context):
        for candidate in context.candidates:
            report = candidate.metadata.get("static_evaluation")
            if not report:
                continue
            card = report.get("scorecard") or {}
            summary = {k: report.get(k) for k in ("accepted", "reason", "quality_score")}
            summary["deductions"] = card.get("deductions", [])
            summary["blocking_count"] = card.get("blocking_count")
            if self.static_reports.get(candidate.candidate_id) == summary:
                continue
            self.static_reports[candidate.candidate_id] = summary
            score, threshold = report.get("quality_score"), card.get("threshold", 75)
            verdict = "通过" if report.get("accepted") else "未通过"
            label = "参考线" if card.get("threshold_mode") == "advisory" else "门槛"
            print(f"[静态验收] {candidate.candidate_id}: {score}/100，"
                  f"{label} {threshold}，{verdict}")
            if card.get("threshold_mode") == "advisory":
                print(f"  阻塞风险 {card.get('blocking_count', 0)}；"
                      f"风险项 {card.get('risk_count', 0)}；"
                      f"提示项 {card.get('advisory_count', 0)}；"
                      "静态分数不代表功能或综合通过")
                if card.get("incomplete_checks"):
                    print("  工具兼容性限制，部分静态检查未完成；仍须功能验证")
            for deduction in summary["deductions"][:5]:
                evidence = deduction.get("evidence", {})
                print(f"  扣分：{deduction.get('rule')} -{deduction.get('penalty')}；"
                      f"来源 {deduction.get('scope', 'unknown')}；"
                      f"行 {evidence.get('line', '?')}：{evidence.get('message', '')}")
            if not report.get("accepted") and report.get("reason"):
                print("  原因：" + report["reason"])

    def show_budget(self, context):
        budget = context.budget
        state = (budget.generated_candidates, budget.repair_attempts, context.selected_candidate_id)
        if self.budget_seen == state:
            return
        self.budget_seen = state
        print(f"[预算] 候选 {budget.generated_candidates}/{budget.max_candidates}；"
              f"修复 {budget.repair_attempts}/{budget.max_repairs}")
        if context.selected_candidate_id:
            candidate = context.candidate()
            print(f"[当前候选] {candidate.candidate_id}；"
                  f"父候选：{candidate.parent_id or '独立初稿'}；代数：{candidate.generation}")

    def show_events(self, events, context):
        for event in events[self.events_seen:]:
            name, payload = event.event_type.value, event.payload
            if name == "EVENT_TASK_CREATED":
                print(f"[{name}] 需求文件：{self.requirement_source}")
            elif name == "EVENT_CLARIFICATION_ANSWERED":
                print("[澄清] 补充说明已记录。")
            elif name == "EVENT_CLARIFICATION_REQUESTED":
                continue  # Questions are displayed only at the actual input prompt.
            elif name == "EVENT_MEMORY_RETRIEVED":
                state = "已关闭" if payload["mode"] == "off" else f"命中 {payload['hits']} 条"
                print(f"[Memory 检索] {payload['role']} / "
                      f"{','.join(payload['types']) or '相关经验'}：{state}；"
                      f"{payload['duration_ms']/1000:.2f}s")
                for identity in payload["memory_ids"]:
                    print(f"  参考：{identity}")
            elif name == "EVENT_SYNTHESIS_CHECKED":
                result = payload
                for candidate in context.candidates:
                    report = candidate.metadata.get("synthesis_result", {})
                    if report and all(report.get(key) == value for key, value in payload.items()):
                        result = report
                        break
                self.show_synthesis(result)
            elif name == "EVENT_STAGE_CHANGED":
                if payload.get("from") == "EVALUATING" and payload.get("to") == "GENERATING":
                    rejected = [c for c in context.candidates
                                if c.metadata.get("static_evaluation", {}).get("accepted") is False]
                    if rejected:
                        candidate = rejected[-1]
                        reason = candidate.metadata["static_evaluation"].get(
                            "reason", "静态验收未通过",
                        )
                        print(f"[策略] {candidate.candidate_id}：{reason}；"
                              "仍有独立候选预算，重新生成下一候选。")
                print(f"[阶段] {payload.get('from')} → {payload.get('to')}")
            else:
                print(f"[{name}] " + json.dumps(payload, ensure_ascii=False))
        self.events_seen = len(events)

    def show_files(self):
        for path in sorted(self.task_root.rglob("*")):
            if not path.is_file() or path.suffix not in {".v", ".sv", ".json"}:
                continue
            relative = path.relative_to(self.task_root)
            if {"knowledge", "synthesis"}.intersection(relative.parts) or path.name in {
                "context.json", "events.json", "cost_summary.json",
            }:
                continue
            data = path.read_bytes()
            parsed = None
            if path.suffix == ".json":
                try:
                    parsed = json.loads(data)
                    data = json.dumps(parsed, sort_keys=True, ensure_ascii=False).encode()
                except (ValueError, UnicodeError):
                    pass  # A diagnostic file may be incomplete after a tool failure.
            digest = sha256(data).hexdigest()
            if self.files.get(path) == digest:
                continue
            self.files[path] = digest
            print(f"  输出：{path}")
            if path.parent.name == "tool_runs" and isinstance(parsed, dict):
                keys = ("action", "tool", "status", "category", "duration_ms")
                fields = {k: parsed[k] for k in keys if k in parsed}
                metrics = parsed.get("metrics", {})
                fields.update({k: metrics[k] for k in ("score", "threshold", "warning_count")
                               if k in metrics})
                print("    " + json.dumps(fields, ensure_ascii=False))
                progress = metrics.get("simulation_progress")
                if progress:
                    samples = progress.get("samples", [])
                    last = samples[-1] if samples else {}
                    print(f"    仿真观测：{progress.get('diagnosis')}；"
                          f"时间 {last.get('simulation_time_ticks', '未知')} ticks；"
                          f"完成帧 {last.get('frames_completed', '未知')}")

    def costs(self, context, *, final=False):
        calls = context.metadata.get("model_calls", [])
        usage = summarize_calls(calls)
        summary = {"scope": "current_console_session", "started_at": self.started_at,
                   "updated_at": datetime.now(timezone.utc).isoformat(),
                   "task_id": context.task_id, "stage": context.current_stage.value,
                   "wall_seconds": round(perf_counter() - self.started, 6),
                   "processing_seconds": round(sum(s["duration_seconds"] for s in self.steps), 6),
                   "user_wait_seconds": round(self.user_wait_seconds, 6),
                   "graph_steps": self.steps, "model_usage": usage,
                   "notes": ["Cached input is a subset of input tokens, not an extra total.",
                             "Missing token usage is unknown, never zero.",
                             "No currency cost estimated without provider pricing.",
                             "Graph-step durations span entry-to-exit; not exclusive node times."]}
        write_json_if_changed(self.task_root / "cost_summary.json", summary)
        if len(calls) > self.calls_seen and not final:
            delta = summarize_calls(calls[self.calls_seen:])
            seconds = delta["latency_ms"] / 1000
            print(f"[本段模型成本] {delta['call_count']} 次，耗时 {seconds:.2f}s；"
                  f"输入 {token_text(delta, 'input_tokens')}，"
                  f"输出 {token_text(delta, 'output_tokens')} token")
        self.calls_seen = len(calls)
        if final:
            print(f"[成本汇总] 总经过 {summary['wall_seconds']:.2f}s；"
                  f"程序执行 {summary['processing_seconds']:.2f}s；"
                  f"等待用户 {summary['user_wait_seconds']:.2f}s")
            print(f"  模型 {usage['call_count']} 次，累计调用耗时 {usage['latency_ms']/1000:.2f}s；"
                  f"输入 {token_text(usage, 'input_tokens')}，"
                  f"输出 {token_text(usage, 'output_tokens')}，"
                  f"缓存输入 {token_text(usage, 'cached_input_tokens')} token")
            for role, row in usage["by_role"].items():
                print(f"  {role}: {row['call_count']} 次，{row['latency_ms']/1000:.2f}s，"
                      f"输入 {token_text(row, 'input_tokens')} / "
                      f"输出 {token_text(row, 'output_tokens')}")
            print(f"  成本证据：{self.task_root / 'cost_summary.json'}")
