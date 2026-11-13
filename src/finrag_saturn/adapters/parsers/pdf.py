"""PDF 解析（F-01/F-02，R-01 主战场）。一期 pypdf 逐页抽取；多引擎位见设计书 4.1。"""
from __future__ import annotations

from pathlib import Path

from pypdf import PdfReader

from finrag_saturn.adapters.parsers.common import build_document, make_block
from finrag_saturn.core.protocols import Loader
from finrag_saturn.types import Document


class PdfLoader(Loader):
    formats = frozenset({"pdf"})

    def load(self, source: str | Path, *, meta: dict | None = None) -> Document:
        p = Path(source)
        reader = PdfReader(str(p))
        blocks: list[dict] = []
        texts: list[str] = []
        for page_no, page in enumerate(reader.pages, start=1):
            try:
                text = page.extract_text() or ""
            except Exception:  # noqa: BLE001 - 单页损坏不阻断整篇解析
                text = ""
            text = "\n".join(line.strip() for line in text.splitlines() if line.strip())
            if text:
                blocks.append(make_block(text, page=page_no))
                texts.append(text)

        doc = build_document(p, "pdf", meta=meta)
        doc.meta["blocks"] = blocks
        doc.meta["text"] = "\n\n".join(texts)
        doc.meta["page_count"] = len(reader.pages)
        if not texts:
            # 扫描件无文本层：状态将置 failed，供解析质量报告统计（F-09/R-01）
            doc.meta["warning"] = "no_text_extracted"
        return doc
