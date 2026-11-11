"""纯文本解析（F-01）。M1 实现。"""
from __future__ import annotations

from pathlib import Path

from finrag_saturn.core.protocols import Loader
from finrag_saturn.types import Document


class TextLoader(Loader):
    formats = frozenset({"txt", "md"})

    def load(self, source: str | Path, *, meta: dict | None = None) -> Document:
        raise NotImplementedError("M1 接入纵切实现（FRS-RA-003 第 13 章）")
