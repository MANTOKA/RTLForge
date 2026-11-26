from __future__ import annotations

import json
from dataclasses import replace

import pytest
from dotenv import dotenv_values

from rtlforge import console, providers, services
from rtlforge.configuration import (
    MODEL_KEYS,
    ROLES,
    RUNTIME,
    effective_settings,
    public_model_settings,
    read_environment,
    role_settings,
)
from rtlforge.providers import OpenAIResponsesProvider
from rtlforge.providers.base import OutputLimitError
from rtlforge.providers.interactive import InteractiveProvider
from rtlforge.testing import ScriptedProvider, counter_candidate_payload, counter_plan_payload
from tests.integration.test_langgraph_workflow import PassingRunner
from tests.unit.test_ross_knowledge import action, catalog_fixture


def test_profile_wins_over_process_and_blank_inherits(tmp_path, monkeypatch):
    monkeypatch.setenv("RTLFORGE_MODEL", "process-model")
    monkeypatch.setenv("RTLFORGE_TEMPERATURE", "0.2")
    profile = tmp_path / ".env"
    profile.write_text("RTLFORGE_MODEL=profile-model\nRTLFORGE_TEMPERATURE=\n", encoding="utf-8")
    values = read_environment(profile)
    assert values["RTLFORGE_MODEL"] == "profile-model"
    assert values["RTLFORGE_TEMPERATURE"] == "0.2"


def test_runtime_env_overrides_saved_and_preserves_unspecified():
    saved = console.Settings(candidates=1, max_repairs=0, docker_image="saved",
                             synthesis={"part": "saved", "clock_port": "clk"})
    result = effective_settings(saved, {
        "RTLFORGE_CANDIDATES": "3", "RTLFORGE_MAX_REPAIRS": "2",
        "RTLFORGE_MEMORY_MODE": "read_only", "RTLFORGE_MEMORY_PATH": "custom_memory",
        "RTLFORGE_DOCKER_BIN": "custom/docker", "RTLFORGE_EDA_TIMEOUT_SECONDS": "240",
        "RTLFORGE_VIVADO_TIMEOUT_SECONDS": "2000", "RTLFORGE_SYNTHESIS_ENABLED": "true",
        "RTLFORGE_SYNTHESIS_PART": "xc7a12ticsg325-1L",
        "RTLFORGE_SYNTHESIS_CLOCK_PERIOD_NS": "10", "RTLFORGE_SYNTHESIS_MAX_LUT": "0",
        "RTLFORGE_SYNTHESIS_TIMING_SCOPE": "io",
        "RTLFORGE_ROSS_ENABLED": "1", "RTLFORGE_ROSS_CALLS_PER_ROLE": "3",
        "RTLFORGE_ROSS_CALLS_PER_TASK": "5", "RTLFORGE_AMD_DOC_TOP_K": "2",
        "RTLFORGE_AMD_DOC_ALPHA": "0.4", "RTLFORGE_AMD_DOC_TIMEOUT_SECONDS": "30",
    })
    assert result.candidates == 3 and result.max_repairs == 2
    assert result.memory_path == "custom_memory" and result.memory_mode == "read_only"
    assert result.docker_image == "saved" and result.docker_bin == "custom/docker"
    assert result.eda_timeout_seconds == 240 and result.vivado_timeout_seconds == 2000
    assert result.synthesis["clock_port"] == "clk"
    assert result.synthesis["clock_period_ns"] == 10
    assert result.synthesis["timing_scope"] == "io"
    assert result.synthesis["resource_limits"] == {"lut": 0}
    assert result.ross_enabled and result.ross_calls_per_role == 3
    assert result.ross_calls_per_task == 5 and result.amd_doc_top_k == 2
    assert result.amd_doc_alpha == 0.4 and result.amd_doc_timeout_seconds == 30
    assert saved.candidates == 1 and "resource_limits" not in saved.synthesis
    assert effective_settings(result, {"RTLFORGE_SYNTHESIS_ENABLED": "false"}).synthesis is None


@pytest.mark.parametrize("name,value", [
    ("MAX_REPAIRS", "4"), ("CANDIDATES", "0"), ("MEMORY_MODE", "invalid"),
    ("EDA_TIMEOUT_SECONDS", "0"), ("ROSS_ENABLED", "sometimes"),
    ("ROSS_CALLS_PER_ROLE", "9"), ("AMD_DOC_TOP_K", "11"), ("AMD_DOC_ALPHA", "nan"),
    ("SYNTHESIS_ENABLED", "maybe"), ("SYNTHESIS_CLOCK_PERIOD_NS", "-10"),
])
def test_invalid_runtime_fails_before_any_tool_call(name, value):
    with pytest.raises(ValueError, match="RTLFORGE_"):
        effective_settings(console.Settings(), {"RTLFORGE_" + name: value})


