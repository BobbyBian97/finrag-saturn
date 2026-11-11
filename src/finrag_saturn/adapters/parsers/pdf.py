"""PDF 解析（F-01/F-02，R-01 主战场）。一期 pypdf；多引擎位见设计书 4.1。"""
from __future__ import annotations

from pathlib import Path

from finrag_saturn.core.protocols import Loader
from finrag_saturn.types import Document


class PdfLoader(Loader):
    formats = frozenset({"pdf"})

    def load(self, source: str | Path, *, meta: dict | None = None) -> Document:
        raise NotImplementedError("M1 接入纵切实现（FRS-RA-003 第 13 章）")
