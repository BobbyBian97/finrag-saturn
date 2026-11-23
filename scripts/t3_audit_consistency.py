#!/usr/bin/env python
"""R3/T2b 三层一致性审计：PG 唯一事实源 ↔ Qdrant ↔ Meilisearch（只读）。

审计项（发现任一不一致即 exit 1，作最终验收门客观判定）：
1. 文档总览：按 (parse_status, version) 计数；列出全部非 indexed 文档。
2. 逐 indexed 文档：PG chunks 行数 = Qdrant payload(doc_id) 点数 =
   Meili doc_id 文档数；chunk_id 集合三方一致（缺失/多余给样例）。
3. 全局总量：PG chunks 总数 / Qdrant 全集合点数 / Meili 文档总数；
   在飞文档（doc_status != indexed）的引擎点位单列，不误判为 drift；
   PG 无对应行的孤儿 chunk 一律算不一致。
4. Qdrant 点 id 契约：point.id == _point_id(chunk_id)（全量校验，规模上
   自然覆盖「跨文档至少 200 个」）；payload chunk_id 无重复。
5. Qdrant payload 与 PG 行字段一致：doc_id/corpus_id/data_level/
   doc_version/seq/is_table/section_path(list)/clause(可空)。
6. Meili 字段：index_text 非空；doc_version/seq 等与 PG 一致；
   filterableAttributes == [corpus_id, data_level, doc_version, doc_id]；
   searchableAttributes == [index_text]。
7. Qdrant 集合配置：distance=Cosine、size=embedding 维度、payload 索引
   含 corpus_id/data_level/doc_version/doc_id。
8. 逐 indexed 文档 meta.chunk_audit：numeric_missing_count == 0 且
   numeric_multiset_ok 为真。
9. 审计哈希链完整（verify_audit_chain 的只读等价实现：不构造 PgStore，
   规避其构造期链头兜底 INSERT；逐条重算 SHA-256 并核对链头锚点）。
10. 补偿窗口语义抽检（只读）：随机取一个 indexed 文档核对「切片行
    doc_version == documents.version」活不变量；并以内存 fake store
    演示 DistributedIndex._assemble 对旧版本/引擎残留命中的丢弃（纯
    内存，不触引擎）；同时引用 tests/ 既有测试用例佐证。

只读保障：PG 会话 SET default_transaction_read_only = on（任何写语句被
服务端拒绝，先以 SHOW 复核后才开始）；Qdrant 仅 get_collection/count/
scroll；Meili 仅 httpx GET（settings / documents 翻页），不用 SDK
（0.43 的 get_tasks 与 pydantic 2.14 不兼容）。全程不打印任何
口令/密钥/DSN；报告只写 local/data/experiments/t3/。

部分完成兼容：全量重接入（version+1）进行中时仅部分文档 indexed——
非 indexed 文档不入逐文档一致性判定；pending/indexing 文档的引擎在飞
点位单独计数；审计窗口内状态/版本发生变化的文档记 raced 并跳过逐文档
比对，避免把 worker 正在写的文档误判为 drift。

用法（工作树根目录）：
    FINRAG_ENV_FILE=.env PYTHONPATH=src .venv/Scripts/python.exe \\
        scripts/t3_audit_consistency.py

退出码：0 = 无不一致；1 = 发现不一致；2 = 审计自身失败（连不上等）。
"""
from __future__ import annotations

