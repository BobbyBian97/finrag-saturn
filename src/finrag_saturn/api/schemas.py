"""API 请求/响应模型（pydantic 仅进 api 层，FRS-RA-003 3.2）。"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, model_validator

from finrag_saturn.services.auth_service import LoginResult, UserProfile
from finrag_saturn.types import Answer


class CitationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    doc_id: str
    title: str
    page: int | None = None
    section: str | None = None
    snippet: str = ""
    chunk_id: str = ""


class AskRequest(BaseModel):
    question: str
    session_id: str | None = None
    # 流式降级重放专用：SSE 侧已先落用户问题时置 False，避免重复落库。
    persist_question: bool = True


class AskResponse(BaseModel):
    answer: str
    refused: bool = False
    refusal_reason: str | None = None
    citations: list[CitationOut] = []
    disclaimer: str = ""
    latency_ms: float | None = None
    session_id: str | None = None


class DocumentCreate(BaseModel):
    source_uri: str | None = None
    file_id: str | None = None
    corpus_id: str
    title: str | None = None
    format: str | None = None
    data_level: str = "internal"
    effective_date: str | None = None
    expiry_date: str | None = None

    @model_validator(mode="after")
    def _exactly_one_source(self) -> DocumentCreate:
        if bool(self.source_uri) == bool(self.file_id):
            raise ValueError("source_uri 与 file_id 必须且只能提供一个")
        return self


class DocumentPatchRequest(BaseModel):
    """R-06：仅允许更新有效期（分级/标题需重新接入）。"""

    effective_date: str | None = None
    expiry_date: str | None = None
    # 显式接收后再由服务层 400 拒绝，避免 Pydantic 静默忽略导致“看似成功”。
    data_level: str | None = None


class DocumentOut(BaseModel):
    id: str
    corpus_id: str
    title: str
    source_uri: str
    format: str
    data_level: str
    parse_status: str
    version: int = 1
    created_at: str | None = None
    effective_date: str | None = None
    expiry_date: str | None = None
    error: str | None = None
    error_type: str | None = None
    page_count: int | None = None
    chunk_count: int | None = None
    file_id: str | None = None
    sha256: str | None = None
    original_name: str | None = None


class AsyncIngestOut(DocumentOut):
    """异步接入响应：文档已登记（pending）并入队；deduplicated 表示复用在飞任务。"""

    deduplicated: bool = False


class FileOut(BaseModel):
    file_id: str
    sha256: str
    size_bytes: int
    original_name: str
    content_type: str = ""
    storage_backend: str
    deduplicated: bool
    created_at: str | None = None


class StorageStatusOut(BaseModel):
    backend: str
    available: bool
    detail: str = ""
    bucket: str = ""
    prefix: str = ""
    max_upload_bytes: int = 0


class SessionCreate(BaseModel):
    title: str = ""


class SessionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    title: str = ""
    created_at: str | None = None


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    role: str
    content: str
    citations: list[CitationOut] = []
    refused: bool = False
    latency_ms: float | None = None


class IndexRebuildRequest(BaseModel):
    corpus_id: str = "*"


class IndexStatsOut(BaseModel):
    corpus_id: str
    doc_count: int = 0
    chunk_count: int = 0
    phase: str = "idle"
    updated_at: str | None = None


class AuditEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    ts: str
    user_id: str
    action: str
    resource: str = ""
    detail: dict[str, Any] = {}
    outcome: str = "ok"


class ErrorResponse(BaseModel):
    code: str
    message: str
    detail: str = ""


# ---- 认证与用户管理（等保三级）----


class UserOut(BaseModel):
    id: str
    username: str
    dept: str = ""
    role: str = ""
    disabled: bool = False
    must_change_password: bool = False
    locked: bool = False
    locked_until: str | None = None
    last_login_at: str | None = None
    password_changed_at: str | None = None


class LoginRequest(BaseModel):
    username: str
    password: str
    # T3 TOTP：账号已启用 TOTP 且全局开关开启时必填；其余场景忽略。
    totp_code: str | None = None
    # 登录端：admin 仅三员；qa 额外放行 analyst/guest（问答端用户）。
    client: Literal["admin", "qa"] = "admin"


class TotpVerifyRequest(BaseModel):
    code: str


class TotpDisableRequest(BaseModel):
    code: str


class TotpStatusResponse(BaseModel):
    enabled: bool
    pending: bool
    confirmed_at: str | None = None
    issuer: str


class TotpEnrollResponse(BaseModel):
    """绑定材料仅经本响应一次性下发；勿缓存/转发/写日志。"""

    secret: str
    otpauth_url: str


class LoginResponse(BaseModel):
    token: str
    expires_at: str
    must_change_password: bool
    user: UserOut


class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str


class OkResponse(BaseModel):
    ok: bool = True


class UserCreateRequest(BaseModel):
    username: str
    dept: str = ""
    role: str


class UserUpdateRequest(BaseModel):
    dept: str | None = None
    role: str | None = None
    disabled: bool | None = None


class UserCreateResponse(BaseModel):
    user: UserOut
    temporary_password: str


class UserResetResponse(BaseModel):
    user: UserOut
    temporary_password: str


def to_user_out(profile: UserProfile) -> UserOut:
    user = profile.user
    return UserOut(
        id=user.id,
        username=user.username,
        dept=user.dept,
        role=user.role,
        disabled=user.disabled,
        must_change_password=profile.must_change_password,
        locked=profile.locked,
        locked_until=profile.locked_until,
        last_login_at=profile.last_login_at,
        password_changed_at=profile.password_changed_at,
    )


def to_login_response(result: LoginResult) -> LoginResponse:
    return LoginResponse(
        token=result.token,
        expires_at=result.expires_at,
        must_change_password=result.must_change_password,
        user=to_user_out(result.profile),
    )


def to_ask_response(
    answer: Answer, *, disclaimer: str, session_id: str | None
) -> AskResponse:
    """Answer（core 数据类型）→ API 响应（pydantic 仅存在于 api 层）。"""
    return AskResponse(
        answer=answer.content,
        refused=answer.refused,
        refusal_reason=answer.refusal_reason,
        citations=[CitationOut.model_validate(c) for c in answer.citations],
        disclaimer=disclaimer,
        latency_ms=answer.latency_ms,
        session_id=session_id,
    )
