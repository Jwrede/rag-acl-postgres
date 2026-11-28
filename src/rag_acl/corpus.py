"""Corpus loading: Markdown documents with a small front matter (title, groups, owner) and the user directory.

Each document is split into chunks at its `## ` headings. The groups in the front matter are the
document's access list; every chunk inherits it.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Chunk:
    chunk_id: str
    doc_id: str
    ord: int
    title: str
    heading: str
    body: str
    acl: tuple[str, ...]


@dataclass(frozen=True)
class Document:
    doc_id: str
    title: str
    owner: str
    acl: tuple[str, ...]
    source: str
    sha: str
    chunks: tuple[Chunk, ...]


class CorpusError(Exception):
    pass


def _front_matter(text: str, path: Path) -> tuple[dict, str]:
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    if not m:
        raise CorpusError(f"{path}: missing front matter")
    meta: dict = {}
    for line in m.group(1).splitlines():
        key, _, value = line.partition(":")
        value = value.strip()
        if value.startswith("[") and value.endswith("]"):
            meta[key.strip()] = [v.strip() for v in value[1:-1].split(",") if v.strip()]
        else:
            meta[key.strip()] = value
    return meta, text[m.end():]


def load_document(path: Path) -> Document:
    text = path.read_text(encoding="utf-8")
    meta, body = _front_matter(text, path)
    groups = meta.get("groups")
    if not groups or not isinstance(groups, list):
        raise CorpusError(f"{path}: front matter needs a non-empty groups list")
    if not meta.get("title"):
        raise CorpusError(f"{path}: front matter needs a title")
    doc_id = path.stem
    acl = tuple(sorted(groups))
    chunks = []
    for i, part in enumerate(re.split(r"(?m)^## ", body.strip())):
        if not part.strip():
            continue
        heading, _, content = part.partition("\n")
        content = " ".join(content.split())
        if not content:
            continue
        chunks.append(Chunk(f"{doc_id}#{len(chunks) + 1}", doc_id, len(chunks) + 1, meta["title"],
                            heading.strip(), content, acl))
    if not chunks:
        raise CorpusError(f"{path}: no '## ' sections with text")
    return Document(doc_id, meta["title"], meta.get("owner", ""), acl, str(path),
                    hashlib.sha256(text.encode()).hexdigest()[:16], tuple(chunks))


def load_corpus(directory: str | Path) -> list[Document]:
    paths = sorted(Path(directory).glob("*.md"))
    if not paths:
        raise CorpusError(f"no .md documents in {directory}")
    return [load_document(p) for p in paths]


def load_directory(path: str | Path) -> dict[str, list[str]]:
    """user id -> groups"""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return {u: sorted(v["groups"]) for u, v in data["users"].items()}


def visible(acl: tuple[str, ...] | list[str], groups: list[str]) -> bool:
    """Reference implementation of the access rule, used to check the database policy."""
    return bool(set(acl) & set(groups))
