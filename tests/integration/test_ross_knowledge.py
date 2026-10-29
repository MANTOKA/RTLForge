"""Scripted role decisions with real gateways; no paid LLM calls."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from rtlforge import console, providers
from rtlforge.knowledge import AMDDocSearch
from rtlforge.testing import ScriptedProvider, counter_candidate_payload, counter_plan_payload
from tests.integration.test_docker_wrapper import docker_image as docker_image
from tests.unit.test_ross_knowledge import action, catalog_fixture


@pytest.mark.integration
def test_console_uses_selected_skill_and_example_with_real_docker(
    tmp_path, monkeypatch, docker_image,
):
    catalog = catalog_fixture(tmp_path)
    monkeypatch.setattr(console, "ROOT", tmp_path)
    env = tmp_path / ".env.test"
    env.write_text("OPENAI_API_KEY=scripted\nRTLFORGE_MODEL=scripted\n")
    tb = tmp_path / "golden.sv"
    project_root = Path(__file__).resolve().parents[2]
    tb.write_bytes((project_root / "examples/counter/golden_tb.sv").read_bytes())
    provider = ScriptedProvider(
        action("load_skill", entry="skill:vivado-rtl-lint"), action(), counter_plan_payload(),
        action("read_example", entry="example:hls-intro-matmul"), action(),
        {"candidates": counter_candidate_payload()["candidates"][:1]},
    )
    monkeypatch.setattr(providers, "OpenAIResponsesProvider", lambda _: provider)
    console.run_requirement("Create a counter", console.Settings(
        env_file=str(env), docker_image=docker_image, candidates=1, max_repairs=0,
        memory_mode="off", ross_enabled=True, ross_catalog=str(catalog.database),
        amd_doc_search_enabled=False,
    ), tb)
    source = next((tmp_path / "runs").rglob("context.json"))
    context = json.loads(source.read_text(encoding="utf-8"))
    assert context["current_stage"] == "COMPLETED"
    assert context["metadata"]["golden_tb_pass"] is True
    calls = list((source.parent / "knowledge").glob("call_*.json"))
    assert len(calls) == 2
    assert [row["action"] for row in context["metadata"]["knowledge_calls"]] == [
        "load_skill", "read_example",
    ]
    assert "COUNTER_GOLDEN_PASS" not in str(provider.requests)
    assert "SECRET_GOLDEN" not in str(provider.requests)


@pytest.mark.integration
def test_real_streamable_http_mcp_protocol(tmp_path):
    pytest.importorskip("mcp")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    server = tmp_path / "test_docs_server.py"
    server.write_text(f'''
from mcp.server.fastmcp import FastMCP
mcp=FastMCP("test-amd-docs",host="127.0.0.1",port={port},
            streamable_http_path="/mcp/doc-search")
@mcp.tool()
def vivado_doc_search(query: str, top_k: int=5, alpha: float=0.8) -> str:
    assert query == "Vivado reset"
    assert top_k == 3
    return "UG901 version 2026.1 https://docs.amd.com/r/test/ug901"
mcp.run(transport="streamable-http")
''', encoding="utf-8")
    environment = {key: value for key, value in os.environ.items()
                   if key.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP"}}
    with (tmp_path / "server.log").open("w", encoding="utf-8") as log:
        process = subprocess.Popen([sys.executable, str(server)], env=environment,
                                   stdout=log, stderr=log)
        try:
            deadline = time.monotonic() + 15
            while True:
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                        break
                except OSError:
                    if time.monotonic() >= deadline or process.poll() is not None:
                        pytest.fail("test MCP server did not start")
                    time.sleep(0.1)
            result = AMDDocSearch(url=f"http://127.0.0.1:{port}/mcp/doc-search").search(
                "Vivado reset", top_k=3,
            )
            assert result["status"] == "OK"
            assert result["server"]["name"] == "test-amd-docs"
            assert result["source_urls"] == ["https://docs.amd.com/r/test/ug901"]
            assert "2026.1" in result["content"]
        finally:
            process.terminate()
            process.wait(timeout=10)
