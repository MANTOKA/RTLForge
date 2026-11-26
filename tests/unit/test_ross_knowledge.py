from __future__ import annotations

import json
from pathlib import Path

import pytest

from rtlforge.agents import ArtifactRepository, RealDebugger, RealGenerator, RealPlanner
from rtlforge.domain import RTLTaskContext
from rtlforge.knowledge import AMDDocSearch, KnowledgeService, RossCatalog, build_catalog
from rtlforge.memory import SQLiteMemoryStore
from rtlforge.testing import ScriptedProvider, counter_candidate_payload, counter_plan_payload
from tests.unit.test_real_debugger import _context


def action(name="none", *, query="", entry="", resource="", line=1):
    return {"action": name, "query": query, "entry_id": entry, "resource": resource,
            "start_line": line}


def catalog_fixture(tmp_path: Path):
    root = tmp_path / "upstream"
    for name in ["vivado-rtl-lint", "hls-optimize", "vitis-embedded", "hw-ila", "vai-custom-op"]:
        skill = root / "skills" / name
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Vivado lint FPGA guide\nlicense: MIT\n"
            "allowed-tools: Bash Write\nmetadata:\n  version: '1.0'\n---\n"
            "Consult documentation then use allowed tools. Never weaken a test.\n",
            encoding="utf-8",
        )
        (skill / "reference.md").write_text("Use the exact reset contract.\n", encoding="utf-8")
    for name in ["rtl-lint/multi-violation", "hls-intro-matmul"]:
        directory = root / "examples" / name
        directory.mkdir(parents=True)
        (directory / "README.md").write_text("# FPGA design reference\n", encoding="utf-8")
    (root / "private_golden.sv").write_text("SECRET_GOLDEN", encoding="utf-8")
    (root / "examples/README.md").write_text("# Example catalog\n", encoding="utf-8")
    path = tmp_path / "catalog.sqlite"
    build_catalog(root, path)
    return RossCatalog(path)


def test_catalog_all_domains_and_unverified_examples(tmp_path):
    catalog = catalog_fixture(tmp_path)
    assert {row["domain"] for row in catalog.summary() if row["kind"] == "skill"} == {
        "vivado", "hls", "vitis-embedded", "hardware-debug", "vitis-ai",
    }
    entries = catalog.search("example")
    assert len(entries) == 3
    assert not any(row["verified_in_rtlforge"] for row in entries)
    negative = catalog.entry("example:rtl-lint/multi-violation")
    assert negative["classification"] == "diagnostic_negative_example"
    assert catalog.entry("example:.")["classification"] == "catalog_index"
    assert "SKILL.md" in catalog.read("skill:vivado-rtl-lint")["resource"]


def test_pinned_resource_read_blocks_private_paths_and_modified_content(tmp_path):
    catalog = catalog_fixture(tmp_path)
    identity = "skill:vivado-rtl-lint"
    with pytest.raises(PermissionError):
        catalog.read(identity, "../../private_golden.sv")
    with pytest.raises(PermissionError):
        catalog.read(identity, "unindexed.md")
    first = catalog.read(identity, max_characters=30)
    assert first["next_line"]
    assert catalog.read(identity, start_line=first["next_line"])["content"]
    (catalog.root / "skills/vivado-rtl-lint/reference.md").write_text("tampered")
    with pytest.raises(PermissionError, match="changed"):
        catalog.read(identity, "reference.md")


@pytest.mark.parametrize("query", [
    "module secret(input clk); endmodule", "private\nRTL", "D:\\private\\core.v",
    "sk-" + "a"*32, "", "a"*513,
])
def test_online_query_rejects_code_paths_and_keys_without_network(query):
    with pytest.raises(ValueError):
        AMDDocSearch().search(query)


def test_endpoint_and_token_policy():
    assert "private-token" not in repr(AMDDocSearch(token="private-token"))
    with pytest.raises(ValueError):
        AMDDocSearch(url="https://untrusted.invalid/mcp")
    assert AMDDocSearch(url="http://127.0.0.1:8080/mcp/doc-search")


class FakeDocSearch:
    url = "https://ross.amd.com/mcp/doc-search"

    def __init__(self):
        self.queries = []

    def search(self, query):
        self.queries.append(query)
        return {"status": "OK", "source": "AMD_DOC_SEARCH", "content": "UG901 reset guidance",
                "source_urls": ["https://docs.amd.com/r/2026.1/ug901"]}


