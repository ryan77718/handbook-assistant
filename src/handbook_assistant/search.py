"""Find the handbook passages most likely to answer a question.

Keyword search (BM25, the standard search-engine scoring formula). Words in the page
title and section heading count extra. Setup v3 also passes search words suggested by
the model ("freelance" -> "outside employment"), which count about a third as much as the
question's own words.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

from .passages import Passage

STOPWORDS = set("""
a an and are as at be been but by can could do does did for from get got has have
how i if in into is it its me my of on or our should so than that the their them
then there these they this to us was we what when where which who why will with
would you your am any all also about just may might must need want gitlab team member
members
""".split())

K1 = 1.2
B = 0.75
HEADING_WEIGHT = 2   # title and section words are counted this many extra times
EXTRA_WEIGHT = 0.3   # suggested search words count about a third as much as the question's own words


def stem(word: str) -> str:
    """A deliberately small stemmer: plurals and a few common endings."""
    if len(word) <= 3:
        return word
    for suffix, repl in (("ies", "y"), ("sses", "ss"), ("ing", ""), ("ed", ""), ("s", "")):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            if suffix == "s" and word.endswith("ss"):
                return word
            return word[: -len(suffix)] + repl
    return word


def tokens(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return [stem(w) for w in words if w not in STOPWORDS]


@dataclass
class Hit:
    passage: Passage
    score: float


class Index:
    def __init__(self, passages: list[Passage]):
        self.passages = passages
        self.docs: list[Counter] = []
        for p in passages:
            heading_words = tokens(p.page_title + " " + p.section)
            counts = Counter(tokens(p.text))
            for w in heading_words:
                counts[w] += HEADING_WEIGHT
            self.docs.append(counts)
        self.lengths = [sum(d.values()) for d in self.docs]
        self.avg_len = sum(self.lengths) / max(len(self.lengths), 1)
        df: Counter = Counter()
        for d in self.docs:
            df.update(d.keys())
        n = len(self.docs)
        self.idf = {w: math.log(1 + (n - c + 0.5) / (c + 0.5)) for w, c in df.items()}

    def search(self, question: str, k: int = 5, extra: str = "", extra_weight: float = EXTRA_WEIGHT) -> list[Hit]:
        """Top k passages for the question. `extra` holds suggested search words; they count
        `extra_weight` as much as the question's own words."""
        weights = {w: 1.0 for w in tokens(question)}
        for w in tokens(extra):
            weights.setdefault(w, extra_weight)
        scored = []
        for i, doc in enumerate(self.docs):
            s = 0.0
            for w, weight in weights.items():
                tf = doc.get(w)
                if not tf:
                    continue
                norm = tf + K1 * (1 - B + B * self.lengths[i] / self.avg_len)
                s += weight * self.idf[w] * tf * (K1 + 1) / norm
            if s > 0:
                scored.append((s, i))
        scored.sort(reverse=True)
        return [Hit(self.passages[i], s) for s, i in scored[:k]]


RRF_K = 60   # the usual constant for reciprocal rank fusion; not tuned on the test questions


def fuse_rankings(rankings: list[list[Hit]], k: int, rrf_k: int = RRF_K) -> list[Hit]:
    """Combine several ranked lists into one (reciprocal rank fusion): each list gives a passage
    1 / (rrf_k + its rank), and the totals decide the order. Scores from different methods
    can't be compared directly; ranks can."""
    totals: dict[str, float] = {}
    passages: dict[str, Passage] = {}
    for hits in rankings:
        for rank, hit in enumerate(hits, start=1):
            pid = hit.passage.id
            totals[pid] = totals.get(pid, 0.0) + 1.0 / (rrf_k + rank)
            passages.setdefault(pid, hit.passage)
    order = sorted(totals, key=lambda pid: (-totals[pid], pid))
    return [Hit(passages[pid], totals[pid]) for pid in order[:k]]
