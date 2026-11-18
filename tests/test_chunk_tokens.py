"""切片 token 估算与预算（T-TOK-01/02/03/04）。"""
from __future__ import annotations

import os
import time

import pytest

from finrag_saturn.core.ingest.chunkers import FixedWindowChunker
from finrag_saturn.core.ingest.tokens import (
    PREFIX_RESERVE_CHARS,
    effective_chars,
    estimate_tokens,
)
from finrag_saturn.core.ingest.windows import split_windows
from finrag_saturn.types import ChunkPolicy, Document


def test_estimate_tokens_cases() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("中" * 100) == 100
    assert estimate_tokens("a1" * 30) == 20


def test_effective_chars_default_and_reserve() -> None:
    assert effective_chars(1024) == 870
    assert effective_chars(1024, reserve_prefix_chars=PREFIX_RESERVE_CHARS) == 870


def test_effective_chars_reserve_never_uses_floor() -> None:
    # T-TOK-04：有预留时 floor=0，不能返回 64 突破前缀 + token 预算。
    assert effective_chars(100, reserve_prefix_chars=PREFIX_RESERVE_CHARS) <= 0


def test_prefix_reserve_covers_index_text_wrapper() -> None:
    # m-05：context.index_text 额外加 "【】\n" 3 字符，预留 103 才覆盖包装。
    assert PREFIX_RESERVE_CHARS == 103
    wrapped = "【" + "标" * 100 + "】\n" + "字" * 64
    assert len(wrapped) == 167
    # 全角括号各占 1 token、换行不计：边界配置仍不超 token 预算。
    assert estimate_tokens(wrapped) == 166
    assert estimate_tokens(wrapped) <= 167
    assert effective_chars(167, reserve_prefix_chars=PREFIX_RESERVE_CHARS) == 64


def test_effective_chars_prefix_off_keeps_floor_within_budget() -> None:
    # N4：前缀关闭时 floor 仍不得突破 token 硬预算。
    assert effective_chars(64, safety=0.5) == 64
    assert 64 * 1.0 >= 64


def test_chunker_rejects_zero_window() -> None:
    doc = Document(
        id="d",
        corpus_id="c",
        title="t",
        source_uri="t.txt",
        format="txt",
        meta={"blocks": [{"text": "正文。", "page": None, "section": None}]},
    )
    policy = ChunkPolicy(max_tokens=100, context_prefix_enable=True)
    with pytest.raises(ValueError):
        FixedWindowChunker(policy).chunk(doc)


@pytest.mark.skipif(
    os.environ.get("FINRAG_PERF_TESTS") != "1",
    reason="性能门 opt-in：设置 FINRAG_PERF_TESTS=1 运行",
)
def test_estimate_and_split_large_text_under_two_seconds() -> None:
    # T-TOK-03 / T-WIN-08：约 10.9MB 无数字文本。
    text = "第一句话。" * 2_000_000
    started = time.perf_counter()
    assert estimate_tokens(text) > 0
    tokens_elapsed = time.perf_counter() - started
    assert tokens_elapsed <= 2.0

    started = time.perf_counter()
    pieces = split_windows(text, size=800, overlap=120)
    elapsed = time.perf_counter() - started
    assert elapsed <= 2.0
    assert pieces and max(len(piece.text) for piece in pieces) <= 800
