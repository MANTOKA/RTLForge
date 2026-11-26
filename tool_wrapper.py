#!/usr/bin/env python3

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
from hashlib import sha256
from pathlib import Path
from typing import Any

from rtlforge.static_quality import assess_diagnostics, load_score_config
from rtlforge.static_quality import score_diagnostics as score_diagnostics

IVERILOG_RE = re.compile(
    r"^(?P<file>[^:]+):(?P<line>\d+):\s*"
    r"(?:(?P<severity>error|warning|Warning):\s*)?"
    r"(?P<msg>.*)",
    re.IGNORECASE,
)

VERILATOR_RE = re.compile(
    r"^%(?P<severity>Error|Warning)"
    r"(?:-(?P<code>[A-Z0-9_]+))?:\s*"
    r"(?P<file>[^:]+):"
    r"(?P<line>\d+):"
    r"(?:(?P<col>\d+):)?\s*"
    r"(?P<msg>.*)"
)

SUPPORTED_SUFFIXES = {".v", ".sv", ".vh", ".svh"}
SCHEMA_VERSION = 1
FAILURE_TEXT_RE = re.compile(
    r"(?:\bFAIL(?:ED|URE)?\b|\bFATAL\b|ASSERT(?:ION)?.*(?:FAIL|ERROR))",
    re.IGNORECASE,
)
ZERO_FAILURE_COUNT_RE = re.compile(
    r"(?:\bFAIL(?:ED|URES?)?\s*[:=]\s*0\b|\b0\s+FAILURES?\b)",
    re.IGNORECASE,
)
MISMATCH_COUNT_RE = re.compile(
    r"(?:\bMismatches?\s*:\s*|\bhas\s+|\bTotal mismatched samples is\s+)(\d+)",
    re.IGNORECASE,
)
YOSYS_METRICS = {
    "wire_count": re.compile(r"Number of wires:\s+(\d+)"),
    "wire_bits": re.compile(r"Number of wire bits:\s+(\d+)"),
    "cell_count": re.compile(r"Number of cells:\s+(\d+)"),
}
VERILATOR_UNSUPPORTED_CODES = {"BLKLOOPINIT"}


def parse_iverilog(stderr: str) -> list[dict[str, Any]]:
    """Parse Icarus diagnostics into stable fields for downstream repair."""
    errors = []
    for line in stderr.splitlines():
        match = IVERILOG_RE.match(line)
        if not match:
            continue
        data = match.groupdict()
        errors.append(
            {
                "tool": "iverilog",
                "severity": (data["severity"] or "ERROR").upper(),
                "type": (data["severity"] or "ERROR").upper(),
                "file": data["file"],
                "line": int(data["line"]),
                "message": data["msg"].strip(),
            }
        )
    return errors


def parse_verilator(stderr: str) -> list[dict[str, Any]]:
    """Parse Verilator diagnostics into stable fields for downstream repair."""
    errors = []
    for line in stderr.splitlines():
        match = VERILATOR_RE.match(line)
        if not match:
            continue
        data = match.groupdict()
        errors.append(
            {
                "tool": "verilator",
                "severity": data["severity"].upper(),
                "type": data["code"] or data["severity"].upper(),
                "file": data["file"],
                "line": int(data["line"]),
                "message": data["msg"].strip(),
            }
        )
    return errors


def parse_error(tool: str, stderr: str) -> list[dict[str, Any]]:
    if tool == "iverilog":
        return parse_iverilog(stderr)
    if tool == "verilator":
        return parse_verilator(stderr)
    return []


def _timeout(name: str, default: int) -> int:
    raw_value = os.environ.get(f"RTLFORGE_{name.upper()}_TIMEOUT", str(default))
    try:
        value = int(raw_value)
    except ValueError:
        return default
    return max(1, value)


def _output_text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode(errors="replace")
    return value


def contains_failure_marker(output: str) -> bool:
    if any(int(match.group(1)) > 0 for match in MISMATCH_COUNT_RE.finditer(output)):
        return True
    normalized = ZERO_FAILURE_COUNT_RE.sub("", output)
    return FAILURE_TEXT_RE.search(normalized) is not None


