from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path
from typing import Any

from rtlforge.domain import Candidate, RTLTaskContext, VerificationOutcome
from rtlforge.services.candidate_evaluation import (
    DockerEDARunner,
    DockerToolError,
    MultiFileEDARunner,
)

_CATEGORY_MAP = {
    "SYNTAX_ERROR": "SYNTAX_ERROR",
    "LINT_ERROR": "LINT_ERROR",
    "ASSERTION_FAILURE": "FUNCTIONAL_MISMATCH",
    "SIMULATION_ERROR": "FUNCTIONAL_MISMATCH",
    "TIMEOUT": "TIMEOUT",
    "SYSTEM_ERROR": "SYSTEM_ERROR",
    "PATH_VIOLATION": "SYSTEM_ERROR",
    "INPUT_NOT_FOUND": "SYSTEM_ERROR",
    "UNSUPPORTED_INPUT": "SYSTEM_ERROR",
}

_OUTPUT_MISMATCH_RE = re.compile(
    r"^Hint: Output '([A-Za-z_][A-Za-z0-9_$]*)' has (\d+) mismatches\. "
    r"First mismatch occurred at time (\d+)\.$",
    re.MULTILINE,
)
_TOTAL_MISMATCH_RE = re.compile(
    r"^Hint: Total mismatched samples is (\d+) out of (\d+) samples$",
    re.MULTILINE,
)
_FRAME_MISMATCH_RE = re.compile(
    r"\b(?:output\s+)?mismatch\s+(?P<index_kind>frame|case)\s*[=: #]?\s*(\d+)"
    r"\s*[,;:]?\s*(?:position|output(?:[ _]?(?:index|idx))?|index|pos)\s*[=:#]?\s*(\d+)"
    r"(?P<details>[^\r\n]*)",
    re.IGNORECASE,
)


