"""拒答机制（F-08）：三条件判定——检索为空 / 原始检索分低于阈值 / 生成端无依据。

T0-2 校准：分数阈值只作用于**原始检索分**（RetrievalHit.raw_score，
raw_route 为 vector 余弦或 rerank 分），绝不使用 RRF 融合分（融合分上限
约 2/61≈0.033，与任何阈值量纲均不可比，旧口径实际失效）。
"""
from __future__ import annotations

from collections.abc import Sequence

from finrag_saturn.types import RetrievalHit

REASON_EMPTY = "no_evidence"
REASON_LOW_SCORE = "low_score"
REASON_NO_BASIS = "generator_no_basis"

# 生成端无依据标记：提示词强制模型在资料不足时只输出该标记
NO_EVIDENCE_MARKER = "[[NO_EVIDENCE]]"

# 参与阈值判定的原始分来源：向量路余弦分与 rerank 分。
# BM25 分无界、RRF 融合分量纲不可比，均不在内。
SCORED_ROUTES = frozenset({"vector", "rerank"})


def build_refusal_message(hits: Sequence[RetrievalHit]) -> str:
    """固定拒答话术 + 最近似来源提示（不生成无依据内容）。"""
    base = "未在语料中找到足够依据回答该问题，已拒答。"
    if not hits:
        return base + "建议调整关键词或补充相关语料后再试。"
    titles: list[str] = []
    for hit in hits[:3]:
        title = str(hit.chunk.anchor.get("title") or hit.chunk.doc_id)
        if title not in titles:
            titles.append(title)
    if titles:
        return base + "以下为可能相关的来源，请人工核实：" + "；".join(titles)
    return base


class RefusalPolicy:
    """拒答判定。返回 (是否拒答, 原因码)。"""

    def __init__(self, min_score: float = 0.0) -> None:
        self.min_score = min_score

    def should_refuse(
        self, question: str, hits: Sequence[RetrievalHit]
    ) -> tuple[bool, str]:
        if not hits:
            return True, REASON_EMPTY
        if self.min_score > 0:
            # 阈值只作用于原始检索分（向量余弦 / rerank），绝不使用融合分。
            raw_scores = [
                hit.raw_score
                for hit in hits
                if hit.raw_score is not None and hit.raw_route in SCORED_ROUTES
            ]
            if raw_scores and max(raw_scores) < self.min_score:
                return True, REASON_LOW_SCORE
            # 回退态（EMBEDDING_ENABLE=false，所有 hit 均无 raw_score）：
            # BM25 分与融合分均无可比量纲，分数拒答 N/A，不做分数判定，
            # 仅保留 REASON_EMPTY 与生成端 [[NO_EVIDENCE]] 标记兜底
            # （方案 5.1 T0-2 回退态，运维文档须明示此口径）。
        return False, ""

    def should_refuse_answer(self, content: str) -> bool:
        """生成端判定：仅当无依据标记外没有实质内容时拒答。

        小模型可能在给出正确答案后误附带标记；此时应保留答案、剥除标记，
        而不是把正确回答丢弃为拒答。
        """
        index = content.find(NO_EVIDENCE_MARKER)
        if index < 0:
            return False
        before = "".join(ch for ch in content[:index] if ch.isalnum())
        if not before:
            # 标记先于任何实质内容：与流式语义一致，整段按拒答处理
            # （标记后即使还有文本，也不作为可信答案）。
            return True
        remainder = content.replace(NO_EVIDENCE_MARKER, "")
        remainder = "".join(ch for ch in remainder if ch.isalnum())
        return not remainder
