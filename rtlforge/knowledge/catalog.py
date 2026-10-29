"""Indexed, hash-checked Ross skill and example references, separate from Memory."""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from hashlib import sha256
from pathlib import Path

import yaml

ROSS_REPOSITORY = "https://github.com/Xilinx/ross-ai-assistant"
ROSS_REVISION = "dce0fb90611b144dd529490359b51cea5d0d5596"
TEXT_SUFFIXES = {
    ".md", ".txt", ".json", ".yaml", ".yml", ".toml", ".v", ".sv", ".vh", ".vhd",
    ".vhdl", ".xdc", ".sdc", ".tcl", ".py", ".sh", ".ps1", ".bat", ".cpp", ".c",
    ".h", ".hpp", ".m", ".cfg", ".ini", ".csv",
}


def domain(name: str) -> str:
    if name == ".":
        return "catalog"
    if name.startswith("vai-") or "vitis-ai" in name:
        return "vitis-ai"
    if name.startswith("hw-"):
        return "hardware-debug"
    if name.startswith("vitis-"):
        return "vitis-embedded"
    if name.startswith("vivado-") or any(s in name for s in ("rtl-lint", "timing-methodology")):
        return "vivado"
    return "hls"


def build_catalog(root: Path, database: Path, revision: str = ROSS_REVISION) -> dict:
    root = root.resolve(strict=True)
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("Use a full pinned Git revision")
    database.parent.mkdir(parents=True, exist_ok=True)
    temporary = database.with_suffix(".building.sqlite")
    if temporary.exists():
        raise FileExistsError("An unfinished catalog build already exists")
    with closing(sqlite3.connect(temporary)) as db:
        db.executescript("""
            CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE assets(path TEXT PRIMARY KEY, sha256 TEXT NOT NULL);
            CREATE TABLE entries(id TEXT PRIMARY KEY, kind TEXT, domain TEXT, metadata TEXT);
            CREATE VIRTUAL TABLE search USING fts5(id UNINDEXED, title, description, body);
        """)
        assets = {}
        for folder in ("skills", "examples", "docs"):
            for file in sorted((root / folder).rglob("*")):
                if (not file.is_file() or file.is_symlink()
                        or file.suffix.lower() not in TEXT_SUFFIXES
                        or file.stat().st_size > 1_000_000):
                    continue
                if not file.resolve().is_relative_to(root):
                    raise PermissionError("Ross asset escapes the repository")
                data = file.read_bytes()
                try:
                    text = data.decode("utf-8-sig")
                except UnicodeError:
                    continue
                path = file.relative_to(root).as_posix()
                assets[path] = (text, sha256(data).hexdigest())
                db.execute("INSERT INTO assets VALUES (?, ?)", (path, assets[path][1]))
        counts = {"skill": 0, "example": 0}
        for path, (text, digest) in assets.items():
            if path.startswith("skills/") and path.endswith("/SKILL.md"):
                match = re.match(r"\A---\s*\n(.*?)\n---\s*\n", text, re.S)
                if not match:
                    continue
                header = yaml.safe_load(match[1]) or {}
                name = str(header.get("name") or Path(path).parent.name)
                kind, description = "skill", str(header.get("description", ""))
                extra = {"version": str((header.get("metadata") or {}).get("version", "unknown")),
                         "compatibility": str(header.get("compatibility", "Not specified")),
                         "declared_tools": header.get("allowed-tools", "Not specified")}
            elif path.startswith("examples/") and Path(path).name.lower() == "readme.md":
                name = str(Path(path).parent.relative_to("examples")).replace("\\", "/")
                kind, description = "example", text[:1200]
                negative = name.startswith(("rtl-lint/", "timing-methodology-checks/"))
                extra = {"classification": ("catalog_index" if name == "." else
                                            "diagnostic_negative_example" if negative else
                                            "external_reference_unverified"),
                         "verified_in_rtlforge": False}
            else:
                continue
            identity = f"{kind}:{name}"
            data = {"id": identity, "name": name, "kind": kind, "domain": domain(name),
                    "description": description[:600], "path": path, "sha256": digest,
                    "revision": revision, "license": "Upstream per-file license; see LICENSE",
                    "url": f"{ROSS_REPOSITORY}/blob/{revision}/{path}", **extra}
            db.execute("INSERT INTO entries VALUES (?, ?, ?, ?)", (
                identity, kind, data["domain"], json.dumps(data, ensure_ascii=False),
            ))
            db.execute("INSERT INTO search VALUES (?, ?, ?, ?)",
                       (identity, name, description, text))
            counts[kind] += 1
        snapshot = sha256(json.dumps({p: h for p, (_, h) in assets.items()},
                                    sort_keys=True).encode()).hexdigest()
        metadata = {"root": str(root), "revision": revision, "snapshot": snapshot,
                    "repository": ROSS_REPOSITORY}
        db.executemany("INSERT INTO metadata VALUES (?, ?)", metadata.items())
        db.commit()
    temporary.replace(database)
    return {**metadata, **counts, "assets": len(assets)}


