"""Install/catalog Ross references and check AMD document retrieval without an LLM."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

from rtlforge.knowledge import AMDDocSearch, RossCatalog, build_catalog
from rtlforge.knowledge.catalog import ROSS_REPOSITORY, ROSS_REVISION

ROOT = Path(__file__).resolve().parents[2]


def install(source: Path, database: Path) -> dict:
    source = source.resolve()
    git = ["git", "-c", f"safe.directory={source.as_posix()}"]
    if not source.exists():
        source.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "--depth", "1", "--filter=blob:none", "--sparse",
                        ROSS_REPOSITORY + ".git", str(source)], check=True, timeout=180)
    remote = subprocess.check_output([*git, "-C", str(source), "remote", "get-url", "origin"],
                                     text=True).strip().removesuffix(".git")
    if remote.lower() != ROSS_REPOSITORY.lower():
        raise ValueError("Ross source must be the official repository")
    revision = subprocess.check_output([*git, "-C", str(source), "rev-parse", "HEAD"],
                                       text=True).strip()
    if revision != ROSS_REVISION:
        subprocess.run([*git, "-C", str(source), "fetch", "--depth", "1", "origin", ROSS_REVISION],
                       check=True, timeout=180)
        subprocess.run([*git, "-C", str(source), "checkout", "--detach", ROSS_REVISION],
                       check=True, timeout=30)
    subprocess.run(
        [*git, "-C", str(source), "sparse-checkout", "set", "skills", "examples", "docs"],
        check=True, timeout=180,
    )
    changed = subprocess.check_output([*git, "-C", str(source), "status", "--porcelain"], text=True)
    if changed.strip():
        raise ValueError("Ross checkout has local modifications; refusing to mark it as upstream")
    return build_catalog(source, database, ROSS_REVISION)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=ROOT / "work/ross_catalog.sqlite")
    sub = parser.add_subparsers(dest="command", required=True)
    setup = sub.add_parser("install")
    setup.add_argument("--source", type=Path, default=ROOT / "work/ross-ai-assistant")
    listing = sub.add_parser("list")
    listing.add_argument("--kind", choices=["skill", "example"], default="skill")
    listing.add_argument("--query", default="")
    listing.add_argument("--limit", type=int, default=10)
    read = sub.add_parser("read")
    read.add_argument("entry_id")
    read.add_argument("--resource", default="")
    read.add_argument("--start-line", type=int, default=1)
    doctor = sub.add_parser("doctor")
    doctor.add_argument("--env-file", type=Path, default=ROOT / ".env")
    doctor.add_argument("--query", default="Vivado UG901 synchronous reset synthesis")
    args = parser.parse_args()
    if args.command == "install":
        result = install(args.source, args.database)
    elif args.command == "list":
        result = RossCatalog(args.database).search(args.kind, args.query, args.limit)
    elif args.command == "read":
        result = RossCatalog(args.database).read(args.entry_id, args.resource, args.start_line)
    else:
        from rtlforge.console import Settings, resolve_configuration

        settings, environment = resolve_configuration(Settings(env_file=str(args.env_file)))
        client = AMDDocSearch(
            url=settings.amd_doc_search_url, token=environment.get("RTLFORGE_AMD_DOC_TOKEN", ""),
            timeout_seconds=settings.amd_doc_timeout_seconds,
            top_k=settings.amd_doc_top_k, alpha=settings.amd_doc_alpha,
        )
        try:
            result = client.search(args.query)
        except Exception as error:
            result = {"status": "UNAVAILABLE", "error_type": type(error).__name__,
                      "hint": "Check endpoint reachability and local MCP credentials"}
        path = ROOT / "work/ross_doc_search_check.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        result = {key: value for key, value in result.items() if key != "content"} | {
            "evidence": str(path),
        }
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
