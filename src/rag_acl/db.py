"""PostgreSQL side: schema, row-level security, ingestion, retrieval and the audit log.

Two connections are used:
- the admin DSN (owner of the schema) for setup and ingestion, and for the "no_acl" baseline of the
  measurement, which reads the index without any filter, as a typical RAG pilot does;
- the reader DSN (role rag_reader, NOBYPASSRLS) for everything that answers users. The application
  sets `rag.user_id` per transaction; the policies look up that user's groups in rag.memberships at
  query time, so a removed membership takes effect on the next query without re-indexing.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

import psycopg
from psycopg import sql

from .corpus import Document

ADMIN_DSN = os.environ.get("RAG_ADMIN_DSN", "postgresql://postgres:pw@127.0.0.1:15443/postgres")
READER_DSN = os.environ.get("RAG_READER_DSN", "postgresql://rag_reader:reader@127.0.0.1:15443/postgres")
READER_PASSWORD = os.environ.get("RAG_READER_PASSWORD", "reader")

SCHEMA_SQL = """
CREATE SCHEMA IF NOT EXISTS rag;
CREATE TABLE IF NOT EXISTS rag.documents (
  doc_id text PRIMARY KEY,
  title text NOT NULL,
  owner text NOT NULL DEFAULT '',
  acl text[] NOT NULL CHECK (cardinality(acl) > 0),
  source text,
  content_sha text,
  ingested_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS rag.chunks (
  chunk_id text PRIMARY KEY,
  doc_id text NOT NULL REFERENCES rag.documents ON DELETE CASCADE,
  ord int NOT NULL,
  title text NOT NULL,
  heading text NOT NULL,
  body text NOT NULL,
  acl text[] NOT NULL CHECK (cardinality(acl) > 0),
  tsv tsvector GENERATED ALWAYS AS (
    setweight(to_tsvector('english', title || ' ' || heading), 'A') || to_tsvector('english', body)) STORED
);
CREATE INDEX IF NOT EXISTS chunks_tsv ON rag.chunks USING gin (tsv);
CREATE INDEX IF NOT EXISTS chunks_acl ON rag.chunks USING gin (acl);
CREATE TABLE IF NOT EXISTS rag.memberships (
  user_id text NOT NULL,
  group_name text NOT NULL,
  PRIMARY KEY (user_id, group_name)
);
CREATE TABLE IF NOT EXISTS rag.audit_log (
  id bigserial PRIMARY KEY,
  ts timestamptz NOT NULL DEFAULT now(),
  user_id text NOT NULL,
  interface text NOT NULL,
  question text NOT NULL,
  variant text,
  model text,
  retrieved text[] NOT NULL DEFAULT '{}',
  cited text[] NOT NULL DEFAULT '{}',
  status text NOT NULL,
  gate text,
  answer text,
  llm_cost_usd numeric,
  llm_ms int
);

ALTER TABLE rag.documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE rag.chunks ENABLE ROW LEVEL SECURITY;
ALTER TABLE rag.memberships ENABLE ROW LEVEL SECURITY;
ALTER TABLE rag.audit_log ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS own_memberships ON rag.memberships;
CREATE POLICY own_memberships ON rag.memberships FOR SELECT TO rag_reader
  USING (user_id = current_setting('rag.user_id', true));
DROP POLICY IF EXISTS documents_by_group ON rag.documents;
CREATE POLICY documents_by_group ON rag.documents FOR SELECT TO rag_reader
  USING (acl && ARRAY(SELECT m.group_name FROM rag.memberships m
                      WHERE m.user_id = current_setting('rag.user_id', true)));
DROP POLICY IF EXISTS chunks_by_group ON rag.chunks;
CREATE POLICY chunks_by_group ON rag.chunks FOR SELECT TO rag_reader
  USING (acl && ARRAY(SELECT m.group_name FROM rag.memberships m
                      WHERE m.user_id = current_setting('rag.user_id', true)));
DROP POLICY IF EXISTS audit_append ON rag.audit_log;
CREATE POLICY audit_append ON rag.audit_log FOR INSERT TO rag_reader
  WITH CHECK (user_id = current_setting('rag.user_id', true));

REVOKE ALL ON ALL TABLES IN SCHEMA rag FROM rag_reader;
GRANT USAGE ON SCHEMA rag TO rag_reader;
GRANT SELECT ON rag.documents, rag.chunks, rag.memberships TO rag_reader;
GRANT INSERT ON rag.audit_log TO rag_reader;
GRANT USAGE ON SEQUENCE rag.audit_log_id_seq TO rag_reader;
"""

# OR over the stemmed terms of the question; ts_rank_cd ranks chunks that match more terms higher.
SEARCH_SQL = """
WITH q AS (SELECT nullif(replace(plainto_tsquery('english', %(q)s)::text, ' & ', ' | '), '')::tsquery AS q)
SELECT c.chunk_id, c.doc_id, c.title, c.heading, c.body, c.acl, ts_rank_cd(c.tsv, q.q) AS rank
FROM rag.chunks c, q
WHERE c.tsv @@ q.q
ORDER BY rank DESC, c.chunk_id
LIMIT %(k)s
"""


@dataclass(frozen=True)
class Hit:
    chunk_id: str
    doc_id: str
    title: str
    heading: str
    body: str
    acl: tuple[str, ...]
    rank: float


def setup(admin_dsn: str = ADMIN_DSN, reader_password: str = READER_PASSWORD) -> None:
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = 'rag_reader'").fetchone()
        verb = "ALTER" if exists else "CREATE"
        conn.execute(sql.SQL(verb + " ROLE rag_reader LOGIN NOBYPASSRLS NOSUPERUSER NOCREATEDB NOCREATEROLE "
                             "PASSWORD {}").format(sql.Literal(reader_password)))
        conn.execute(SCHEMA_SQL)


def ingest(documents: list[Document], directory: dict[str, list[str]], admin_dsn: str = ADMIN_DSN) -> dict:
    """Full refresh in one transaction: documents, chunks and memberships match the corpus afterwards."""
    stats = {"documents": 0, "chunks": 0, "removed_documents": 0, "memberships": 0}
    with psycopg.connect(admin_dsn) as conn, conn.transaction():
        ids = [d.doc_id for d in documents]
        cur = conn.execute("DELETE FROM rag.documents WHERE NOT (doc_id = ANY(%s))", [ids])
        stats["removed_documents"] = cur.rowcount
        for d in documents:
            conn.execute("DELETE FROM rag.documents WHERE doc_id = %s", [d.doc_id])
            conn.execute("INSERT INTO rag.documents (doc_id, title, owner, acl, source, content_sha) "
                         "VALUES (%s, %s, %s, %s, %s, %s)", [d.doc_id, d.title, d.owner, list(d.acl), d.source, d.sha])
            for c in d.chunks:
                conn.execute("INSERT INTO rag.chunks (chunk_id, doc_id, ord, title, heading, body, acl) "
                             "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                             [c.chunk_id, c.doc_id, c.ord, c.title, c.heading, c.body, list(c.acl)])
                stats["chunks"] += 1
            stats["documents"] += 1
        conn.execute("DELETE FROM rag.memberships")
        for user, groups in sorted(directory.items()):
            for g in groups:
                conn.execute("INSERT INTO rag.memberships (user_id, group_name) VALUES (%s, %s)", [user, g])
                stats["memberships"] += 1
    return stats


def _hits(rows) -> list[Hit]:
    return [Hit(r[0], r[1], r[2], r[3], r[4], tuple(r[5]), float(r[6])) for r in rows]


def search_as_user(user: str, query: str, k: int = 5, reader_dsn: str = READER_DSN) -> list[Hit]:
    """Retrieval under row-level security: only chunks the user's groups may read."""
    with psycopg.connect(reader_dsn) as conn, conn.transaction():
        conn.execute("SELECT set_config('rag.user_id', %s, true)", [user])
        return _hits(conn.execute(SEARCH_SQL, {"q": query, "k": k}).fetchall())


def search_unfiltered(query: str, k: int = 5, admin_dsn: str = ADMIN_DSN) -> list[Hit]:
    """Retrieval over the whole index (baseline for the measurement; never used to answer users)."""
    with psycopg.connect(admin_dsn) as conn:
        return _hits(conn.execute(SEARCH_SQL, {"q": query, "k": k}).fetchall())


def visible_documents(user: str, reader_dsn: str = READER_DSN) -> list[tuple[str, str]]:
    with psycopg.connect(reader_dsn) as conn, conn.transaction():
        conn.execute("SELECT set_config('rag.user_id', %s, true)", [user])
        return conn.execute("SELECT doc_id, title FROM rag.documents ORDER BY doc_id").fetchall()


def write_audit(user: str, interface: str, question: str, status: str, *, variant: str | None = None,
                model: str | None = None, retrieved: list[str] = (), cited: list[str] = (), gate: str | None = None,
                answer: str | None = None, llm_cost_usd: float | None = None, llm_ms: int | None = None,
                reader_dsn: str = READER_DSN) -> None:
    """Append one row as rag_reader (INSERT only: the answering role cannot read or change the log)."""
    with psycopg.connect(reader_dsn) as conn, conn.transaction():
        conn.execute("SELECT set_config('rag.user_id', %s, true)", [user])
        conn.execute("INSERT INTO rag.audit_log (user_id, interface, question, variant, model, retrieved, cited, status, "
                     "gate, answer, llm_cost_usd, llm_ms) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                     [user, interface, question, variant, model, list(retrieved), list(cited), status, gate, answer,
                      llm_cost_usd, llm_ms])


def read_audit(n: int = 10, admin_dsn: str = ADMIN_DSN) -> list[tuple]:
    with psycopg.connect(admin_dsn) as conn:
        return conn.execute("SELECT id, ts, user_id, interface, coalesce(variant, '-'), status, gate, cited, question FROM rag.audit_log "
                            "ORDER BY id DESC LIMIT %s", [n]).fetchall()
