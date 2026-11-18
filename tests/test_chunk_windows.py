"""窗口/重叠/数字守卫（T-WIN-01..07/10）。"""
from __future__ import annotations

import random

import pytest

from finrag_saturn.core.ingest.chunkers import FixedWindowChunker, _split_text
from finrag_saturn.core.ingest.windows import (
    _PROTECTED_RE,
    _token_span_containing,
    split_windows,
)
from finrag_saturn.types import ChunkPolicy, Document

FULLWIDTH_TOKENS = [
    "２０２４年１２月３１日",
    "２０２４年１月１日",
    "１２．５亿元",
    "１２．５％",
    "－１２．５",
    "２０２４．１２．３１",
    "２０２４／１２／３１",
    "２０２４－１２－３１",
    "＄１，２３４．５６",
    "１，２３４，５６７．８９",
    "2024年１２月31日",
    "12．5亿元",
    "２０２４-１２-３１",
]


def _assert_tokens_cover_occurrences(
    pieces, text: str, tokens: list[str]
) -> None:
    for token in tokens:
        offset = 0
        while True:
            start = text.find(token, offset)
            if start < 0:
                break
            end = start + len(token)
            assert any(
                piece.char_start <= start and end <= piece.char_end
                for piece in pieces
            ), f"token {token!r} at {start} was cut"
            offset = start + 1


def test_split_windows_respects_size_and_seq() -> None:
    text = "第一句话。" * 200
    pieces = split_windows(text, size=200, overlap=40)
    assert len(pieces) > 1
    assert all(len(piece.text) <= 200 for piece in pieces)
    assert pieces[-1].char_end == len(text)
    assert [piece.char_start for piece in pieces] == sorted(
        piece.char_start for piece in pieces
    )


def test_token_guard_protects_amount_date_and_thousands() -> None:
    amount = "营业收入12.5亿元"
    text = "x" * 190 + amount
    start = 190
    span, exhausted = _token_span_containing(
        text, start + len("营业收入") + 2, cap=200
    )
    assert not exhausted
    assert span == (start + len("营业收入"), start + len(amount))

    date = "2025年12月31日"
    date_text = "报告期为" + date + "止"
    date_start = date_text.index(date)
    span, _ = _token_span_containing(date_text, date_start + 6, cap=200)
    assert span == (date_start, date_start + len(date))

    thousands = "1,234,567.89"
    money = "金额" + thousands
    money_start = money.index(thousands)
    span, _ = _token_span_containing(money, money_start + 4, cap=200)
    assert span == (money_start, money_start + len(thousands))


def test_window_cut_moves_back_before_amount() -> None:
    token = "12.5亿元"
    text = "x" * 190 + "营业收入" + token + "y" * 100
    pieces = split_windows(text, size=200, overlap=0)
    assert pieces
    # 数值 token 必须完整出现在某一块中（“。”/“.”句读回退不得切开数值）。
    assert any(token in piece.text for piece in pieces)
    for piece in pieces:
        assert not piece.text.endswith("12.5")
        assert not piece.text.endswith("12.5亿")


def test_pathological_token_hard_cut_with_warning() -> None:
    # T-WIN-05：受保护 token 长于窗口时硬切，必须带 warning。
    text = "2025年12月31日" * 5
    pieces = split_windows(text, size=10, overlap=0)
    assert pieces
    assert all(len(piece.text) <= 10 for piece in pieces)
    assert any("protected_token_hard_cut" in piece.warning for piece in pieces)


def test_hard_cut_warning_reaches_anchor() -> None:
    doc = Document(
        id="d",
        corpus_id="c",
        title="数字密集",
        source_uri="n.txt",
        format="txt",
        meta={
            "blocks": [
                {"text": "2025年12月31日" * 5, "page": None, "section": None}
            ]
        },
    )
    policy = ChunkPolicy(
        size=10,
        overlap=0,
        min_chunk_chars=0,
        structure_enable=False,
        context_prefix_enable=False,
    )
    chunks = FixedWindowChunker(policy).chunk(doc)
    assert any(
        "protected_token_hard_cut" in chunk.anchor.get("warnings", [])
        for chunk in chunks
    )


def test_overlap_start_inside_token_moves_to_token_end() -> None:
    token = "2025年12月31日"
    text = "a" * 95 + token + "c" * 200
    pieces = split_windows(text, size=130, overlap=30)
    assert pieces
    assert token in pieces[0].text
    # 第二块起点从 overlap 位置（token 内部）移到 token 末尾。
    assert pieces[1].char_start == 95 + len(token)


def test_no_punctuation_text_fully_covered() -> None:
    text = "数" * 1000
    pieces = split_windows(text, size=200, overlap=0)
    assert pieces
    assert all(len(piece.text) <= 200 for piece in pieces)
    assert pieces[-1].char_end == len(text)
    assert "".join(piece.text for piece in pieces) == text


def test_overlap_clamped_to_half_window() -> None:
    pieces = _split_text(
        "第一句话。" * 200, ChunkPolicy(size=200, overlap=199)
    )
    assert len(pieces) > 1
    assert all(len(piece) <= 200 for piece in pieces)


