"""受控生成（F-06/F-08）：拒答判定 → 提示词构建 → 生成 → 引用对齐。

非流式 ``generate`` 与流式 ``generate_stream``（T0-5）共用拒答/提示词/引用
逻辑，仅生成消费方式不同。
"""
from __future__ import annotations

import time
from collections.abc import Iterator, Sequence

from finrag_saturn.core.generation.budget import fit_context
from finrag_saturn.core.generation.citations import CitationBuilder
from finrag_saturn.core.generation.prompts import build_qa_prompt
from finrag_saturn.core.generation.refusal import (
    NO_EVIDENCE_MARKER,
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
from finrag_saturn.core.protocols import ChatProvider, Generator
from finrag_saturn.observability import monitor
from finrag_saturn.types import Answer, ChatMessage, RetrievalHit


class GroundedGenerator(Generator):
    """Generator 实现：强制引用对齐与拒答，任何异常路径都不编造答案。"""

    def __init__(
        self,
        *,
        chat: ChatProvider,
        refusal: RefusalPolicy | None = None,
        citations: CitationBuilder | None = None,
        disclaimer: str = "",
        prefix_enabled: bool = True,
        max_context_chars: int | None = None,
    ) -> None:
        self.chat = chat
        self.refusal = refusal or RefusalPolicy()
        self.citations = citations or CitationBuilder()
        self.disclaimer = disclaimer
        self.prefix_enabled = prefix_enabled
        self.max_context_chars = max_context_chars

    def generate(
        self,
        question: str,
        hits: Sequence[RetrievalHit],
        history: Sequence[ChatMessage] | None = None,
    ) -> Answer:
        started = time.perf_counter()
        # P0-5：预算裁剪后的 hits 同时用于提示词与 CitationBuilder；重叠只在
        # 渲染文本中裁剪，Citation snippet 仍取原 chunk。
        fitted = fit_context(
            hits,
            max_chars=self.max_context_chars,
            prefix_enabled=self.prefix_enabled,
        )
        hits = fitted.hits
        with monitor.span("generation.refusal_check", hits=len(hits)) as span:
            refused, reason = self.refusal.should_refuse(question, hits)
            span.set_attribute("refused", refused)
        if refused:
            return self._refuse(hits, reason, started)

        messages = build_qa_prompt(
            question,
            hits,
            history,
            disclaimer=self.disclaimer,
            prefix_enabled=self.prefix_enabled,
            material_texts=fitted.render_texts,
        )
        with monitor.span(
            "generation.llm", messages=len(messages), hits=len(hits)
        ) as span:
            output = self.chat.chat(messages, stream=False)
            content = output if isinstance(output, str) else "".join(output)
            span.set_attribute("chars", len(content))

        with monitor.span("generation.refusal_check_answer") as span:
            should_refuse = self.refusal.should_refuse_answer(content)
            span.set_attribute("refused", should_refuse)
        if should_refuse:
            return self._refuse(hits, REASON_NO_BASIS, started)

        content = content.replace(NO_EVIDENCE_MARKER, "")
        if not content.strip():
            # 模型返回空/纯空白：不是有效答案，按无依据拒答，避免把空回答
            # 连同全部引用一起持久化为成功结果。
            return self._refuse(hits, REASON_NO_BASIS, started)
        with monitor.span("generation.citations", hits=len(hits)) as span:
            content, citations = self.citations.align(content, hits)
            span.set_attribute("citations", len(citations))
        return Answer(
            content=content.strip(),
            citations=citations,
            refused=False,
            evidence=list(hits),
            latency_ms=(time.perf_counter() - started) * 1000,
        )

    def generate_stream(
        self,
        question: str,
        hits: Sequence[RetrievalHit],
        history: Sequence[ChatMessage] | None = None,
    ) -> Iterator[StreamEvent]:
        """流式受控生成（T0-5）。

        事件序列：``delta*`` → ``refusal`` 或 ``done``（二者其一为终止事件）。
        - 分数阈值拒答（should_refuse）在首个分片前完成，不触发生成；
        - 生成端 [[NO_EVIDENCE]] 跨分片检测：标记先于任何实质内容出现时
          立即中止底层流并返回拒答（不泄露半截标记）；正文已流出后出现
          标记仅剥除、保留答案（与非流式 should_refuse_answer 对齐）；
        - 结束后用 CitationBuilder.align 对齐引用，组装 Answer
          （evidence 取前 3）。
        """
        started = time.perf_counter()
        fitted = fit_context(
            hits,
            max_chars=self.max_context_chars,
            prefix_enabled=self.prefix_enabled,
        )
        hits = fitted.hits
        # 拒答判定基于检索原始分（T0-2 口径：本分支沿用 score 字段语义）。
        with monitor.span("generation.refusal_check", hits=len(hits)) as span:
            refused, reason = self.refusal.should_refuse(question, hits)
            span.set_attribute("refused", refused)
        if refused:
            yield StreamEvent(
                kind=EVT_REFUSAL, answer=self._refuse(hits, reason, started)
            )
            return

        messages = build_qa_prompt(
            question,
            hits,
            history,
            disclaimer=self.disclaimer,
            prefix_enabled=self.prefix_enabled,
            material_texts=fitted.render_texts,
        )
        with monitor.span(
            "generation.llm", messages=len(messages), hits=len(hits), stream=True
        ) as span:
            stream = self.chat.chat(messages, stream=True)
            if isinstance(stream, str):
                # 防御：Provider 忽略 stream 标志返回完整文本（测试替身/降级态）。
                stream = iter([stream])

            scanner = MarkerStreamScanner()
            emitted: list[str] = []
            aborted = False
            try:
                for piece in stream:
                    result = scanner.feed(
                        piece if isinstance(piece, str) else str(piece)
                    )
                    if result.marker_hit and not scanner.has_substantive():
                        # 标记先于任何实质内容：立即中止生成，半截标记未放行。
                        aborted = True
                        break
                    if result.text:
                        emitted.append(result.text)
                        yield StreamEvent(kind=EVT_DELTA, text=result.text)
                if not aborted:
                    rest = scanner.flush()
                    if rest:
                        emitted.append(rest)
                        yield StreamEvent(kind=EVT_DELTA, text=rest)
            finally:
                # 正常结束、拒答中止、异常与消费方提前关闭（GeneratorExit）
                # 都要立即释放底层迭代器/连接。
                GroundedGenerator._close(stream)
            span.set_attribute("chars", len("".join(emitted)))

        if aborted:
            yield StreamEvent(
                kind=EVT_REFUSAL,
                answer=self._refuse(hits, REASON_NO_BASIS, started),
            )
            return

        content = "".join(emitted)
        if not content.strip():
            yield StreamEvent(
                kind=EVT_REFUSAL,
                answer=self._refuse(hits, REASON_NO_BASIS, started),
            )
            return
        with monitor.span("generation.citations", hits=len(hits)) as span:
            content, citations = self.citations.align(content, hits)
            span.set_attribute("citations", len(citations))
        yield StreamEvent(
            kind=EVT_DONE,
            answer=Answer(
                content=content.strip(),
                citations=citations,
                refused=False,
                evidence=list(hits)[:3],
                latency_ms=(time.perf_counter() - started) * 1000,
            ),
        )

    @staticmethod
    def _close(stream: object) -> None:
        close = getattr(stream, "close", None)
        if close is None:
            return
        try:
            close()
        except Exception:
            # 关闭失败不影响主流程（连接由 httpx 上下文兜底回收）。
            pass

    def _refuse(
        self, hits: Sequence[RetrievalHit], reason: str, started: float
    ) -> Answer:
        return Answer(
            content=build_refusal_message(hits),
            citations=[],
            refused=True,
            refusal_reason=reason,
            evidence=list(hits)[:3],
            latency_ms=(time.perf_counter() - started) * 1000,
        )
