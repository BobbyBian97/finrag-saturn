"""问答路由（F-04~06/F-08）：单轮问答、会话内追问与 SSE 流式（T0-5）。"""
from __future__ import annotations

import json
import logging
from collections.abc import Iterator

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from finrag_saturn.api.deps import (
    ensure_session_owner,
    get_container,
    get_current_user,
)
from finrag_saturn.api.schemas import (
    AskRequest,
    AskResponse,
    CitationOut,
    to_ask_response,
)
from finrag_saturn.bootstrap import Container
from finrag_saturn.core.generation.streaming import (
    EVT_DELTA,
    EVT_DONE,
    EVT_ERROR,
    EVT_REFUSAL,
)
from finrag_saturn.types import Answer, User

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/qa", tags=["qa"])

_SSE_HEADERS = {
    "Cache-Control": "no-store",
    "X-Accel-Buffering": "no",
}


def _sse_frame(event: str, data: dict) -> str:
    """SSE 帧：event 名 + 单行 JSON data（json.dumps 转义换行，帧定界 \\n\\n）。"""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _answer_payload(
    answer: Answer, *, disclaimer: str, session_id: str | None
) -> dict:
    """Answer → refusal/done 载荷（完整 Answer 字段 + UI 所需 disclaimer/session）。"""
    return {
        "content": answer.content,
        "citations": [
            CitationOut.model_validate(c).model_dump() for c in answer.citations
        ],
        "refused": answer.refused,
        "refusal_reason": answer.refusal_reason,
        "latency_ms": answer.latency_ms,
        "disclaimer": disclaimer,
        "session_id": session_id,
    }


@router.post("/ask", response_model=AskResponse)
def ask(
    payload: AskRequest,
    user: User = Depends(get_current_user),
    container: Container = Depends(get_container),
) -> AskResponse:
    """单轮问答（携带 session_id 时复用会话历史）。"""
    if payload.session_id is not None:
        # IDOR 防护：经单轮入口携带他人会话 ID 与会话端点同罪，必须校验归属
        #（不存在 → 404；非属主 → 403；sysadmin 运维豁免）。
        ensure_session_owner(container, payload.session_id, user)
    answer = container.qa.ask(
        payload.question,
        user,
        session_id=payload.session_id,
        persist_question=payload.persist_question,
    )
    return to_ask_response(
        answer,
        disclaimer=container.settings.disclaimer_text,
        session_id=payload.session_id,
    )


@router.post("/stream")
def ask_stream(
    payload: AskRequest,
    user: User = Depends(get_current_user),
    container: Container = Depends(get_container),
) -> StreamingResponse:
    """SSE 流式问答（T0-5）。

    事件协议（``text/event-stream; charset=utf-8``）：
    - ``meta``：``{"session_id": ...}``（连接建立后首帧）；
    - ``delta``：``{"text": "..."}`` 增量文本；
    - ``refusal`` / ``done``：完整 Answer 字段（content/citations/refused/
      refusal_reason/latency_ms + disclaimer/session_id），二者其一为终止帧；
    - ``error``：``{"message": "..."}``（对外不泄漏堆栈）。

    同步生成器交由 Starlette 线程池消费，不阻塞事件循环。
    """
    if payload.session_id is not None:
        # 与 /ask 相同的 IDOR 防护：流式入口不得绕过会话归属校验。
        ensure_session_owner(container, payload.session_id, user)
    disclaimer = container.settings.disclaimer_text
    session_id = payload.session_id

    def event_source() -> Iterator[str]:
        yield _sse_frame("meta", {"session_id": session_id})
        try:
            for event in container.qa.ask_stream(
                payload.question, user, session_id=session_id
            ):
                if event.kind == EVT_DELTA:
                    yield _sse_frame("delta", {"text": event.text})
                elif event.kind == EVT_REFUSAL:
                    answer = event.answer
                    yield _sse_frame(
                        "refusal",
                        _answer_payload(
                            answer, disclaimer=disclaimer, session_id=session_id
                        ),
                    )
                elif event.kind == EVT_DONE:
                    answer = event.answer
                    yield _sse_frame(
                        "done",
                        _answer_payload(
                            answer, disclaimer=disclaimer, session_id=session_id
                        ),
                    )
                elif event.kind == EVT_ERROR:
                    yield _sse_frame("error", {"message": event.message})
        except Exception:
            # 兜底：链路外异常不外泄堆栈，客户端以 error 事件收尾。
            logger.exception("SSE 流式问答异常")
            yield _sse_frame("error", {"message": "服务内部错误，请稍后重试"})

    return StreamingResponse(
        event_source(),
        media_type="text/event-stream; charset=utf-8",
        headers=_SSE_HEADERS,
    )
