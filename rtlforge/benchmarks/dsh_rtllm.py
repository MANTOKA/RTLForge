"""Run DSH against hidden RTL benchmark tests using the existing RTLForge Docker EDA."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from time import perf_counter
from urllib.parse import urlsplit

from dotenv import dotenv_values

from rtlforge.benchmarks.console_batch import DATASETS, load_cases, select_cases, write_reports
from rtlforge.benchmarks.preflight import preflight_references
from rtlforge.benchmarks.rtllm import adapt_rtllm_reference
from rtlforge.services.candidate_evaluation import DockerEDARunner, DockerToolError
from rtlforge.services.verification import _debugger_feedback, _verification_category

RESPONSES_PROVIDER = "deepseek-responses"
DEEPSEEK_BASE_URL = "https://api.deepseek.com"


def headless_config(model):
    disabled = ("tool-web", "tool-pwsh", "tool-bash", "tool-fs", "tool-fs-search", "tool-skill",
                "tool-plugin-manager", "tool-agent-team", "tool-subagent", "tool-subagent-fork",
                "tool-workflow", "session-title-llm", "session-log-deepseek")
    # JSON is also valid YAML and preserves model IDs as strings.
    return [
        {"id": "llm-pi-ai", "config": {"providers": {RESPONSES_PROVIDER: {
            "api": "openai-responses", "baseURL": DEEPSEEK_BASE_URL,
            "apiKeyEnv": "DEEPSEEK_API_KEY", "models": [{"id": model}],
        }}}},
        {"id": "agent-default-model", "config": {"provider": RESPONSES_PROVIDER, "model": model}},
        *({"id": plugin, "disabled": True} for plugin in disabled),
    ]


def session_calls(home, session, model):
    if not session:
        return None
    import zstandard

    # DSH encodes the absolute workspace in its session path; use extended paths on Windows.
    sessions = home / "sessions"
    if os.name == "nt":
        sessions = Path("\\\\?\\" + str(sessions))
    logs = sorted(sessions.glob(f"*/{session}/session.v*.jsonl*"))
    if not logs:
        return None
    log = logs[-1]
    with log.open("rb") as stream:
        if log.suffix == ".zstd":
            with zstandard.ZstdDecompressor().stream_reader(stream) as reader:
                data = reader.read()
        else:
            data = stream.read()
    calls = []
    step_time = None
    for line in data.splitlines():
        event = json.loads(line)
        detail = event.get("data", {})
        kind = event["type"]
        if kind == "request/context":
            model = detail.get("model", model)
        elif kind in {"step/start", "llm/retry-started"}:
            step_time = event.get("time")
        elif kind in {"assistant/message", "assistant/attempt"}:
            usage = detail.get("usage") or {}
            cached = usage.get("cacheReadTokens")
            inputs = usage.get("inputTokens")
            outputs = usage.get("outputTokens")
            if inputs is not None:
                inputs += (cached or 0) + (usage.get("cacheWriteTokens") or 0)
            ended = event.get("time")
            if isinstance(ended, str) and isinstance(step_time, str):
                latency = round(1000 * (datetime.fromisoformat(ended) -
                                        datetime.fromisoformat(step_time)).total_seconds())
            elif isinstance(ended, (int, float)) and isinstance(step_time, (int, float)):
                latency = round(ended - step_time)
            else:
                latency = 0
            calls.append({"role": "dsh", "model": model, "latency_ms": max(latency, 0),
                          "status": "SUCCESS" if kind == "assistant/message" else "ERROR",
                          "input_tokens": inputs, "output_tokens": outputs,
                          "cached_input_tokens": cached,
                          "usage_status": ("REPORTED" if inputs is not None and outputs is not None
                                           else "PARTIAL" if usage else "NOT_REPORTED")})
    return calls or None


def dsh_turn(dsh, directory, patch, env, prompt, session, timeout):
    command = [str(dsh), "--profile", "headless", "--patch", str(patch),
               "--permission-mode", "read-only", "--approval-policy", "never", "--json"]
    if session:
        command += ["--session-id", session]
    result = subprocess.run(command + ["-"], input=prompt.encode("utf-8"),
                            capture_output=True, cwd=directory, env=env, timeout=timeout)
    (directory / "dsh.jsonl").write_bytes(result.stdout)
    (directory / "dsh.stderr.log").write_bytes(result.stderr)
    events = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    opening = next((item for item in events if item["type"] == "session"), {})
    final = next((item for item in reversed(events) if item["type"] == "final"), {})
    if result.returncode or (final.get("reason") or {}).get("kind") != "completed":
        error = next((item for item in events if item["type"] == "error"), {})
        return None, opening.get("sessionId"), str(error.get("code") or
                    (final.get("reason") or {}).get("code") or "DSH_RUN_ERROR")
    answer = final.get("text") or final.get("answer") or ""
    blocks = re.findall(r"```(?:verilog|systemverilog|sv|v)?[^\S\r\n]*\r?\n(.*?)```",
                        answer, re.I | re.S)
    rtl = blocks[0].strip() if len(blocks) == 1 else answer.strip() if not blocks else ""
    return (rtl if re.search(r"\bmodule\s+", rtl) else None), opening.get("sessionId"), None


def evaluate(runner, case, rtl, directory, *, human_v2=False):
    raw = {}
    result = {"rtl_path": str(rtl), "rtl_sha256": sha256(rtl.read_bytes()).hexdigest(),
              "static": "NOT_RUN", "compile": "NOT_RUN", "functional": "NOT_RUN",
              "synthesis": "NOT_RUN", "synthesis_acceptance": "NOT_RUN"}
    category = "OK"
    for action, field in (("lint", "static"), ("compile", "compile"), ("simulate", "functional")):
        inputs = [case.testbench_path, rtl] if action == "simulate" else [rtl]
        if action == "simulate" and human_v2:
            inputs.insert(1, case.reference_path)
        tool = runner.run_files(action, inputs)
        raw[action] = tool
        result[field] = tool.get("status", "FAIL")
        category = (_verification_category(tool, rtl, runner.simulation_module)
                    if action == "simulate" else tool.get("category", "UNKNOWN"))
        if result[field] != "PASS":
            break
    (directory / "eda.json").write_text(json.dumps(raw, ensure_ascii=False, indent=2),
                                        encoding="utf-8")
    result["failure_category"] = category
    feedback = _debugger_feedback(tool, category)
    feedback["errors"] = [item for item in feedback["errors"] if item["file"] == rtl.name]
    return result, feedback


def run_case(case, row, case_root, args, patch, env):
    human_v2 = args.dataset == "human-v2"
    module_name = "TopModule" if human_v2 else case.module_name
    case_root.mkdir(parents=True)
    row["result_file"] = str(case_root / "result.json")
    runner = DockerEDARunner(case_root / "eda", image=args.image, timeout_seconds=args.eda_timeout,
                             simulation_timeout_seconds=args.simulation_timeout,
                             readonly_roots=(case.prompt_path.parent,), simulation_module=None)
    reference = preflight_references(
        [case], runner, case_root / "preflight.json", artifact_root=runner.runs_root / "references",
        reference_adapter=None if human_v2 else adapt_rtllm_reference,
        include_original_reference=human_v2, dataset_name=args.dataset,
    )["results"][0]
    row["reference_preflight"] = reference
    if reference["status"] != "PASS":
        row.update(status="ERROR" if reference["category"] == "SYSTEM_ERROR" else "SKIPPED_REFERENCE",
                   failure_category=reference["category"])
        return
    print("----generating", end="", flush=True)
    runner = replace(runner, simulation_module=module_name)
    prompt = ("Implement the hardware specification below as synthesizable Verilog/SystemVerilog. "
              f"Use exactly the required top module {module_name}. Return only one fenced "
              "verilog block with the complete implementation. The external grader runs lint, "
              "compile and a hidden golden simulation; assume no additional user input.\n\n"
              + case.read_agent_spec())
    session = None
    workspace = case_root / "agent"
    workspace.mkdir()
    row["candidates"] = []
    for number in range(1, args.attempts + 1):
        attempt = case_root / "eda" / f"cand_{number:02d}"
        attempt.mkdir(parents=True)
        print("----dsh" if number == 1 else "----debug----dsh", end="", flush=True)
        rtl, session, error = dsh_turn(args.dsh, workspace, patch, env, prompt, session, args.timeout)
        for filename in ("dsh.jsonl", "dsh.stderr.log"):
            (workspace / filename).replace(attempt / filename)
        row["session_id"] = session
        row["dsh_turns"] = number
        try:
            calls = session_calls(Path(env["DSH_HOME"]), session, args.model)
        except (OSError, ValueError, ImportError):
            calls = None
        if calls is not None:
            row["model_calls"] = calls
        if error:
            row.update(status="ERROR", failure_category=error)
            return
        if rtl is None:
            row.update(status="FAIL", failure_category="NO_RTL_DELIVERED")
            prompt = "No usable module was submitted. Return exactly one complete fenced verilog block."
            continue
        path = attempt / "candidate.sv"
        path.write_text(rtl + "\n", encoding="utf-8")
        print("----eda", end="", flush=True)
        candidate, feedback = evaluate(runner, case, path, attempt, human_v2=human_v2)
        candidate["candidate_id"] = attempt.name
        row["candidates"].append(candidate)
        row["selected_candidate_id"] = attempt.name
        if all(candidate[key] == "PASS" for key in ("static", "compile", "functional")):
            row.update(status="PASS", failure_category=None)
            return
        row.update(status="ERROR" if candidate["failure_category"] == "SYSTEM_ERROR" else "FAIL",
                   failure_category=candidate["failure_category"])
        if row["status"] == "ERROR":
            return
        prompt = ("The external grader rejected your previous RTL. Keep the same interface and "
                  "requirements. Repair it and return exactly one complete fenced verilog block. "
                  "Diagnostics: " + json.dumps(feedback, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsh", required=True, type=Path)
    parser.add_argument("--dataset", choices=DATASETS, default="rtllm-2.1")
    parser.add_argument("--env-file", default=".env.ds", type=Path)
    parser.add_argument("--model", default="deepseek-flash")
    parser.add_argument("--image", default="rtlforge-sandbox:latest")
    parser.add_argument("--eda-timeout", type=int, default=120)
    parser.add_argument("--simulation-timeout", type=int, default=60)
    parser.add_argument("--timeout", type=int, help="Optional DSH timeout per turn in seconds")
    parser.add_argument("--attempts", type=int, choices=range(1, 5), default=4)
    parser.add_argument("--cases", default="all")
    args = parser.parse_args()
    args.dsh = args.dsh.resolve(strict=True)
    if args.timeout is not None and args.timeout <= 0:
        parser.error("--timeout must be positive")
    if not re.fullmatch(r"[\w.-]+", args.model):
        parser.error("invalid model ID")
    profile = dotenv_values(args.env_file.resolve(strict=True))
    key = os.environ.get("DEEPSEEK_API_KEY")
    if not key and urlsplit(profile.get("OPENAI_BASE_URL") or "").hostname == "api.deepseek.com":
        key = profile.get("OPENAI_API_KEY")
    if not key:
        parser.error("DeepSeek API credential unavailable")
    cases = load_cases(args.dataset, Path("data/benchmarks") / DATASETS[args.dataset])
    numbers = select_cases(args.cases, cases, set())
    root = (Path("runs", args.dataset, "ds", "batch").resolve() /
            (datetime.now().strftime("%Y%m%d_%H%M%S_%f") + "_dsh_" + args.dataset))
    root.mkdir(parents=True)
    env = {**os.environ, "DSH_HOME": str(root / "dsh-home"), "DEEPSEEK_API_KEY": key,
           "DSH_TELEMETRY_DISABLED": "1"}
    patch = root / "headless.yml"
    patch.write_text(json.dumps(headless_config(args.model), indent=2) + "\n", encoding="utf-8")
    report = {"schema_version": 2, "dataset": args.dataset, "orchestrator": "deepseek-harness",
              "status": "RUNNING", "evaluation_mode": "A", "wait_policy": "unattended",
              "created_at": datetime.now(timezone.utc).isoformat(),
              "protocol": "oracle_assisted_closed_loop",
              "configuration": {"docker_image": args.image, "model": args.model,
                                "provider": RESPONSES_PROVIDER, "base_url": DEEPSEEK_BASE_URL,
                                "api_style": "responses", "max_submissions": args.attempts,
                                "model_turn_timeout_seconds": args.timeout,
                                "eda_timeout_seconds": args.eda_timeout,
                                "simulation_timeout_seconds": args.simulation_timeout,
                                "static_policy": "docker_lint_then_compile",
                                "dsh": str(args.dsh)}, "results": []}
    for number in numbers:
        case = cases[number - 1]
        report["results"].append(
            {"number": number, "problem_id": case.problem_id, "status": "NOT_RUN",
             "evaluation_mode": "A", "inputs": {
                 name: {"path": str(path.resolve()), "sha256": sha256(path.read_bytes()).hexdigest()}
                 for name, path in (("prompt", case.prompt_path), ("testbench", case.testbench_path),
                                    ("reference", case.reference_path))}})
    print(root, flush=True)
    started = perf_counter()
    write_reports(root, report, started)
    try:
        for row in report["results"]:
            case = cases[row["number"] - 1]
            row["status"] = "RUNNING"
            timestamp = perf_counter()
            print(f"[{row['number']:03d}] {case.problem_id}----preflight", end="", flush=True)
            try:
                run_case(case, row, root / "cases" / f"{row['number']:03d}_{case.problem_id}",
                         args, patch, env)
            except KeyboardInterrupt:
                row["status"] = "INTERRUPTED"
                raise
            except (ValueError, OSError, DockerToolError, subprocess.TimeoutExpired) as error:
                row.update(status="ERROR", failure_category=type(error).__name__)
            finally:
                row["wall_seconds"] = round(perf_counter() - timestamp, 6)
                if not row.get("dsh_turns") and row["status"] == "SKIPPED_REFERENCE":
                    row["model_calls"] = []
                write_reports(root, report, started, case_row=row)
                print(f" => {row['status']} {row.get('failure_category') or ''}", flush=True)
            if row.get("dsh_turns") == 1 and (
                row.get("failure_category") in {"MISSING_CREDENTIAL", "INVALID_CREDENTIAL"}
                or row.get("failure_category") == "DSH_RUN_ERROR" and not row.get("session_id")
            ):
                raise RuntimeError("DSH startup failed; inspect the per-case event and error logs")
        report["status"] = "FINISHED"
    except KeyboardInterrupt:
        report["status"] = "INTERRUPTED"
        raise
    except Exception:
        report["status"] = "ERROR"
        raise
    finally:
        write_reports(root, report, started)


if __name__ == "__main__":
    main()
