"""Selected env profile overrides saved console values; secrets never enter snapshots."""
from __future__ import annotations

import math
import os
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values

from rtlforge.domain.synthesis import SynthesisConstraints
from rtlforge.providers import ProviderSettings

ROLES = ("planner", "generator", "testbench", "debugger")
MODEL_KEYS = {
    "API_KEY": "OPENAI_API_KEY", "BASE_URL": "OPENAI_BASE_URL", "MODEL": "RTLFORGE_MODEL",
    **{name: "RTLFORGE_" + name for name in (
        "API_STYLE", "REQUEST_TIMEOUT_SECONDS", "MAX_OUTPUT_TOKENS", "MAX_RETRIES",
        "TEMPERATURE", "TOP_P", "SEED", "REASONING_EFFORT", "RESPONSES_STREAM",
    )},
}


def read_environment(path: Path) -> dict[str, str]:
    if not path.is_file():
        raise ValueError(f"找不到模型配置文件：{path}")
    # Empty profile values mean inheritance, not erasure of process settings.
    values = {k: v for k, v in os.environ.items() if v.strip()}
    values.update({k: v for k, v in dotenv_values(path).items() if v and v.strip()})
    return values


def boolean(value: str) -> bool:
    if value.lower() not in {"true", "false", "1", "0"}:
        raise ValueError("expected true/false or 1/0")
    return value.lower() in {"true", "1"}


def integer(low: int, high: int | None = None):
    def parse(value):
        number = int(value)
        if number < low or (high is not None and number > high):
            raise ValueError("integer outside allowed range")
        return number
    return parse


def positive_float(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise ValueError("expected positive finite number")
    return number


RUNTIME = {
    "OUTPUT_DIR": ("output_dir", str),
    "CANDIDATES": ("candidates", integer(1, 3)),
    "MAX_REPAIRS": ("max_repairs", integer(0, 3)),
    "MEMORY_MODE": ("memory_mode", str), "MEMORY_PATH": ("memory_path", str),
    "DOCKER_IMAGE": ("docker_image", str), "DOCKER_BIN": ("docker_bin", str),
    "EDA_TIMEOUT_SECONDS": ("eda_timeout_seconds", integer(1)),
    "SIMULATION_TIMEOUT_SECONDS": ("simulation_timeout_seconds", integer(1)),
    "VIVADO_MCP_SERVER": ("vivado_mcp_server", str), "VIVADO_PATH": ("vivado_path", str),
    "VIVADO_TIMEOUT_SECONDS": ("vivado_timeout_seconds", integer(1)),
    "ROSS_ENABLED": ("ross_enabled", boolean), "ROSS_CATALOG": ("ross_catalog", str),
    "ROSS_CALLS_PER_ROLE": ("ross_calls_per_role", integer(1, 8)),
    "ROSS_CALLS_PER_TASK": ("ross_calls_per_task", integer(1, 32)),
    "AMD_DOC_SEARCH_ENABLED": ("amd_doc_search_enabled", boolean),
    "AMD_DOC_SEARCH_URL": ("amd_doc_search_url", str),
    "AMD_DOC_TIMEOUT_SECONDS": ("amd_doc_timeout_seconds", integer(1, 120)),
    "AMD_DOC_TOP_K": ("amd_doc_top_k", integer(1, 10)),
    "AMD_DOC_ALPHA": ("amd_doc_alpha", float),
    "MAX_OUTPUT_TOKENS": ("max_output_tokens", integer(1)),
}


def effective_settings(settings, environment: dict[str, str]):
    updates = {}
    for suffix, (field, parser) in RUNTIME.items():
        key = "RTLFORGE_" + suffix
        if environment.get(key, "").strip():
            try:
                updates[field] = parser(environment[key].strip())
            except (ValueError, TypeError):
                raise ValueError(f"{key} 配置无效，请检查模板中的类型与范围") from None
    result = replace(settings, **updates)
    if result.memory_mode not in {"off", "read_only", "read_write"}:
        raise ValueError("RTLFORGE_MEMORY_MODE 必须是 off/read_only/read_write")
    if (environment.get("RTLFORGE_SIMULATION_TIMEOUT_SECONDS", "").strip()
            and result.eda_timeout_seconds <= result.simulation_timeout_seconds):
        raise ValueError("RTLFORGE_EDA_TIMEOUT_SECONDS 需大于 RTLFORGE_SIMULATION_TIMEOUT_SECONDS，"
                         "并为编译及诊断预留时间")
    if not math.isfinite(result.amd_doc_alpha) or not 0 <= result.amd_doc_alpha <= 1:
        raise ValueError("RTLFORGE_AMD_DOC_ALPHA 必须在0..1之间")
    enabled = environment.get("RTLFORGE_SYNTHESIS_ENABLED", "").strip()
    try:
        synthesis = dict(result.synthesis or {})
        if enabled:
            result = replace(result, synthesis=synthesis if boolean(enabled) else None)
        fields = {"PART": ("part", str), "CLOCK_PORT": ("clock_port", str),
                  "CLOCK_PERIOD_NS": ("clock_period_ns", positive_float),
                  "XDC_PATH": ("xdc_path", str), "REQUIRE_TIMING": ("require_timing", boolean),
                  "TIMING_SCOPE": ("timing_scope", str)}
        for suffix, (field, parser) in fields.items():
            key = "RTLFORGE_SYNTHESIS_" + suffix
            if environment.get(key, "").strip():
                synthesis[field] = parser(environment[key].strip())
        limits = dict(synthesis.get("resource_limits", {}))
        for resource in ("lut", "ff", "bram", "dsp"):
            key = "RTLFORGE_SYNTHESIS_MAX_" + resource.upper()
            if environment.get(key, "").strip():
                limits[resource] = integer(0)(environment[key].strip())
        synthesis["resource_limits"] = limits
        if result.synthesis is not None:
            result = replace(result, synthesis=SynthesisConstraints.from_dict(synthesis).to_dict())
    except (ValueError, TypeError):
        raise ValueError("RTLFORGE_SYNTHESIS_* 配置无效，请检查器件、时钟和资源限制") from None
    return result


def role_settings(environment: dict[str, str], *, output_limit=None) -> dict[str, ProviderSettings]:
    base = {k: v for k, v in environment.items() if v.strip()}
    if output_limit is not None and "RTLFORGE_MAX_OUTPUT_TOKENS" not in base:
        base["RTLFORGE_MAX_OUTPUT_TOKENS"] = str(output_limit)
    result = {}
    for role in ROLES:
        values = dict(base)
        for suffix, target in MODEL_KEYS.items():
            override = base.get(f"RTLFORGE_{role.upper()}_{suffix}", "").strip()
            if override:
                values[target] = override
        try:
            result[role] = ProviderSettings.from_env(values)
        except ValueError as error:
            raise ValueError(f"{role} 模型配置无效：{error}") from None
    return result


def public_model_settings(settings: ProviderSettings) -> dict:
    return {"model": settings.model, "endpoint_host": urlsplit(settings.base_url or "").hostname,
            "api_style": settings.resolved_api_style, "temperature": settings.temperature,
            "top_p": settings.top_p, "seed": settings.seed,
            "reasoning_effort": settings.reasoning_effort,
            "max_output_tokens": settings.max_output_tokens,
            "timeout_seconds": settings.timeout_seconds, "max_retries": settings.max_retries,
            "responses_stream": settings.responses_stream}
