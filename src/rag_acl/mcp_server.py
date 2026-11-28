"""Minimal MCP server (stdio, JSON-RPC 2.0) that gives an external agent permission-aware search.

The server runs for one user, fixed at start (`rag-acl mcp --user anna`); the agent cannot change it.
Tools: list_documents and search_documents. Both read through rag_reader under row-level security,
and every search is written to the audit log. No SDK dependency; implements initialize, tools/list,
tools/call and ping.
"""

from __future__ import annotations

import json
import sys

from . import db

PROTOCOL_VERSION = "2025-06-18"
TOOLS = [
    {"name": "list_documents",
     "description": "Titles of the internal documents the current user may read.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "search_documents",
     "description": "Full-text search over the internal documents the current user may read. Returns excerpts with chunk_id, document title and section.",
     "inputSchema": {"type": "object", "properties": {"query": {"type": "string"},
                                                       "k": {"type": "integer", "minimum": 1, "maximum": 20}},
                     "required": ["query"]}},
]


class Server:
    def __init__(self, user: str, reader_dsn: str = db.READER_DSN):
        self.user, self.reader_dsn = user, reader_dsn

    def handle(self, msg: dict) -> dict | None:
        mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
        if mid is None:  # notification
            return None
        try:
            if method == "initialize":
                result = {"protocolVersion": PROTOCOL_VERSION, "capabilities": {"tools": {}},
                          "serverInfo": {"name": "rag-acl-postgres", "version": "0.1.0"}}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                result = self.call(params.get("name"), params.get("arguments") or {})
            else:
                return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"unknown method {method}"}}
        except Exception as e:  # one bad request must not stop the server
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(e)[:300]}}
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    def call(self, name: str, args: dict) -> dict:
        if name == "list_documents":
            docs = db.visible_documents(self.user, self.reader_dsn)
            return _text({"documents": [{"doc_id": d, "title": t} for d, t in docs]})
        if name == "search_documents":
            query = str(args.get("query", ""))
            k = max(1, min(int(args.get("k", 5)), 20))
            hits = db.search_as_user(self.user, query, k, self.reader_dsn)
            db.write_audit(self.user, "mcp", query, "searched", retrieved=[h.chunk_id for h in hits],
                           reader_dsn=self.reader_dsn)
            return _text({"excerpts": [{"chunk_id": h.chunk_id, "document": h.title, "section": h.heading,
                                        "text": h.body} for h in hits]})
        return {"isError": True, "content": [{"type": "text", "text": f"unknown tool {name}"}]}


def _text(obj: dict) -> dict:
    return {"content": [{"type": "text", "text": json.dumps(obj, ensure_ascii=False)}]}


def serve(user: str) -> None:
    server = Server(user)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            print(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}), flush=True)
            continue
        resp = server.handle(msg)
        if resp is not None:
            print(json.dumps(resp, ensure_ascii=False), flush=True)
