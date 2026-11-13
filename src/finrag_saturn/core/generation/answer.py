"""受控生成（F-06/F-08）：拒答判定 → 提示词构建 → 生成 → 引用对齐。"""
from __future__ import annotations

import time
from collections.abc import Sequence

from finrag_saturn.core.generation.citations import CitationBuilder
from finrag_saturn.core.generation.prompts import build_qa_prompt
from finrag_saturn.core.generation.refusal import (
    NO_EVIDENCE_MARKER,
    REASON_NO_BASIS,
    RefusalPolicy,
    build_refusal_message,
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
    ) -> None:
        self.chat = chat
        self.refusal = refusal or RefusalPolicy()
        self.citations = citations or CitationBuilder()
        self.disclaimer = disclaimer

    def generate(
        self,
        question: str,
        hits: Sequence[RetrievalHit],
        history: Sequence[ChatMessage] | None = None,
    ) -> Answer:
        started = time.perf_counter()
        with monitor.span("generation.refusal_check", hits=len(hits)) as span:
            refused, reason = self.refusal.should_refuse(question, hits)
            span.set_attribute("refused", refused)
        if refused:
            return self._refuse(hits, reason, started)

        messages = build_qa_prompt(
            question, hits, history, disclaimer=self.disclaimer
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
