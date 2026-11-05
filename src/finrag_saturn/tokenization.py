"""Dependency-free tokenization for Chinese and English finance text."""

from __future__ import annotations

import re
import unicodedata

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")
_ASCII_RE = re.compile(r"[a-z][a-z0-9_]*|\d[\d,]*(?:\.\d+)?%?")


def normalize_text(text: str) -> str:
    """Normalize width and case while preserving finance numbers."""
    return unicodedata.normalize("NFKC", text).lower()


def _cjk_tokens(run: str) -> list[str]:
    if len(run) == 1:
        return [run]
    return [run[start : start + 2] for start in range(len(run) - 1)]


def tokenize(text: str) -> list[str]:
    """Split text into ASCII words/numbers and overlapping CJK bigrams.

    Chinese word segmentation is intentionally avoided to keep the package
    dependency-free. Bigrams are a reasonable recall-oriented fallback for
    finance terms and can be replaced by a domain tokenizer later.
    """
    if not text:
        return []

    normalized = normalize_text(text)
    tokens: list[str] = []
    position = 0
    for match in _CJK_RE.finditer(normalized):
        if match.start() > position:
            tokens.extend(_ASCII_RE.findall(normalized[position : match.start()]))
        tokens.extend(_cjk_tokens(match.group(0)))
        position = match.end()
    if position < len(normalized):
        tokens.extend(_ASCII_RE.findall(normalized[position:]))
    return tokens
