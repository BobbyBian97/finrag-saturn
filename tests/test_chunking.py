import pytest

from finrag_saturn.chunking import chunk_loaded_document, split_text
from finrag_saturn.loaders.base import LoadedDocument, LoadedSegment


def test_short_text_single_chunk() -> None:
    chunks = split_text("第一句。第二句！第三句？", chunk_size=100, chunk_overlap=10)
    assert chunks == ["第一句。\n第二句！\n第三句？"]


def test_paragraphs_are_not_merged() -> None:
    chunks = split_text("段落一内容。\n\n段落二内容。", chunk_size=100, chunk_overlap=10)
    assert len(chunks) == 2


def test_chunk_size_respected_and_overlap_present() -> None:
    sentences = [f"第{index}句话内容为营业收入相关的说明。" for index in range(1, 13)]
    text = "".join(sentences)
    chunks = split_text(text, chunk_size=100, chunk_overlap=30)
    assert len(chunks) > 1
    assert all(len(chunk) <= 100 for chunk in chunks)
    assert chunks[1].startswith(sentences[4][:10])


def test_long_sentence_hard_split() -> None:
    text = "营" * 250
    chunks = split_text(text, chunk_size=100, chunk_overlap=10)
    assert [len(chunk) for chunk in chunks] == [100, 100, 70]
    assert chunks[1].startswith(chunks[0][-10:])


def test_invalid_parameters() -> None:
    with pytest.raises(ValueError):
        split_text("text", chunk_size=50, chunk_overlap=10)
    with pytest.raises(ValueError):
        split_text("text", chunk_size=100, chunk_overlap=100)


def test_loaded_document_does_not_cross_segments() -> None:
    document = LoadedDocument(
        title="测试",
        file_type="pdf",
        segments=[
            LoadedSegment(text="第一页内容。", page=1, heading="概述"),
            LoadedSegment(text="第二页内容。", page=2, heading="财务"),
        ],
    )
    drafts = chunk_loaded_document(document, chunk_size=100, chunk_overlap=10)
    assert len(drafts) == 2
    assert drafts[0].page == 1
    assert drafts[0].heading == "概述"
    assert drafts[1].page == 2
    assert drafts[1].heading == "财务"
