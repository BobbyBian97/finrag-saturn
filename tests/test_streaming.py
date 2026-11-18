"""流式生成（T0-5）：事件模型、[[NO_EVIDENCE]] 跨分片扫描、流式拒答语义。

流式单测不依赖 Ollama/真实 LLM：FakeChat 以生成器 yield 分片。
"""
from __future__ import annotations

import pytest

from finrag_saturn.core.generation.answer import GroundedGenerator
from finrag_saturn.core.generation.refusal import (
    NO_EVIDENCE_MARKER,
    REASON_EMPTY,
    REASON_LOW_SCORE,
    REASON_NO_BASIS,
    RefusalPolicy,
    build_refusal_message,
)
from finrag_saturn.core.generation.streaming import (
    EVT_DELTA,
    EVT_DONE,
    EVT_REFUSAL,
    MarkerStreamScanner,
    StreamEvent,
)
from finrag_saturn.types import Chunk, RetrievalHit


class StreamFakeChat:
    """记录调用与关闭的流式替身；pieces 为增量分片序列。

    closed=True 表示底层生成器被中途关闭（拒答中止/消费方断开）；
    finished=True 表示正常跑完；consumed_after_close 统计关闭后仍被拉取的分片。
    """

    def __init__(self, pieces: list[str]) -> None:
        self.pieces = pieces
        self.calls: list[list] = []
        self.closed = False
        self.finished = False
        self.consumed_after_close = 0

    def chat(self, messages, *, stream: bool = False):
        self.calls.append(list(messages))
        assert stream is True, "generate_stream 必须以 stream=True 调用"
        return self._stream()

    def _stream(self):
        self.closed = False
        self.finished = False
        try:
            for piece in self.pieces:
                if self.closed:
                    self.consumed_after_close += 1
                yield piece
            self.finished = True
        except GeneratorExit:
            self.closed = True
            raise


class StringFakeChat:
    """忽略 stream 标志、直接返回完整文本的替身（防御路径）。"""

    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.calls: list[list] = []

    def chat(self, messages, *, stream: bool = False):
        self.calls.append(list(messages))
        return self.reply


def _hit(
    chunk_id: str,
    text: str,
    doc_id: str = "d1",
    *,
    raw_score: float | None = None,
    raw_route: str = "",
) -> RetrievalHit:
    return RetrievalHit(
        chunk=Chunk(
            id=chunk_id,
            doc_id=doc_id,
            seq=0,
            text=text,
            page=3,
            section="经营情况",
            anchor={"title": f"标题-{doc_id}"},
        ),
        score=1.0,
        raw_score=raw_score,
        raw_route=raw_route,
    )


def _run(generator) -> tuple[list[StreamEvent], StreamEvent]:
    events = list(generator)
    assert events, "事件序列不得为空"
    terminal = events[-1]
    assert terminal.kind in {EVT_REFUSAL, EVT_DONE}
    return events, terminal


def _delta_text(events: list[StreamEvent]) -> str:
    return "".join(e.text for e in events if e.kind == EVT_DELTA)


# ---------------------------------------------------------------------------
# 扫描器：跨分片标记
# ---------------------------------------------------------------------------

def test_scanner_splits_marker_across_pieces() -> None:
    scanner = MarkerStreamScanner()
    first = scanner.feed("[[NO_E")
    # 半截标记被尾缓冲扣住，未放行任何字符。
    assert first.text == "" and first.marker_hit is False
    second = scanner.feed("VIDENCE]]")
    assert second.text == "" and second.marker_hit is True
    assert scanner.has_substantive() is False
    assert scanner.flush() == ""


def test_scanner_marker_after_content_keeps_content() -> None:
    scanner = MarkerStreamScanner()
    first = scanner.feed("营业收入12.5亿元[1]。")
    assert first.text == "营业收入12.5亿元[1]。"
    assert first.marker_hit is False
    hit = scanner.feed(NO_EVIDENCE_MARKER)
    assert hit.marker_hit is True and hit.text == ""
    joined = first.text + hit.text
    assert "[[NO_E" not in joined and NO_EVIDENCE_MARKER not in joined
    assert scanner.has_substantive() is True
    assert scanner.flush() == ""


