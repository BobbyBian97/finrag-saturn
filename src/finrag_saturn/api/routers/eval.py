"""评测路由（F-12）：检索/引用/拒答指标运行、列表与详情。

运行档案落 ``{data_dir}/eval/runs/*.json``；本路由只负责校验与编排，
指标计算在 ``services.eval_service``。仅系统管理员可触发与查看。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from finrag_saturn.api.deps import get_container, get_management_user
from finrag_saturn.bootstrap import Container
from finrag_saturn.core.exceptions import (
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from finrag_saturn.core.security.authz import RoleBasedAuthorizer
from finrag_saturn.services.eval_service import EvalCase
from finrag_saturn.types import User

router = APIRouter(prefix="/api/v1/eval", tags=["eval"])


class EvalCaseIn(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    expected_doc_ids: list[str] = Field(default_factory=list, max_length=50)
    expect_refusal: bool | None = None
    expected_terms: list[str] = Field(default_factory=list, max_length=50)


class EvalRunIn(BaseModel):
    cases: list[EvalCaseIn] = Field(min_length=1, max_length=200)
    mode: str = Field(default="retrieval", pattern="^(retrieval|full)$")
    top_k: int | None = Field(default=None, ge=1, le=50)


def _require_sysadmin(user: User) -> None:
    if user.role != RoleBasedAuthorizer.SYSADMIN_ROLE:
        raise PermissionDeniedError("仅系统管理员可执行评测")


@router.post("/runs", response_model=dict)
def create_run(
    payload: EvalRunIn,
    user: User = Depends(get_management_user),
    container: Container = Depends(get_container),
) -> dict:
    _require_sysadmin(user)
    cases = [
        EvalCase(
            question=item.question,
            expected_doc_ids=tuple(item.expected_doc_ids),
            expect_refusal=item.expect_refusal,
            expected_terms=tuple(item.expected_terms),
        )
        for item in payload.cases
    ]
    try:
        return container.eval.run(
            cases,
            mode=payload.mode,
            top_k=payload.top_k,
            created_by=user.username or user.id,
        )
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc


@router.get("/runs", response_model=list[dict])
def list_runs(
    limit: int = Query(default=20, ge=1, le=100),
    user: User = Depends(get_management_user),
    container: Container = Depends(get_container),
) -> list[dict]:
    _require_sysadmin(user)
    return container.eval.list_runs(limit=limit)


@router.get("/runs/{run_id}", response_model=dict)
def get_run(
    run_id: str,
    user: User = Depends(get_management_user),
    container: Container = Depends(get_container),
) -> dict:
    _require_sysadmin(user)
    run = container.eval.get_run(run_id)
    if run is None:
        raise NotFoundError(f"评测运行不存在：{run_id}")
    return run
