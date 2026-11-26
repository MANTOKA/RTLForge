"""Deterministic static diagnostics policy shared by host and EDA sandbox."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any


def load_score_config() -> dict[str, Any]:
    configured = os.environ.get("RTLFORGE_SCORE_CONFIG")
    path = Path(configured) if configured else Path(__file__).with_name("static_score_v2.json")
    config = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(config.get("penalties"), dict):
        raise ValueError("static score config requires penalties")
    return config


def _rule_value(rule: str, values: dict, default: Any) -> Any:
    matches = [key for key in values if rule.startswith(key)]
    return values[max(matches, key=len)] if matches else default


def _filename(value: str) -> str:
    return str(value).replace("\\", "/").casefold()


def assess_diagnostics(
    diagnostics: list[dict], config: dict, *, top_file: str = "",
    dependency_files: list[str] = (), critical_signals: dict[str, list[str]] | None = None,
    output_signals: dict[str, list[str]] | None = None,
    reviewed_ids: set[str] | None = None,
) -> dict:
    """Score unique evidence; blockers, rather than the score, control v2 admission."""
    deductions, findings, seen = [], [], set()
    totals: dict[str, int] = {}
    dependencies = {_filename(path) for path in dependency_files}
    critical = {_filename(path): names for path, names in (critical_signals or {}).items()}
    outputs = {_filename(path): names for path, names in (output_signals or {}).items()}
    for diagnostic in diagnostics:
        rule = str(diagnostic.get("type", "UNKNOWN")).upper()
        evidence = {key: diagnostic.get(key) for key in ("file", "line", "message")}
        evidence["message"] = evidence["message"] or ""
        identity = json.dumps([rule, evidence], sort_keys=True, ensure_ascii=False)
        diagnostic_id = hashlib.sha256(identity.encode()).hexdigest()
        if diagnostic_id in seen:
            continue
        seen.add(diagnostic_id)
        filename = _filename(evidence["file"] or "")
        scope = ("dependency" if filename in dependencies else
                 "top" if filename == _filename(top_file) else "unknown")
        names = set(re.findall(r"['\"]([A-Za-z_][A-Za-z_0-9$]*)['\"]", evidence["message"]))
        contract_signal = bool(names.intersection(critical.get(filename, [])))
        blocking = (rule in config.get("blocking_rules", []) or
                    (rule.startswith(("UNUSED", "UNDRIVEN")) and contract_signal) or
                    (rule == "UNDRIVEN" and names.intersection(outputs.get(filename, []))) or
                    (rule == "UNDRIVEN" and scope == "unknown"))
        reviewed = diagnostic_id in (reviewed_ids or set())
        category = _rule_value(rule, config.get("rule_categories", {}), "semantic")
        raw = int(_rule_value(rule, config["penalties"], config.get(
            "default_error_penalty" if diagnostic.get("severity") == "ERROR"
            else "default_warning_penalty", 0)))
        cap = config.get("category_caps", {}).get(category)
        penalty = min(raw, max(0, cap - totals.get(category, 0))) if cap is not None else raw
        # Frozen dependencies retain risk evidence without reducing the new top's score.
        if scope == "dependency":
            penalty = 0
        totals[category] = totals.get(category, 0) + penalty
        item = {"diagnostic_id": diagnostic_id, "rule": rule, "category": category,
                "scope": scope, "blocking": blocking and not reviewed,
                "reviewed": reviewed, "contract_signal": contract_signal,
                "penalty": penalty, "raw_penalty": raw, "evidence": evidence}
        findings.append(item)
        deductions.append(item.copy())
    score = max(0, int(config.get("initial_score", 100)) - sum(totals.values()))
    blockers = [item for item in findings if item["blocking"]]
    return {"score": score, "threshold": config.get("threshold", 75),
            "threshold_mode": config.get("threshold_mode", "required"),
            "config_version": config.get("config_version", "unknown"),
            "deductions": deductions, "diagnostics": findings,
            "blocking_diagnostics": blockers, "blocking_count": len(blockers),
            "risk_count": sum(item["category"] != "style" and not item["reviewed"]
                              for item in findings),
            "advisory_count": sum(item["category"] == "style" for item in findings),
            "category_penalties": totals}


def score_diagnostics(diagnostics: list[dict], config: dict) -> tuple[int, list[dict]]:
    metrics = assess_diagnostics(diagnostics, config)
    return metrics["score"], metrics["deductions"]


def static_admitted(report: dict) -> bool:
    """Read v2 decisions and historical decisions without inventing a new threshold."""
    return bool(report.get("accepted", report.get("eligible_for_verification", False)))


def static_gate_rank(stage: str) -> int:
    return {"PATH_VALIDATED": 0, "INTERFACE_PASSED": 1, "LINT_PASSED": 2,
            "COMPILE_PASSED": 3, "STATIC_SCORED": 4}.get(stage, -1)
