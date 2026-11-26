from __future__ import annotations

import json
from types import SimpleNamespace

from rtlforge import console
from rtlforge.configuration import role_settings
from rtlforge.providers import OpenAIResponsesProvider


def setup_profile(tmp_path, monkeypatch):
    monkeypatch.setattr(console, "ROOT", tmp_path)
    monkeypatch.setattr(console, "SETTINGS_PATH", tmp_path / "settings.json")
    profile = tmp_path / ".env.test"
    profile.write_text(
        "OPENAI_API_KEY=test\nRTLFORGE_MODEL=scripted\n"
        "RTLFORGE_MAX_OUTPUT_TOKENS=32768\n"
        "RTLFORGE_GENERATOR_MAX_OUTPUT_TOKENS=49152\n",
        encoding="utf-8",
    )
    return profile


def edit_limit(settings, value, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda prompt: value if "单次输出上限" in prompt else "")
    console.edit_settings(settings)
    return console.load_settings()


def test_menu_limit_survives_reload_confirm_and_reaches_every_actual_request(
    tmp_path, monkeypatch, capsys,
):
    profile = setup_profile(tmp_path, monkeypatch)
    before = profile.read_bytes()
    settings = edit_limit(console.Settings(env_file=str(profile)), "65536", monkeypatch)
    monkeypatch.setattr("builtins.input", lambda _: "y")
    assert console.confirm(settings, None)
    assert console.confirm(settings, None)
    assert settings.max_output_tokens == 65536
    resolved, environment = console.resolve_configuration(settings)
    models = role_settings(environment, output_limit=resolved.max_output_tokens)
    requests = []

    def create(**kwargs):
        requests.append(kwargs)
        return SimpleNamespace(output_text="{}", status="completed")

    for model in models.values():
        client = SimpleNamespace(responses=SimpleNamespace(create=create))
        OpenAIResponsesProvider(model, client=client).generate_structured(
            instructions="test", input_text="test", schema_name="test", schema={"type": "object"},
        )
    assert [r["max_output_tokens"] for r in requests] == [65536] * 4
    assert profile.read_bytes() == before
    saved = json.loads(console.SETTINGS_PATH.read_text(encoding="utf-8"))
    assert saved["output_limit_override"] == 65536
    assert "窗口覆盖（所有角色）" in capsys.readouterr().out


def test_env_restores_role_limits_without_turning_confirmed_values_into_overrides(
    tmp_path, monkeypatch,
):
    monkeypatch.delenv("RTLFORGE_MAX_OUTPUT_TOKENS", raising=False)
    profile = setup_profile(tmp_path, monkeypatch)
    before = profile.read_bytes()
    settings = edit_limit(console.Settings(env_file=str(profile)), "65536", monkeypatch)
    settings = edit_limit(settings, "env", monkeypatch)
    monkeypatch.setattr("builtins.input", lambda _: "y")
    assert console.confirm(settings, None)
    assert settings.max_output_tokens == 32768
    profile.write_text(profile.read_text(encoding="utf-8").replace("32768", "16384"),
                       encoding="utf-8")
    assert console.confirm(settings, None)
    resolved, environment = console.resolve_configuration(settings)
    models = role_settings(environment, output_limit=resolved.max_output_tokens)
    assert models["planner"].max_output_tokens == 16384
    assert models["generator"].max_output_tokens == 49152
    assert settings.output_limit_override is None
    assert profile.read_bytes() == before.replace(b"32768", b"16384")
    profile.write_text(profile.read_text(encoding="utf-8").replace(
        "RTLFORGE_MAX_OUTPUT_TOKENS=16384\n", "",
    ), encoding="utf-8")
    assert console.confirm(settings, None)
    resolved, environment = console.resolve_configuration(settings)
    models = role_settings(environment, output_limit=resolved.max_output_tokens)
    assert models["planner"].max_output_tokens == 32768
    assert models["generator"].max_output_tokens == 49152
