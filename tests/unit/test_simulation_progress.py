from rtlforge.services.simulation_progress import classify_progress, tb_module
from rtlforge.services.verification import _debugger_feedback


def test_timeout_diagnoses_keep_evidence_strength():
    result = {"timed_out": True, "returncode": -1, "stdout": "", "stderr": ""}
    assert classify_progress(result, [
        {"simulation_time_ticks": 0}, {"simulation_time_ticks": 100},
    ], []) == "SIMULATION_TIME_ADVANCING"
    assert classify_progress(result, [
        {"simulation_time_ticks": 100}, {"simulation_time_ticks": 100},
    ], []) == "NO_SIMULATION_TIME_ADVANCE"
    assert classify_progress(result, [], []) == "INSUFFICIENT_EVIDENCE"
    result.update(timed_out=False, returncode=1, stdout="cycle budget exceeded cycles=32768")
    assert classify_progress(result, [], [32768]) == "TESTBENCH_CYCLE_LIMIT_REACHED"
    assert classify_progress(result, [], []) == "TESTBENCH_OR_SIMULATOR_FAILURE"
    assert tb_module("module helper; endmodule\nmodule tb; endmodule") == "tb"


def test_progress_feedback_never_copies_raw_transcript():
    result = {"status": "FAIL", "category": "TIMEOUT", "stdout": "SECRET_EXPECTED_MESSAGE",
              "errors": [], "metrics": {"simulation_progress": {
                  "diagnosis": "NO_SIMULATION_TIME_ADVANCE", "wall_limit_seconds": 60,
                  "samples": [{"simulation_time_ticks": 2780000, "simulation_time_ns": 2780,
                               "frames_completed": 0, "controls": {"tb.dut.cs": 1}}],
              }}}
    feedback = _debugger_feedback(result, "TIMEOUT")
    assert "SECRET_EXPECTED_MESSAGE" not in str(feedback)
    assert feedback["simulation_progress"]["controls"] == {"tb.dut.cs": 1}
    assert feedback["simulation_progress"]["wall_limit_seconds"] == 60


def test_debugger_diagnostic_read_preserves_control_progress(tmp_path):
    from types import SimpleNamespace

    from rtlforge.orchestration.policy import DebugAction
    from rtlforge.services.debug_tools import DebugTools
    from tests.unit.test_real_debugger import _context

    context, _, runs = _context(tmp_path)
    progress = {"diagnosis": "SIMULATION_TIME_ADVANCING", "frames_completed": 80}
    operations = SimpleNamespace(_selected_debugger_feedback=lambda _: {
        "simulation_progress": progress, "stdout": "SECRET_EXPECTED_MESSAGE",
    })
    result = DebugTools(operations, runs).call(DebugAction.READ_DIAGNOSTICS, context)
    assert result["simulation_progress"] == progress
    assert "SECRET_EXPECTED_MESSAGE" not in str(result)
