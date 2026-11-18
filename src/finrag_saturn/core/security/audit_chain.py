"""审计哈希链的规范化与哈希计算（F-11，T2a 共享模块）。

SQLite 与 PostgreSQL 双实现共用同一份字节级逻辑，保证哈希链跨后端迁移
（rowid → 显式 seq）前后校验和一致。任何对此模块的修改都会破坏既有链的
可复算性——除新增后端适配外禁止改动。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any


def canonical_audit_payload(
    *,
    event_id: str,
    ts: str,
    user_id: str,
    action: str,
    resource: str,
    detail: Any,
    outcome: str,
    prev_hash: str,
) -> str:
    """审计哈希链的规范化 JSON（sort_keys，保证跨进程可复算）。"""
    return json.dumps(
        {
            "id": event_id,
            "ts": ts,
            "user_id": user_id,
            "action": action,
            "resource": resource,
            "detail": detail,
            "outcome": outcome,
            "prev_hash": prev_hash,
        },
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )


def audit_hash(
    *,
    event_id: str,
    ts: str,
    user_id: str,
    action: str,
    resource: str,
    detail: Any,
    outcome: str,
    prev_hash: str,
) -> str:
    """链上单条事件的 SHA-256（输入为 canonical_audit_payload 的 UTF-8 字节）。"""
    payload = canonical_audit_payload(
        event_id=event_id,
        ts=ts,
        user_id=user_id,
        action=action,
        resource=resource,
        detail=detail,
        outcome=outcome,
        prev_hash=prev_hash,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def parse_audit_detail(raw: str | None) -> Any:
    """读库时还原 detail 字段：TEXT 存 JSON；解析失败按原始字符串参与哈希。

    与 SqliteStore 的链校验/回填语义保持一致（历史数据防御路径）。
    """
    try:
        return json.loads(raw or "{}")
    except json.JSONDecodeError:
        return raw


def chain_checksum(hashes: list[str]) -> dict[str, object]:
    """全链校验和：按序拼接 hash 的 sha256 + 末条 hash + 条数。

    ETL 迁移前后分别计算并比对，一致方可切换（一致性门，方案 §7）。
    """
    joined = "\n".join(hashes)
    return {
        "sha256": hashlib.sha256(joined.encode("utf-8")).hexdigest(),
        "last_hash": hashes[-1] if hashes else "",
        "count": len(hashes),
    }
