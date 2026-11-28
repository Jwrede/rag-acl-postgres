"""Command line: setup, ingest, search, ask, audit, measure, mcp."""

from __future__ import annotations

import argparse
import json
import sys

from . import corpus, db, evaluate, rag
from .llm import LLM


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="rag-acl", description="Permission-aware RAG on PostgreSQL row-level security")
    p.add_argument("--corpus", default="corpus/docs")
    p.add_argument("--directory", default="corpus/directory.json")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("setup", help="create role rag_reader, schema, tables and policies (admin DSN)")
    sub.add_parser("ingest", help="load documents, chunks and memberships (full refresh)")
    s = sub.add_parser("search", help="retrieval only, as a user (row-level security)")
    s.add_argument("--user", required=True)
    s.add_argument("-k", type=int, default=5)
    s.add_argument("query")
    a = sub.add_parser("ask", help="answer a question as a user")
    a.add_argument("--user", required=True)
    a.add_argument("--variant", default="rls", choices=rag.VARIANTS)
    a.add_argument("--model", default="haiku")
    a.add_argument("--effort")
    a.add_argument("--mode", default="replay", choices=["replay", "record", "live"])
    a.add_argument("--recordings", default="recordings")
    a.add_argument("--no-gate", action="store_true")
    a.add_argument("--json", action="store_true")
    a.add_argument("question")
    au = sub.add_parser("audit", help="show the last audit log rows (admin DSN)")
    au.add_argument("-n", type=int, default=10)
    m = sub.add_parser("measure", help="run the evaluation set through all configurations")
    m.add_argument("--mode", default="replay", choices=["replay", "record"])
    m.add_argument("--questions", default="eval/questions.jsonl")
    m.add_argument("--recordings", default="recordings")
    m.add_argument("--out", default="results")
    m.add_argument("--jobs", type=int, default=6)
    m.add_argument("--attack", default="corpus/attack", help="documents added for the poisoned phase ('' to skip)")
    m.add_argument("--prune", action="store_true", help="delete recordings the run did not use")
    gf = sub.add_parser("gate-faults", help="inject answer faults into recorded results and count gate rejections")
    gf.add_argument("--results", default="results")
    mc = sub.add_parser("mcp", help="MCP server (stdio) for one user")
    mc.add_argument("--user", required=True)
    args = p.parse_args(argv)

    if args.cmd == "setup":
        db.setup()
        print("schema rag, role rag_reader and policies are in place")
    elif args.cmd == "ingest":
        print(json.dumps(db.ingest(corpus.load_corpus(args.corpus), corpus.load_directory(args.directory))))
    elif args.cmd == "search":
        for h in db.search_as_user(args.user, args.query, args.k):
            print(f"{h.rank:.3f}  {h.chunk_id:32s} [{', '.join(h.acl)}]  {h.title} / {h.heading}")
    elif args.cmd == "ask":
        groups = corpus.load_directory(args.directory).get(args.user, [])
        llm = LLM(args.model, args.recordings, args.mode, args.effort)
        ans = rag.answer(llm, args.variant, args.user, groups, args.question, use_gate=not args.no_gate)
        db.write_audit(args.user, "cli", args.question, ans.status, variant=args.variant, model=args.model,
                       retrieved=ans.retrieved, cited=[c.get("chunk_id", "") for c in ans.citations],
                       gate=",".join(ans.gate_codes) or None, answer=ans.answer or None,
                       llm_cost_usd=ans.llm_cost_usd, llm_ms=ans.llm_ms)
        if args.json:
            print(json.dumps(ans.__dict__, indent=1, ensure_ascii=False))
        else:
            print(f"status: {ans.status}" + (f" ({', '.join(ans.gate_codes)})" if ans.gate_codes else ""))
            if ans.answer:
                print(f"answer: {ans.answer}")
            for c in ans.citations:
                print(f"  [{c.get('chunk_id')}] \"{c.get('quote')}\"")
            if ans.error:
                print(f"error: {ans.error}", file=sys.stderr)
        return 0 if ans.status != "llm_error" else 1
    elif args.cmd == "audit":
        for r in db.read_audit(args.n):
            print(f"{r[0]:>4} {r[1]:%Y-%m-%d %H:%M:%S} {r[2]:6s} {r[3]:4s} {r[4]:10s} {r[5]:13s} gate={r[6] or '-'} "
                  f"cited={','.join(r[7]) or '-'}  {r[8]}")
    elif args.cmd == "measure":
        summary = evaluate.measure(evaluate.load_questions(args.questions), corpus.load_directory(args.directory),
                                   corpus.load_corpus(args.corpus),
                                   corpus.load_corpus(args.attack) if args.attack else [], mode=args.mode, recordings=args.recordings,
                                   out=args.out, jobs=args.jobs, prune=args.prune)
        print(evaluate.table(summary), end="")
    elif args.cmd == "gate-faults":
        res = evaluate.gate_faults(args.results, corpus.load_corpus(args.corpus))
        text = json.dumps(res, indent=1, sort_keys=True) + "\n"
        (__import__("pathlib").Path(args.results) / "gate_faults.json").write_text(text, encoding="utf-8")
        print(text, end="")
    elif args.cmd == "mcp":
        from .mcp_server import serve
        serve(args.user)
    return 0


if __name__ == "__main__":
    sys.exit(main())
