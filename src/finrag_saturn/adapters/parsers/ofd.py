"""OFD 解析：一期不支持（FRS-RA-003 4.1），显式抛错，不假装支持。"""
from __future__ import annotations

from pathlib import Path

from finrag_saturn.core.exceptions import UnsupportedFormatError
from finrag_saturn.core.protocols import Loader
from finrag_saturn.types import Document


class OfdLoader(Loader):
    formats = frozenset({"ofd"})

    def preflight(self) -> None:
        """登记前预检：格式明确不支持时立即拒绝，不留下 PENDING 文档行。"""
        raise UnsupportedFormatError(
            "OFD 格式一期不支持（FRS-RA-003 4.1），待二期评估解析方案"
        )

    def load(self, source: str | Path, *, meta: dict | None = None) -> Document:
        raise UnsupportedFormatError(
            "OFD 格式一期不支持（FRS-RA-003 4.1），待二期评估解析方案"
        )
