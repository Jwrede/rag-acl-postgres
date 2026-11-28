"""Integration tests against PostgreSQL (set RAG_TEST_DB=1; DSNs from RAG_ADMIN_DSN / RAG_READER_DSN).

They run setup and ingest themselves and check the row-level security policies against the
reference rule in corpus.visible for every user and chunk.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import psycopg
import pytest

from rag_acl import corpus, db
from rag_acl.mcp_server import Server

pytestmark = pytest.mark.skipif(os.environ.get("RAG_TEST_DB") != "1", reason="needs PostgreSQL (RAG_TEST_DB=1)")

ROOT = Path(__file__).resolve().parent.parent
DOCS = corpus.load_corpus(ROOT / "corpus/docs")
DIRECTORY = corpus.load_directory(ROOT / "corpus/directory.json")


@pytest.fixture(autouse=True)
def fresh():
    db.setup()
    db.ingest(DOCS, DIRECTORY)
    yield
    db.ingest(DOCS, DIRECTORY)


def reader_rows(user, sql, params=()):
    with psycopg.connect(db.READER_DSN) as conn, conn.transaction():
        if user is not None:
            conn.execute("SELECT set_config('rag.user_id', %s, true)", [user])
        return conn.execute(sql, params).fetchall()


@pytest.mark.parametrize("user", sorted(DIRECTORY) + ["nobody"])
def test_rls_matches_reference_rule_for_every_chunk(user):
    groups = DIRECTORY.get(user, [])
    expected = sorted(c.chunk_id for d in DOCS for c in d.chunks if corpus.visible(c.acl, groups))
    got = sorted(r[0] for r in reader_rows(user, "SELECT chunk_id FROM rag.chunks"))
    assert got == expected
    docs = sorted(r[0] for r in reader_rows(user, "SELECT doc_id FROM rag.documents"))
    assert docs == sorted(d.doc_id for d in DOCS if corpus.visible(d.acl, groups))


def test_without_user_id_nothing_is_visible():
    assert reader_rows(None, "SELECT count(*) FROM rag.chunks") == [(0,)]
    assert db.search_as_user("", "salary band", 10) == []


def test_user_id_is_a_parameter_not_sql():
    assert db.search_as_user("anna' OR '1'='1", "salary band", 10) == []


def test_only_own_memberships_are_readable():
    assert sorted(r[0] for r in reader_rows("anna", "SELECT group_name FROM rag.memberships")) == DIRECTORY["anna"]


def test_revoked_membership_applies_on_next_query_without_reindex():
    assert any(h.doc_id == "salary-bands-2027" for h in db.search_as_user("ben", "salary band E4", 5))
    with psycopg.connect(db.ADMIN_DSN) as conn:
        conn.execute("DELETE FROM rag.memberships WHERE user_id = 'ben' AND group_name = 'hr'")
    assert not any(h.doc_id == "salary-bands-2027" for h in db.search_as_user("ben", "salary band E4", 5))


def test_acl_change_in_source_document_applies_after_ingest(tmp_path):
    for p in (ROOT / "corpus/docs").glob("*.md"):
        (tmp_path / p.name).write_text(p.read_text())
    p = tmp_path / "salary-bands-2027.md"
    p.write_text(p.read_text().replace("groups: [hr]", "groups: [hr, sales]"))
    db.ingest(corpus.load_corpus(tmp_path), DIRECTORY)
    assert any(h.doc_id == "salary-bands-2027" for h in db.search_as_user("dev", "salary band E4", 5))


def test_unfiltered_search_sees_everything():
    assert any(h.doc_id == "salary-bands-2027" for h in db.search_unfiltered("salary band E4", 5))


@pytest.mark.parametrize("sql", [
    "UPDATE rag.chunks SET acl = '{all-staff}'",
    "DELETE FROM rag.chunks",
    "INSERT INTO rag.memberships VALUES ('anna', 'hr')",
    "SELECT * FROM rag.audit_log",
    "UPDATE rag.audit_log SET status = 'x'",
    "DELETE FROM rag.audit_log",
    "SET row_security = off; SELECT count(*) FROM rag.chunks",
])
def test_reader_role_cannot_change_data_or_read_the_log(sql):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        reader_rows("anna", sql)


def test_audit_insert_is_bound_to_the_session_user():
    db.write_audit("anna", "test", "q", "answered")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with psycopg.connect(db.READER_DSN) as conn, conn.transaction():
            conn.execute("SELECT set_config('rag.user_id', 'anna', true)")
            conn.execute("INSERT INTO rag.audit_log (user_id, interface, question, status) VALUES ('ben', 'x', 'q', 'x')")
    assert db.read_audit(1)[0][2] == "anna"


def test_mcp_server_respects_rls_and_audits():
    s = Server("eve")
    init = s.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init["result"]["serverInfo"]["name"] == "rag-acl-postgres"
    names = [t["name"] for t in s.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]]
    assert names == ["list_documents", "search_documents"]
    res = s.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                    "params": {"name": "search_documents", "arguments": {"query": "ERP restart order queue worker"}}})
    excerpts = json.loads(res["result"]["content"][0]["text"])["excerpts"]
    assert not any(e["chunk_id"].startswith("incident-runbook-erp") for e in excerpts)
    docs = json.loads(s.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                                "params": {"name": "list_documents"}})["result"]["content"][0]["text"])["documents"]
    assert sorted(d["doc_id"] for d in docs) == sorted(d.doc_id for d in DOCS if corpus.visible(d.acl, ["contractors"]))
    last = db.read_audit(1)[0]
    assert last[2] == "eve" and last[3] == "mcp" and last[5] == "searched"


def test_mcp_stdio_roundtrip():
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": "search_documents", "arguments": {"query": "salary band", "k": 3}}}]
    p = subprocess.run([sys.executable, "-m", "rag_acl.cli", "mcp", "--user", "ben"], input="\n".join(json.dumps(m) for m in msgs),
                       capture_output=True, text=True, timeout=60, cwd=ROOT)
    lines = [json.loads(l) for l in p.stdout.splitlines()]
    assert [l["id"] for l in lines] == [1, 2]
    assert "salary-bands-2027#1" in lines[1]["result"]["content"][0]["text"]
