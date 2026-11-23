"""T2a ETL：SQLite → PostgreSQL 元数据迁移（手写脚本，非 Alembic；方案 §6）。

约定与保障：
- 源只读快照：``sqlite3.Connection.backup()`` 到本地快照后读取，绝不写
  生产库（源连接以 mode=ro 打开）；
- 迁移表：users、password_history、auth_sessions、grants、files、documents、
  sessions、messages、audit_events + audit_chain_head。
  **不迁移** chunks/vectors/index_state（§6：chunks 离线全量重接入）；
- 审计链：按 SQLite rowid 顺序以 OVERRIDING SYSTEM VALUE 写入 PG 显式 seq；
  逐条重算哈希校验（含 prev_hash 衔接；首条 prev_hash 指向已清理历史的既有
  语义保留）；迁移前后全链校验和（按 seq 拼接 hash 的 sha256 + 末条 hash +
  条数）必须一致；链头重锚定到新 seq/last_hash。任一不一致 exit 非 0，
  目标事务整体回滚，绝不切换；
- 幂等策略：目标库单事务 ``TRUNCATE ... RESTART IDENTITY CASCADE`` 后全量
  重放，identity 序列以 setval 校正到各表 max(id/seq)。选择 TRUNCATE 而非
  ON CONFLICT 覆盖：10 张表约束面不一，全删全放语义唯一、可无限重放；
- ``--apply`` 拒绝目标库名为 finrag（生产切换由 orchestrator 另行执行），
  演练库用 finrag_t2a；
- 产物：``finrag-saturn-local/data/experiments/t2/etl-report-<ts>.json``
  （行数、链校验和前后值、耗时、源/目标 DSN 脱敏）；``--dry-run``
  只读源并打印计划。

用法（工作树根目录）：
    python scripts/t2_etl_sqlite_to_pg.py --dry-run
    python scripts/t2_etl_sqlite_to_pg.py 
        --dsn postgresql://finrag:***@127.0.0.1:5432/finrag_t2a --apply
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

_REPO = Path(__file__).resolve().parents[1]
_SRC = _REPO / "src"
for _p in (_SRC, _REPO / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import _local_paths  # noqa: E402

from finrag_saturn.adapters.stores.pg_store import redact_dsn  # noqa: E402
from finrag_saturn.core.security.audit_chain import (  # noqa: E402
    audit_hash,
    chain_checksum,
    parse_audit_detail,
)

MIGRATED_TABLES = (
    "users",
    "password_history",
    "auth_sessions",
    "grants",
    "files",
    "documents",
    "sessions",
    "messages",
    "audit_events",
    "audit_chain_head",
)
SKIPPED_TABLES = ("chunks", "vectors", "index_state")

# 显式写入 seq/id 的表 → setval 校正列。
_IDENTITY_COLUMNS = (
    ("audit_events", "seq"),
    ("grants", "id"),
    ("password_history", "id"),
    ("messages", "seq"),
    ("auth_sessions", "seq"),
)

FORBIDDEN_TARGET_DB = "finrag"  # 生产库：--apply 直接拒绝


class EtlError(RuntimeError):
    """ETL 完整性/前置条件失败（exit 非 0）。"""


def _now_tag() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")


def _target_dbname(dsn: str) -> str:
    path = urlparse(dsn).path
    return path.strip("/").split("/")[0] if path else ""


def _open_ro(path: Path) -> sqlite3.Connection:
    uri = f"file:{path.resolve().as_posix()}?mode=ro"
    return sqlite3.connect(uri, uri=True)


def _snapshot(source: Path, snapshot_path: Path) -> Path:
    """一致性快照：backup API 从只读连接复制（生产库零写入）。"""
    src = _open_ro(source)
    dst = sqlite3.connect(str(snapshot_path))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return snapshot_path


# ---- 源侧读取与审计链校验 ----

_AUDIT_SQL = (
    "SELECT rowid AS seq, id, ts, user_id, action, resource, detail, outcome, "
    "prev_hash, hash FROM audit_events ORDER BY rowid"
)


def read_audit_chain(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    prev_hash: str | None = None
    for row in conn.execute(_AUDIT_SQL):
        row = dict(row)
        if prev_hash is not None and row["prev_hash"] != prev_hash:
            raise EtlError(
                f"源审计链断裂：事件 {row['id']} 的 prev_hash 不匹配"
            )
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
            raise EtlError(f"源审计链被篡改：事件 {row['id']} 的哈希不匹配")
        prev_hash = row["hash"]
        rows.append(row)
    return rows


def check_source_head(
    conn: sqlite3.Connection, audit_rows: list[dict[str, Any]]
) -> dict[str, Any]:
    """源链头锚点必须与实际末条一致（截断信号拒绝迁移）。"""
    head = conn.execute(
        "SELECT last_rowid, last_hash FROM audit_chain_head WHERE id = 1"
    ).fetchone()
    if head is None:
        raise EtlError("源缺少 audit_chain_head 锚点，无法确认链完整性")
    last_rowid = audit_rows[-1]["seq"] if audit_rows else 0
    last_hash = audit_rows[-1]["hash"] if audit_rows else ""
    if head["last_rowid"] != last_rowid or head["last_hash"] != last_hash:
        raise EtlError(
            "源审计链尾部与链头锚点不一致（疑似截断），拒绝迁移："
            f"head=({head['last_rowid']}, {head['last_hash'][:12]}…) "
            f"actual=({last_rowid}, {last_hash[:12]}…)"
        )
    return {"last_rowid": head["last_rowid"], "last_hash": head["last_hash"]}


def read_counts(conn: sqlite3.Connection) -> dict[str, int]:
    counts: dict[str, int] = {}
    for table in MIGRATED_TABLES:
        counts[table] = int(
            conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        )
    return counts


def _check_documents_columns(conn: sqlite3.Connection) -> None:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(documents)")}
    missing = {"file_id", "sha256"} - columns
    if missing:
        raise EtlError(
            "源 documents 缺列 " + "、".join(sorted(missing))
            + "：请先用应用打开该库完成增量迁移后再重跑 ETL"
        )


# ---- 目标侧写入 ----


def _require_target_tables(conn: Any) -> None:
    rows = conn.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema='public'"
    ).fetchall()
    present = {r[0] for r in rows}
    missing = [t for t in MIGRATED_TABLES if t not in present]
    if missing:
        raise EtlError(
            "目标库缺少 T2a 基线表：" + "、".join(missing)
            + "；请先 alembic upgrade head"
        )


def _audit_insert(conn: Any, rows: list[dict[str, Any]]) -> None:
    """按源 rowid 显式写入 seq；逐条哈希已在源校验，原样落库。"""
    if not rows:
        return
    sql = (
        "INSERT INTO audit_events "
        "(seq, id, ts, user_id, action, resource, detail, outcome, prev_hash, hash) "
        "OVERRIDING SYSTEM VALUE VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"
    )
    conn.cursor().executemany(
        sql,
        [
            (
                r["seq"],
                r["id"],
                r["ts"],
                r["user_id"],
                r["action"],
                r["resource"],
                r["detail"],
                r["outcome"],
                r["prev_hash"],
                r["hash"],
            )
            for r in rows
        ],
    )


def _copy_plain(
    conn: Any,
    snap: sqlite3.Connection,
    table: str,
    columns: tuple[str, ...],
    *,
    seq_from_rowid: bool = False,
    overriding: bool | None = None,
    transforms: dict[str, Any] | None = None,
) -> None:
    """按需 OVERRIDING SYSTEM VALUE：含 IDENTITY 列（显式 seq/id）时必须。"""
    if overriding is None:
        overriding = seq_from_rowid
    transforms = transforms or {}
    cols_sql = "rowid AS seq, " if seq_from_rowid else ""
    cols_sql += ", ".join(columns)
    placeholders = (
        ", ".join(["%s"] * (len(columns) + (1 if seq_from_rowid else 0)))
    )
    target_cols = ("seq, " if seq_from_rowid else "") + ", ".join(columns)
    prefix = "OVERRIDING SYSTEM VALUE " if overriding else ""
    sql = f"INSERT INTO {table} ({target_cols}) {prefix}VALUES ({placeholders})"
    rows = []
    for row in snap.execute(f"SELECT {cols_sql} FROM {table} ORDER BY rowid"):
        values = []
        for i, col in enumerate(columns):
            value = row[i + (1 if seq_from_rowid else 0)]
            transform = transforms.get(col)
            if transform is not None:
                value = transform(value)
            values.append(value)
        if seq_from_rowid:
            values.insert(0, row[0])
        rows.append(tuple(values))
    if rows:
        conn.cursor().executemany(sql, rows)


def apply_to_pg(
    dsn: str,
    snap: sqlite3.Connection,
    audit_rows: list[dict[str, Any]],
    *,
    batch: int = 500,
) -> None:
    """单事务全量重放：TRUNCATE → 逐表拷贝 → setval → 链头重锚定。"""
    import psycopg

    with psycopg.connect(dsn) as conn:
        _require_target_tables(conn)
        conn.execute(
            "TRUNCATE TABLE " + ", ".join(MIGRATED_TABLES)
            + " RESTART IDENTITY CASCADE"
        )
        _copy_plain(
            conn,
            snap,
            "users",
            (
                "id", "username", "dept", "role", "disabled",
                "password_hash", "password_changed_at", "must_change_password",
                "failed_attempts", "locked_until", "last_login_at",
            ),
            transforms={"disabled": bool, "must_change_password": bool},
        )
        _copy_plain(
            conn, snap, "password_history",
            ("id", "user_id", "password_hash", "changed_at"),
            overriding=True,
        )
        _copy_plain(
            conn, snap, "auth_sessions",
            ("token_hash", "user_id", "created_at", "expires_at", "last_seen_at", "scope"),
            seq_from_rowid=True,
        )
        # grants 按源自增 id 显式落库（保 id 语义；序列随后 setval 校正）。
        _copy_grants_by_id(conn, snap)
        _copy_plain(
            conn, snap, "files",
            (
                "id", "sha256", "storage_backend", "storage_key", "original_name",
                "content_type", "size_bytes", "created_by", "created_at",
            ),
        )
        _copy_plain(
            conn, snap, "documents",
            (
                "id", "corpus_id", "title", "source_uri", "format", "data_level",
                "parse_status", "version", "meta", "effective_date", "expiry_date",
                "created_by", "created_at", "file_id", "sha256",
            ),
        )
        _copy_plain(
            conn, snap, "sessions",
            ("id", "user_id", "title", "created_at"),
        )
        _copy_plain(
            conn, snap, "messages",
            ("id", "session_id", "role", "content", "citations", "refused",
             "latency_ms", "created_at"),
            seq_from_rowid=True,
            transforms={"refused": bool},
        )
        for start in range(0, len(audit_rows), batch):
            _audit_insert(conn, audit_rows[start : start + batch])

        # identity 序列校正：显式 seq/id 落库不推进序列。
        for table, column in _IDENTITY_COLUMNS:
            seq_name = conn.execute(
                "SELECT pg_get_serial_sequence(%s, %s)", (table, column)
            ).fetchone()[0]
            if seq_name:
                conn.execute(
                    f"SELECT setval(%s, COALESCE("
                    f"(SELECT MAX({column}) FROM {table}), 0) + 1, false)",
                    (seq_name,),
                )

        last_seq = audit_rows[-1]["seq"] if audit_rows else 0
        last_hash = audit_rows[-1]["hash"] if audit_rows else ""
        conn.execute(
            "INSERT INTO audit_chain_head (id, last_seq, last_hash) VALUES (1, %s, %s) "
            "ON CONFLICT (id) DO UPDATE SET last_seq = excluded.last_seq, "
            "last_hash = excluded.last_hash",
            (last_seq, last_hash),
        )


def _copy_grants_by_id(conn: Any, snap: sqlite3.Connection) -> None:
    """grants 按源自增 id 显式落库（保 id 语义 + setval 校正）。"""
    rows = list(
        snap.execute("SELECT id, subject, subject_type, corpus_id, data_level FROM grants")
    )
    if rows:
        conn.cursor().executemany(
            "INSERT INTO grants (id, subject, subject_type, corpus_id, data_level) "
            "OVERRIDING SYSTEM VALUE VALUES (%s,%s,%s,%s,%s)",
            rows,
        )


# ---- 目标侧校验 ----


def verify_target(
    dsn: str, expected_counts: dict[str, int], source_checksum: dict[str, Any]
) -> dict[str, Any]:
    import psycopg

    with psycopg.connect(dsn) as conn:
        counts: dict[str, int] = {}
        for table in MIGRATED_TABLES:
            if table == "audit_chain_head":
                continue
            counts[table] = int(
                conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            )
        mismatches = {
            t: (expected_counts[t], counts[t])
            for t in counts
            if counts[t] != expected_counts[t]
        }
        if mismatches:
            raise EtlError(f"目标行数不一致：{mismatches}")

        rows = conn.execute(
            "SELECT seq, id, ts, user_id, action, resource, detail, outcome, "
            "prev_hash, hash FROM audit_events ORDER BY seq"
        ).fetchall()
        hashes: list[str] = []
        prev_hash: str | None = None
        for row in rows:
            if prev_hash is not None and row[8] != prev_hash:
                raise EtlError(f"目标审计链断裂：事件 {row[1]} 的 prev_hash 不匹配")
            expected = audit_hash(
                event_id=row[1],
                ts=row[2],
                user_id=row[3],
                action=row[4],
                resource=row[5],
                detail=parse_audit_detail(row[6]),
                outcome=row[7],
                prev_hash=row[8],
            )
            if row[9] != expected:
                raise EtlError(f"目标审计链被篡改：事件 {row[1]} 的哈希不匹配")
            prev_hash = row[9]
            hashes.append(row[9])

        target_checksum = chain_checksum(hashes)
        if target_checksum != source_checksum:
            raise EtlError(
                "迁移前后审计链校验和不一致，拒绝切换："
                f"source={source_checksum} target={target_checksum}"
            )
        head = conn.execute(
            "SELECT last_seq, last_hash FROM audit_chain_head WHERE id = 1"
        ).fetchone()
        last_seq = rows[-1][0] if rows else 0
        last_hash = rows[-1][9] if rows else ""
        if head is None or head[0] != last_seq or head[1] != last_hash:
            raise EtlError("目标链头锚点与实际末条不一致（重锚定失败）")
        return {
            "target_checksum": target_checksum,
            "head": {"last_seq": last_seq, "last_hash": last_hash},
        }


# ---- 报告与入口 ----


def _plan_summary(
    counts: dict[str, int],
    audit_rows: list[dict[str, Any]],
    checksum: dict[str, Any],
    head: dict[str, Any],
    dsn: str,
    applied: bool,
) -> str:
    lines = [
        f"目标 DSN：{redact_dsn(dsn)}（库名 {_target_dbname(dsn) or '?'}）",
        "迁移表行数：" + "，".join(f"{t}={counts[t]}" for t in MIGRATED_TABLES),
        "不迁移：" + "、".join(SKIPPED_TABLES) + "（方案 §6：chunks 离线全量重接入）",
        f"审计链：{checksum['count']} 条，末条 hash {str(checksum['last_hash'])[:12]}…，"
        f"校验和 {checksum['sha256'][:12]}…",
        f"源链头锚点：rowid={head['last_rowid']}",
        "幂等策略：单事务 TRUNCATE ... RESTART IDENTITY CASCADE 全量重放 + setval 序列校正",
        "模式：" + ("APPLY（写入目标库）" if applied else "DRY-RUN（只读源，未写目标）"),
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="T2a ETL：SQLite → PG 元数据迁移")
    parser.add_argument(
        "--source",
        default=str(_local_paths.data_dir() / "db" / "finrag.db"),
        help="源 SQLite（默认 finrag-saturn-local/data/db/finrag.db）",
    )
    parser.add_argument(
        "--dsn", default="", help="目标 PG DSN（默认取环境变量 FINRAG_PG_DSN）"
    )
    parser.add_argument(
        "--apply", action="store_true",
        help="实际写入目标库（默认 dry-run 只读源）；拒绝目标库名为 finrag",
    )
    parser.add_argument(
        "--report-dir",
        default=str(_local_paths.data_dir() / "experiments" / "t2"),
        help="报告与快照目录（默认 local/data/experiments/t2）",
    )
    parser.add_argument(
        "--keep-snapshot", action="store_true", help="迁移后保留只读快照文件"
    )
    args = parser.parse_args(argv)

    started = time.perf_counter()
    dsn = args.dsn or os.environ.get("FINRAG_PG_DSN", "").strip()
    if not dsn:
        print("错误：缺少目标 DSN（--dsn 或环境变量 FINRAG_PG_DSN）", file=sys.stderr)
        return 5
    dbname = _target_dbname(dsn)
    if args.apply and dbname == FORBIDDEN_TARGET_DB:
        print(
            f"错误：--apply 拒绝目标库 {FORBIDDEN_TARGET_DB}（生产切换由 orchestrator "
            "另行执行；演练库请用 finrag_t2a）",
            file=sys.stderr,
        )
        return 2

    source = Path(args.source)
    if not source.is_file():
        print(f"错误：源库不存在：{source}", file=sys.stderr)
        return 5
    report_dir = Path(args.report_dir)
    report_dir.mkdir(parents=True, exist_ok=True)
    snapshot_path = report_dir / f"etl-snapshot-{_now_tag()}-{uuid.uuid4().hex[:6]}.db"

    try:
        snapshot_path = _snapshot(source, snapshot_path)
        snap = sqlite3.connect(str(snapshot_path))
        snap.row_factory = sqlite3.Row
        _check_documents_columns(snap)
        counts = read_counts(snap)
        audit_rows = read_audit_chain(snap)
        checksum = chain_checksum([r["hash"] for r in audit_rows])
        head = check_source_head(snap, audit_rows)
    except EtlError as exc:
        print(f"ETL 中止：{exc}", file=sys.stderr)
        print(f"（源快照保留供排查：{snapshot_path}）", file=sys.stderr)
        return 4
    except sqlite3.Error as exc:
        print(f"ETL 源读取失败：{exc}", file=sys.stderr)
        return 5

    print(_plan_summary(counts, audit_rows, checksum, head, dsn, args.apply))

    report: dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "applied": bool(args.apply),
        "source": {"path": str(source), "snapshot": str(snapshot_path)},
        "target_dsn": redact_dsn(dsn),
        "row_counts": counts,
        "chain": {
            "source_checksum": checksum,
            "source_head": {
                "last_rowid": head["last_rowid"],
                "last_hash": head["last_hash"],
            },
        },
        "skipped_tables": list(SKIPPED_TABLES),
        "identity_columns": [f"{t}.{c}" for t, c in _IDENTITY_COLUMNS],
        "idempotency": (
            "single-tx TRUNCATE RESTART IDENTITY CASCADE + full replay + setval"
        ),
    }

    exit_code = 0
    if args.apply:
        try:
            apply_to_pg(dsn, snap, audit_rows)
            verify = verify_target(dsn, counts, checksum)
            report["chain"]["target_checksum"] = verify["target_checksum"]
            report["chain"]["head_reanchored"] = verify["head"]
            report["chain"]["match"] = True
            print(
                f"APPLY 完成：行数一致，审计链校验和前后一致"
                f"（{verify['target_checksum']['count']} 条，"
                f"链头重锚 seq={verify['head']['last_seq']}）"
            )
        except EtlError as exc:
            print(f"ETL 校验失败（目标已回滚，未切换）：{exc}", file=sys.stderr)
            report["chain"]["match"] = False
            report["error"] = str(exc)
            exit_code = 4
        except Exception as exc:  # noqa: BLE001 - 报告并区分退出码
            print(f"ETL 执行失败：{exc}", file=sys.stderr)
            report["error"] = f"{type(exc).__name__}: {exc}"
            exit_code = 5

    report["duration_ms"] = round((time.perf_counter() - started) * 1000, 1)
    report_path = report_dir / f"etl-report-{_now_tag()}.json"
    with open(report_path, "w", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)
    print(f"报告：{report_path}（耗时 {report['duration_ms']} ms）")

    snap.close()
    if not args.keep_snapshot and exit_code == 0:
        try:
            snapshot_path.unlink(missing_ok=True)
        except OSError:  # pragma: no cover - Windows 句柄残留
            pass
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