def test_role_overrides_inherit_global_and_keep_secrets_private():
    models = role_settings({
        "OPENAI_API_KEY": "global-private", "RTLFORGE_MODEL": "same-model",
        "OPENAI_BASE_URL": "https://user:password@example.test/v1?token=private-query",
        "RTLFORGE_TEMPERATURE": "0.1", "RTLFORGE_RESPONSES_STREAM": "false",
        "RTLFORGE_GENERATOR_MODEL": "generator-model", "RTLFORGE_GENERATOR_TEMPERATURE": "0.4",
        "RTLFORGE_GENERATOR_MAX_OUTPUT_TOKENS": "65536",
        "RTLFORGE_DEBUGGER_API_KEY": "debug-private", "RTLFORGE_DEBUGGER_TOP_P": "0.8",
        "RTLFORGE_PLANNER_MODEL": "", "RTLFORGE_TESTBENCH_TEMPERATURE": "0",
    })
    assert models["planner"].model == "same-model"
    assert models["generator"].model == "generator-model"
    assert models["generator"].temperature == 0.4
    assert models["generator"].max_output_tokens == 65536
    assert models["debugger"].api_key == "debug-private" and models["debugger"].top_p == 0.8
    assert models["testbench"].temperature == 0
    public = json.dumps({r: public_model_settings(s) for r, s in models.items()})
    for secret in ("global-private", "debug-private", "password", "private-query"):
        assert secret not in public
    assert "example.test" in public


def test_each_role_sampling_and_stream_reach_its_actual_request():
    from types import SimpleNamespace

    models = role_settings({"OPENAI_API_KEY": "private", "RTLFORGE_MODEL": "model",
                           "RTLFORGE_GENERATOR_TEMPERATURE": "0.5",
                           "RTLFORGE_DEBUGGER_RESPONSES_STREAM": "true"})
    requests = []

    def create(**kwargs):
        requests.append(kwargs)
        response = SimpleNamespace(output_text="{}", status="completed")
        return (iter([SimpleNamespace(type="response.completed", response=response)])
                if kwargs.get("stream") else response)

    for role, settings in models.items():
        client = SimpleNamespace(responses=SimpleNamespace(create=create))
        OpenAIResponsesProvider(settings, client=client).generate_structured(
            instructions=role, input_text="x", schema_name="test", schema={"type": "object"},
        )
    assert [r["temperature"] for r in requests] == [0.1, 0.5, 0.1, 0.1]
    assert [r.get("stream", False) for r in requests] == [False, False, False, True]


