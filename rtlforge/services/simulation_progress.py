"""Read-only vvp snapshots: fixed commands, control signals only, no oracle payloads."""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import threading
import time
from pathlib import Path


class Capture:
    def __init__(self, pipe):
        self.data = bytearray()
        self.condition = threading.Condition()
        self.thread = threading.Thread(target=self.read, args=(pipe,), daemon=True)
        self.thread.start()

    def read(self, pipe):
        while chunk := os.read(pipe.fileno(), 4096):
            with self.condition:
                self.data.extend(chunk)
                self.condition.notify_all()

    def text(self):
        with self.condition:
            return self.data.decode("utf-8", errors="replace")

    def until(self, marker, offset, timeout=1.0):
        deadline = time.monotonic() + timeout
        with self.condition:
            while marker.encode() not in self.data[offset:]:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self.condition.wait(remaining)
            return self.data[offset:].decode("utf-8", errors="replace")


class VVPProbe:
    def __init__(self, process, stdout, testbench: str, expected_module: str | None):
        self.process, self.stdout = process, stdout
        self.sequence = 0
        self.frame_counter = (tb_module(testbench) + ".count" if re.search(
            r"RS_(?:BM|RIBM)_FULL_PASS cases=%0d", testbench,
        ) else None)

    def command(self, commands, *, resume=False):
        self.sequence += 1
        marker = f"__RTLFORGE_PROBE_END_{self.sequence}__"
        offset = len(self.stdout.data)
        text = "\n".join([*commands, f'$display "{marker}"', *(["cont"] if resume else [])]) + "\n"
        try:
            self.process.stdin.write(text.encode())
            self.process.stdin.flush()
        except (BrokenPipeError, OSError):
            return None
        return self.stdout.until(marker, offset)

    def sample(self, *, interrupt=True, resume=True):
        if interrupt:
            try:
                self.process.send_signal(signal.SIGINT)
            except ProcessLookupError:
                return {"probe_status": "PROCESS_ENDED",
                        "simulation_time_ticks": None, "controls": {}}
        result = self.command(["$rtlforge_progress"], resume=resume)
        if result is None:
            return {"probe_status": "UNRESPONSIVE", "simulation_time_ticks": None, "controls": {}}
        matches = re.findall(r"(?m)^__RTLFORGE_SNAPSHOT__ (\{.*\})\r?$", result)
        if not matches:
            return {"probe_status": "UNAVAILABLE", "simulation_time_ticks": None, "controls": {}}
        sample = json.loads(matches[-1])
        sample["controls"] = {k: int(v) if re.fullmatch(r"-?\d+", v) else v
                              for k, v in sample["controls"].items()}
        sample.update(probe_status="OK",
                      frames_completed=sample["controls"].get(self.frame_counter))
        return sample


def tb_module(testbench):
    names = re.findall(r"\bmodule\s+([A-Za-z_]\w*)", testbench)
    return next((n for n in names if n in {"tb", "testbench", "tb_top"}), names[0] if names else "")


def classify_progress(result, samples, cycle_limits):
    if result["timed_out"]:
        observed = [s for s in samples if s.get("simulation_time_ticks") is not None]
        if len(observed) >= 2:
            return ("SIMULATION_TIME_ADVANCING" if observed[-1]["simulation_time_ticks"] >
                    observed[-2]["simulation_time_ticks"] else "NO_SIMULATION_TIME_ADVANCE")
        return "PROBE_UNRESPONSIVE" if samples else "INSUFFICIENT_EVIDENCE"
    if result["returncode"] != 0:
        text = result["stdout"] + result["stderr"]
        reported = [int(v) for v in re.findall(r"\bcycles\s*[=:]?\s*(\d+)", text)]
        if reported and any(v >= bound for v in reported for bound in cycle_limits):
            return "TESTBENCH_CYCLE_LIMIT_REACHED"
        return "TESTBENCH_OR_SIMULATOR_FAILURE"
    return "COMPLETED"