# ---- M-03：全角数字/分隔符保护 -------------------------------------------


@pytest.mark.parametrize("token", FULLWIDTH_TOKENS)
def test_protected_re_fullmatches_fullwidth_tokens(token: str) -> None:
    assert _PROTECTED_RE.fullmatch(token)


@pytest.mark.parametrize("token", FULLWIDTH_TOKENS)
def test_token_span_guard_fullwidth_positions(token: str) -> None:
    text = "报表说明" + token + "结束"
    start = len("报表说明")
    for pos in range(start + 1, start + len(token)):
        span, exhausted = _token_span_containing(text, pos, cap=200)
        assert not exhausted
        assert span == (start, start + len(token)), (token, pos)


def test_fullwidth_date_and_amount_not_cut() -> None:
    date = "２０２４年１２月３１日"
    amount = "１２．５亿元"
    text = (date + "，营业收入为" + amount + "。") * 12
    pieces = split_windows(text, size=100, overlap=20)
    assert pieces
    _assert_tokens_cover_occurrences(pieces, text, [date, amount])
    assert not any("protected_token_hard_cut" in p.warning for p in pieces)


def test_fullwidth_dot_and_slash_dates_not_cut() -> None:
    tokens = ["２０２４．１２．３１", "２０２４／１２／３１", "２０２４－１２－３１"]
    text = "".join(token + "，本期数据已披露。" for token in tokens) * 6
    pieces = split_windows(text, size=60, overlap=12)
    assert pieces
    _assert_tokens_cover_occurrences(pieces, text, tokens)
    assert not any("protected_token_hard_cut" in p.warning for p in pieces)


def test_mixed_ascii_fullwidth_tokens_not_cut() -> None:
    tokens = ["2024年１２月31日", "12．5亿元", "＄１，２３４．５６"]
    text = "".join(token + "；" for token in tokens) * 10
    pieces = split_windows(text, size=64, overlap=16)
    assert pieces
    _assert_tokens_cover_occurrences(pieces, text, tokens)
    assert not any("protected_token_hard_cut" in p.warning for p in pieces)


def test_fullwidth_window_boundary_fuzz() -> None:
    rng = random.Random(20261117)
    filler = ["报告正文", "公司披露", "详见附注", "本期数据"]
    size = 60
    for _ in range(20):
        parts: list[str] = []
        for _ in range(80):
            if rng.random() < 0.45:
                parts.append(rng.choice(FULLWIDTH_TOKENS))
            else:
                parts.append(rng.choice(filler))
            parts.append(rng.choice("。，；"))
        text = "".join(parts)
        pieces = split_windows(text, size=size, overlap=12)
        assert pieces
        assert all(len(piece.text) <= size for piece in pieces)
        _assert_tokens_cover_occurrences(pieces, text, FULLWIDTH_TOKENS)
        assert not any("protected_token_hard_cut" in p.warning for p in pieces)


# ---- m-03：良性长数字串不得伪报硬切 --------------------------------------


def test_spaced_digit_runs_do_not_emit_hard_cut_warnings() -> None:
    text = "12345 " * 3000
    assert not _PROTECTED_RE.search(text)
    pieces = split_windows(text, size=800, overlap=120)
    assert pieces
    assert all(len(piece.text) <= 800 for piece in pieces)
    assert not any(piece.warning for piece in pieces)
    assert pieces[0].char_start == 0
    assert pieces[-1].char_end == len(text.rstrip())


@pytest.mark.parametrize("size,overlap", [(200, 20), (100, 32), (50, 0)])
def test_spaced_digit_runs_no_warning_all_sizes(size: int, overlap: int) -> None:
    pieces = split_windows("12345 " * 3000, size=size, overlap=overlap)
    assert pieces
    assert all(len(piece.text) <= size for piece in pieces)
    assert not any(piece.warning for piece in pieces)


# ---- m-04：长小数不得在 "." 处切断 ---------------------------------------


def test_long_decimal_not_cut_at_dot() -> None:
    token = "9" * 700 + ".5"
    text = (token + "，") * 4
    pieces = split_windows(text, size=800, overlap=120)
    assert pieces
    assert all(len(piece.text) <= 800 for piece in pieces)
    _assert_tokens_cover_occurrences(pieces, text, [token])
    assert not any(piece.text.endswith(".") for piece in pieces)
    assert not any("protected_token_hard_cut" in p.warning for p in pieces)


def test_long_decimal_spanning_window_boundary_stays_whole() -> None:
    token = "1" * 150 + "." + "2" * 150
    text = (token + "；") * 4
    pieces = split_windows(text, size=320, overlap=60)
    assert pieces
    assert all(len(piece.text) <= 320 for piece in pieces)
    _assert_tokens_cover_occurrences(pieces, text, [token])
    assert not any(piece.text.endswith(".") for piece in pieces)
    assert not any("protected_token_hard_cut" in p.warning for p in pieces)
