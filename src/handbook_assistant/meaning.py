"""Meaning-based search: find passages that mean the same as the question, even when they use other words
("6 foot 7" and "taller than 6'5\"", "four months ago" and "more than 90 days").

A small embedding model (nomic-embed-text, run by Ollama) turns every passage and every question into a list
of 768 numbers that describe its meaning; passages whose numbers point the same way as the question's are
close in meaning. The model runs on the CPU so the answering model keeps the graphics card.

Setup v4 combines this with keyword search (see `hybrid_search`). Everything here uses Python's standard
library only: the passage vectors are stored as one block of 32-bit floats next to the passages.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
import urllib.request
from array import array
from functools import lru_cache
from pathlib import Path
from typing import Callable

from .passages import PASSAGES_FILE, Passage
from .search import Hit, Index, fuse_rankings

EMBED_URL = "http://127.0.0.1:11434/api/embed"
EMBED_MODEL = "nomic-embed-text"
DOC_PREFIX = "search_document: "      # nomic-embed-text expects these task prefixes
QUERY_PREFIX = "search_query: "
OPTIONS = {"num_gpu": 0}               # CPU only: keeps the answering model on the graphics card
INDEX_FILE = PASSAGES_FILE.with_name("meaning-index.bin")
META_FILE = PASSAGES_FILE.with_name("meaning-index.json")
POOL = 50                              # how far down each ranking to look before combining them

Embedder = Callable[[list[str]], list[list[float]]]


class MeaningIndexMissing(RuntimeError):
    pass


def _unit(v: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def embed(texts: list[str], timeout: int = 600) -> list[list[float]]:
    """Vectors for the given texts from the local embedding model, scaled to length 1."""
    body = json.dumps({"model": EMBED_MODEL, "input": texts, "options": OPTIONS, "keep_alive": "30m"}).encode()
    req = urllib.request.Request(EMBED_URL, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return [_unit(v) for v in json.load(resp)["embeddings"]]


def passage_text(p: Passage) -> str:
    return DOC_PREFIX + p.for_model()


def fingerprint(passages: list[Passage]) -> str:
    h = hashlib.sha256(EMBED_MODEL.encode())
    for p in passages:
        h.update(b"\0" + p.id.encode() + b"\0" + passage_text(p).encode())
    return h.hexdigest()[:16]


class MeaningIndex:
    def __init__(self, ids: list[str], dims: int, vectors: array):
        self.ids, self.dims, self.vectors = ids, dims, vectors

    def search(self, query_vector: list[float], k: int) -> list[tuple[str, float]]:
        d, v = self.dims, self.vectors
        scores = []
        for i, pid in enumerate(self.ids):
            row = v[i * d:(i + 1) * d]
            scores.append((sum(a * b for a, b in zip(query_vector, row)), pid))
        scores.sort(reverse=True)
        return [(pid, s) for s, pid in scores[:k]]


def build(passages: list[Passage], embedder: Embedder = embed, index_file: Path = INDEX_FILE,
          meta_file: Path = META_FILE, batch: int = 16, progress: bool = True) -> MeaningIndex:
    """Embed every passage and save the vectors. About ten minutes for the full handbook on the CPU."""
    vectors = array("f")
    dims = 0
    started = time.time()
    for start in range(0, len(passages), batch):
        chunk = embedder([passage_text(p) for p in passages[start:start + batch]])
        for v in chunk:
            dims = dims or len(v)
            vectors.extend(v)
        if progress and (start // batch) % 10 == 0:
            done = min(start + batch, len(passages))
            print(f"  meaning index: {done}/{len(passages)} passages ({time.time() - started:.0f}s)", flush=True)
    index_file.write_bytes(vectors.tobytes())
    meta_file.write_text(json.dumps({"model": EMBED_MODEL, "dims": dims, "fingerprint": fingerprint(passages),
                                     "ids": [p.id for p in passages]}), encoding="utf-8")
    return MeaningIndex([p.id for p in passages], dims, vectors)


def load(passages: list[Passage], index_file: Path = INDEX_FILE, meta_file: Path = META_FILE) -> MeaningIndex | None:
    """The saved index, or None if it is missing or was built from different passages."""
    try:
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        raw = index_file.read_bytes()
    except (OSError, ValueError):
        return None
    if meta.get("fingerprint") != fingerprint(passages) or meta.get("model") != EMBED_MODEL:
        return None
    vectors = array("f")
    vectors.frombytes(raw)
    if len(vectors) != len(meta["ids"]) * meta["dims"]:
        return None
    return MeaningIndex(meta["ids"], meta["dims"], vectors)


def build_if_needed(passages: list[Passage]) -> str:
    if load(passages) is not None:
        return "Meaning index is up to date."
    print("Building the meaning index (about ten minutes, once).", flush=True)
    build(passages)
    return f"Built the meaning index for {len(passages)} passages."


@lru_cache(maxsize=1)
def _cached(passages_key: int) -> MeaningIndex | None:
    from . import answer
    return load(answer.index().passages)


def hybrid_search(idx: Index, question: str, k: int, extra: str = "",
                  meaning_index: MeaningIndex | None = None, embedder: Embedder = embed) -> list[Hit]:
    """Keyword search and meaning search, combined by rank (reciprocal rank fusion).

    A passage near the top of either list does well; one near the top of both does best.
    """
    mi = meaning_index if meaning_index is not None else _cached(id(idx))
    if mi is None:
        raise MeaningIndexMissing("The meaning-search index isn't built yet. Run: uv run handbook build --meaning")
    keyword_hits = idx.search(question, POOL, extra=extra)
    by_id = {p.id: p for p in idx.passages}
    qv = embedder([QUERY_PREFIX + question])[0]
    meaning_hits = [Hit(by_id[pid], s) for pid, s in mi.search(qv, POOL) if pid in by_id]
    return fuse_rankings([keyword_hits, meaning_hits], k)
