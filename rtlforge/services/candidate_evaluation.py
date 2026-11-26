from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from copy import deepcopy
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from typing import Any, Protocol

from rtlforge.domain import EvaluationOutcome, RTLTaskContext
from rtlforge.services.interface_check import check_rtl_interface
from rtlforge.static_quality import assess_diagnostics, load_score_config, static_gate_rank


class DockerToolError(RuntimeError):
    """A deterministic sandbox invocation could not produce a ToolResult."""


class EDARunner(Protocol):
    def run(self, action: str, candidate_path: Path) -> dict[str, Any]: ...


class MultiFileEDARunner(EDARunner, Protocol):
    def run_files(self, action: str, input_paths: list[Path]) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class DockerEDARunner:
    """Invoke the existing restricted Docker wrapper for one generated RTL file."""

    runs_root: Path
    image: str = "rtlforge-sandbox:latest"
    docker_bin: str | None = None
    timeout_seconds: int = 120
    readonly_roots: tuple[Path, ...] = ()
    simulation_timeout_seconds: int = 60
    simulation_module: str | None = None
    emit: Any = field(default=None, repr=False, compare=False)

    def run(self, action: str, candidate_path: Path) -> dict[str, Any]:
        host_root = self.runs_root.resolve()
        resolved_candidate = candidate_path.resolve(strict=True)
        try:
            resolved_candidate.relative_to(host_root)
        except ValueError as error:
            raise DockerToolError(
                "candidate artifact is outside the configured runs root"
            ) from error
        return self.run_files(action, [resolved_candidate])

    def run_files(self, action: str, input_paths: list[Path], *, top: str | None = None) -> dict[str, Any]:
        if not input_paths:
            raise DockerToolError("at least one EDA input file is required")
        host_root = self.runs_root.resolve()
        allowed_roots = [host_root, *(root.resolve() for root in self.readonly_roots)]
        resolved_inputs = [path.resolve(strict=True) for path in input_paths]
        mount_targets: dict[Path, str] = {host_root.parent: "/inputs/repo"}
        container_inputs: list[str] = []
        for resolved_input in resolved_inputs:
            matched_root: Path | None = None
            target = ""
            try:
                relative = resolved_input.relative_to(host_root.parent)
                internal_reference_root = host_root.parent / "reference"
                if resolved_input.is_relative_to(host_root) or resolved_input.is_relative_to(
                    internal_reference_root
                ):
                    matched_root = host_root.parent
                    target = "/inputs/repo"
            except ValueError:
                relative = Path()
            if matched_root is None:
                for index, root in enumerate(allowed_roots[1:]):
                    try:
                        relative = resolved_input.relative_to(root)
                    except ValueError:
                        continue
                    matched_root = root
                    target = f"/inputs/oracle_{index}"
                    mount_targets[root] = target
                    break
            if matched_root is None:
                raise DockerToolError("EDA input is outside configured read-only roots")
            container_inputs.append(f"{target}/{relative.as_posix()}")

        docker = self._docker_binary()
        command = [
            docker,
            "run",
            "--rm",
            "--network",
            "none",
            "--read-only",
            "--tmpfs",
            "/work:rw,exec,size=64m,uid=10001,gid=10001,mode=0700",
            "--workdir",
            "/work",
            "--env",
            "TMPDIR=/work",
            "--env",
            "RTLFORGE_INPUT_ROOT=/inputs",
            "--pids-limit",
            "128",
            "--memory",
            "512m",
            "--cpus",
            "1",
        ]
        for source, target in mount_targets.items():
            command.extend(
                ["--mount", f"type=bind,source={source},target={target},readonly"]
            )
        if action == "simulate":
            command.extend(["--env",
                            f"RTLFORGE_SIMULATE_TIMEOUT={self.simulation_timeout_seconds}"])
            if self.simulation_module:
                command.extend(["--env", f"RTLFORGE_SIM_DUT_MODULE={self.simulation_module}"])
        if action == "interface" and top:
            command.extend(["--env", f"RTLFORGE_ELABORATION_TOP={top}"])
        command.extend(
            [
                self.image,
                "python3",
                "-u",
                "/opt/rtlforge/tool_wrapper.py",
                action,
                *container_inputs,
            ]
        )
        try:
            if self.emit:
                self.emit({"kind": "tool_start", "action": action,
                           "candidate": resolved_inputs[-1].name})
            completed = subprocess.run(
                command,
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_seconds,
            )
        except subprocess.TimeoutExpired as error:
            raise DockerToolError(
                f"Docker {action} exceeded {self.timeout_seconds} seconds"
            ) from error
        except OSError as error:
            raise DockerToolError(f"could not start Docker: {error}") from error
        if completed.returncode != 0:
            message = (completed.stderr or completed.stdout).strip()
            raise DockerToolError(f"Docker {action} failed before ToolResult: {message}")
        try:
            payload = json.loads(completed.stdout)
        except json.JSONDecodeError as error:
            raise DockerToolError("Docker wrapper did not return JSON") from error
        if not isinstance(payload, dict) or payload.get("action") != action:
            raise DockerToolError("Docker wrapper returned an unexpected ToolResult")
        file_map = dict(zip(container_inputs, map(str, resolved_inputs), strict=True))
        for diagnostic in payload.get("errors", []):
            if diagnostic.get("file") in file_map:
                diagnostic["file"] = file_map[diagnostic["file"]]
        if self.emit:
            self.emit({"kind": "tool_end", "action": action, "status": payload.get("status"),
                       "category": payload.get("category"),
                       "duration_ms": payload.get("duration_ms", 0)})
        return payload

    def _docker_binary(self) -> str:
        configured = self.docker_bin or os.environ.get("DOCKER_BIN")
        if configured:
            return configured
        discovered = shutil.which("docker")
        if discovered:
            return discovered
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            desktop_cli = (
                Path(local_app_data)
                / "Programs"
                / "DockerDesktop"
                / "resources"
                / "bin"
                / "docker.exe"
            )
            try:
                if desktop_cli.is_file():
                    return str(desktop_cli)
            except PermissionError:
                # A restricted parent process may be allowed to execute Docker while
                # being unable to stat the Docker Desktop installation directory.
                return str(desktop_cli)
        raise DockerToolError("Docker CLI was not found; set DOCKER_BIN to docker.exe")


