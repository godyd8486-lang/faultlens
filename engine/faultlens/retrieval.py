"""BM25 retrieval over the fault library and the case store.

A small, dependency-free BM25 implementation. Korean text is handled by splitting
on whitespace after stripping punctuation and by indexing Hangul *bigrams*, so that
"진동이" matches "진동" and compound nouns in the middle of a phrase are still
retrieved. No stemming, no external model: the point is that the retrieval quality
is reproducible and inspectable rather than hidden in an embedding service.
"""

from __future__ import annotations

import math
import re
from collections import Counter

_TOKEN = re.compile(r"[0-9a-zA-Z가-힣]+")


def tokenize(text: str) -> list[str]:
    """Lower-cased words plus Hangul bigrams (for partial-syllable matching)."""
    tokens: list[str] = []
    for raw in _TOKEN.findall(text.lower()):
        tokens.append(raw)
        # bigrams for Hangul runs, keeps "진동이" contributing to "진동"
        hangul = re.sub(r"[^가-힣]", "", raw)
        if len(hangul) >= 2:
            tokens.extend(hangul[i:i + 2] for i in range(len(hangul) - 1))
        # latin words: 4-gram prefix helps with abbreviations like "temp"
        ascii_part = re.sub(r"[^a-z0-9]", "", raw)
        if len(ascii_part) >= 5:
            tokens.append(ascii_part[:5])
    return tokens


class BM25:
    def __init__(self, docs: list[str], k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.docs = [tokenize(d) for d in docs]
        self.N = max(len(self.docs), 1)
        self.avgdl = sum(len(d) for d in self.docs) / self.N
        self.freqs = [Counter(d) for d in self.docs]
        df: Counter = Counter()
        for f in self.freqs:
            df.update(set(f))
        self.idf = {t: math.log(1 + (self.N - n + 0.5) / (n + 0.5)) for t, n in df.items()}

    def scores(self, query: str) -> list[float]:
        q = tokenize(query)
        out = []
        for f in self.freqs:
            dl = sum(f.values())
            s = 0.0
            for t in q:
                if t not in f:
                    continue
                idf = self.idf.get(t, 0.0)
                tf = f[t]
                s += idf * (tf * (self.k1 + 1)) / (tf + self.k1 * (1 - self.b + self.b * dl / self.avgdl))
            out.append(s)
        return out


def rank(query: str, docs: list[str], top_k: int = 5) -> list[tuple[int, float]]:
    """Return [(doc_index, score)] sorted by score, best first."""
    bm = BM25(docs)
    scores = bm.scores(query)
    order = sorted(range(len(docs)), key=lambda i: scores[i], reverse=True)
    return [(i, scores[i]) for i in order[:top_k] if scores[i] > 0]