def test_scanner_marker_first_aborts_without_leak() -> None:
    scanner = MarkerStreamScanner()
    a = scanner.feed("  \n[[")
    assert a.text == "  \n"  # 无标记前缀可扣的正文照常放行
    b = scanner.feed("NO_EVI")
    assert b.text == ""
    c = scanner.feed("DENCE]]")
    assert c.marker_hit is True
    assert scanner.has_substantive() is False
    assert scanner.flush() == ""


def test_scanner_releases_partial_marker_at_stream_end() -> None:
    scanner = MarkerStreamScanner()
    out = [scanner.feed("[[NO_E").text, scanner.feed("VIDEN").text]
    # "[[NO_EVIDEN" 仍是标记可能前缀，被扣住；流在此结束则 flush 按原文放行。
    assert "".join(out) == ""
    assert scanner.flush() == "[[NO_EVIDEN"
    assert scanner.marker_count == 0


def test_scanner_strips_multiple_markers() -> None:
    scanner = MarkerStreamScanner()
    out = scanner.feed(f"答案{NO_EVIDENCE_MARKER}后半")
    assert out.marker_hit is True
    assert out.text == "答案后半"
    assert scanner.marker_count == 1


def test_scanner_tail_holdback_only_for_marker_prefix() -> None:
    scanner = MarkerStreamScanner()
    result = scanner.feed("正常文字[[X")
    # "[[X" 第三字符已与标记分叉，不可能再扩展为标记，整体放行。
    assert result.text == "正常文字[[X"
    assert result.marker_hit is False
    assert scanner.flush() == ""


# ---------------------------------------------------------------------------
# GroundedGenerator.generate_stream
# ---------------------------------------------------------------------------

def test_generate_stream_happy_path_deltas_then_done() -> None:
    chat = StreamFakeChat(["营业收入为12.5亿元[1]，", "净利润为3.2亿元。"])
    generator = GroundedGenerator(chat=chat, disclaimer="仅供参考")
    hits = [_hit("a", "营业收入12.5亿元"), _hit("b", "净利润3.2亿元")]

    events, terminal = _run(generator.generate_stream("营业收入和净利润？", hits))

    assert terminal.kind == EVT_DONE
    answer = terminal.answer
    assert answer is not None and answer.refused is False
    assert _delta_text(events) == "营业收入为12.5亿元[1]，净利润为3.2亿元。"
    assert answer.content == "营业收入为12.5亿元[1]，净利润为3.2亿元。"
    assert [c.doc_id for c in answer.citations] == ["d1"]
    assert answer.latency_ms is not None
    assert len(answer.evidence) <= 3
    assert chat.finished is True


def test_generate_stream_marker_split_across_pieces_refuses() -> None:
    # 标记被 SSE 分片切断且先于任何实质内容：拒答 + 中止生成。
    chat = StreamFakeChat(["[[NO_E", "VIDENCE]]", "这本不该出现"])
    generator = GroundedGenerator(chat=chat)
    hits = [_hit("a", "资料")]

    events, terminal = _run(generator.generate_stream("q", hits))

    assert terminal.kind == EVT_REFUSAL
    answer = terminal.answer
    assert answer is not None
    assert answer.refused is True and answer.refusal_reason == REASON_NO_BASIS
    # 无任何 delta（半截标记未泄露）、中止后未继续消费后续分片。
    assert _delta_text(events) == ""
    assert NO_EVIDENCE_MARKER not in answer.content
    assert answer.content == build_refusal_message(hits)
    assert chat.closed is True
    assert chat.consumed_after_close == 0
    assert len(answer.evidence) == 1