import argparse
import json
import logging
import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SRC = _REPO_ROOT / "src"
for _p in (_SRC, _REPO_ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import _local_paths  # noqa: E402
from finrag_saturn.adapters.stores.pg_store import redact_dsn  # noqa: E402
from finrag_saturn.adapters.stores.qdrant_index import _point_id  # noqa: E402
from finrag_saturn.config import load_app_settings  # noqa: E402
from finrag_saturn.core.security.audit_chain import (  # noqa: E402
    audit_hash,
    parse_audit_detail,
)

logger = logging.getLogger("t3_audit")

_PAGE = 1000  # Qdrant scroll / Meili documents 单页条数
_MAX_SAMPLES = 5  # 每类不一致的报告样例上限（--max-samples 可调）
_POINT_ID_MIN = 200  # 点 id 契约抽查的最低规模（全量校验自然覆盖）
_TITLE_MAX = 60  # 报告里标题截断长度
_ERROR_MAX = 160  # 报告里错误信息截断长度

_QDRANT_PAYLOAD_FIELDS = (
    "chunk_id", "doc_id", "corpus_id", "data_level", "doc_version",
    "section_path", "clause", "is_table", "seq",
)
_QDRANT_PAYLOAD_INDEX = {
    "corpus_id": "keyword",
    "data_level": "keyword",
    "doc_version": "integer",
    "doc_id": "keyword",
}
_MEILI_DOC_FIELDS = (
    "chunk_id", "doc_id", "corpus_id", "data_level", "doc_version",
    "index_text", "seq",
)
_MEILI_FILTERABLE = ["corpus_id", "data_level", "doc_version", "doc_id"]
_MEILI_SEARCHABLE = ["index_text"]
_COMPENSATION_TESTS = (
    "tests/test_distributed_index.py::"
    "test_assembly_drops_stale_doc_version_and_engine_drift",
    "tests/test_distributed_index.py::"
    "test_assembly_doc_version_cache_counts_once_per_search",
)


class AuditError(RuntimeError):
    """审计自身失败（引擎不可达/脚本缺陷），exit 2。"""


class Findings:
    """全部不一致的收集器：任何 add 都意味着验收失败。"""

    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []

    def add(self, category: str, detail: dict[str, Any]) -> None:
        self.items.append({"category": category, "detail": detail})

    def __len__(self) -> int:
        return len(self.items)


def _trunc(text: Any, limit: int) -> str:
    value = "" if text is None else str(text)
    return value if len(value) <= limit else value[: limit - 1] + "…"


# ---- PG 只读会话 ----


class PgReader:
    """只读 PG 会话：default_transaction_read_only 强制，写语句被服务端拒绝。"""

    def __init__(self, dsn: str) -> None:
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:
            raise AuditError(f"缺少 psycopg 依赖：{exc}") from exc
        try:
            self._conn = psycopg.connect(
                dsn, row_factory=dict_row, autocommit=True
            )
            self._conn.execute("SET default_transaction_read_only = on")
            row = self._conn.execute(
                "SHOW default_transaction_read_only"
            ).fetchone()
        except Exception as exc:  # noqa: BLE001
            raise AuditError(
                f"PG 连接失败（fail-closed）：{redact_dsn(dsn)} {exc}"
            ) from exc
        if str(row["default_transaction_read_only"]).lower() != "on":
            raise AuditError("PG 只读会话模式未能生效，拒绝继续审计")

    def query(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        return self._conn.execute(sql, params).fetchall()

    def close(self) -> None:
        self._conn.close()


# ---- 数据采集（PG / Qdrant / Meili，全部只读） ----


def load_pg_documents(reader: PgReader) -> dict[str, dict[str, Any]]:
    """文档行 + meta 内 chunk_audit/error 摘要（jsonb 抽取，不整取 meta）。"""
    rows = reader.query(
        "SELECT id, corpus_id, title, parse_status, version, "
        "meta::jsonb ? 'chunk_audit' AS has_chunk_audit, "
        "meta::jsonb #>> '{chunk_audit,numeric_missing_count}' "
        "  AS numeric_missing_count, "
        "meta::jsonb #>> '{chunk_audit,numeric_multiset_ok}' "
        "  AS numeric_multiset_ok, "
        "meta::jsonb #>> '{error}' AS error, "
        "meta::jsonb #>> '{error_type}' AS error_type "
        "FROM documents"
    )
    docs: dict[str, dict[str, Any]] = {}
    for row in rows:
        docs[row["id"]] = {
            "corpus_id": row["corpus_id"],
            "title": row["title"],
            "parse_status": row["parse_status"],
            "version": int(row["version"] or 0),
            "has_chunk_audit": bool(row["has_chunk_audit"]),
            "numeric_missing_count": row["numeric_missing_count"],
            "numeric_multiset_ok": row["numeric_multiset_ok"],
            "error": row["error"],
            "error_type": row["error_type"],
        }
    return docs


def load_pg_chunks(
    reader: PgReader,
) -> tuple[dict[str, dict[str, Any]], dict[str, set[str]], int]:
    """全量 chunks 行（不取 text 列）：chunk_id → 行摘要 + doc_id → id 集合。"""
    rows = reader.query(
        "SELECT id, doc_id, corpus_id, data_level, seq, is_table, "
        "doc_version, anchor FROM chunks"
    )
    by_id: dict[str, dict[str, Any]] = {}
    by_doc: dict[str, set[str]] = {}
    for row in rows:
        anchor = json.loads(row["anchor"] or "{}")
        section_path = anchor.get("section_path")
        if not isinstance(section_path, (list, tuple)):
            section_path = []
        clause = anchor.get("clause")
        by_id[row["id"]] = {
            "doc_id": row["doc_id"],
            "corpus_id": row["corpus_id"],
            "data_level": row["data_level"],
            "seq": int(row["seq"]),
            "is_table": bool(row["is_table"]),
            "doc_version": int(row["doc_version"]),
            "section_path": [str(item) for item in section_path],
            "clause": str(clause) if clause else None,
        }
        by_doc.setdefault(row["doc_id"], set()).add(row["id"])
    return by_id, by_doc, len(rows)


def qdrant_collect(settings: Any, findings: Findings) -> dict[str, Any]:
    """Qdrant 只读采集：count(exact) + 全量 scroll + 集合配置。"""
    try:
        from qdrant_client import QdrantClient
    except ImportError as exc:
        raise AuditError(f"缺少 qdrant-client 依赖：{exc}") from exc
    # 3b：Qdrant 开启 API Key 鉴权后审计脚本同样必须持钥（空 = 引擎未
    # 启用鉴权的旧部署兼容）；错钥/缺钥由服务端 401 → AuditError。
    client = QdrantClient(
        url=settings.qdrant_url,
        timeout=60,
        api_key=getattr(settings, "qdrant_api_key", "") or None,
    )
    collection = settings.qdrant_collection
    try:
        info = client.get_collection(collection)
        count = client.count(collection, exact=True)
        total = int(getattr(count, "count", count))
        points: list[tuple[str, dict[str, Any]]] = []
        offset = None
        while True:
            batch, offset = client.scroll(
                collection_name=collection,
                with_payload=True,
                limit=_PAGE,
                offset=offset,
            )
            for point in batch:
                points.append((str(point.id), dict(point.payload or {})))
            if offset is None or not batch:
                break
    except Exception as exc:  # noqa: BLE001
        raise AuditError(f"Qdrant 读取失败：{exc}") from exc
    finally:
        client.close()

    vectors = info.config.params.vectors
    params = next(iter(vectors.values())) if isinstance(vectors, dict) else vectors
    distance = str(getattr(params.distance, "value", params.distance))
    payload_schema: dict[str, str] = {}
    for field, item in (info.payload_schema or {}).items():
        payload_schema[str(field)] = str(
            getattr(item.data_type, "value", item.data_type)
        ).lower()
    if total != len(points):
        findings.add(
            "qdrant_pagination_loss",
            {"count_exact": total, "scrolled": len(points)},
        )
    return {
        "total": total,
        "points": points,
        "size": int(params.size),
        "distance": distance,
        "payload_schema": payload_schema,
    }


def meili_collect(settings: Any, findings: Findings) -> dict[str, Any]:
    """Meili 只读采集（httpx GET）：settings + documents 全量翻页。

    翻页即抽取最小记录（不含 index_text 正文），控制内存占用；
    字段缺失/空 index_text 在此就地记录 findings。
    """
    import httpx

    base = settings.meili_url.rstrip("/")
    headers = {"Authorization": f"Bearer {settings.meili_master_key}"}
    records: list[dict[str, Any]] = []
    total: int | None = None
    empty_index_text = 0
    try:
        with httpx.Client(base_url=base, headers=headers, timeout=30.0) as client:
            resp = client.get(f"/indexes/{settings.meili_index}/settings")
            resp.raise_for_status()
            engine_settings = resp.json()
            offset = 0
            while True:
                resp = client.get(
                    f"/indexes/{settings.meili_index}/documents",
                    params={"limit": _PAGE, "offset": offset},
                )
                resp.raise_for_status()
                body = resp.json()
                if total is None:
                    total = int(body.get("total") or 0)
                results = body.get("results") or []
                for doc in results:
                    absent = [
                        f for f in _MEILI_DOC_FIELDS if f not in doc
                    ]
                    if absent:
                        findings.add(
                            "meili_doc_missing_fields",
                            {"chunk_id": doc.get("chunk_id"), "fields": absent},
                        )
                    text = doc.get("index_text")
                    if not isinstance(text, str) or not text.strip():
                        empty_index_text += 1
                        findings.add(
                            "meili_empty_index_text",
                            {"chunk_id": doc.get("chunk_id")},
                        )
                    records.append(
                        {
                            key: doc.get(key)
                            for key in (
                                "chunk_id", "doc_id", "corpus_id",
                                "data_level", "doc_version", "seq",
                            )
                        }
                    )
                if len(results) < _PAGE:
                    break
                offset += len(results)
    except Exception as exc:  # noqa: BLE001
        raise AuditError(f"Meilisearch 读取失败：{exc}") from exc
    return {
        "settings": engine_settings,
        "records": records,
        "total": total,
        "empty_index_text": empty_index_text,
    }


# ---- 引擎条目分类（项 2/3 基座） ----


def classify_engine_items(
    engine_name: str,
    items: list[dict[str, Any]],
    docs: dict[str, dict[str, Any]],
    pg_chunks: dict[str, dict[str, Any]],
    findings: Findings,
) -> dict[str, Any]:
    """引擎条目按 PG 事实源分类。

    matched = chunk_id 在 PG chunks 行中（按 PG 行的 doc_id 归组，是权限
    归组的权威来源）；inflight = chunk_id 不在 PG，但其 payload doc_id
    对应 PG 文档行且状态非 indexed（version+1 重接入在飞的旧点位瞬态，
    单列不判 drift），以及 matched 但文档状态非 indexed 的在飞新点位；
    orphan = chunk_id 在 PG 无对应行 → 一律不一致。
    """
    by_doc: dict[str, set[str]] = {}
    records: dict[str, dict[str, Any]] = {}
    inflight_by_doc: dict[str, int] = {}
    orphan_count = 0
    dup_count = 0
    malformed = 0
    matched_pg = 0  # chunk_id 在 PG chunks 行中的条目数（含在飞文档的）
    for item in items:
        chunk_id = item.get("chunk_id")
        if not isinstance(chunk_id, str) or not chunk_id:
            malformed += 1
            continue
        if chunk_id in records:
            dup_count += 1
            if dup_count <= _MAX_SAMPLES:
                findings.add(
                    f"{engine_name}_duplicate_chunk_id",
                    {
                        "chunk_id": chunk_id,
                        "note": f"同 chunk_id 出现多个 {engine_name} 条目",
                    },
                )
            continue
        records[chunk_id] = item
        if chunk_id in pg_chunks:
            matched_pg += 1
            pg_doc = pg_chunks[chunk_id]["doc_id"]
            by_doc.setdefault(pg_doc, set()).add(chunk_id)
            if docs.get(pg_doc, {}).get("parse_status") != "indexed":
                inflight_by_doc[pg_doc] = inflight_by_doc.get(pg_doc, 0) + 1
        elif (
            isinstance(item.get("doc_id"), str)
            and item["doc_id"] in docs
            and docs[item["doc_id"]]["parse_status"] != "indexed"
        ):
            inflight_by_doc[item["doc_id"]] = inflight_by_doc.get(
                item["doc_id"], 0
            ) + 1
        else:
            orphan_count += 1
            if orphan_count <= _MAX_SAMPLES:
                findings.add(
                    f"{engine_name}_orphan",
                    {
                        "chunk_id": chunk_id,
                        "doc_id": item.get("doc_id"),
                        "note": "PG chunks 无对应行（引擎残留，唯一事实源缺失）",
                    },
                )
    if malformed:
        findings.add(
            f"{engine_name}_malformed_payload",
            {"count": malformed, "note": "条目缺 chunk_id 或非字符串"},
        )
    return {
        "by_doc": by_doc,
        "records": records,
        "inflight_by_doc": inflight_by_doc,
        "orphan_count": orphan_count,
        "duplicate_count": dup_count,
        "matched": matched_pg,
        "unique_items": len(records),
    }


# ---- 审计项实现 ----


def audit_documents_overview(docs: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """项 1：按 (parse_status, version) 计数 + 非 indexed 文档明细。"""
    grouped: dict[tuple[str, int], int] = {}
    for doc in docs.values():
        key = (doc["parse_status"], doc["version"])
        grouped[key] = grouped.get(key, 0) + 1
    non_indexed = [
        {
            "doc_id": doc_id,
            "title": _trunc(doc["title"], _TITLE_MAX),
            "parse_status": doc["parse_status"],
            "version": doc["version"],
            "error_type": doc["error_type"],
            "error": _trunc(doc["error"], _ERROR_MAX),
        }
        for doc_id, doc in sorted(docs.items())
        if doc["parse_status"] != "indexed"
    ]
    return {
        "by_status_version": [
            {"parse_status": status, "version": version, "count": count}
            for (status, version), count in sorted(grouped.items())
        ],
        "non_indexed": non_indexed,
        "non_indexed_count": len(non_indexed),
    }


def audit_point_ids(
    points: list[tuple[str, dict[str, Any]]], findings: Findings
) -> dict[str, Any]:
    """项 4：point.id == _point_id(chunk_id) 全量契约校验。"""
    checked = 0
    mismatches = 0
    samples: list[dict[str, str]] = []
    for point_id, payload in points:
        chunk_id = payload.get("chunk_id")
        if not isinstance(chunk_id, str) or not chunk_id:
            continue
        checked += 1
        expected = _point_id(chunk_id)
        if point_id.lower() != expected.lower():
            mismatches += 1
            if len(samples) < _MAX_SAMPLES:
                samples.append(
                    {
                        "chunk_id": chunk_id,
                        "point_id": point_id,
                        "expected": expected,
                    }
                )
            if mismatches <= _MAX_SAMPLES:
                findings.add(
                    "qdrant_point_id_mismatch",
                    {
                        "chunk_id": chunk_id,
                        "point_id": point_id,
                        "expected": expected,
                    },
                )
    return {
        "checked": checked,
        "min_required": _POINT_ID_MIN,
        "mismatches": mismatches,
        "samples": samples,
    }


def _cmp(field: str, pg_value: Any, engine_value: Any) -> bool:
    if field in ("seq", "doc_version"):
        try:
            return int(pg_value) == int(engine_value)
        except (TypeError, ValueError):
            return False
    return pg_value == engine_value


def audit_qdrant_payload_fields(
    qdrant: dict[str, Any],
    pg_chunks: dict[str, dict[str, Any]],
    findings: Findings,
) -> dict[str, Any]:
    """项 5：Qdrant payload 与 PG 行逐字段一致 + 字段类型契约。"""
    checked = 0
    mismatched = 0
    missing_fields = 0
    samples: list[dict[str, Any]] = []
    for chunk_id, payload in qdrant["records"].items():
        row = pg_chunks[chunk_id]
        checked += 1
        absent = [f for f in _QDRANT_PAYLOAD_FIELDS if f not in payload]
        if absent:
            missing_fields += 1
            findings.add(
                "qdrant_payload_missing_fields",
                {"chunk_id": chunk_id, "fields": absent},
            )
        diffs: dict[str, Any] = {}
        for field in (
            "doc_id", "corpus_id", "data_level", "doc_version", "seq"
        ):
            if field in payload and not _cmp(field, row[field], payload[field]):
                diffs[field] = {"pg": row[field], "qdrant": payload[field]}
        is_table = payload.get("is_table")
        if not isinstance(is_table, bool):
            diffs["is_table"] = {
                "pg": row["is_table"], "qdrant": is_table,
                "note": "is_table 必须为布尔",
            }
        elif is_table != row["is_table"]:
            diffs["is_table"] = {"pg": row["is_table"], "qdrant": is_table}
        section_path = payload.get("section_path")
        if not isinstance(section_path, list) or not all(
            isinstance(item, str) for item in section_path
        ):
            diffs["section_path"] = {
                "pg": row["section_path"], "qdrant": section_path,
                "note": "section_path 必须为 list[str]（可空）",
            }
        elif [str(item) for item in section_path] != row["section_path"]:
            diffs["section_path"] = {
                "pg": row["section_path"], "qdrant": section_path,
            }
        clause = payload.get("clause")
        if clause is not None and not isinstance(clause, str):
            diffs["clause"] = {
                "pg": row["clause"], "qdrant": clause,
                "note": "clause 只能为 null 或字符串",
            }
        elif (clause or None) != (row["clause"] or None):
            diffs["clause"] = {"pg": row["clause"], "qdrant": clause}
        if diffs:
            mismatched += 1
            if len(samples) < _MAX_SAMPLES:
                samples.append({"chunk_id": chunk_id, "diffs": diffs})
            if mismatched <= _MAX_SAMPLES:
                findings.add(
                    "qdrant_payload_field_mismatch",
                    {"chunk_id": chunk_id, "diffs": diffs},
                )
    return {
        "checked": checked,
        "mismatched": mismatched,
        "missing_fields": missing_fields,
        "samples": samples,
    }


def audit_meili_fields(
    meili: dict[str, Any],
    pg_chunks: dict[str, dict[str, Any]],
    findings: Findings,
) -> dict[str, Any]:
    """项 6：Meili 字段与 PG 行一致 + settings 契约。

    字段缺失/空 index_text 已在 meili_collect 翻页时记录；此处比对
    doc_id/corpus_id/data_level/doc_version/seq 与 PG 事实源。
    """
    checked = 0
    mismatched = 0
    samples: list[dict[str, Any]] = []
    for record in meili["records"]:
        chunk_id = record.get("chunk_id")
        if not isinstance(chunk_id, str) or not chunk_id:
            continue
        row = pg_chunks.get(chunk_id)
        if row is None:
            continue  # 孤儿已在分类阶段记入 findings
        checked += 1
        diffs: dict[str, Any] = {}
        for field in (
            "doc_id", "corpus_id", "data_level", "doc_version", "seq"
        ):
            if not _cmp(field, row[field], record.get(field)):
                diffs[field] = {"pg": row[field], "meili": record.get(field)}
        if diffs:
            mismatched += 1
            if len(samples) < _MAX_SAMPLES:
                samples.append({"chunk_id": chunk_id, "diffs": diffs})
            if mismatched <= _MAX_SAMPLES:
                findings.add(
                    "meili_field_mismatch",
                    {"chunk_id": chunk_id, "diffs": diffs},
                )
    engine_settings = meili["settings"]
    filterable = [
        str(x) for x in engine_settings.get("filterableAttributes") or []
    ]
    searchable = [
        str(x) for x in engine_settings.get("searchableAttributes") or []
    ]
    settings_ok = sorted(filterable) == sorted(_MEILI_FILTERABLE) and (
        searchable == _MEILI_SEARCHABLE
    )
    if not settings_ok:
        findings.add(
            "meili_settings_mismatch",
            {
                "filterableAttributes": filterable,
                "searchableAttributes": searchable,
                "expected_filterable": _MEILI_FILTERABLE,
                "expected_searchable": _MEILI_SEARCHABLE,
            },
        )
    return {
        "checked": checked,
        "mismatched": mismatched,
        "samples": samples,
        "empty_index_text": meili["empty_index_text"],
        "settings": {
            "filterableAttributes": filterable,
            "searchableAttributes": searchable,
            "ok": settings_ok,
        },
    }


def audit_qdrant_collection(
    settings: Any, qdrant_raw: dict[str, Any], findings: Findings
) -> dict[str, Any]:
    """项 7：集合配置（distance/size）+ payload 索引。"""
    expected_size = int(settings.embedding_dim)
    distance_ok = qdrant_raw["distance"].lower() == "cosine"
    size_ok = qdrant_raw["size"] == expected_size
    index_diffs = {
        field: {"expected": schema,
                "actual": qdrant_raw["payload_schema"].get(field)}
        for field, schema in _QDRANT_PAYLOAD_INDEX.items()
        if qdrant_raw["payload_schema"].get(field) != schema
    }
    if index_diffs:
        findings.add(
            "qdrant_payload_index_mismatch",
            {"diffs": index_diffs, "actual_schema": qdrant_raw["payload_schema"]},
        )
    if not distance_ok or not size_ok:
        findings.add(
            "qdrant_collection_config_mismatch",
            {
                "distance": qdrant_raw["distance"],
                "size": qdrant_raw["size"],
                "expected_distance": "Cosine",
                "expected_size": expected_size,
            },
        )
    return {
        "distance": qdrant_raw["distance"],
        "size": qdrant_raw["size"],
        "expected_size": expected_size,
        "payload_schema": qdrant_raw["payload_schema"],
        "ok": distance_ok and size_ok and not index_diffs,
    }


def audit_per_doc(
    docs: dict[str, dict[str, Any]],
    pg_by_doc: dict[str, set[str]],
    qdrant: dict[str, Any],
    meili: dict[str, Any],
    raced: dict[str, str],
    findings: Findings,
) -> dict[str, Any]:
    """项 2：逐 indexed 文档三层行数/集合比对（竞态文档除外，在飞文档
    天然不参与：只有 indexed 文档进入循环）。"""
    rows: list[dict[str, Any]] = []
    count_mismatch = 0
    set_mismatch = 0
    for doc_id, doc in sorted(docs.items()):
        if doc["parse_status"] != "indexed":
            continue
        pg_ids = pg_by_doc.get(doc_id, set())
        qd_ids = qdrant["by_doc"].get(doc_id, set())
        me_ids = meili["by_doc"].get(doc_id, set())
        row: dict[str, Any] = {
            "doc_id": doc_id,
            "title": _trunc(doc["title"], _TITLE_MAX),
            "version": doc["version"],
            "pg": len(pg_ids),
            "qdrant": len(qd_ids),
            "meili": len(me_ids),
        }
        if doc_id in raced:
            row["raced"] = raced[doc_id]
            rows.append(row)
            continue
        counts_equal = len(pg_ids) == len(qd_ids) == len(me_ids)
        sets_equal = pg_ids == qd_ids == me_ids
        row["ok"] = counts_equal and sets_equal
        if not counts_equal:
            count_mismatch += 1
            findings.add(
                "doc_count_mismatch",
                {
                    "doc_id": doc_id,
                    "pg": len(pg_ids),
                    "qdrant": len(qd_ids),
                    "meili": len(me_ids),
                },
            )
        if not sets_equal:
            set_mismatch += 1
            detail = {
                "doc_id": doc_id,
                "missing_in_qdrant": sorted(pg_ids - qd_ids)[:_MAX_SAMPLES],
                "extra_in_qdrant": sorted(qd_ids - pg_ids)[:_MAX_SAMPLES],
                "missing_in_meili": sorted(pg_ids - me_ids)[:_MAX_SAMPLES],
                "extra_in_meili": sorted(me_ids - pg_ids)[:_MAX_SAMPLES],
            }
            findings.add("doc_chunk_set_mismatch", detail)
            row["set_diff_samples"] = {
                key: value
                for key, value in detail.items()
                if key != "doc_id" and value
            }
        rows.append(row)
    return {
        "indexed_docs": len(rows),
        "count_mismatch_docs": count_mismatch,
        "set_mismatch_docs": set_mismatch,
        "raced_docs": len(raced),
        "rows": rows,
    }


def audit_chunk_audit_meta(
    docs: dict[str, dict[str, Any]], findings: Findings
) -> dict[str, Any]:
    """项 8：逐 indexed 文档 chunk_audit 数值完整性（任何违反即失败）。"""
    checked = 0
    violations: list[dict[str, Any]] = []
    for doc_id, doc in sorted(docs.items()):
        if doc["parse_status"] != "indexed":
            continue
        checked += 1
        reason = None
        if not doc["has_chunk_audit"]:
            reason = "missing_chunk_audit"
        else:
            try:
                missing_n = int(doc["numeric_missing_count"])
            except (TypeError, ValueError):
                missing_n = -1
            if missing_n != 0:
                reason = f"numeric_missing_count={missing_n}"
            elif str(doc["numeric_multiset_ok"]).lower() != "true":
                reason = f"numeric_multiset_ok={doc['numeric_multiset_ok']}"
        if reason:
            violations.append({"doc_id": doc_id, "reason": reason})
            findings.add("chunk_audit_violation", {"doc_id": doc_id,
                                                   "reason": reason})
    return {"checked": checked, "violations": violations}


def audit_chain(reader: PgReader, findings: Findings) -> dict[str, Any]:
    """项 9：审计哈希链只读等价校验（PgStore.audit_chain_status 同逻辑，
    不构造 PgStore，规避其构造期链头兜底 INSERT）。"""
    rows = reader.query(
        "SELECT seq, id, ts, user_id, action, resource, detail, outcome, "
        "prev_hash, hash FROM audit_events ORDER BY seq"
    )
    prev_hash = ""
    broken: str | None = None
    for index, row in enumerate(rows):
        if index > 0 and row["prev_hash"] != prev_hash:
            broken = f"审计链断裂：事件 {row['id']} 的 prev_hash 不匹配"
            break
        expected = audit_hash(
            event_id=row["id"],
            ts=row["ts"],
            user_id=row["user_id"],
            action=row["action"],
            resource=row["resource"],
            detail=parse_audit_detail(row["detail"]),
            outcome=row["outcome"],
            prev_hash=row["prev_hash"],
        )
        if row["hash"] != expected:
            broken = f"审计链被篡改：事件 {row['id']} 的哈希不匹配"
            break
        prev_hash = row["hash"]
    head_rows = reader.query(
        "SELECT last_seq, last_hash FROM audit_chain_head WHERE id = 1"
    )
    verified = broken is None
    head: dict[str, Any] | None = None
    if not head_rows:
        verified = False
        broken = broken or "缺少审计链头锚点"
    else:
        head = {
            "last_seq": head_rows[0]["last_seq"],
            "last_hash": head_rows[0]["last_hash"],
        }
        if not rows:
            if head["last_seq"]:
                verified = False
                broken = broken or "审计事件为空但链头非空"
        else:
            last = rows[-1]
            if (
                last["seq"] != head["last_seq"]
                or last["hash"] != head["last_hash"]
            ):
                verified = False
                broken = broken or "审计链尾部与链头锚点不一致"
    if not verified:
        findings.add("audit_chain_broken", {"reason": broken})
    return {
        "verified": verified,
        "events": len(rows),
        "chain_head": head,
        "reason": broken,
        "note": "只读等价实现：SET default_transaction_read_only 会话内重算"
                "哈希链（不构造 PgStore，规避链头兜底 INSERT）",
    }


def audit_compensation_window(
    reader: PgReader,
    docs: dict[str, dict[str, Any]],
    seed: int,
    findings: Findings,
) -> dict[str, Any]:
    """项 10：补偿窗口语义抽检（只读）。

    a) 随机取一个 indexed 文档，核对活不变量「切片行 doc_version 快照 ==
       documents.version」；
    b) 全体 indexed 文档的 stale 行计数（非 0 即失败：文档 indexed 而
       切片行仍是旧版本时，_assemble 会把整个文档从答案中过滤掉）；
    c) 内存 fake store 演示 _assemble 对「旧版本快照 / PG 无此行」命中
       的丢弃（纯内存，不触任何引擎）；
    d) 引用 tests/ 既有测试覆盖（用例名在仓库测试源码中核实存在）。
    """
    indexed_ids = sorted(
        doc_id for doc_id, doc in docs.items()
        if doc["parse_status"] == "indexed"
    )
    rng = random.Random(seed)
    sampled: dict[str, Any] | None = None
    if indexed_ids:
        sampled_id = rng.choice(indexed_ids)
        versions = reader.query(
            "SELECT MIN(doc_version) AS min_v, MAX(doc_version) AS max_v, "
            "COUNT(*) AS n FROM chunks WHERE doc_id = %s",
            (sampled_id,),
        )[0]
        sampled = {
            "doc_id": sampled_id,
            "title": _trunc(docs[sampled_id]["title"], _TITLE_MAX),
            "document_version": docs[sampled_id]["version"],
            "chunk_rows": int(versions["n"] or 0),
            "chunk_doc_version_min": versions["min_v"],
            "chunk_doc_version_max": versions["max_v"],
        }
    stale_rows = reader.query(
        "SELECT c.doc_id, c.id, c.doc_version, d.version "
        "FROM chunks c JOIN documents d ON d.id = c.doc_id "
        "WHERE d.parse_status = 'indexed' AND c.doc_version <> d.version"
    )
    for row in stale_rows[:_MAX_SAMPLES]:
        findings.add(
            "indexed_doc_stale_version_rows",
            {
                "doc_id": row["doc_id"],
                "chunk_id": row["id"],
                "chunk_doc_version": row["doc_version"],
                "document_version": row["version"],
            },
        )

    # c) 内存演示：DistributedIndex._assemble 只依赖 store（引擎与
    # embedder 不被触达），对生产代码做只读行为验证。
    probe: dict[str, Any] = {
        "scenario": "in-memory fake store（不触引擎）",
        "dropped_stale_version": None,
        "dropped_engine_drift": None,
    }
    try:
        from finrag_saturn.adapters.stores.distributed_index import (
            DistributedIndex,
        )
        from finrag_saturn.types import Chunk, Document

        class _FakeStore:
            """_assemble 最小依赖替身：文档当前版本 + 切片行版本快照。"""

            def __init__(self, *, current: int, snapshot: int) -> None:
                self.current = current
                self.snapshot = snapshot

            def get_document(self, document_id: str) -> Document:
                return Document(
                    id=document_id, corpus_id="research", title="t",
                    source_uri="s", format="pdf", version=self.current,
                )

            def get_chunks_by_ids(self, ids: list[str]) -> list[tuple]:
                return [
                    (
                        Chunk(id=cid, doc_id="d1", seq=0, text="x"),
                        "research", "internal", self.snapshot,
                    )
                    for cid in ids
                    if cid != "ghost"
                ]

        def _hits(store: _FakeStore, engine_hit: tuple[str, float]) -> list:
            index = DistributedIndex(
                store=store, embedder=object(),
                qdrant=None, meili=None,  # type: ignore[arg-type]
            )
            return index._assemble(  # type: ignore[arg-type]
                [engine_hit], route="vector", raw_route="vector"
            )

        # 场景 1：文档已 bump 到 v2，引擎命中的切片行快照仍为 v1 → 丢弃。
        probe["dropped_stale_version"] = not _hits(
            _FakeStore(current=2, snapshot=1), ("c1", 0.9)
        )
        # 场景 2：引擎返回 PG 无对应行的残留 id → 丢弃。
        probe["dropped_engine_drift"] = not _hits(
            _FakeStore(current=2, snapshot=2), ("ghost", 0.9)
        )
    except Exception as exc:  # noqa: BLE001
        probe["error"] = str(exc)
    if (
        probe["dropped_stale_version"] is not True
        or probe["dropped_engine_drift"] is not True
    ):
        findings.add("compensation_window_probe_failed", probe)

    tests_src = _read_text(
        _REPO_ROOT / "tests" / "test_distributed_index.py"
    )
    logic_src = _read_text(
        _REPO_ROOT / "src" / "finrag_saturn" / "adapters" / "stores"
        / "distributed_index.py"
    )
    return {
        "sampled_doc": sampled,
        "stale_version_rows_total": len(stale_rows),
        "in_memory_probe": probe,
        "logic": {
            "file": "src/finrag_saturn/adapters/stores/distributed_index.py",
            "function": "DistributedIndex._assemble",
            "source_present": "doc_version" in logic_src
            and "_assemble" in logic_src,
        },
        "tests": list(_COMPENSATION_TESTS),
        "tests_present_in_repo": all(
            ref.split("::")[-1] in tests_src for ref in _COMPENSATION_TESTS
        ),
        "note": "「旧版本 chunk 不在 PG」场景需写入引擎才能构造（本审计只读"
                "不可行）；以活不变量 + 内存演示 + 既有测试覆盖替代。",
    }


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


# ---- 主流程 ----


def run_audit(settings: Any, out_path: Path) -> tuple[dict[str, Any], int]:
    started = time.perf_counter()
    findings = Findings()
    reader = PgReader(settings.pg_dsn)
    try:
        docs = load_pg_documents(reader)
        pg_chunks, pg_by_doc, pg_total = load_pg_chunks(reader)
        qdrant_raw = qdrant_collect(settings, findings)
        meili_raw = meili_collect(settings, findings)

        # 竞态检测：引擎读取期间文档行状态/版本变化或增删 → 该文档本轮
        # 不入逐文档一致性判定（避免把 worker 正在写的文档误判为 drift）。
        docs_after = {
            row["id"]: (row["parse_status"], int(row["version"] or 0))
            for row in reader.query(
                "SELECT id, parse_status, version FROM documents"
            )
        }
        raced: dict[str, str] = {}
        for doc_id, doc in docs.items():
            after = docs_after.get(doc_id)
            if after is None:
                raced[doc_id] = "deleted_during_audit"
            elif after != (doc["parse_status"], doc["version"]):
                raced[doc_id] = (
                    f"{doc['parse_status']}@v{doc['version']} -> "
                    f"{after[0]}@v{after[1]}"
                )
        for doc_id in docs_after:
            if doc_id not in docs:
                raced[doc_id] = "created_during_audit"

        qdrant = classify_engine_items(
            "qdrant",
            [payload for _, payload in qdrant_raw["points"]],
            docs, pg_chunks, findings,
        )
        meili = classify_engine_items(
            "meili", meili_raw["records"], docs, pg_chunks, findings
        )

        indexed_count = sum(
            1 for doc in docs.values() if doc["parse_status"] == "indexed"
        )
        total_docs = len(docs)
        partial = indexed_count < total_docs
        global_totals = {
            "pg_chunks": pg_total,
            "qdrant_points": qdrant_raw["total"],
            "meili_documents": meili_raw["total"],
            "qdrant_matched": qdrant["matched"],
            "meili_matched": meili["matched"],
            "qdrant_orphan_points": qdrant["orphan_count"],
            "meili_orphan_documents": meili["orphan_count"],
        }
        # 终态（全部 indexed）时原始总量必须三方相等；部分完成时以逐文档
        # 比对为准（pending/indexing 文档的 PG 行与引擎在飞点位允许瞬态差）。
        if not partial:
            totals = (
                pg_total, qdrant_raw["total"], int(meili_raw["total"] or 0)
            )
            if len(set(totals)) != 1:
                findings.add(
                    "global_totals_mismatch",
                    {"pg": totals[0], "qdrant": totals[1], "meili": totals[2]},
                )

        # 在飞文档引擎点位单列（项 3：不误判为 drift）。
        inflight_qdrant = {
            doc_id: {
                "doc_status": docs[doc_id]["parse_status"],
                "points": count,
            }
            for doc_id, count in qdrant["inflight_by_doc"].items()
        }
        inflight_meili = {
            doc_id: {
                "doc_status": docs[doc_id]["parse_status"],
                "documents": count,
            }
            for doc_id, count in meili["inflight_by_doc"].items()
        }

        overview = audit_documents_overview(docs)
        point_ids = audit_point_ids(qdrant_raw["points"], findings)
        payload_check = audit_qdrant_payload_fields(
            qdrant, pg_chunks, findings
        )
        meili_check = audit_meili_fields(meili_raw, pg_chunks, findings)
        collection_check = audit_qdrant_collection(
            settings, qdrant_raw, findings
        )
        per_doc = audit_per_doc(docs, pg_by_doc, qdrant, meili, raced, findings)
        chunk_audit = audit_chunk_audit_meta(docs, findings)
        chain = audit_chain(reader, findings)
        compensation = audit_compensation_window(
            reader, docs, seed=int(time.time()), findings=findings
        )

        report: dict[str, Any] = {
            "script": "t3_audit_consistency",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "env": {
                "store_backend": settings.store_backend,
                "index_backend": settings.index_backend,
                "qdrant_url": settings.qdrant_url,
                "qdrant_collection": settings.qdrant_collection,
                "meili_url": settings.meili_url,
                "meili_index": settings.meili_index,
                "embedding_dim": settings.embedding_dim,
            },
            "partial": {
                "flag": partial,
                "indexed_docs": indexed_count,
                "total_docs": total_docs,
                "note": (
                    f"partial：{indexed_count}/{total_docs} indexed"
                    if partial
                    else "全量完成状态"
                ),
            },
            "documents": overview,
            "global_totals": global_totals,
            "inflight_engine_items": {
                "qdrant_by_doc": inflight_qdrant,
                "meili_by_doc": inflight_meili,
            },
            "raced_docs": raced,
            "per_doc": per_doc,
            "point_id_check": point_ids,
            "qdrant_payload_check": payload_check,
            "meili_check": meili_check,
            "qdrant_collection": collection_check,
            "chunk_audit_check": chunk_audit,
            "audit_chain": chain,
            "compensation_window": compensation,
            "inconsistencies": {
                "count": len(findings),
                "items": findings.items,
            },
            "elapsed_sec": round(time.perf_counter() - started, 1),
            "verdict": "PASS" if not findings else "FAIL",
        }
    finally:
        reader.close()

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    return report, (0 if report["verdict"] == "PASS" else 1)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="R3 三层一致性审计（PG ↔ Qdrant ↔ Meili，只读）"
    )
    parser.add_argument(
        "--out",
        default="",
        help="报告 JSON 输出路径（缺省 local/data/experiments/t3/audit-<UTC时间戳>.json）",
    )
    parser.add_argument(
        "--max-samples",
        type=int,
        default=_MAX_SAMPLES,
        help="每类不一致的报告样例上限（默认 5）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    global _MAX_SAMPLES
    _MAX_SAMPLES = max(1, args.max_samples)
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )
    # qdrant-client/httpx 逐请求 INFO 日志对审计摘要无用，压到 WARNING。
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = load_app_settings()
    if (
        settings.store_backend != "postgres"
        or settings.index_backend != "distributed"
    ):
        logger.error(
            "本脚本只审计生产分布式栈（postgres + distributed）；当前 %s + %s",
            settings.store_backend,
            settings.index_backend,
        )
        return 2

    tag = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    out_path = (
        Path(args.out) if args.out
        else _local_paths.data_dir() / "experiments" / "t3" / f"audit-{tag}.json"
    )
    logger.info(
        "三层一致性审计开始（只读）：Qdrant=%s Meili=%s",
        settings.qdrant_collection,
        settings.meili_index,
    )
    try:
        report, code = run_audit(settings, out_path)
    except AuditError as exc:
        logger.error("审计失败：%s", exc)
        return 2

    totals = report["global_totals"]
    inflight = report["inflight_engine_items"]
    inflight_qd = sum(v["points"] for v in inflight["qdrant_by_doc"].values())
    inflight_me = sum(
        v["documents"] for v in inflight["meili_by_doc"].values()
    )
    per_doc = report["per_doc"]
    print("=" * 66)
    print(f"报告：{out_path}")
    print(f"状态：{report['partial']['note']}")
    print(
        f"三层总量：PG={totals['pg_chunks']} Qdrant={totals['qdrant_points']}"
        f" Meili={totals['meili_documents']}"
        f"｜在飞点位：Qdrant={inflight_qd} Meili={inflight_me}"
        f"｜孤儿：Qdrant={totals['qdrant_orphan_points']}"
        f" Meili={totals['meili_orphan_documents']}"
    )
    print(
        f"逐文档：indexed={per_doc['indexed_docs']}"
        f" 行数不一致={per_doc['count_mismatch_docs']}"
        f" 集合不一致={per_doc['set_mismatch_docs']}"
        f" 竞态跳过={per_doc['raced_docs']}"
    )
    print(
        f"点 id 契约：checked={report['point_id_check']['checked']}"
        f"（要求≥{_POINT_ID_MIN}）"
        f" 不符={report['point_id_check']['mismatches']}"
        f"｜Qdrant payload 不一致={report['qdrant_payload_check']['mismatched']}"
        f"｜Meili 字段不一致={report['meili_check']['mismatched']}"
        f" index_text 空={report['meili_check']['empty_index_text']}"
    )
    print(
        f"集合配置：{report['qdrant_collection']['distance']}"
        f"/{report['qdrant_collection']['size']}"
        f" ok={report['qdrant_collection']['ok']}"
        f"｜Meili settings ok={report['meili_check']['settings']['ok']}"
        f"｜chunk_audit 违规={len(report['chunk_audit_check']['violations'])}"
    )
    compensation = report["compensation_window"]
    print(
        f"审计链：verified={report['audit_chain']['verified']}"
        f" events={report['audit_chain']['events']}"
        f"｜补偿窗口：indexed 文档 stale 行="
        f"{compensation['stale_version_rows_total']}"
        f" 内存探针(stale/drift)="
        f"{compensation['in_memory_probe'].get('dropped_stale_version')}"
        f"/{compensation['in_memory_probe'].get('dropped_engine_drift')}"
        f" 测试覆盖={compensation['tests_present_in_repo']}"
    )
    print(f"不一致总数：{report['inconsistencies']['count']}")
    for item in report["inconsistencies"]["items"][:10]:
        detail = json.dumps(item["detail"], ensure_ascii=False)
        print(f"  - [{item['category']}] {detail[:200]}")
    print(f"结论：{report['verdict']}（exit {code}）")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
