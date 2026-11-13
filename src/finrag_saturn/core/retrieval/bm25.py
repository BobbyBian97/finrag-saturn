"""BM25 检索结构（F-04）：内置实现，中文双字切分 + 英文/数字词元。零第三方依赖。"""
from __future__ import annotations

import math
import re

_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[._][a-z0-9]+)*%?|[\u4e00-\u9fff]+")


def tokenize(text: str) -> list[str]:
    """金融文本粗粒度分词：CJK 连续串取双字 bigram（单字串保留），英文/数字整体。

    数值（如 10.5%、2025）保持完整词元，保障财报问答的数值召回。
    """
    tokens: list[str] = []
    for match in _TOKEN_RE.finditer(text.lower()):
        token = match.group()
        if "\u4e00" <= token[0] <= "\u9fff":
            if len(token) == 1:
                tokens.append(token)
            else:
                tokens.extend(token[i : i + 2] for i in range(len(token) - 1))
        else:
            tokens.append(token)
    return tokens


class Bm25Index:
    """倒排索引 + Okapi BM25。支持按 chunk_id 集合前置过滤（F-10）。"""

    def __init__(self, *, k1: float = 1.5, b: float = 0.75) -> None:
        self.k1 = k1
        self.b = b
        self._postings: dict[str, dict[str, int]] = {}
        self._doc_len: dict[str, int] = {}
        self._doc_terms: dict[str, list[str]] = {}
        self._total_len = 0

    def __len__(self) -> int:
        return len(self._doc_len)

    def add(self, chunk_id: str, text: str) -> None:
        if chunk_id in self._doc_len:
            self.remove(chunk_id)
        tokens = tokenize(text)
        term_freq: dict[str, int] = {}
        for token in tokens:
            term_freq[token] = term_freq.get(token, 0) + 1
        for term, freq in term_freq.items():
            self._postings.setdefault(term, {})[chunk_id] = freq
        self._doc_len[chunk_id] = len(tokens)
        self._doc_terms[chunk_id] = list(term_freq)
        self._total_len += len(tokens)

    def remove(self, chunk_id: str) -> None:
        for term in self._doc_terms.pop(chunk_id, []):
            posting = self._postings.get(term)
            if posting is None:
                continue
            posting.pop(chunk_id, None)
            if not posting:
                self._postings.pop(term, None)
        self._total_len -= self._doc_len.pop(chunk_id, 0)

    def search(
        self, query: str, *, top_k: int, allowed: set[str] | None = None
    ) -> list[tuple[str, float]]:
        """返回 (chunk_id, score) 降序；allowed 为 None 表示不限制。"""
        if not self._doc_len or top_k <= 0:
            return []
        total_docs = len(self._doc_len)
        avgdl = self._total_len / total_docs if total_docs else 0.0
        if avgdl <= 0:
            return []

        scores: dict[str, float] = {}
        for term in set(tokenize(query)):
            posting = self._postings.get(term)
            if not posting:
                continue
            df = len(posting)
            idf = math.log(1 + (total_docs - df + 0.5) / (df + 0.5))
            for chunk_id, tf in posting.items():
                if allowed is not None and chunk_id not in allowed:
                    continue
                dl = self._doc_len[chunk_id]
                denom = tf + self.k1 * (1 - self.b + self.b * dl / avgdl)
                scores[chunk_id] = scores.get(chunk_id, 0.0) + idf * tf * (self.k1 + 1) / denom

        ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
        return ranked[:top_k]