@dataclass(slots=True)
class GoldenTestbenchVerificationService:
    """Verify ranked candidates against one authoritative, hidden testbench."""

    runner: MultiFileEDARunner
    runs_root: Path
    testbench_resolver: Callable[[RTLTaskContext], Path]
    reference_resolver: Callable[[RTLTaskContext], Path] | None = None
    testbench_source: str = "benchmark_golden"
    confidence: str = "HIGH"

    def verify(self, context: RTLTaskContext, candidate: Candidate) -> VerificationOutcome:
        from rtlforge.integration import dependency_files

        testbench = self.testbench_resolver(context).resolve(strict=True)
        reference = (
            self.reference_resolver(context).resolve(strict=True)
            if self.reference_resolver is not None
            else None
        )
        task_root = self.runs_root / context.task_id
        evidence_root = task_root / "tool_runs"
        evidence_root.mkdir(parents=True, exist_ok=True)
        order = self._verification_order(context, candidate)
        attempts: list[dict[str, Any]] = []

        for candidate_id in order:
            current = context.candidate(candidate_id)
            try:
                inputs = [testbench]
                if reference is not None:
                    inputs.append(reference)
                inputs.append(Path(current.artifact_path))
                inputs.extend(dependency_files(context))
                runner = self.runner
                if isinstance(runner, DockerEDARunner) and context.spec_ir is not None:
                    runner = replace(runner, simulation_module=context.spec_ir.module_name)
                result = runner.run_files("simulate", inputs)
            except (DockerToolError, OSError) as error:
                attempt = {
                    "candidate_id": candidate_id,
                    "status": "FAIL",
                    "category": "SYSTEM_ERROR",
                    "reason": str(error),
                }
                attempts.append(attempt)
                return self._finish(
                    context,
                    attempts,
                    passed=False,
                    category="SYSTEM_ERROR",
                    selected_candidate_id=candidate_id,
                    testbench=testbench,
                    reference=reference,
                    task_root=task_root,
                )

            raw_path = evidence_root / f"{candidate_id}_simulate.json"
            raw_path.write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
                newline="\n",
            )
            category = _verification_category(
                result,
                Path(current.artifact_path),
                expected_module_name=(
                    context.spec_ir.module_name if context.spec_ir is not None else None
                ),
            )
            attempt = {
                "candidate_id": candidate_id,
                "status": result.get("status", "FAIL"),
                "category": category,
                "duration_ms": result.get("duration_ms", 0),
                "evidence_path": str(raw_path),
                "debugger_feedback": _debugger_feedback(result, category),
            }
            attempts.append(attempt)
            if category == "SYSTEM_ERROR":
                context.selected_candidate_id = candidate_id
                return self._finish(
                    context,
                    attempts,
                    passed=False,
                    category="SYSTEM_ERROR",
                    selected_candidate_id=candidate_id,
                    testbench=testbench,
                    reference=reference,
                    task_root=task_root,
                )
            if result.get("status") == "PASS":
                context.selected_candidate_id = candidate_id
                return self._finish(
                    context,
                    attempts,
                    passed=True,
                    category="OK",
                    selected_candidate_id=candidate_id,
                    testbench=testbench,
                    reference=reference,
                    task_root=task_root,
                )

        active_candidate_id = order[0]
        context.selected_candidate_id = active_candidate_id
        return self._finish(
            context,
            attempts,
            passed=False,
            category=attempts[0]["category"] if attempts else "UNKNOWN",
            selected_candidate_id=active_candidate_id,
            testbench=testbench,
            reference=reference,
            task_root=task_root,
        )

    def _finish(
        self,
        context: RTLTaskContext,
        attempts: list[dict[str, Any]],
        *,
        passed: bool,
        category: str,
        selected_candidate_id: str,
        testbench: Path,
        reference: Path | None,
        task_root: Path,
    ) -> VerificationOutcome:
        summary_path = task_root / "verification.json"
        payload = {
            "task_id": context.task_id,
            "passed": passed,
            "category": category,
            "selected_candidate_id": selected_candidate_id,
            "attempts": attempts,
            "testbench": {
                "source": self.testbench_source,
                "confidence": self.confidence,
                "path": str(testbench),
                "sha256": sha256(testbench.read_bytes()).hexdigest(),
                "content_exposed_to_agents": False,
            },
            "reference": (
                {
                    "path": str(reference),
                    "sha256": sha256(reference.read_bytes()).hexdigest(),
                    "usage": "simulator_black_box",
                    "content_exposed_to_agents": False,
                }
                if reference is not None
                else None
            ),
        }
        summary_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        context.metadata["verification_report"] = str(summary_path)
        context.metadata["verification_attempts"] = attempts
        history = context.metadata.setdefault("verification_history", [])
        if isinstance(history, list):
            history.append(
                {
                    "cycle": len(history) + 1,
                    "passed": passed,
                    "category": category,
                    "selected_candidate_id": selected_candidate_id,
                    "attempts": attempts,
                    "evidence_path": str(summary_path),
                }
            )
        return VerificationOutcome(
            passed=passed,
            category=category,
            evidence_path=str(summary_path),
            details={
                "selected_candidate_id": selected_candidate_id,
                "attempted_candidate_ids": [item["candidate_id"] for item in attempts],
                "confidence": self.confidence,
                "debugger_feedback": attempts[0].get("debugger_feedback", {})
                if attempts
                else {},
            },
        )

    @staticmethod
    def _verification_order(context: RTLTaskContext, selected: Candidate) -> list[str]:
        if context.metadata.get("candidate_policy") == "sequential_repair_first_v1":
            return [selected.candidate_id]
        configured = context.metadata.get("verification_order", [])
        valid_ids = {candidate.candidate_id for candidate in context.candidates}
        order = [candidate_id for candidate_id in configured if candidate_id in valid_ids]
        if selected.candidate_id not in order:
            order.insert(0, selected.candidate_id)
        return order


def _verification_category(
    result: dict[str, Any],
    candidate_path: Path,
    expected_module_name: str | None = None,
) -> str:
    if result.get("status") == "PASS":
        return "OK"
    if result.get("category") == "SYNTAX_ERROR":
        if expected_module_name and any(
            f"Unknown module type: {expected_module_name}" in str(error.get("message", ""))
            for error in result.get("errors", [])
        ):
            return "INTERFACE_MISMATCH"
        diagnostic_files = {
            Path(str(error["file"])).name
            for error in result.get("errors", [])
            if error.get("file")
        }
        if diagnostic_files and candidate_path.name not in diagnostic_files:
            return "SYSTEM_ERROR"
    return _CATEGORY_MAP.get(str(result.get("category", "UNKNOWN")), "UNKNOWN")


