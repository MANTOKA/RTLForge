from __future__ import annotations

import pytest

from rtlforge.agents import RealDebugger
from rtlforge.domain import Budget, EventType, TaskStage
from rtlforge.orchestration.policy import validate_debug_action
from rtlforge.testing import FakeVerifier, ScriptedProvider
from tests.integration.test_graph_runtime import ChoosingDebugger, make_graph


def test_real_debugger_schema_is_exact_current_allowlist():
    provider = ScriptedProvider({"action": "repair", "reason": "fix known RTL error"})
    RealDebugger(provider).decide_next_action({
        "allowed_actions": ["read_rtl", "repair", "ask_user", "stop"],
    })
    enum = provider.requests[0]["schema"]["properties"]["action"]["enum"]
    assert enum == ["read_rtl", "repair", "ask_user", "stop"]
    assert "read_synthesis_report" not in enum and "run_synthesis" not in enum


def test_rejected_unavailable_report_is_corrected_without_spending_repair_budget(tmp_path):
    debugger = ChoosingDebugger("read_synthesis_report", "read_diagnostics", "repair")
    graph = make_graph(tmp_path, verifier=FakeVerifier(failures_before_pass=1), debugger=debugger)
    try:
        task = graph.create_task("counter", budget=Budget(max_repairs=1))
        result = graph.run_task(task.task_id)
        assert result.current_stage is TaskStage.COMPLETED
        assert result.budget.repair_attempts == 1
        assert result.metadata["debug_action_count"] == 2
        assert len(result.metadata["debug_action_rejections"]) == 1
        corrected = debugger.observations[1]
        assert corrected["remaining_repairs"] == 1
        assert "read_synthesis_report" not in corrected["allowed_actions"]
        assert corrected["decision_rejections"][0]["action"] == "read_synthesis_report"
        actions = [e.payload["action"] for e in graph.store.list_events(task.task_id)
                   if e.event_type is EventType.DEBUG_ACTION_SELECTED]
        assert actions == ["read_diagnostics", "repair"]
        with pytest.raises(ValueError):
            validate_debug_action(result, {"action": "read_synthesis_report", "reason": "try"}, 12)
    finally:
        graph.close()


def test_repeated_invalid_choices_fall_back_to_validated_repair(tmp_path):
    debugger = ChoosingDebugger("run_synthesis", "read_synthesis_report", "run_shell")
    graph = make_graph(tmp_path, verifier=FakeVerifier(failures_before_pass=1), debugger=debugger)
    try:
        task = graph.create_task("counter", budget=Budget(max_repairs=1))
        result = graph.run_task(task.task_id)
        assert result.current_stage is TaskStage.COMPLETED
        assert len(debugger.observations) == 3
        assert len(result.metadata["debug_action_rejections"]) == 3
        assert result.budget.repair_attempts == 1
        assert result.metadata["debug_action_count"] == 1
        assert result.metadata["pending_debug_action"]["action"] == "repair"
    finally:
        graph.close()


def test_benchmark_rejects_ask_user_and_continues_with_rtl_repair(tmp_path):
    debugger = ChoosingDebugger("ask_user", "repair")
    graph = make_graph(tmp_path, verifier=FakeVerifier(failures_before_pass=1), debugger=debugger)
    try:
        task = graph.create_task("counter", budget=Budget(max_repairs=1),
                                 metadata={"autonomous_benchmark": True})
        result = graph.run_task(task.task_id)
        assert "ask_user" not in debugger.observations[0]["allowed_actions"]
        assert result.metadata["debug_action_rejections"][0]["action"] == "ask_user"
        assert result.current_stage is TaskStage.COMPLETED
        assert result.budget.repair_attempts == 1
    finally:
        graph.close()


def test_memory_off_removes_unavailable_retrieval_before_model_decides(tmp_path):
    debugger = ChoosingDebugger("retrieve_memory", "repair")
    graph = make_graph(tmp_path, verifier=FakeVerifier(failures_before_pass=1), debugger=debugger,
                       memory_mode="off")
    try:
        task = graph.create_task("counter", budget=Budget(max_repairs=1))
        result = graph.run_task(task.task_id)
        assert result.current_stage is TaskStage.COMPLETED
        allowed = debugger.observations[0]["allowed_actions"]
        assert not any(a.startswith("retrieve_") for a in allowed)
        assert result.metadata["debug_action_rejections"][0]["action"] == "retrieve_memory"
        assert not result.metadata.get("debug_observations")
        assert result.budget.repair_attempts == 1
    finally:
        graph.close()


def test_rtl_investigation_advances_to_next_page_and_does_not_repeat(tmp_path):
    from hashlib import sha256
    from pathlib import Path

    from rtlforge.testing import FakeGenerator

    source = "module counter;\n" + "// padding\n" * 1750 + "wire last_output;\nendmodule\n"

    class WritingGenerator(FakeGenerator):
        def generate(self, context, candidate_count):
            candidates = super().generate(context, candidate_count)
            for candidate in candidates:
                path = graph.runs_root / Path(candidate.artifact_path).relative_to("runs")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(source, encoding="utf-8")
                candidate.artifact_path = str(path)
                candidate.code_hash = sha256(path.read_bytes()).hexdigest()
            return candidates

    debugger = ChoosingDebugger("read_rtl", "read_rtl", "read_rtl", "repair")
    graph = make_graph(tmp_path, generator=WritingGenerator(), debugger=debugger,
                       verifier=FakeVerifier(failures_before_pass=1))
    try:
        task = graph.create_task("counter", budget=Budget(max_repairs=1))
        result = graph.run_task(task.task_id)
        assert result.current_stage is TaskStage.COMPLETED
        first, second = [item["result"] for item in result.metadata["debug_observations"]]
        assert first["next_offset"] == second["offset"] == 16384
        assert first["rtl"] + second["rtl"] == source
        assert second["next_offset"] is None
        assert result.metadata["debug_action_rejections"][0]["action"] == "read_rtl"
    finally:
        graph.close()


def test_enabled_read_only_memory_remains_available_and_cannot_publish(tmp_path):
    from rtlforge.memory import SQLiteMemoryStore

    memory = SQLiteMemoryStore(tmp_path / "memory.sqlite", toolchain_version="test")
    debugger = ChoosingDebugger("retrieve_error_patterns", "repair")
    graph = make_graph(tmp_path, verifier=FakeVerifier(failures_before_pass=1), debugger=debugger,
                       memory_store=memory, memory_mode="read_only")
    try:
        task = graph.create_task("counter", budget=Budget(max_repairs=1))
        result = graph.run_task(task.task_id)
        assert result.current_stage is TaskStage.COMPLETED
        assert "retrieve_error_patterns" in debugger.observations[0]["allowed_actions"]
        assert result.metadata["debug_observations"][0]["tool"] == "retrieve_error_patterns"
        assert memory.list_memories() == []
    finally:
        graph.close()
