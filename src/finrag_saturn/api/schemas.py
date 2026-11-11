"""API 请求/响应模型（pydantic 仅进 api 层，FRS-RA-003 3.2）。"""
from __future__ import annotations

from pydantic import BaseModel


class CitationOut(BaseModel):
    doc_id: str
    title: str
    page: int | None = None
    section: str | None = None
    snippet: str = ""


class AskRequest(BaseModel):
    question: str
    session_id: str | None = None


class AskResponse(BaseModel):
    answer: str
    refused: bool = False
    citations: list[CitationOut] = []
    disclaimer: str = ""


class DocumentCreate(BaseModel):
    source_uri: str
    corpus_id: str
    title: str
    format: str
    data_level: str = "internal"


class DocumentOut(BaseModel):
    id: str
    corpus_id: str
    title: str
    format: str
    data_level: str
    parse_status: str
    created_at: str | None = None


class SessionOut(BaseModel):
    id: str
    title: str
    created_at: str | None = None


class ErrorResponse(BaseModel):
    code: str
    message: str
    detail: str = ""