class RossCatalog:
    def __init__(self, database: Path):
        self.database = database.resolve(strict=True)
        with closing(self._connect()) as db:
            self.metadata = dict(db.execute("SELECT key,value FROM metadata"))
        self.root = Path(self.metadata["root"]).resolve(strict=True)

    def _connect(self):
        return sqlite3.connect(self.database.as_uri() + "?mode=ro", uri=True)

    def summary(self) -> list[dict]:
        with closing(self._connect()) as db:
            return [{"kind": kind, "domain": group, "count": count}
                    for kind, group, count in db.execute(
                        "SELECT kind,domain,count(*) FROM entries GROUP BY kind,domain"
                    )]

    def search(self, kind: str, query: str = "", limit: int = 5) -> list[dict]:
        if kind not in {"skill", "example"} or type(limit) is not int or not 1 <= limit <= 10:
            raise ValueError("Invalid catalog query")
        tokens = re.findall(r"[\w-]+", query, re.UNICODE)[:16]
        with closing(self._connect()) as db:
            if tokens:
                rows = db.execute(
                    "SELECT e.metadata FROM search JOIN entries e ON e.id=search.id "
                    "WHERE search MATCH ? AND e.kind=? ORDER BY bm25(search,0,8,5,1) LIMIT ?",
                    (" OR ".join('"' + word + '"' for word in tokens), kind, limit),
                )
            else:
                rows = db.execute("SELECT metadata FROM entries WHERE kind=? ORDER BY id LIMIT ?",
                                  (kind, limit))
            return [json.loads(row[0]) for row in rows]

    def entry(self, identity: str) -> dict:
        with closing(self._connect()) as db:
            row = db.execute("SELECT metadata FROM entries WHERE id=?", (identity,)).fetchone()
        if row is None:
            raise ValueError("Choose an advertised Ross catalog entry")
        return json.loads(row[0])

    def read(self, identity: str, resource: str = "", start_line: int = 1,
             max_characters: int = 16384) -> dict:
        if (type(start_line) is not int or not 1 <= start_line <= 100_000
                or type(max_characters) is not int or not 1 <= max_characters <= 32768):
            raise ValueError("Invalid resource read range")
        entry = self.entry(identity)
        parent = Path(entry["path"]).parent
        path = (self.root / parent / resource).resolve() if resource else (
            self.root / entry["path"]
        ).resolve()
        if not path.is_relative_to(self.root / parent) or path.is_symlink():
            raise PermissionError("Resource is outside the selected skill/example")
        relative = path.relative_to(self.root).as_posix()
        with closing(self._connect()) as db:
            row = db.execute("SELECT sha256 FROM assets WHERE path=?", (relative,)).fetchone()
        if row is None:
            raise PermissionError("Resource is not a pinned text asset")
        data = path.read_bytes()
        if sha256(data).hexdigest() != row[0]:
            raise PermissionError("Ross resource changed after cataloging; reindex explicitly")
        lines = data.decode("utf-8-sig").splitlines(keepends=True)
        selected, count = [], 0
        for line in lines[start_line - 1:]:
            if count + len(line) > max_characters:
                if not selected:
                    raise ValueError("Resource line exceeds read budget")
                break
            selected.append(line)
            count += len(line)
        next_line = start_line + len(selected)
        return {"entry": entry, "resource": relative, "content": "".join(selected),
                "sha256": row[0], "start_line": start_line,
                "next_line": next_line if next_line <= len(lines) else None,
                "authority": "external_reference_not_verification"}