def test_model_selects_skill_docs_and_example_before_generation(tmp_path):
    catalog = catalog_fixture(tmp_path)
    docs = FakeDocSearch()
    events = []
    service = KnowledgeService(catalog, doc_search=docs, evidence_root=tmp_path / "runs",
                               emit=events.append)
    provider = ScriptedProvider(
        action("search_skills", query="lint"),
        action("load_skill", entry="skill:vivado-rtl-lint"),
        action("search_docs", query="Vivado UG901 reset"), action(), counter_plan_payload(),
        action("search_examples", query="FPGA"),
        action("read_example", entry="example:hls-intro-matmul"), action(),
        {"candidates": counter_candidate_payload()["candidates"][:1]},
    )
    context = RTLTaskContext("knowledge_case", "Create a counter")
    plan = RealPlanner(provider, knowledge=service).plan(context)
    context.spec_ir, context.task_tree_root = plan.spec_ir, plan.task_tree_root
    candidates = RealGenerator(provider, knowledge=service,
                               artifacts=ArtifactRepository(tmp_path / "runs")).generate(context, 1)
    assert docs.queries == ["Vivado UG901 reset"]
    assert "UG901 reset guidance" in provider.requests[4]["input_text"]
    assert "Bash Write" in provider.requests[4]["input_text"]
    assert "does not authorize" in provider.requests[4]["instructions"]
    assert len(context.metadata["knowledge_calls"]) == 5
    assert len(list((tmp_path / "runs/knowledge_case/knowledge").glob("call_*.json"))) == 5
    assert candidates[0].metadata["external_example_references"][0]["id"] == (
        "example:hls-intro-matmul"
    )
    assert "SECRET_GOLDEN" not in str(provider.requests)
    assert not list(tmp_path.rglob("DESIGN_PATTERN.sqlite"))
    assert [e["role"] for e in events if e["kind"] == "knowledge_begin"] == [
        "planner", "generator",
    ]
    results = [e for e in events if e["kind"] == "knowledge_result"]
    assert len(results) == 5
    assert all(e["duration_ms"] >= 0 for e in results)
    assert results[0]["hits"] >= 1
    assert results[1]["selected"] == "skill:vivado-rtl-lint"
    assert results[2]["sources"] == ["https://docs.amd.com/r/2026.1/ug901"]
    assert "content" not in str(events)


def test_task_budget_and_rejected_request_redaction(tmp_path):
    events = []
    service = KnowledgeService(catalog_fixture(tmp_path), evidence_root=tmp_path / "runs",
                               doc_search=AMDDocSearch(), max_calls_per_task=1, emit=events.append)
    secret = "sk-" + "a"*32
    context = RTLTaskContext("redaction", "counter")
    provider = ScriptedProvider(action("search_docs", query=secret))
    service.investigate(context, "planner", provider)
    service.investigate(context, "generator", provider)
    saved = (tmp_path / "runs/redaction/knowledge/call_001.json").read_text(encoding="utf-8")
    assert secret not in saved
    assert secret not in json.dumps(context.to_dict())
    assert secret not in str(events)
    assert events[-1]["kind"] == "knowledge_done" and events[-1]["calls"] == 0
    assert len(provider.requests) == 1
    context.metadata["knowledge_snapshot"] = "other"
    with pytest.raises(ValueError, match="snapshot"):
        service.investigate(context, "debugger", provider)


def test_truncated_guidance_keeps_document_source_and_hash(tmp_path):
    class LargeDocSearch(FakeDocSearch):
        def search(self, query):
            return {"status": "OK", "source": "AMD_DOC_SEARCH",
                    "response_sha256": "a"*64, "content": "quoted \\\" guidance "*3000}

    service = KnowledgeService(catalog_fixture(tmp_path), evidence_root=tmp_path / "runs",
                               doc_search=LargeDocSearch(), max_calls_per_task=1)
    context = RTLTaskContext("bounded", "counter")
    guidance = service.investigate(context, "planner", ScriptedProvider(
        action("search_docs", query="Vivado reset"),
    ))
    result = guidance[0]["result"]
    assert result["budget_truncated"]
    assert result["source"] == "AMD_DOC_SEARCH"
    assert result["response_sha256"] == "a"*64
    assert len(json.dumps(result, ensure_ascii=False)) <= 24576


def test_debugger_research_guides_patch_without_exposing_test_transcripts(tmp_path):
    context, candidate, runs = _context(tmp_path)
    service = KnowledgeService(catalog_fixture(tmp_path), evidence_root=runs,
                               doc_search=FakeDocSearch())
    source = Path(candidate.artifact_path).read_text(encoding="utf-8")
    provider = ScriptedProvider(
        action("search_docs", query="Vivado simulation reset mismatch"),
        action("load_skill", entry="skill:vivado-rtl-lint"),
        action("read_example", entry="example:hls-intro-matmul"), action(),
        {"patched_rtl": source.replace("q - 1'b1", "q + 1'b1"),
         "rationale": "Correct direction", "expected_impact": "Increment", "risks": []},
    )
    child = RealDebugger(provider, artifacts=ArtifactRepository(runs), knowledge=service).repair(
        context, candidate,
    )
    assert child.parent_id == candidate.candidate_id
    request = json.loads(provider.requests[-1]["input_text"])
    assert request["expert_guidance"][0]["result"]["source"] == "AMD_DOC_SEARCH"
    assert "private agent TB values" not in str(provider.requests)
    assert "SECRET_GOLDEN" not in str(provider.requests)
    assert child.metadata["external_example_references"][0]["id"] == (
        "example:hls-intro-matmul"
    )
    with pytest.raises(PermissionError):
        service.call(action("shell", query="run arbitrary command"))


def test_verified_application_retains_sources_without_promoting_bad_examples(tmp_path):
    store = SQLiteMemoryStore(tmp_path / "memory", toolchain_version="test")
    good = {"id": "example:matmul", "classification": "external_reference_unverified",
            "sha256": "a"*64, "url": "https://github.com/Xilinx/ross-ai-assistant"}
    bad = {**good, "id": "example:broken", "classification": "diagnostic_negative_example"}
    item = store.record_verified_design_pattern(
        task_id="verified", candidate_id="cand_01", module_family="counter",
        source_problem_id=None, design_pattern="verified application", evidence_path=None,
        reference_sources=[good, bad],
    )
    assert item.provenance["external_references"] == [good]
    assert item.provenance["verification_scope"] == "application_in_this_candidate_only"
    assert "a"*64 in item.evidence_hashes
