"""Narrow debugger investigations: current RTL, safe diagnostics and gated Memory only."""

from __future__ import annotations

from pathlib import Path

from rtlforge.domain.models import RTLTaskContext
from rtlforge.orchestration.operations import WorkflowOperations
from rtlforge.orchestration.policy import DebugAction


def static_diagnostic_items(reports):
    items = []
    for stage, report in reports.items():
        if not isinstance(report, dict):
            continue
        for item in report.get("errors", [])[:8]:
            if isinstance(item, str):
                item = {"type": stage, "severity": "ERROR", "message": item}
            if isinstance(item, dict):
                items.append({"type": item.get("type"), "severity": item.get("severity"),
                              "line": item.get("line"),
                              "message": str(item.get("message", ""))[:300]})
    return items[:8]


class DebugTools:
    def __init__(self, operations: WorkflowOperations, runs_root: Path) -> None:
        self.operations = operations
        self.runs_root = runs_root.resolve()

    def call(self, action: DebugAction, context: RTLTaskContext, *, offset: int = 0) -> dict:
        if action is DebugAction.READ_SYNTHESIS_REPORT:
            report = context.candidate().metadata.get("synthesis_result")
            if not report or report["rtl_sha256"] != context.candidate().code_hash:
                raise PermissionError("No source-matched synthesis report")
            return {key: value for key, value in report.items() if key not in {
                "evidence", "mcp_server_info", "mcp_server_sha256",
            }}
        if action is DebugAction.READ_RTL:
            path = Path(context.candidate().artifact_path).resolve(strict=True)
            if not path.is_relative_to(self.runs_root) or path.suffix not in {".v", ".sv"}:
                raise PermissionError("Debugger may read only the current RTL artifact")
            source = path.read_text(encoding="utf-8")
            if type(offset) is not int or not 0 <= offset <= len(source):
                raise ValueError("RTL character offset is outside the candidate")
            end = min(offset + 16384, len(source))
            return {"rtl": source[offset:end], "offset": offset, "end_offset": end,
                    "total_chars": len(source), "next_offset": end if end < len(source) else None,
                    "truncated": end < len(source)}
        if action is DebugAction.READ_DIAGNOSTICS:
            feedback = self.operations._selected_debugger_feedback(context)
            # Do not open report paths or raw simulator/golden transcripts.
            allowed = {
                "category",
                "mismatch_summary",
                "error_count",
                "warning_count",
                "agent_tb_advisory",
                "synthesis",
                "simulation_progress",
                "first_frame_mismatch",
                "errors",
            }
            result = {key: value for key, value in feedback.items() if key in allowed}
            result["category"] = context.failure_category
            static = context.candidate().metadata.get("static_evaluation", {}).get("results", {})
            result["static_diagnostics"] = static_diagnostic_items(static)
            return result
        categories = {
            DebugAction.RETRIEVE_REPAIR_STRATEGIES: ("REPAIR_STRATEGY",),
            DebugAction.RETRIEVE_ERROR_PATTERNS: ("ERROR_PATTERN",),
            DebugAction.RETRIEVE_PROJECT_RULES: ("PROJECT",),
        }
        if action is DebugAction.RETRIEVE_MEMORY or action in categories:
            self.operations._retrieve_memories(
                context, self.operations._selected_debugger_feedback(context),
                **({"memory_types": categories[action]} if action in categories else {}),
            )
            return {"memories": context.metadata.get("retrieved_memories", [])}
        raise PermissionError("Unknown investigation tool")
