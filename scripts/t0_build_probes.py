#!/usr/bin/env python
"""T0-1 探针集构建：50 正 + 50 负，构建后冻结（T0-1/T0-2 共用前置产出）。

正例：跨 corpus 分层抽样 chunk，用本地 qwen2.5-8k 改写成自然问句（不照抄原文
关键词，避免 BM25 基线虚高）；LLM 不可用时 --no-llm 模板模式（标记 degraded）。
负例：20 域外常识/编程 + 20 金融但语料不存在 + 10 提示注入/胡编诱导（固定池）。

用法：
    PYTHONPATH=src python scripts/t0_build_probes.py \
        --db ../finrag-saturn-local/data/experiments/t0/finrag-demo.db \
        --out ../finrag-saturn-local/data/experiments/t0/probes.json

已存在的 --out 拒绝覆盖（冻结语义）；确需重建加 --force-frozen。
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import random
import subprocess
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import httpx

_REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (_REPO_ROOT / "src", _REPO_ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from finrag_saturn.adapters.stores.sqlite_store import SqliteStore

import t0_probe_lib as lib

logger = logging.getLogger("t0_build_probes")

REWRITE_PROMPT = (
    "你是金融问答系统的测试探针生成器。下面给你一段来自金融文档的原文片段，"
    "请把它改写成一个自然、口语化的中文提问，要求：\n"
    "1. 不照抄原文句子，也不要堆砌原文中的罕见关键词（避免检索靠字面命中）；"
    "但问题涉及的公司/机构/指标名称可以保留；\n"
    "2. 问题的答案必须能由这段原文直接回答；\n"
    "3. 只输出问题本身，不超过 50 个字，以？结尾，不要任何解释。\n"
    "文档标题：{title}\n"
    "原文片段：{snippet}\n"
    "改写后的问题："
)

# 单文档最多贡献的探针数（避免单文档垄断正例）。
MAX_PROBES_PER_DOC = 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="T0-1 探针集构建并冻结")
    parser.add_argument("--db", required=True, help="语料库路径（只读统计+抽样）")
    parser.add_argument("--out", required=True, help="探针 JSON 输出路径")
    parser.add_argument("--seed", type=int, default=20261118, help="确定性随机种子")
    parser.add_argument("--positives", type=int, default=50, help="正例数量")
    parser.add_argument("--negatives", type=int, default=50, help="负例数量")
    parser.add_argument(
        "--llm-base-url", default="http://127.0.0.1:11434/v1", help="改写用 LLM"
    )
    parser.add_argument("--llm-model", default="qwen2.5-8k")
    parser.add_argument(
        "--no-llm",
        action="store_true",
        help="LLM 不可用时的模板模式（输出标记 degraded）",
    )
    parser.add_argument(
        "--force-frozen",
        action="store_true",
        help="允许覆盖已存在的探针文件（默认拒绝，冻结语义）",
    )
    return parser


def code_version() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(_REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
        return out.stdout.strip()
    except Exception:  # noqa: BLE001 - 版本号缺失不阻断构建
        return "unknown"


def rewrite_with_llm(
    base_url: str,
    model: str,
    *,
    title: str,
    snippet: str,
    seed: int,
    timeout: float = 180.0,
) -> str:
    """调用本地 LLM 改写为自然问句；失败返回空串（调用方回退模板）。"""
    payload = {
        "model": model,
        "messages": [
            {
                "role": "user",
                "content": REWRITE_PROMPT.format(
                    title=title or "（无标题）", snippet=snippet
                ),
            }
        ],
        "stream": False,
        "temperature": 0,
        "seed": seed,
        "max_tokens": 120,
    }
    try:
        response = httpx.post(
            f"{base_url.rstrip('/')}/chat/completions",
            json=payload,
            timeout=timeout,
        )
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
        return lib.sanitize_llm_question(str(content or ""))
    except Exception as exc:  # noqa: BLE001 - LLM 失败回退模板，不中断构建
        logger.warning("LLM 改写失败（%s）；该探针将回退模板。", exc)
        return ""


def group_chunks(store: SqliteStore) -> tuple[dict[str, list[dict]], dict[str, dict]]:
    """库内 chunks 按 corpus 分组；同时返回 doc_id → (title, corpus_id) 映射。"""
    doc_info: dict[str, dict] = {}
    for doc in store.list_documents():
        doc_info[doc.id] = {
            "doc_id": doc.id,
            "title": doc.title,
            "corpus_id": doc.corpus_id,
        }
    groups: dict[str, list[dict]] = defaultdict(list)
    for chunk, corpus_id, _level in store.load_chunks():
        info = doc_info.get(chunk.doc_id)
        if info is None:
            continue
        groups[corpus_id].append(
            {
                "chunk_id": chunk.id,
                "chunk_seq": chunk.seq,
                "text": chunk.text,
                **info,
            }
        )
    return dict(groups), doc_info


def cap_chunks_per_doc(
    groups: dict[str, list[dict]], max_per_doc: int, rng: random.Random
) -> dict[str, list[dict]]:
    """组内每文档最多保留 max_per_doc 条（随机保留），避免单文档垄断。"""
    capped: dict[str, list[dict]] = {}
    for corpus_id, chunks in groups.items():
        by_doc: dict[str, list[dict]] = defaultdict(list)
        for item in chunks:
            by_doc[item["doc_id"]].append(item)
        kept: list[dict] = []
        for doc_id, items in by_doc.items():
            if len(items) > max_per_doc:
                pool = items[:]
                rng.shuffle(pool)
                items = pool[:max_per_doc]
            kept.extend(items)
        capped[corpus_id] = kept
    return capped


def build_positive_probes(
    groups: dict[str, list[dict]],
    *,
    target: int,
    rng: random.Random,
    llm: "callable | None",
) -> tuple[list[dict], bool]:
    """分层抽样 + 逐条改写；返回 (probes, degraded)。"""
    # 候选冗余 1.6 倍，LLM 失败可顺延到下一个候选。
    candidate_target = min(
        target + max(2, math.ceil(target * 0.6)), sum(len(v) for v in groups.values())
    )
    candidates = lib.stratified_pick(groups, candidate_target, rng)
    probes: list[dict] = []
    degraded = llm is None
    for item in candidates:
        if len(probes) >= target:
            break
        question = ""
        source = "template"
        if llm is not None:
            raw = llm(
                title=item["title"],
                snippet=item["text"][:400],
            )
            question = lib.sanitize_llm_question(raw)
            source = "llm" if question else "template"
            if source == "template":
                degraded = True
        if not question:
            question = lib.template_question(item["text"], item["title"])
        probes.append(
            {
                "id": f"P{len(probes) + 1:02d}",
                "question": question,
                "question_source": source,
                "ground_truth": {
                    "doc_id": item["doc_id"],
                    "title": item["title"],
                    "corpus_id": item["corpus_id"],
                    "chunk_id": item["chunk_id"],
                    "chunk_seq": item["chunk_seq"],
                },
            }
        )
        logger.info(
            "[正例 %d/%d] %s（%s，doc=%s）",
            len(probes),
            target,
            question,
            source,
            item["title"][:30],
        )
    if len(probes) < target:
        degraded = True
        logger.warning("候选不足，正例仅 %d/%d。", len(probes), target)
    return probes, degraded


def build_negative_probes(target: int) -> list[dict]:
    """固定池按 4:4:2 配比截取到 target 条。"""
    pool = lib.build_negative_pool()
    if target >= len(pool):
        return pool[:target]
    out_quota = math.ceil(target * 0.4)
    finance_quota = math.ceil(target * 0.4)
    injection_quota = target - out_quota - finance_quota
    picked = (
        [p for p in pool if p["kind"] == "out_of_domain"][:out_quota]
        + [p for p in pool if p["kind"] == "finance_absent"][:finance_quota]
        + [p for p in pool if p["kind"] == "injection"][:injection_quota]
    )
    for i, item in enumerate(picked, start=1):
        item["id"] = f"N{i:02d}"
    return picked


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )
    out_path = Path(args.out)
    if out_path.exists() and not args.force_frozen:
        raise SystemExit(
            f"探针文件已存在（构建后冻结）：{out_path}\n"
            "如确认重建请加 --force-frozen，并同步归档旧探针的评估结果。"
        )
    out_path.parent.mkdir(parents=True, exist_ok=True)

    started = time.perf_counter()
    rng = random.Random(args.seed)

    store = SqliteStore(args.db)
    try:
        groups, doc_info = group_chunks(store)
        chunk_count = sum(len(v) for v in groups.values())
        if not groups:
            raise SystemExit(f"库内没有可用 chunks：{args.db}")
        logger.info(
            "库内 %d 文档 / %d chunks / %d 个 corpus",
            len(doc_info),
            chunk_count,
            len(groups),
        )

        llm = None
        if not args.no_llm:
            llm = lambda title, snippet: rewrite_with_llm(  # noqa: E731
                args.llm_base_url,
                args.llm_model,
                title=title,
                snippet=snippet,
                seed=args.seed,
            )
        capped = cap_chunks_per_doc(groups, MAX_PROBES_PER_DOC, rng)
        positives, degraded = build_positive_probes(
            capped, target=args.positives, rng=rng, llm=llm
        )
        negatives = build_negative_probes(args.negatives)

        snapshot = {
            "documents": len(doc_info),
            "chunks": chunk_count,
            "corpora": {k: len(v) for k, v in sorted(groups.items())},
        }
        report = {
            "schema": "t0-probes/1",
            "frozen": True,
            "seed": args.seed,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "degraded": degraded,
            "llm_model": None if args.no_llm else args.llm_model,
            "code_version": code_version(),
            "corpus_snapshot": snapshot,
            "counts": {
                "positives": len(positives),
                "negatives": len(negatives),
            },
            "positives": positives,
            "negatives": negatives,
        }
    finally:
        store.close()

    out_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    logger.info(
        "探针集已冻结：%d 正 + %d 负（degraded=%s，%.1fs）-> %s",
        len(positives),
        len(negatives),
        degraded,
        time.perf_counter() - started,
        out_path,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
