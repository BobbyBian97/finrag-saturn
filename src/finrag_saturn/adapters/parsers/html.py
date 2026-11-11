"""HTML 解析（F-01，公告/舆情）。M1 实现。"""
from __future__ import annotations

from pathlib import Path

from finrag_saturn.core.protocols import Loader
from finrag_saturn.types import Document


class HtmlLoader(Loader):
    formats = frozenset({"html", "htm"})

    def load(self, source: str | Path, *, meta: dict | None = None) -> Document:
        raise NotImplementedError("M1 接入纵切实现（FRS-RA-003 第 13 章）")
