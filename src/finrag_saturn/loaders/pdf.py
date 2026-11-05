"""PDF loader built on pypdf with per-page citations."""

from __future__ import annotations

import io
import re
from pathlib import Path

from pypdf import PdfReader

from ..errors import IngestionError
from .base import LoadedDocument, LoadedSegment


def _clean_page_text(text: str) -> str:
    text = text.replace("\x00", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


class PdfLoader:
    extensions = (".pdf",)

    def load(self, data: bytes, filename: str) -> LoadedDocument:
        try:
            reader = PdfReader(io.BytesIO(data))
            if reader.is_encrypted:
                try:
                    if reader.decrypt("") == 0:
                        raise IngestionError("PDF 已加密，且无法使用空密码解密")
                except IngestionError:
                    raise
                except Exception as exc:
                    raise IngestionError("PDF 已加密，无法解密") from exc
            page_count = len(reader.pages)
        except IngestionError:
            raise
        except Exception as exc:
            raise IngestionError(f"无法读取 PDF：{exc}") from exc

        segments: list[LoadedSegment] = []
        for page_number, page in enumerate(reader.pages, start=1):
            try:
                text = _clean_page_text(page.extract_text() or "")
            except Exception as exc:
                raise IngestionError(f"PDF 第 {page_number} 页解析失败：{exc}") from exc
            if text:
                segments.append(
                    LoadedSegment(
                        text=text,
                        page=page_number,
                        metadata={"format": "pdf", "kind": "page"},
                    )
                )

        if not segments:
            raise IngestionError(
                "PDF 未提取到文本；可能是扫描件，当前版本不支持 OCR。"
            )

        metadata_title = ""
        try:
            if reader.metadata and reader.metadata.title:
                metadata_title = str(reader.metadata.title).strip()
        except Exception:
            metadata_title = ""

        return LoadedDocument(
            title=metadata_title or Path(filename).stem,
            file_type="pdf",
            segments=segments,
            metadata={"format": "pdf", "page_count": page_count},
        )