def test_role_truncation_is_isolated_and_evidence_paths_do_not_collide(tmp_path, monkeypatch):
    models = role_settings({"OPENAI_API_KEY": "private", "RTLFORGE_MODEL": "model"})

    class TruncatesOnce:
        def __init__(self, settings):
            self.settings, self.calls = settings, 0

        def generate_structured(self, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise OutputLimitError(self.settings.max_output_tokens, "partial")
            return {}

    monkeypatch.setattr("builtins.input", lambda _: "65536")
    for role in ("planner", "generator"):
        provider = InteractiveProvider(TruncatesOnce(models[role]), tmp_path, role=role)
        provider.generate_structured(schema_name="rtl_knowledge_action", instructions="x",
                                     input_text="x", schema={})
        assert provider.settings.max_output_tokens == 65536
        assert provider.calls[-1]["role"] == role
        assert (tmp_path / "output_limit" / role / "attempt_001/decision.json").is_file()
    assert models["debugger"].max_output_tokens == 32768


def test_console_effective_env_reaches_roles_memory_eda_and_ross(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(console, "ROOT", tmp_path)
    catalog = catalog_fixture(tmp_path)
    profile = tmp_path / ".env.test"
    profile.write_text(
        "OPENAI_API_KEY=DO_NOT_LOG_SECRET\nRTLFORGE_MODEL=shared\n"
        "RTLFORGE_PLANNER_MODEL=plan-model\nRTLFORGE_GENERATOR_MODEL=rtl-model\n"
        "RTLFORGE_GENERATOR_TEMPERATURE=0.35\nRTLFORGE_MAX_REPAIRS=0\n"
        "RTLFORGE_CANDIDATES=1\nRTLFORGE_MEMORY_MODE=read_only\n"
        f"RTLFORGE_MEMORY_PATH={tmp_path.as_posix()}/experience\n"
        "RTLFORGE_DOCKER_IMAGE=custom-image\nRTLFORGE_DOCKER_BIN=custom-docker\n"
        "RTLFORGE_EDA_TIMEOUT_SECONDS=77\nRTLFORGE_ROSS_ENABLED=true\n"
        f"RTLFORGE_ROSS_CATALOG={catalog.database.as_posix()}\n"
        "RTLFORGE_ROSS_CALLS_PER_ROLE=2\nRTLFORGE_ROSS_CALLS_PER_TASK=4\n"
        "RTLFORGE_AMD_DOC_SEARCH_ENABLED=true\nRTLFORGE_AMD_DOC_TIMEOUT_SECONDS=25\n"
        "RTLFORGE_AMD_DOC_TOP_K=2\nRTLFORGE_AMD_DOC_ALPHA=0.3\n",
        encoding="utf-8",
    )
    payloads = [[action(), counter_plan_payload()],
                [action(), {"candidates": counter_candidate_payload()["candidates"][:1]}], [], []]
    constructed = []

    def factory(settings):
        provider = ScriptedProvider(*payloads[len(constructed)])
        provider.settings = settings
        constructed.append(provider)
        return provider

    monkeypatch.setattr(providers, "OpenAIResponsesProvider", factory)
    runner_arguments = []
    monkeypatch.setattr(services, "DockerEDARunner", lambda *a, **kw: (
        runner_arguments.append(kw) or PassingRunner()
    ))
    import rtlforge.knowledge as knowledge

    doc_options = []
    real_client = knowledge.AMDDocSearch
    monkeypatch.setattr(knowledge, "AMDDocSearch", lambda **kw: (
        doc_options.append(kw) or real_client(**kw)
    ))
    golden = tmp_path / "golden.sv"
    golden.write_text("SECRET_GOLDEN", encoding="utf-8")
    settings = console.Settings(env_file=str(profile), memory_mode="off", candidates=3)
    monkeypatch.setattr("builtins.input", lambda _: "y")
    assert console.confirm(settings, golden)
    assert settings.candidates == 1
    console.run_requirement("Create counter", settings, golden)
    source = next((tmp_path / "runs").rglob("context.json"))
    context = json.loads(source.read_text(encoding="utf-8"))
    assert context["current_stage"] == "COMPLETED"
    assert context["budget"]["max_repairs"] == 0
    assert (tmp_path / "experience").is_dir()
    assert runner_arguments[0]["timeout_seconds"] == 77
    assert runner_arguments[0]["image"] == "custom-image"
    assert runner_arguments[0]["docker_bin"] == "custom-docker"
    assert doc_options[0]["timeout_seconds"] == 25
    assert doc_options[0]["top_k"] == 2 and doc_options[0]["alpha"] == 0.3
    assert not constructed[2].requests and not constructed[3].requests
    assert constructed[1].settings.temperature == 0.35
    calls = context["metadata"]["model_calls"]
    assert [(c["role"], c["model"]) for c in calls] == [
        ("planner", "plan-model"), ("planner", "plan-model"),
        ("generator", "rtl-model"), ("generator", "rtl-model"),
    ]
    assert context["metadata"]["knowledge_decisions"][0]["role"] == "planner"
    config = next((tmp_path / "runs").rglob("run_config.json")).read_text(encoding="utf-8")
    assert json.loads(config)["roles"]["generator"]["temperature"] == 0.35
    assert "DO_NOT_LOG_SECRET" not in config + capsys.readouterr().out
    assert "SECRET_GOLDEN" not in str([p.requests for p in constructed])


def test_vivado_timeout_reaches_runner(tmp_path, monkeypatch):
    import rtlforge.services.vivado_mcp as vivado

    calls = []
    monkeypatch.setattr(vivado, "VivadoMCPRunner", lambda *a, **kw: calls.append((a, kw)))
    settings = replace(console.Settings(), vivado_mcp_server="mcp.exe",
                       vivado_path="vivado.bat", vivado_timeout_seconds=2345)
    console.make_synthesis_runner(settings, tmp_path)
    assert calls[0][1]["timeout"] == 2345


def test_template_contains_only_implemented_variables():
    template = dotenv_values(console.ROOT / ".env.example")
    supported = set(MODEL_KEYS.values()) | {"RTLFORGE_" + key for key in RUNTIME}
    supported |= {f"RTLFORGE_{role.upper()}_{key}" for role in ROLES for key in MODEL_KEYS}
    supported |= {"RTLFORGE_AMD_DOC_TOKEN", "RTLFORGE_SYNTHESIS_ENABLED"}
    supported |= {"RTLFORGE_SYNTHESIS_" + key for key in (
        "PART", "CLOCK_PORT", "CLOCK_PERIOD_NS", "XDC_PATH", "REQUIRE_TIMING", "TIMING_SCOPE",
        "MAX_LUT", "MAX_FF", "MAX_BRAM", "MAX_DSP",
    )}
    assert set(template) <= supported
