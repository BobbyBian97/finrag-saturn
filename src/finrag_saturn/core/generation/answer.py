"""受控生成（F-06/F-08）：拒答判定 → 提示词构建 → 生成 → 引用对齐。"""
from __future__ import annotations

import time
from collections.abc import Sequence

from finrag_saturn.core.generation.budget import fit_context
from finrag_saturn.core.generation.citations import CitationBuilder
from finrag_saturn.core.generation.prompts import build_qa_prompt
from finrag_saturn.core.generation.refusal import (
    NO_EVIDENCE_MARKER,
    REASON_NO_BASIS,
    RefusalPolicy,
    build_refusal_message,
)
from finrag_saturn.core.protocols import ChatProvider, Generator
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
        refused, reason = self.refusal.should_refuse(question, hits)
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
        output = self.chat.chat(messages, stream=False)
        content = output if isinstance(output, str) else "".join(output)

        if self.refusal.should_refuse_answer(content):
            return self._refuse(hits, REASON_NO_BASIS, started)

        content = content.replace(NO_EVIDENCE_MARKER, "")
        content, citations = self.citations.align(content, hits)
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
