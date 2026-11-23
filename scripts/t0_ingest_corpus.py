#!/usr/bin/env python
"""T0-1 批量语料接入：走真实 IngestService 链路（解析→切片 v2→chunk_audit→落库）。

用法（Windows GitBash，worktree 为 cwd）：
    PYTHONPATH=src python scripts/t0_ingest_corpus.py \
        --db ../finrag-saturn-local/data/experiments/t0/finrag-demo.db \
        --with-embedding --limit 3 --resume

安全约束：
- ``--db`` 必填，缺省拒绝执行；指向生产库（local/data/db/finrag.db）同样拒绝。
- sha256 去重：内容哈希与库内已成功（INDEXED）文档重复则跳过（断点续跑幂等）。
- 混维防护：开启 embedding 时先探测模型维度，与库内既有向量维度不一致即拒绝。
- 失败文档显式 FAILED 汇总；默认 fail-fast，``--resume`` 失败后继续。
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path

# 允许直接以脚本执行（无需安装）：把 src 与 scripts 加入 sys.path。
_REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (_REPO_ROOT / "src", _REPO_ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from finrag_saturn.adapters.openai_compat.embedding import (
    OpenAICompatEmbeddingProvider,
)
from finrag_saturn.adapters.stores.hybrid_index import HybridIndex
from finrag_saturn.adapters.stores.sqlite_store import SqliteStore
from finrag_saturn.core.ingest.chunkers import FixedWindowChunker
from finrag_saturn.core.ingest.loaders import LoaderRegistry
from finrag_saturn.adapters.parsers.csv import CsvLoader
from finrag_saturn.adapters.parsers.docx import DocxLoader
from finrag_saturn.adapters.parsers.excel import ExcelLoader
from finrag_saturn.adapters.parsers.html import HtmlLoader
from finrag_saturn.adapters.parsers.ofd import OfdLoader
from finrag_saturn.adapters.parsers.pdf import PdfLoader
from finrag_saturn.adapters.parsers.text import TextLoader
from finrag_saturn.core.exceptions import IngestError
from finrag_saturn.services.ingest_service import IngestService
from finrag_saturn.types import ChunkPolicy, DataLevel, ParseStatus

import _local_paths
import t0_probe_lib as lib

logger = logging.getLogger("t0_ingest")

_PROD_DB_HINTS = (
    "finrag-saturn/data/finrag.db",
    "finrag-saturn\\data\\finrag.db",
    "finrag-saturn-local/data/db/finrag.db",
    "finrag-saturn-local\\data\\db\\finrag.db",
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="T0-1 批量语料接入（真实 IngestService 链路）"
    )
    parser.add_argument(
        "--db", required=True, help="目标 SQLite 库路径（必填；生产库被拒绝）"
    )
    parser.add_argument(
        "--data-dir",
        default=str(_local_paths.corpus_dir()),
        help="语料根目录（默认同级 finrag-saturn-local/corpus；含 5/6 大类一级子目录）",
    )
    parser.add_argument(
        "--corpus-map",
        default="",
        help="目录→corpus_id 映射 JSON 文件路径（缺省用内置映射）",
    )
    parser.add_argument(
        "--with-embedding",
        action="store_true",
        help="写入向量（bge-m3 @ Ollama /v1/embeddings）",
    )
    parser.add_argument(
        "--embedding-base-url",
        default="http://127.0.0.1:11434/v1",
    )
    parser.add_argument("--embedding-model", default="bge-m3")
    parser.add_argument("--embedding-batch-size", type=int, default=32)
    parser.add_argument(
        "--embedding-dim",
        type=int,
        default=1024,
        help="预期向量维度（探测不符即拒绝）",
    )
    parser.add_argument(
        "--limit", type=int, default=None, help="最多接入的文件数（按排序取前 N）"
    )
    parser.add_argument(
        "--data-level",
        default="public",
        choices=[level.value for level in DataLevel],
        help="语料数据分级（默认 public：全部为公开金融文档）",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="只列出计划（含去重判定），不接入"
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="失败后继续处理后续文档（默认 fail-fast 停止）",
    )
    parser.add_argument(
        "--allow-production",
        action="store_true",
        help="显式允许写入生产库（编排器离线窗口专用；默认拒绝疑似生产库）",
    )
    parser.add_argument(
        "--out", default="", help="JSON 报告输出路径（缺省打印到 stdout）"
    )
    return parser


def load_corpus_map(path: str) -> dict[str, str]:
    if not path:
        return dict(lib.DEFAULT_CORPUS_MAP)
    with open(path, encoding="utf-8") as handle:
        mapping = json.load(handle)
    if not isinstance(mapping, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in mapping.items()
    ):
        raise SystemExit(f"--corpus-map 不是 str→str 的 JSON 对象：{path}")
    return mapping


def guard_production_db(db_arg: str, *, allow: bool = False) -> Path:
    db_path = Path(db_arg).resolve()
    normalized = str(db_path).replace("\\", "/").lower()
    if not allow and any(
        hint.replace("\\", "/").lower() in normalized for hint in _PROD_DB_HINTS
    ):
        raise SystemExit(
            f"拒绝在疑似生产库上执行：{db_path}\n"
            "T0 接入只允许指向工作区临时库"
            "（如 finrag-saturn-local/data/experiments/t0/*.db）。"
        )
    if db_path.exists():
        # 已存在也不允许是主仓库库的同路径；上面已覆盖，这里保留占位。
        pass
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return db_path


def build_embedder(args: argparse.Namespace):
    return OpenAICompatEmbeddingProvider(
        base_url=args.embedding_base_url,
        api_key="ollama",
        model=args.embedding_model,
        batch_size=args.embedding_batch_size,
        timeout=300.0,
        max_retries=3,
    )


def probe_embedding_dim(embedder, expected: int) -> int:
    dim = len(embedder.embed_query("T0-1 维度探测：FinRAG-Saturn"))
    if dim != expected:
        raise SystemExit(
            f"Embedding 维度探测失败：模型输出 {dim} 维，与预期 {expected} 维不符；"
            "混维防护要求全库单一维度，请核对 --embedding-model / --embedding-dim。"
        )
    return dim


def ensure_vector_dim_consistency(store: SqliteStore, dim: int) -> None:
    """库内既有向量必须与新模型同维，否则 vstack 将崩（vector_numpy:56）。"""
    existing = store.load_vectors()
    if not existing:
        return
    sample_dim = len(next(iter(existing.values())))
    if sample_dim != dim:
        raise SystemExit(
            f"库内已有 {len(existing)} 条 {sample_dim} 维向量，与本次接入模型 "
            f"{dim} 维不一致。混维防护：请换全新库，或清空 vectors 后整库重接入"
            "（换模型 = 清空重接入，禁滚动混接入）。"
        )


def build_container_components(
    store: SqliteStore, embedder
) -> tuple[HybridIndex, IngestService]:
    """与 bootstrap.py 相同口径组装接入链路（只接接入所需组件）。"""
    index = HybridIndex(store=store, embedder=embedder, prefix_enabled=True)
    chunker = FixedWindowChunker(ChunkPolicy())
    registry = LoaderRegistry()
    for loader in (
        PdfLoader(),
        DocxLoader(),
        HtmlLoader(),
        ExcelLoader(),
        CsvLoader(),
        TextLoader(),
        OfdLoader(),
    ):
        registry.register(loader)
    ingest = IngestService(
        loaders=registry,
        chunker=chunker,
        indexer=index,
        store=store,
        policy=chunker.policy,
        audit_logger=store,
    )
    return index, ingest


def classify_targets(
    files: list[tuple[str, str]],
    indexed_shas: set[str],
    *,
    dry_run: bool,
) -> list[dict[str, object]]:
    """逐文件计算 sha256 并给出 plan（indexed=same_sha → skipped）。"""
    plan: list[dict[str, object]] = []
    for idx, (path, corpus_id) in enumerate(files, start=1):
        sha = lib.sha256_file(path)
        skipped = sha in indexed_shas
        plan.append(
            {
                "no": idx,
                "path": path,
                "corpus_id": corpus_id,
                "sha256": sha,
                "action": "skip" if skipped else "ingest",
            }
        )
        if dry_run:
            logger.info(
                "[dry-run %d/%d] %s -> %s (%s)",
                idx,
                len(files),
                Path(path).name,
                corpus_id,
                "已接入，跳过" if skipped else "待接入",
            )
    return plan


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )
    started = datetime.now(timezone.utc).isoformat()
    t0 = time.perf_counter()

    db_path = guard_production_db(args.db, allow=args.allow_production)
    corpus_map = load_corpus_map(args.corpus_map)
    files = lib.iter_corpus_files(args.data_dir, corpus_map, limit=args.limit)
    if not files:
        logger.error("语料目录没有可接入文件：%s", args.data_dir)
        return 2
    logger.info("发现 %d 个可接入文件（语料根：%s）", len(files), args.data_dir)

    store = SqliteStore(str(db_path))
    embedder = None
    dim = None
    if args.with_embedding:
        embedder = build_embedder(args)
        dim = probe_embedding_dim(embedder, args.embedding_dim)
        ensure_vector_dim_consistency(store, dim)
        logger.info(
            "embedding 探测通过：%s 输出 %d 维，batch=%d",
            args.embedding_model,
            dim,
            args.embedding_batch_size,
        )
    try:
        indexed_shas = lib.indexed_sha_set(store.list_documents())
        logger.info("库内已成功文档 t0_sha256：%d 个（去重基准）", len(indexed_shas))
        plan = classify_targets(files, indexed_shas, dry_run=args.dry_run)

        report: dict[str, object] = {
            "script": "t0_ingest_corpus",
            "started_at": started,
            "db": str(db_path),
            "data_dir": str(Path(args.data_dir).resolve()),
            "embedding": {
                "enabled": embedder is not None,
                "model": args.embedding_model if embedder else None,
                "dim": dim,
                "batch_size": args.embedding_batch_size if embedder else None,
            },
            "dry_run": args.dry_run,
            "total_files": len(plan),
        }
        if args.dry_run:
            report.update(
                {
                    "finished_at": datetime.now(timezone.utc).isoformat(),
                    "elapsed_sec": round(time.perf_counter() - t0, 2),
                    "succeeded": 0,
                    "failed": 0,
                    "skipped": sum(
                        1 for item in plan if item["action"] == "skip"
                    ),
                    "total_chunks": 0,
                    "documents": plan,
                    "failures": [],
                }
            )
            _emit(report, args.out)
            return 0

        index, ingest = build_container_components(store, embedder)
        results: list[dict[str, object]] = []
        failures: list[dict[str, object]] = []
        succeeded = skipped = failed = 0
        total_chunks = 0
        for item in plan:
            if item["action"] == "skip":
                skipped += 1
                results.append({**item, "status": "skipped"})
                logger.info(
                    "[%d/%d] SKIP %s（sha256 已成功接入）",
                    item["no"],
                    len(plan),
                    Path(str(item["path"])).name,
                )
                continue
            path = str(item["path"])
            doc_t0 = time.perf_counter()
            try:
                doc_id = ingest.ingest(
                    path,
                    corpus_id=str(item["corpus_id"]),
                    title=Path(path).stem,
                    data_level=DataLevel(args.data_level),
                    created_by="t0-ingest",
                    meta={"t0_sha256": str(item["sha256"])},
                )
                doc = store.get_document(doc_id)
                chunk_count = int((doc.meta or {}).get("chunk_count") or 0)
                doc_elapsed = time.perf_counter() - doc_t0
                succeeded += 1
                total_chunks += chunk_count
                results.append(
                    {
                        **item,
                        "status": "indexed",
                        "doc_id": doc_id,
                        "chunks": chunk_count,
                        "version": doc.version,
                        "elapsed_sec": round(doc_elapsed, 2),
                    }
                )
                logger.info(
                    "[%d/%d] OK   %s -> %s（%d chunks，%.1fs）",
                    item["no"],
                    len(plan),
                    Path(path).name,
                    item["corpus_id"],
                    chunk_count,
                    doc_elapsed,
                )
            except IngestError as exc:
                failed += 1
                record = {
                    **item,
                    "status": "failed",
                    "error": str(exc),
                    "elapsed_sec": round(time.perf_counter() - doc_t0, 2),
                }
                results.append(record)
                failures.append(record)
                logger.error(
                    "[%d/%d] FAIL %s：%s",
                    item["no"],
                    len(plan),
                    Path(path).name,
                    exc,
                )
                if not args.resume:
                    logger.error("fail-fast：未加 --resume，停止后续文档。")
                    break

        # "" = 全库口径（"*" 会被 count_* 当作字面 corpus_id 统计成 0）。
        stats = index._refresh_stats("")
        report.update(
            {
                "finished_at": datetime.now(timezone.utc).isoformat(),
                "elapsed_sec": round(time.perf_counter() - t0, 2),
                "succeeded": succeeded,
                "failed": failed,
                "skipped": skipped,
                "total_chunks": total_chunks,
                "documents": results,
                "failures": failures,
                "final_stats": {
                    "doc_count": stats.doc_count,
                    "chunk_count": stats.chunk_count,
                },
            }
        )
        _emit(report, args.out)
        logger.info(
            "接入完成：成功 %d / 失败 %d / 跳过 %d，总 chunks %d，耗时 %.1fs；报告%s",
            succeeded,
            failed,
            skipped,
            total_chunks,
            report["elapsed_sec"],
            f"已写入 {args.out}" if args.out else "见 stdout",
        )
        return 1 if failed else 0
    finally:
        store.close()


def _emit(report: dict[str, object], out: str) -> None:
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if out:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(text, encoding="utf-8")
    else:
        print(text)


if __name__ == "__main__":
    raise SystemExit(main())
