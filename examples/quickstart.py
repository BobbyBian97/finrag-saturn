"""Minimal FinRAG Saturn example.

Run from the repository root:

    python examples/quickstart.py

Without an API key this still demonstrates ingestion, BM25 retrieval, and
source metadata. Configure ``FINRAG_API_KEY`` (and optionally ``FINRAG_BASE_URL``
/ ``FINRAG_CHAT_MODEL``) to exercise question answering.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

from finrag_saturn import FinRAGSaturn, Settings


def _location(hit) -> str:
    parts = []
    if hit.page is not None:
        parts.append(f"第 {hit.page} 页")
    if hit.sheet:
        parts.append(f"工作表 {hit.sheet}")
    if hit.row_start is not None:
        parts.append(f"第 {hit.row_start} 行")
    heading = getattr(hit, "heading", None)
    if heading:
        parts.append(heading)
    return " · ".join(parts) or hit.source_path


def main() -> None:
    project_root = Path(__file__).resolve().parent.parent
    defaults = Settings.from_env()
    settings = dataclasses.replace(
        defaults, db_path=project_root / "data" / "quickstart.db"
    )

    question = "公司 2024 年营业收入和净利润分别是多少？"
    with FinRAGSaturn(settings) as rag:
        document = rag.add_file(project_root / "examples" / "sample_financial_report.md")
        print(f"已导入：{document.title}（{document.chunk_count} 个文本块）")

        print("\n检索结果：")
        for hit in rag.search(question, top_k=3):
            print(f"[{hit.rank}] {hit.title} — {_location(hit)}")
            print(f"    {hit.text[:120]}...")

        if not rag.chat_configured:
            print("\n未配置聊天模型，跳过问答。")
            print("设置 FINRAG_API_KEY 后可运行完整 RAG 问答。")
            return

        answer = rag.ask(question)
        print("\n回答：")
        print(answer.text)
        if answer.citations:
            print("\n引用：")
            for citation in answer.citations:
                print(f"[{citation.number}] {citation.title} — {_location(citation)}")
                print(f"    {citation.snippet}")


if __name__ == "__main__":
    main()
