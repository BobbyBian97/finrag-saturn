"""流式生成事件模型与 [[NO_EVIDENCE]] 跨分片扫描（T0-5）。

核心层事件契约（零框架依赖）：
- ``StreamEvent(kind=EVT_DELTA, text=...)``   增量文本；
- ``StreamEvent(kind=EVT_REFUSAL, answer=...)`` 拒答终止事件（含完整 Answer）；
- ``StreamEvent(kind=EVT_DONE, answer=...)``  正常完成终止事件（含完整 Answer：
  content/citations/refused/refusal_reason/latency_ms）；
- ``StreamEvent(kind=EVT_ERROR, message=...)`` 编排层异常终止（不携带堆栈）。

拒答语义与非流式 ``refusal.should_refuse_answer`` 对齐：
- 标记先于任何实质内容出现 → 立即中止生成、不泄露半截标记、返回拒答
  （REASON_NO_BASIS）；
- 正文已产出后出现标记 → 仅剥除标记、保留答案。
跨 SSE 分片陷阱：标记可能被分片切断，扫描器保留 len(marker)-1 尾缓冲。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from finrag_saturn.core.generation.refusal import NO_EVIDENCE_MARKER
from finrag_saturn.types import Answer

EVT_DELTA = "delta"
EVT_REFUSAL = "refusal"
EVT_DONE = "done"
EVT_ERROR = "error"


@dataclass(frozen=True)
class StreamEvent:
    """流式事件。delta 携带增量文本；refusal/done 携带完整 Answer；error 携带消息。"""

    kind: str
    text: str = ""
    answer: Answer | None = None
    message: str = field(default="", repr=False)


@dataclass(frozen=True)
class ScanPiece:
    """一次 feed 的结果：可安全放行文本 + 是否命中完整标记。"""

    text: str = ""
    marker_hit: bool = False


class MarkerStreamScanner:
    """增量 [[NO_EVIDENCE]] 扫描器：任意分片边界下保证不泄露半截标记。

    规则：
    - 完整标记出现即剥除（文本流不再包含标记）；
    - 尾部保留"既是文本后缀、又是标记前缀"的最长串（≤ len(marker)-1），
      待后续分片判定或流结束时 flush 放行；
    - emitted 记录已放行文本，用于判定"标记前是否存在实质内容"。
    """

    def __init__(self, marker: str = NO_EVIDENCE_MARKER) -> None:
        self.marker = marker
        self.buffer = ""
        self.emitted = ""
        self.marker_count = 0

    def feed(self, piece: str) -> ScanPiece:
        if not piece:
            return ScanPiece()
        self.buffer += piece
        out: list[str] = []
        hit = False
        while True:
            index = self.buffer.find(self.marker)
            if index >= 0:
                out.append(self.buffer[:index])
                self.emitted += self.buffer[:index]
                self.buffer = self.buffer[index + len(self.marker):]
                self.marker_count += 1
                hit = True
                continue
            keep = self._tail_overlap()
            safe = self.buffer[: len(self.buffer) - keep]
            if safe:
                out.append(safe)
                self.emitted += safe
                self.buffer = self.buffer[len(self.buffer) - keep:]
            break
        return ScanPiece(text="".join(out), marker_hit=hit)

    def flush(self) -> str:
        """流结束：无后续分片可补全标记，剩余缓冲按原文放行。"""
        rest = self.buffer
        self.buffer = ""
        self.emitted += rest
        return rest

    def has_substantive(self) -> bool:
        """已放行文本是否含实质内容（与 should_refuse_answer 同口径：alnum）。"""
        return any(ch.isalnum() for ch in self.emitted)

    def _tail_overlap(self) -> int:
        """buffer 后缀同时是标记前缀的最大长度（< len(marker)）。"""
        limit = min(len(self.buffer), len(self.marker) - 1)
        for keep in range(limit, 0, -1):
            if self.marker.startswith(self.buffer[-keep:]):
                return keep
        return 0