@dataclass(slots=True)
class StaticCandidateEvaluator:
    """Gate candidates with deterministic compile/lint checks and choose a stable winner."""

    runner: EDARunner
    runs_root: Path

    def evaluate(self, context: RTLTaskContext) -> EvaluationOutcome:
        from rtlforge.integration import dependency_files, module_contracts

        if not context.candidates:
            return EvaluationOutcome(False, None, reason="no generated candidates")
        if context.spec_ir is None:
            return EvaluationOutcome(False, None, reason="SpecIR is required for interface gating")
        try:
            config = load_score_config()
        except (OSError, ValueError) as error:
            return EvaluationOutcome(False, None, category="SYSTEM_ERROR",
                                     reason=f"invalid static score configuration: {error}")

        task_root = self.runs_root / context.task_id
        evidence_root = task_root / "tool_runs"
        evidence_root.mkdir(parents=True, exist_ok=True)
        reports: dict[str, dict[str, Any]] = {}
        scores: dict[str, float] = {}

        candidates = context.candidates
        if context.selected_candidate_id is not None:
            selected = context.candidate()
            if selected.parent_id is not None or context.metadata.get("candidate_policy") == (
                "sequential_repair_first_v1"
            ):
                candidates = [selected]

        for candidate in candidates:
            report = self._evaluate_candidate(
                candidate.artifact_path,
                candidate.candidate_id,
                evidence_root,
                context.spec_ir,
                dependency_files(context), module_contracts(context),
                code_hash=candidate.code_hash,
                reviews=context.metadata.get("static_reviews", []),
                config=config,
            )
            reports[candidate.candidate_id] = report
            candidate.metadata["static_evaluation"] = report
            scores[candidate.candidate_id] = (
                float(report["quality_score"])
                if report["eligible_for_verification"]
                else 0.0
            )

        report_path = task_root / "static_evaluation.json"
        report_path.write_text(
            json.dumps({"candidates": reports}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        accepted = [
            candidate
            for candidate in candidates
            if reports[candidate.candidate_id]["accepted"]
        ]
        if not accepted:
            reasons = "; ".join(
                f"{candidate_id}: {report['reason']}" for candidate_id, report in reports.items()
            )
            failed_candidate = max(
                candidates,
                key=lambda item: (
                    self._gate_rank(reports[item.candidate_id]["scorecard"]["gate_stage"]),
                    scores[item.candidate_id],
                    item.candidate_id,
                ),
            )
            category = self._failure_category(reports[failed_candidate.candidate_id])
            context.metadata["static_evaluation_report"] = str(report_path)
            return EvaluationOutcome(
                False,
                failed_candidate.candidate_id,
                scores=scores,
                reason=reasons,
                category=category,
                details={"report_path": str(report_path)},
            )

        ranked = sorted(
            accepted,
            key=lambda item: (
                reports[item.candidate_id]["scorecard"].get("risk_count", 0),
                -scores[item.candidate_id],
                item.candidate_id,
            ),
        )
        context.metadata["verification_order"] = [item.candidate_id for item in ranked]
        if all(item.parent_id is None for item in candidates):
            context.metadata["initial_verification_order"] = [
                item.candidate_id for item in ranked
            ]
        context.metadata["static_evaluation_report"] = str(report_path)
        selected = ranked[0]
        return EvaluationOutcome(True, selected.candidate_id, scores=scores)

    @staticmethod
    def _gate_rank(stage: str) -> int:
        return static_gate_rank(stage)

    @staticmethod
    def _failure_category(report: dict[str, Any]) -> str:
        results = report.get("results", {})
        for action in ("interface", "coding_style", "compile", "lint", "eval_quality"):
            result = results.get(action, {})
            if action == "coding_style" and not result:
                continue
            if result.get("status") != "PASS":
                return str(result.get("category") or "SYSTEM_ERROR")
        return "QUALITY_ERROR"

    def _evaluate_candidate(
        self, artifact_path: str, candidate_id: str, evidence_root: Path, spec_ir: Any,
        dependencies: list[Path] | None = None, contracts: list[dict] | None = None,
        *, code_hash: str = "", reviews: list[dict] = (), config: dict | None = None,
    ) -> dict[str, Any]:
        path = Path(artifact_path)
        results: dict[str, dict[str, Any]] = {}
        try:
            from rtlforge.integration import check_top_only

            check_top_only(path, spec_ir.module_name, contracts or [])
            interface_result = check_rtl_interface(path, spec_ir)
        except (OSError, UnicodeError, ValueError) as error:
            interface_result = {
                "status": "FAIL",
                "category": "INTERFACE_MISMATCH",
                "errors": [str(error)],
            }
        if interface_result["status"] == "UNRESOLVED":
            try:
                elaboration = (self.runner.run_files(
                    "interface", [path, *(dependencies or [])], top=spec_ir.module_name,
                ) if isinstance(self.runner, DockerEDARunner) else {})
            except (DockerToolError, OSError) as error:
                elaboration = {"category": "SYSTEM_ERROR", "errors": [str(error)]}
            ports = elaboration.get("metrics", {}).get("ports")
            interface_result = (check_rtl_interface(path, spec_ir, elaborated_ports=ports)
                                if elaboration.get("status") == "PASS" and ports else {
                                    **interface_result, "status": "FAIL",
                                    "category": elaboration.get("category") or "TOOL_INCOMPATIBILITY",
                                    "errors": elaboration.get("errors") or [
                                        "Interface elaboration unavailable for symbolic widths",
                                    ],
                                })
            interface_result["elaboration_tool"] = "iverilog"
        results["interface"] = interface_result
        (evidence_root / f"{candidate_id}_interface.json").write_text(
            json.dumps(interface_result, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        if interface_result["status"] != "PASS":
            return self._report(
                candidate_id,
                results,
                accepted=False,
                hard_gates_passed=False,
                gate_stage="PATH_VALIDATED",
                reason="interface gate failed",
            )

        if spec_ir.coding_style_constraint == "strict_sv" and not spec_ir.simulation_only:
            source = re.sub(
                r"//[^\n]*|/\*.*?\*/", "", path.read_text(encoding="utf-8"),
                flags=re.DOTALL,
            )
            if re.search(r"\binitial\b", source):
                results["coding_style"] = {
                    "status": "FAIL",
                    "category": "QUALITY_ERROR",
                    "errors": ["strict_sv forbids initial blocks in DUT"],
                }
                return self._report(
                    candidate_id, results, accepted=False, hard_gates_passed=False,
                    gate_stage="INTERFACE_PASSED", reason="strict_sv coding style failed",
                )

        try:
            for action in ("lint", "compile", "eval_quality"):
                if action == "eval_quality" and results["lint"].get("metrics", {}).get(
                    "static_analysis"
                ) == "lint-and-quality-v1" and results["lint"]["metrics"].get("input_hashes") == [
                    sha256(source.read_bytes()).hexdigest()
                    for source in [path, *(dependencies or [])]
                ]:
                    result = deepcopy(results["lint"])
                    result.update(action="eval_quality", stage="QUALITY", duration_ms=0,
                                  reused_from="lint")
                    if result.get("category") == "LINT_ERROR":
                        result["category"] = "QUALITY_ERROR"
                else:
                    result = (self.runner.run_files(action, [path, *dependencies])
                              if dependencies else self.runner.run(action, path))
                results[action] = result
                (evidence_root / f"{candidate_id}_{action}.json").write_text(
                    json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                    newline="\n",
                )
        except (DockerToolError, OSError) as error:
            return self._report(
                candidate_id,
                results,
                accepted=False,
                hard_gates_passed=False,
                gate_stage=self._gate_stage(results),
                reason=str(error),
            )

        incompatible = [
            action
            for action in ("lint", "eval_quality")
            if results.get(action, {}).get("category") == "TOOL_INCOMPATIBILITY"
        ]
        failed = [
            action
            for action in ("interface", "lint", "compile", "eval_quality")
            if results.get(action, {}).get("status") != "PASS" and action not in incompatible
        ]
        diagnostics = [item for action in ("lint", "eval_quality")
                       for item in results[action].get("errors", [])
                       if action not in incompatible or item.get("tool") == "yosys"]
        signals, outputs = {}, {}
        for filename, contract in [(str(path), spec_ir.to_dict()), *[
            (str(dependency), contract["spec_ir"])
            for dependency, contract in zip(dependencies or [], contracts or [], strict=True)
        ]]:
            controls = [contract.get("clock"), contract.get("reset")]
            for domain in contract.get("clock_domains", []):
                controls.extend((domain["clock"], domain.get("reset")))
            for handshake in contract.get("handshakes", []):
                controls.extend([handshake.get("request"), handshake.get("acknowledge")])
            signals[filename] = [name for name in controls if name]
            outputs[filename] = [port["name"] for port in contract.get("ports", [])
                                 if port["direction"] == "output"]
        actual_hash = sha256(path.read_bytes()).hexdigest()
        reviewed_ids = {review["diagnostic_id"] for review in reviews
                        if code_hash == actual_hash and review.get("code_hash") == code_hash
                        and review.get("reason", "").strip() and review.get("reviewer")
                        and review.get("diagnostic_id")}
        metrics = assess_diagnostics(
            diagnostics, config if config is not None else load_score_config(), top_file=str(path),
            dependency_files=list(map(str, dependencies or [])),
            critical_signals=signals, output_signals=outputs, reviewed_ids=reviewed_ids,
        )
        metrics["incomplete_checks"] = sorted(set(incompatible + results["eval_quality"].get(
            "metrics", {}
        ).get("incomplete_checks", [])))
        metrics["reviews"] = [review for review in reviews
                              if review.get("diagnostic_id") in reviewed_ids]
        # Keep the tool's original metrics as evidence; the host applies the current policy.
        results["eval_quality"]["tool_metrics"] = results["eval_quality"].get("metrics", {})
        results["eval_quality"]["metrics"] = metrics
        quality_score = float(metrics.get("score", 0))
        threshold = float(metrics.get("threshold", 75))
        hard_gates_passed = not failed and not metrics["blocking_count"]
        accepted = hard_gates_passed and (
            metrics["threshold_mode"] == "advisory" or quality_score >= threshold
        )
        if failed:
            reason = f"failed static gates: {', '.join(failed)}"
        elif metrics["blocking_count"]:
            reason = "blocking static risks require repair or explicit review: " + ", ".join(
                sorted({item["rule"] for item in metrics["blocking_diagnostics"]})
            )
        elif incompatible:
            reason = (
                "Verilator tool incompatibility bypassed; Icarus compile passed and "
                "functional verification remains mandatory"
            )
        elif quality_score < threshold:
            reason = f"static score {quality_score:g} below advisory reference {threshold:g}"
        else:
            reason = ""
        return self._report(
            candidate_id,
            results,
            accepted=accepted,
            hard_gates_passed=hard_gates_passed,
            gate_stage=self._gate_stage(results),
            reason=reason,
        )

    @staticmethod
    def _gate_stage(results: dict[str, dict[str, Any]]) -> str:
        stage = "PATH_VALIDATED"
        for action, passed_stage in (
            ("interface", "INTERFACE_PASSED"),
            ("lint", "LINT_PASSED"),
            ("compile", "COMPILE_PASSED"),
            ("eval_quality", "STATIC_SCORED"),
        ):
            if results.get(action, {}).get("status") != "PASS":
                break
            stage = passed_stage
        return stage

    @staticmethod
    def _report(
        candidate_id: str,
        results: dict[str, dict[str, Any]],
        *,
        accepted: bool,
        hard_gates_passed: bool,
        gate_stage: str,
        reason: str,
    ) -> dict[str, Any]:
        metrics = results.get("eval_quality", {}).get("metrics", {})
        quality_score = float(metrics.get("score", 0))
        threshold = float(metrics.get("threshold", 75))
        scorecard = {
            "candidate_id": candidate_id,
            "static_quality_score": quality_score,
            "threshold": threshold,
            "is_acceptable": accepted,
            "deductions": list(metrics.get("deductions", [])),
            "gate_stage": gate_stage,
            "config_version": str(metrics.get("config_version", "unknown")),
            **{key: metrics.get(key) for key in (
                "threshold_mode", "diagnostics", "blocking_diagnostics", "blocking_count",
                "risk_count", "advisory_count", "category_penalties",
                "incomplete_checks",
                "reviews",
            )},
        }
        return {
            "accepted": accepted,
            "eligible_for_verification": accepted,
            "hard_gates_passed": hard_gates_passed,
            "threshold_passed": quality_score >= threshold,
            "reason": reason,
            "quality_score": quality_score,
            "scorecard": scorecard,
            "results": results,
        }