def test_generate_stream_marker_before_content_refuses() -> None:
    chat = StreamFakeChat(["[[", "NO_EVIDENCE]]", "之后的内容被中止，不会生成"])
    generator = GroundedGenerator(chat=chat)
    events, terminal = _run(generator.generate_stream("q", [_hit("a", "资料")]))
    assert terminal.kind == EVT_REFUSAL
    assert _delta_text(events) == ""
    assert chat.closed is True


def test_generate_stream_marker_after_content_strips_keeps_answer() -> None:
    chat = StreamFakeChat(
        ["营业收入为12.5亿元[1]。", "[[NO_E", "VIDENCE]]", "（以上为依据）"]
    )
    generator = GroundedGenerator(chat=chat)
    hits = [_hit("a", "营业收入12.5亿元")]

    events, terminal = _run(generator.generate_stream("营业收入？", hits))

    assert terminal.kind == EVT_DONE
    answer = terminal.answer
    assert answer is not None and answer.refused is False
    assert NO_EVIDENCE_MARKER not in _delta_text(events)
    assert answer.content == "营业收入为12.5亿元[1]。（以上为依据）"
    assert [c.doc_id for c in answer.citations] == ["d1"]


def test_generate_stream_threshold_refusal_before_first_piece() -> None:
    chat = StreamFakeChat(["不该被调用"])
    generator = GroundedGenerator(
        chat=chat, refusal=RefusalPolicy(min_score=2.0)
    )
    events, terminal = _run(
        generator.generate_stream(
            "q", [_hit("a", "资料", "d1", raw_score=0.1, raw_route="vector")]
        )
    )
    assert terminal.kind == EVT_REFUSAL
    answer = terminal.answer
    assert answer is not None
    assert answer.refusal_reason == REASON_LOW_SCORE
    assert chat.calls == []  # 首个分片前已拒答，不触发生成
    assert _delta_text(events) == ""


def test_generate_stream_empty_hits_refuses_without_generation() -> None:
    chat = StreamFakeChat(["不该被调用"])
    generator = GroundedGenerator(chat=chat)
    _, terminal = _run(generator.generate_stream("q", []))
    assert terminal.answer is not None
    assert terminal.answer.refusal_reason == REASON_EMPTY
    assert chat.calls == []


def test_generate_stream_whitespace_then_marker_refuses() -> None:
    chat = StreamFakeChat(["\n", "  [[NO_E", "VIDENCE]]"])
    generator = GroundedGenerator(chat=chat)
    events, terminal = _run(generator.generate_stream("q", [_hit("a", "资料")]))
    assert terminal.kind == EVT_REFUSAL
    # 允许空白 delta 先行（不含任何标记字符），但无实质内容泄漏。
    assert _delta_text(events).strip() == ""
    assert terminal.answer is not None
    assert terminal.answer.refused is True


def test_generate_stream_provider_returns_string_degrades() -> None:
    # Provider 忽略 stream 标志返回完整文本：按单分片处理。
    chat = StringFakeChat(f"答案内容{NO_EVIDENCE_MARKER}")
    generator = GroundedGenerator(chat=chat)
    events, terminal = _run(generator.generate_stream("q", [_hit("a", "资料")]))
    assert terminal.kind == EVT_DONE
    answer = terminal.answer
    assert answer is not None
    assert answer.content == "答案内容"


def test_generate_stream_consumer_close_releases_provider() -> None:
    chat = StreamFakeChat(["第一段", "第二段", "第三段"])
    generator = GroundedGenerator(chat=chat)
    stream = generator.generate_stream("q", [_hit("a", "资料")])
    next(stream)
    stream.close()  # 消费方提前关闭（客户端断开）
    assert chat.closed is True


def test_generate_stream_provider_error_propagates() -> None:
    class FailingChat:
        def chat(self, messages, *, stream: bool = False):
            def _gen():
                yield "第一段"
                raise RuntimeError("provider timed out")
            return _gen()

    generator = GroundedGenerator(chat=FailingChat())
    with pytest.raises(RuntimeError):
        list(generator.generate_stream("q", [_hit("a", "资料")]))
