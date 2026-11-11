"""受控生成（F-06）：答案标注 [n] 与 Citation 强制对齐。"""
from __future__ import annotations

from collections.abc import Sequence

from finrag_saturn.core.generation.citations import CitationBuilder
from finrag_saturn.core.generation.refusal import RefusalPolicy
from finrag_saturn.core.protocols import ChatProvider, Generator
from finrag_saturn.types import Answer, ChatMessage, RetrievalHit


class GroundedGenerator(Generator):
    """Generator 实现：拒答判定 → 提示词构建 → 生成 → 引用对齐。M2 实现。"""

    def __init__(
        self,
        *,
        chat: ChatProvider,
        refusal: RefusalPolicy | None = None,
        citations: CitationBuilder | None = None,
    ) -> None:
        self.chat = chat
        self.refusal = refusal or RefusalPolicy()
        self.citations = citations or CitationBuilder()

    def generate(
        self,
        question: str,
        hits: Sequence[RetrievalHit],
        history: Sequence[ChatMessage] | None = None,
    ) -> Answer:
        raise NotImplementedError("M2 问答纵切实现（FRS-RA-003 第 13 章）")
