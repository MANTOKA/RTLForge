"""Read-only MCP client for AMD's documentation retrieval service."""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
from datetime import timedelta
from hashlib import sha256
from urllib.parse import urlsplit

AMD_DOC_SEARCH_URL = "https://ross.amd.com/mcp/doc-search"


def validate_query(query: str) -> str:
    query = query.strip()
    if not query or len(query) > 512:
        raise ValueError("Documentation query must contain 1..512 characters")
    if re.search(r"[\r\n;`]|\bmodule\s+\w+\s*\(|[A-Za-z]:[\\/]|/home/|/Users/|"
                 r"\b(?:sk-|ghp_|github_pat_)[A-Za-z0-9_-]{12,}", query):
        raise ValueError("Send a documentation question, not RTL, private paths or credentials")
    return query


@dataclass(frozen=True)
class AMDDocSearch:
    url: str = AMD_DOC_SEARCH_URL
    token: str = field(default="", repr=False)
    timeout_seconds: int = 45
    top_k: int = 5
    alpha: float = 0.8

    def __post_init__(self):
        parsed = urlsplit(self.url)
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("MCP endpoint must not contain credentials, query or fragment")
        if not (self.url == AMD_DOC_SEARCH_URL or (
            parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
            and parsed.path == "/mcp/doc-search"
        )):
            raise ValueError("Use the official AMD endpoint or an explicit loopback knowledge base")
        if not 1 <= self.timeout_seconds <= 120:
            raise ValueError("Invalid documentation search timeout")
        if type(self.top_k) is not int or not 1 <= self.top_k <= 10 or not 0 <= self.alpha <= 1:
            raise ValueError("Invalid documentation retrieval defaults")

    def search(self, query: str, top_k: int | None = None, alpha: float | None = None) -> dict:
        query = validate_query(query)
        top_k = self.top_k if top_k is None else top_k
        alpha = self.alpha if alpha is None else alpha
        if type(top_k) is not int or not 1 <= top_k <= 10 or not 0 <= alpha <= 1:
            raise ValueError("Invalid documentation search parameters")
        return asyncio.run(self._search(query, top_k, alpha))

    async def _search(self, query: str, top_k: int, alpha: float) -> dict:
        import httpx
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        async with httpx.AsyncClient(headers=headers, timeout=self.timeout_seconds,
                                     follow_redirects=False) as client:
            async with streamable_http_client(self.url, http_client=client) as (read, write, _):
                async with ClientSession(
                    read, write, read_timeout_seconds=timedelta(seconds=self.timeout_seconds),
                ) as session:
                    initialized = await session.initialize()
                    tools = await session.list_tools()
                    tool = next((t for t in tools.tools if t.name == "vivado_doc_search"), None)
                    if tool is None:
                        raise RuntimeError("AMD server does not advertise vivado_doc_search")
                    properties = tool.inputSchema.get("properties", {})
                    args = {"query": query}
                    args.update({k: v for k, v in {"top_k": top_k, "alpha": alpha}.items()
                                 if k in properties})
                    reply = await session.call_tool("vivado_doc_search", args)
                    payload = reply.model_dump(mode="json", exclude_none=True)
                    encoded = "\n".join(
                        item["text"] for item in payload.get("content", [])
                        if item.get("type") == "text"
                    ) or json.dumps(payload, ensure_ascii=False)
                    server = initialized.serverInfo
                    return {
                        "status": "ERROR" if reply.isError else "OK",
                        "source": "AMD_DOC_SEARCH", "endpoint": self.url,
                        "tool": tool.name, "query": query,
                        "server": {"name": server.name, "version": server.version},
                        "response_sha256": sha256(encoded.encode()).hexdigest(),
                        "content": encoded[:16384], "truncated": len(encoded) > 16384,
                        "source_urls": list(dict.fromkeys(re.findall(
                            r'https://docs\.amd\.com/[^\s<>"\\]+', encoded[:16384],
                        )))[:10],
                    }
