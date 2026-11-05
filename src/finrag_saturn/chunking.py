"""Structure-aware text chunking for retrieval and citations."""

from __future__ import annotations

import re

from .loaders.base import LoadedDocument
from .models import ChunkDraft

_PARAGRAPH_RE = re.compile(r"\n\s*\n+")
# Split after Chinese sentence punctuation, hard newlines, or English sentence
# punctuation followed by whitespace. The negative lookbehind keeps decimals
# such as 3.14 intact.
_SENTENCE_RE = re.compile(
    r"(?<=[。！？；])|\n+|(?<=[.!?])(?<!\d\.)\s+|(?<=;)\s+"
)


def _hard_split(text: str, chunk_size: int, chunk_overlap: int) -> list[str]:
    stride = chunk_size - chunk_overlap
    if stride <= 0:
        raise ValueError("chunk_size 必须大于 chunk_overlap")
    chunks: list[str] = []
    start = 0
    length = len(text)
    while start < length:
        end = min(start + chunk_size, length)
        piece = text[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= length:
            break
        start += stride
    return chunks


def _split_sentences(paragraph: str) -> list[str]:
    parts = _SENTENCE_RE.split(paragraph)
    return [part.strip() for part in parts if part and part.strip()]


def _sentence_windows(
    sentences: list[str], chunk_size: int, chunk_overlap: int
) -> list[str]:
    chunks: list[str] = []
    total = len(sentences)
    start = 0
    while start < total:
        end = start
        length = 0
        while end < total:
            addition = len(sentences[end]) + (1 if end > start else 0)
            if end > start and length + addition > chunk_size:
                break
            length += addition
            end += 1

        if end == start:  # Defensive: a sentence larger than chunk_size.
            end += 1

        text = "\n".join(sentences[start:end]).strip()
        if text:
            chunks.append(text)
        if end >= total:
            break

        if chunk_overlap <= 0:
            start = end
            continue

        overlap_start = end
        overlap_length = 0
        while overlap_start > start:
            candidate = len(sentences[overlap_start - 1]) + (1 if overlap_length else 0)
            if overlap_length + candidate > chunk_overlap:
                break
            overlap_length += candidate
            overlap_start -= 1

        next_start = overlap_start if overlap_start > start else start + 1
        start = next_start

    return chunks


def split_text(text: str, *, chunk_size: int, chunk_overlap: int) -> list[str]:
    """Split text into paragraph/sentence-aware chunks with overlap."""
    if chunk_size < 100:
        raise ValueError("chunk_size 不能小于 100")
    if not 0 <= chunk_overlap < chunk_size:
        raise ValueError("chunk_overlap 必须满足 0 <= overlap < chunk_size")

    normalized = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    if not normalized.strip():
        return []

    chunks: list[str] = []
    for paragraph in _PARAGRAPH_RE.split(normalized):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        sentences = _split_sentences(paragraph)
        if not sentences:
            continue
        if any(len(sentence) > chunk_size for sentence in sentences):
            chunks.extend(_hard_split(paragraph, chunk_size, chunk_overlap))
        else:
            chunks.extend(_sentence_windows(sentences, chunk_size, chunk_overlap))
    return chunks


def chunk_loaded_document(
    document: LoadedDocument, *, chunk_size: int, chunk_overlap: int
) -> list[ChunkDraft]:
    """Chunk every loader segment without crossing page/sheet boundaries."""
    drafts: list[ChunkDraft] = []
    for segment in document.segments:
        for piece in split_text(
            segment.text, chunk_size=chunk_size, chunk_overlap=chunk_overlap
        ):
            drafts.append(
                ChunkDraft(
                    text=piece,
                    heading=segment.heading,
                    page=segment.page,
                    sheet=segment.sheet,
                    row_start=segment.row_start,
                    row_end=segment.row_end,
                    metadata=dict(segment.metadata),
                )
            )
    return drafts
