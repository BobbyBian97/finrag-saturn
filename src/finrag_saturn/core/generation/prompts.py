"""提示词构建：检索内容定界包裹，系统提示与语料隔离（FRS-RA-003 10.4）。"""
from __future__ import annotations

from collections.abc import Sequence

from finrag_saturn.types import ChatMessage, RetrievalHit


def build_qa_prompt(
    question: str,
    hits: Sequence[RetrievalHit],
    history: Sequence[ChatMessage] | None = None,
    *,
    disclaimer: str = "",
) -> list[ChatMessage]:
    """构建问答消息序列。M2 实现。"""
    raise NotImplementedError("M2 问答纵切实现（FRS-RA-003 第 13 章）")