def _debugger_feedback(result: dict[str, Any], category: str) -> dict[str, Any]:
    """Expose diagnostics, never the golden testbench source or full simulator transcript."""
    errors = []
    for error in result.get("errors", [])[:10]:
        errors.append(
            {
                "tool": error.get("tool"),
                "severity": error.get("severity"),
                "type": error.get("type"),
                "file": Path(str(error["file"])).name if error.get("file") else None,
                "line": error.get("line"),
                "message": str(error.get("message", ""))[:500],
            }
        )
    feedback = {
        "category": category,
        "tool": result.get("tool"),
        "errors": errors,
        "timed_out": result.get("category") == "TIMEOUT",
    }
    progress = result.get("metrics", {}).get("simulation_progress")
    if isinstance(progress, dict):
        samples = progress.get("samples", [])
        last = samples[-1] if samples else {}
        feedback["simulation_progress"] = {
            "diagnosis": progress.get("diagnosis"),
            "wall_limit_seconds": progress.get("wall_limit_seconds"),
            "simulation_time_ticks": last.get("simulation_time_ticks"),
            "simulation_time_ns": last.get("simulation_time_ns"),
            "frames_completed": last.get("frames_completed"), "controls": last.get("controls", {}),
            "testbench_literal_cycle_limits": progress.get("testbench_literal_cycle_limits", []),
            "interpretation": "Control-only observation; no advance is not proof of a delta loop.",
        }
    stdout = str(result.get("stdout", ""))
    if category == "FUNCTIONAL_MISMATCH":
        for text in (stdout, str(result.get("stderr", ""))):
            for match in _FRAME_MISMATCH_RE.finditer(text):
                details = match["details"][:400]
                index_kind = match["index_kind"].lower()
                frame = {"case_index" if index_kind == "case" else "frame": int(match[2]),
                         "output_position": int(match[3])}
                for name, value in re.findall(
                    r"\b(expected|exp|got|actual|root|invalid|mag)(?:\s*[:=]\s*|\s+)"
                    r"([0-9a-fA-FxXzZ_'hHbBdDoO,+-]{1,64})(?=\s|$|[;,)])",
                    details, re.I,
                ):
                    key = {"exp": "expected", "actual": "got"}.get(name.lower(), name.lower())
                    frame[key] = value.rstrip(",")
                feedback["first_frame_mismatch"] = frame
                break
            if "first_frame_mismatch" in feedback:
                break
    if "completion timeout/protocol" in stdout.lower():
        feedback["protocol_failure"] = "completion_timeout"
        feedback["diagnostic_focus"] = (
            "Check FSM progress, loop counter width and terminal-count reachability, "
            "and the busy/done handshake against the specified cycle bound."
        )
    output_mismatches = [
        {
            "output": match.group(1),
            "mismatches": int(match.group(2)),
            "first_mismatch_time": int(match.group(3)),
        }
        for match in _OUTPUT_MISMATCH_RE.finditer(stdout)
    ][:10]
    total = _TOTAL_MISMATCH_RE.search(stdout)
    if output_mismatches or total:
        reported_total = int(total.group(1)) if total else None
        observed_total = sum(item["mismatches"] for item in output_mismatches)
        total_mismatched_samples = reported_total
        summary: dict[str, Any] = {
            "outputs": output_mismatches,
            "total_mismatched_samples": total_mismatched_samples,
            "total_samples": int(total.group(2)) if total else None,
        }
        # Some Human v2 testbenches can report a non-zero per-output count while
        # their aggregate counter remains zero. Preserve the raw transcript, but
        # do not let that inconsistent aggregate hide a confirmed failure.
        if reported_total == 0 and observed_total > 0:
            summary["total_mismatched_samples"] = observed_total
            summary["reported_total_mismatched_samples"] = reported_total
            summary["total_source"] = "sum_of_output_mismatches"
        if (
            summary["total_mismatched_samples"] == 1
            and isinstance(summary["total_samples"], int)
            and summary["total_samples"] > 1
            and output_mismatches
        ):
            summary["temporal_pattern"] = "isolated_single_sample"
            summary["diagnostic_focus"] = (
                "Check initial state, reset assumptions, first-cycle sampling, and "
                "nonblocking-assignment timing before changing steady-state logic."
            )
        feedback["mismatch_summary"] = summary
    return feedback