def run_command(cmd: list[str], *, timeout_seconds: int) -> dict[str, Any]:
    """Run an EDA subprocess with bounded time and structured system failures."""
    started = time.perf_counter()
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
        return {
            "returncode": result.returncode,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "timed_out": False,
            "system_error": None,
            "duration_ms": round((time.perf_counter() - started) * 1000),
        }
    except subprocess.TimeoutExpired as error:
        return {
            "returncode": -1,
            "stdout": _output_text(error.stdout),
            "stderr": _output_text(error.stderr),
            "timed_out": True,
            "system_error": None,
            "duration_ms": round((time.perf_counter() - started) * 1000),
        }
    except OSError as error:
        return {
            "returncode": -1,
            "stdout": "",
            "stderr": str(error),
            "timed_out": False,
            "system_error": str(error),
            "duration_ms": round((time.perf_counter() - started) * 1000),
        }


def _result(
    stage: str,
    status: str,
    category: str,
    command_result: dict[str, Any] | None = None,
    *,
    tool: str | None = None,
    errors: list[dict[str, Any]] | None = None,
    metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    command_result = command_result or {}
    metrics = dict(metrics or {})
    if "simulation_progress" in command_result:
        metrics["simulation_progress"] = command_result["simulation_progress"]
    action_by_stage = {
        "COMPILE": "compile",
        "INTERFACE": "interface",
        "LINT": "lint",
        "SIMULATION": "simulate",
        "QUALITY": "eval_quality",
        "BENCHMARK": "benchmark",
        "INPUT": "input",
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "action": action_by_stage[stage],
        "stage": stage,
        "status": status,
        "category": category,
        "tool": tool,
        "returncode": command_result.get("returncode"),
        "duration_ms": command_result.get("duration_ms", 0),
        "errors": errors or [],
        "metrics": metrics or {},
        "stdout": command_result.get("stdout", ""),
        "stderr": command_result.get("stderr", ""),
    }


def _classify_command_failure(
    stage: str,
    result: dict[str, Any],
    tool: str,
    default_category: str,
) -> dict[str, Any]:
    if result["timed_out"]:
        return _result(stage, "FAIL", "TIMEOUT", result, tool=tool)
    if result["system_error"]:
        return _result(stage, "FAIL", "SYSTEM_ERROR", result, tool=tool)
    if result["returncode"] != 0:
        errors = parse_error(tool, result["stderr"])
        if tool == "verilator" and errors and all(
            item.get("type") in VERILATOR_UNSUPPORTED_CODES
            or "unsupported" in str(item.get("message", "")).lower()
            for item in errors
        ):
            return _result(
                stage,
                "FAIL",
                "TOOL_INCOMPATIBILITY",
                result,
                tool=tool,
                errors=errors,
            )
        return _result(
            stage,
            "FAIL",
            default_category,
            result,
            tool=tool,
            errors=errors,
        )
    return _result(stage, "PASS", "OK", result, tool=tool)


def _workspace() -> tempfile.TemporaryDirectory[str]:
    temp_root = os.environ.get("TMPDIR")
    return tempfile.TemporaryDirectory(prefix="rtlforge-", dir=temp_root)


def validate_input_files(files: list[str]) -> tuple[list[str], dict[str, Any] | None]:
    """Resolve RTL inputs and reject files outside the configured read-only input root."""
    root = Path(os.environ.get("RTLFORGE_INPUT_ROOT", os.getcwd())).resolve()
    resolved_files = []

    for raw_file in files:
        try:
            resolved = Path(raw_file).resolve(strict=True)
        except OSError as error:
            return [], _result(
                "INPUT", "FAIL", "INPUT_NOT_FOUND", {"stderr": str(error)}
            )

        if not resolved.is_file() or resolved.suffix.lower() not in SUPPORTED_SUFFIXES:
            return [], _result(
                "INPUT",
                "FAIL",
                "UNSUPPORTED_INPUT",
                {"stderr": f"Unsupported RTL input: {raw_file}"},
            )
        if not resolved.is_relative_to(root):
            return [], _result(
                "INPUT",
                "FAIL",
                "PATH_VIOLATION",
                {"stderr": f"Input path is outside allowed root: {raw_file}"},
            )
        resolved_files.append(str(resolved))

    return resolved_files, None


def compile_verilog(files: list[str]) -> dict[str, Any]:
    with _workspace() as workspace:
        output = str(Path(workspace) / "compile.out")
        result = run_command(
            ["iverilog", "-g2012", "-o", output, *files],
            timeout_seconds=_timeout("compile", 30),
        )
    return _classify_command_failure("COMPILE", result, "iverilog", "SYNTAX_ERROR")


def lint_verilog(files: list[str]) -> dict[str, Any]:
    result = eval_quality(files)
    result.update(action="lint", stage="LINT")
    if result["category"] == "QUALITY_ERROR":
        result["category"] = "LINT_ERROR"
    return result


def elaborate_interface(files: list[str]) -> dict[str, Any]:
    top = os.environ.get("RTLFORGE_ELABORATION_TOP", "")
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", top) is None:
        return _result("INTERFACE", "FAIL", "SYSTEM_ERROR")
    with _workspace() as workspace:
        compiled = Path(workspace) / "interface.vvp"
        result = run_command(["iverilog", "-g2012", "-s", top, "-o", str(compiled), *files],
                             timeout_seconds=_timeout("compile", 30))
        payload = _classify_command_failure("INTERFACE", result, "iverilog", "SYNTAX_ERROR")
        if payload["status"] != "PASS":
            return payload
        ports = {}
        top_scope = False
        with compiled.open(encoding="utf-8") as stream:
            for line in stream:
                if re.match(r"^\S+ \.scope ", line):
                    if top_scope:
                        break
                    top_scope = f'.scope module, "{top}" "{top}"' in line
                if top_scope and (port := re.fullmatch(
                    r'\s*\.port_info \d+ /(INPUT|OUTPUT|INOUT) (\d+) "([^"]+)";\s*', line
                )):
                    direction, width, name = port.groups()
                    ports[name] = {"direction": direction.lower(), "width": int(width)}
        if not ports:
            return _result("INTERFACE", "FAIL", "TOOL_INCOMPATIBILITY")
        payload["metrics"]["ports"] = ports
        return payload


def simulate(files: list[str]) -> dict[str, Any]:
    with _workspace() as workspace:
        output = str(Path(workspace) / "simulation.out")
        compile_result = run_command(
            ["iverilog", "-g2012", "-o", output, *files],
            timeout_seconds=_timeout("compile", 30),
        )
        classified = _classify_command_failure(
            "SIMULATION", compile_result, "iverilog", "SYNTAX_ERROR"
        )
        if classified["status"] == "FAIL":
            return classified

        import runpy

        progress_path = Path("/opt/rtlforge/rtlforge/services/simulation_progress.py")
        if not progress_path.is_file():
            progress_path = Path(__file__).parent / "rtlforge/services/simulation_progress.py"
        plugin = progress_path.with_name("eda_progress.vpi")
        if plugin.is_file():
            # Keep the standalone sandbox wrapper independent of host package dependencies.
            run_simulation = runpy.run_path(str(progress_path))["run_simulation"]
            simulation_result = run_simulation(
                output, timeout_seconds=_timeout("simulate", 60),
                testbench=Path(files[0]).read_text(encoding="utf-8-sig"),
                expected_module=os.environ.get("RTLFORGE_SIM_DUT_MODULE"),
            )
        else:
            simulation_result = run_command(
                ["vvp", output], timeout_seconds=_timeout("simulate", 60),
            )
            simulation_result["simulation_progress"] = {
                "diagnosis": "PROBE_UNAVAILABLE", "samples": [],
                "notes": ["Rebuild the EDA image to install the read-only progress probe."],
            }
    classified = _classify_command_failure(
        "SIMULATION", simulation_result, "vvp", "SIMULATION_ERROR"
    )
    combined_output = simulation_result["stdout"] + "\n" + simulation_result["stderr"]
    if classified["status"] == "PASS" and contains_failure_marker(combined_output):
        return _result(
            "SIMULATION",
            "FAIL",
            "ASSERTION_FAILURE",
            simulation_result,
            tool="vvp",
            errors=[
                {
                    "tool": "vvp",
                    "severity": "ERROR",
                    "type": "ASSERTION_FAILURE",
                    "file": None,
                    "line": None,
                    "message": "Simulation output contains an assertion or FAIL marker",
                }
            ],
        )
    return classified


def _yosys_latch_diagnostics(files: list[str]) -> tuple[list[dict], dict]:
    """Older Verilator releases lack LATCH; inspect lowered Yosys cells instead."""
    with _workspace() as workspace:
        netlist = Path(workspace) / "latches.json"
        script = Path(workspace) / "latches.ys"
        script.write_text(
            _yosys_read_command(files, workspace)
            + "\nhierarchy -auto-top\nproc\nwrite_json " + _yosys_quote(str(netlist)) + "\n",
            encoding="utf-8",
        )
        result = run_command(["yosys", "-Q", "-T", "-s", str(script)],
                             timeout_seconds=_timeout("lint", 30))
        evidence = {"method": "yosys_proc",
                    "frontend": os.environ.get("RTLFORGE_YOSYS_FRONTEND", "verilog"), **result}
        if result["returncode"] != 0 or not netlist.is_file():
            return [], {"status": "UNAVAILABLE", **evidence}
        design = json.loads(netlist.read_text(encoding="utf-8"))
    diagnostics = []
    for module_name, module in design.get("modules", {}).items():
        for name, cell in module.get("cells", {}).items():
            cell_type = cell.get("type", "").lower()
            if not cell_type.startswith(("$dlatch", "$adlatch", "$_dlatch")):
                continue
            origin = cell.get("attributes", {}).get("src") or module.get("attributes", {}).get(
                "src", ""
            )
            source = re.match(r"^(.*):(\d+)(?:[.:]|$)", origin)
            diagnostics.append({
                "tool": "yosys", "severity": "WARNING", "type": "LATCH",
                "file": source.group(1) if source else None,
                "line": int(source.group(2)) if source else None,
                "message": f"Latch inferred by Yosys proc: {module_name}.{name}",
            })
    return diagnostics, {"status": "PASS", "detected_latches": len(diagnostics), **evidence}


def eval_quality(files: list[str]) -> dict[str, Any]:
    result = run_command(
        ["verilator", "--lint-only", "-Wall", "--Wno-fatal", *files],
        timeout_seconds=_timeout("lint", 30),
    )
    if result["timed_out"] or result["system_error"]:
        return _classify_command_failure("QUALITY", result, "verilator", "QUALITY_ERROR")

    diagnostics = parse_verilator(result["stderr"])
    verilator_diagnostics = diagnostics.copy()
    capability = run_command(["verilator", "-Wwarn-LATCH", "--version"], timeout_seconds=5)
    latch_check = {"status": "PASS", "method": "verilator", "tool_version": capability["stdout"]}
    if capability["returncode"] != 0:
        latch_diagnostics, latch_check = _yosys_latch_diagnostics(files)
        diagnostics.extend(latch_diagnostics)
    config = load_score_config()
    error_count = sum(item["severity"] == "ERROR" for item in diagnostics)
    warning_count = sum(item["severity"] == "WARNING" for item in diagnostics)
    assessment = assess_diagnostics(diagnostics, config, top_file=files[0],
                                    dependency_files=files[1:])
    metrics = {
        **assessment,
        "error_count": error_count,
        "warning_count": warning_count,
        "latch_check": latch_check,
        "incomplete_checks": ["latch_structure"] if latch_check["status"] != "PASS" else [],
        "static_analysis": "lint-and-quality-v1",
        "input_hashes": [sha256(Path(path).read_bytes()).hexdigest() for path in files],
    }
    if result["returncode"] != 0 or error_count:
        category = (
            "TOOL_INCOMPATIBILITY"
            if verilator_diagnostics
            and all(
                item.get("type") in VERILATOR_UNSUPPORTED_CODES
                or "unsupported" in str(item.get("message", "")).lower()
                for item in verilator_diagnostics
            )
            else "QUALITY_ERROR"
        )
        return _result(
            "QUALITY",
            "FAIL",
            category,
            result,
            tool="verilator",
            errors=diagnostics,
            metrics=metrics,
        )
    return _result(
        "QUALITY",
        "PASS",
        "OK",
        result,
        tool="verilator",
        errors=diagnostics,
        metrics=metrics,
    )


def _yosys_quote(path: str) -> str:
    return '"' + path.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _yosys_read_command(files: list[str], workspace: str | Path | None = None) -> str:
    frontend = os.environ.get("RTLFORGE_YOSYS_FRONTEND", "verilog")
    commands = {"verilog": "read_verilog -sv", "slang": "read_slang"}
    if frontend not in commands:
        raise ValueError("RTLFORGE_YOSYS_FRONTEND must be verilog or slang")
    if frontend == "slang":
        if workspace is None:
            raise ValueError("Slang requires a temporary workspace for its file list")
        # Slang receives literal Yosys argument tokens; its file-list reader handles quoting.
        response = Path(workspace) / "inputs.f"
        response.write_text("\n".join(_yosys_quote(path) for path in files) + "\n",
                            encoding="utf-8")
        return f"read_slang -f {response.as_posix()}"
    return commands[frontend] + " " + " ".join(_yosys_quote(path) for path in files)


def benchmark(files: list[str]) -> dict[str, Any]:
    version = run_command(["yosys", "-V"], timeout_seconds=5)
    match = re.search(r"Yosys (\d+)\.(\d+)", version["stdout"])
    structured = bool(match and tuple(map(int, match.groups())) >= (0, 70))
    with _workspace() as workspace:
        script_path = Path(workspace) / "benchmark.ys"
        statistics_path = Path(workspace) / "statistics.json"
        script_path.write_text(
            _yosys_read_command(files, workspace) + "\n"
            "hierarchy -auto-top\n"
            "proc\n"
            "opt\n"
            + (f"tee -o {_yosys_quote(str(statistics_path))} stat -json\n"
               if structured else "stat\n"),
            encoding="utf-8",
        )
        result = run_command(
            ["yosys", "-s", str(script_path)],
            timeout_seconds=_timeout("benchmark", 120),
        )
        statistics = (json.loads(statistics_path.read_text(encoding="utf-8"))
                      if structured and result["returncode"] == 0 else None)

    if result["timed_out"] or result["system_error"] or result["returncode"] != 0:
        return _classify_command_failure(
            "BENCHMARK", result, "yosys", "SYNTHESIS_ERROR"
        )

    if statistics is not None:
        design = statistics["design"]
        metrics = {name: design[key] for name, key in (
            ("wire_count", "num_wires"), ("wire_bits", "num_wire_bits"),
            ("cell_count", "num_cells"),
        )}
        metrics["metric_scope"] = "design"
    else:
        metrics = {
            name: int(match.group(1)) if (match := pattern.search(result["stdout"])) else None
            for name, pattern in YOSYS_METRICS.items()
        }
        metrics["metric_scope"] = "first_reported_module"
    metrics["scope"] = "structural_only_no_sta"
    metrics["frontend"] = os.environ.get("RTLFORGE_YOSYS_FRONTEND", "verilog")
    metrics["tool_version"] = version["stdout"].strip()
    return _result(
        "BENCHMARK", "PASS", "OK", result, tool="yosys", metrics=metrics
    )


def dispatch(mode: str, files: list[str]) -> dict[str, Any]:
    validated_files, validation_error = validate_input_files(files)
    if validation_error:
        return validation_error

    actions = {
        "compile": compile_verilog,
        "interface": elaborate_interface,
        "lint": lint_verilog,
        "simulate": simulate,
        "eval_quality": eval_quality,
        "benchmark": benchmark,
    }
    action = actions.get(mode)
    if action is None:
        return _result(
            "INPUT", "FAIL", "UNKNOWN_ACTION", {"stderr": f"Unknown action: {mode}"}
        )
    return action(validated_files)


def main() -> None:
    if len(sys.argv) < 3:
        result = _result(
            "INPUT",
            "FAIL",
            "INVALID_ARGUMENT",
            {
                "stderr": (
                    "Usage: tool_wrapper.py "
                    "[compile|interface|lint|simulate|eval_quality|benchmark] file.v"
                )
            },
        )
    else:
        result = dispatch(sys.argv[1], sys.argv[2:])
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