def run_simulation(output: str, *, timeout_seconds: int, testbench: str,
                   expected_module: str | None = None,
                   plugin_directory: Path | None = None) -> dict:
    started = time.monotonic()
    plugin = plugin_directory or Path(__file__).parent
    environment = dict(os.environ)
    environment["RTLFORGE_SIM_TB_MODULE"] = tb_module(testbench)
    environment["RTLFORGE_SIM_DUT_MODULE"] = expected_module or ""
    process = subprocess.Popen(["vvp", "-M", str(plugin), "-m", "eda_progress", "-i", "-s", output],
                               env=environment, stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
    stdout, stderr = Capture(process.stdout), Capture(process.stderr)
    samples, overhead = [], 0.0
    probe = None
    timed_out = False
    try:
        tick = time.monotonic()
        probe = VVPProbe(process, stdout, testbench, expected_module)
        sample = probe.sample(interrupt=False)
        sample["wall_seconds"] = round(time.monotonic() - started, 3)
        samples.append(sample)
        overhead += time.monotonic() - tick
        interval = min(5.0, max(0.2, timeout_seconds / 3))
        deadline = started + timeout_seconds
        while process.poll() is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                tick = time.monotonic()
                sample = probe.sample(resume=False)
                sample["wall_seconds"] = round(time.monotonic() - started, 3)
                samples.append(sample)
                overhead += time.monotonic() - tick
                break
            try:
                process.wait(timeout=min(interval, remaining))
            except subprocess.TimeoutExpired:
                if time.monotonic() >= deadline:
                    continue
                tick = time.monotonic()
                sample = probe.sample()
                sample["wall_seconds"] = round(time.monotonic() - started, 3)
                samples.append(sample)
                overhead += time.monotonic() - tick
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=2)
        stdout.thread.join(timeout=2)
        stderr.thread.join(timeout=2)
        process.stdin.close()
    result = {"returncode": -1 if timed_out else process.returncode, "stdout": stdout.text(),
              "stderr": stderr.text(), "timed_out": timed_out, "system_error": None,
              "duration_ms": round((time.monotonic() - started) * 1000)}
    final = re.findall(r"(?m)^__RTLFORGE_SNAPSHOT__ (\{.*\})\r?$", result["stdout"])
    if final:
        snapshot = json.loads(final[-1])
        snapshot["controls"] = {k: int(v) if re.fullmatch(r"-?\d+", v) else v
                                for k, v in snapshot["controls"].items()}
        snapshot.update(probe_status="OK", wall_seconds=round(time.monotonic() - started, 3),
                        frames_completed=snapshot["controls"].get(probe.frame_counter))
        if (not samples or snapshot["controls"] != samples[-1].get("controls") or
                snapshot["simulation_time_ticks"] != samples[-1].get("simulation_time_ticks")):
            samples.append(snapshot)
    if process.returncode < 0 and not timed_out:
        result["system_error"] = "vvp terminated by signal; simulator/probe failure"
    limits = [int(v) for v in re.findall(r"\bcycles\s*<\s*(\d+)", testbench)]
    for sample in samples:
        ticks, exponent = sample.get("simulation_time_ticks"), sample.get("time_precision_exponent")
        sample["simulation_time_ns"] = (
            ticks * 10**(exponent + 9) if ticks is not None and exponent is not None else None
        )
    result["simulation_progress"] = {
        "diagnosis": classify_progress(result, samples, limits), "samples": samples[-16:],
        "wall_limit_seconds": timeout_seconds,
        "testbench_literal_cycle_limits": limits, "probe_overhead_ms": round(overhead * 1000),
        "notes": ["Read-only interactive snapshots; no RTL/TB changes or data-payload reads.",
                  "No time advance suggests a delta loop or blocking computation; not proof.",
                  "Signal sampling pauses add wall time, never simulation time."]}
    return result
