"""Pure-Python BM25 index used for lexical retrieval."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence

from .tokenization import tokenize


class BM25Index:
    """An in-memory Okapi BM25 index over ``(chunk_id, text)`` pairs."""

    def __init__(
        self,
        documents: Iterable[tuple[int, str]],
        *,
        k1: float = 1.5,
        b: float = 0.75,
    ) -> None:
        self.k1 = k1
        self.b = b
        self._postings: dict[str, dict[int, int]] = defaultdict(dict)
        self._doc_len: dict[int, int] = {}

        for chunk_id, text in documents:
            tokens = tokenize(text)
            if not tokens:
                continue
            self._doc_len[chunk_id] = len(tokens)
            for token, frequency in Counter(tokens).items():
                self._postings[token][chunk_id] = frequency

        self._size = len(self._doc_len)
        self._avgdl = sum(self._doc_len.values()) / self._size if self._size else 0.0

    def __len__(self) -> int:
        return self._size

    def search(self, query_tokens: Sequence[str], limit: int) -> list[tuple[int, float]]:
        """Return ``(chunk_id, score)`` pairs sorted by score descending."""
        if limit <= 0 or not self._size:
            return []

        scores: dict[int, float] = defaultdict(float)
        seen: set[str] = set()
        for token in query_tokens:
            if token in seen:
                continue
            seen.add(token)
            postings = self._postings.get(token)
            if not postings:
                continue
            document_frequency = len(postings)
            idf = math.log(
                1 + (self._size - document_frequency + 0.5) / (document_frequency + 0.5)
            )
            for chunk_id, term_frequency in postings.items():
                document_length = self._doc_len[chunk_id]
                denominator = term_frequency + self.k1 * (
                    1 - self.b + self.b * document_length / self._avgdl
                )
                scores[chunk_id] += idf * (term_frequency * (self.k1 + 1)) / denominator

        ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
        return ranked[:limit]
