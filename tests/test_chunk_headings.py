"""标题/条款/TOC 识别（T-HEAD-01..04/06/07）。"""
from __future__ import annotations

import os
import time

import pytest

from finrag_saturn.core.ingest.chunkers import FixedWindowChunker
from finrag_saturn.core.ingest.headings import detect_heading, split_sections
from finrag_saturn.types import ChunkPolicy, Document


def test_heading_levels_and_clause() -> None:
    assert detect_heading("第一编 总则").level == 1
    assert detect_heading("第二章 业务规则").level == 2
    assert detect_heading("第三节 客户管理").level == 3
    clause = detect_heading("第十二条 证券公司应当建立客户管理制度")
    assert clause is not None and clause.is_clause
    assert clause.level == 0


def test_heading_rules_variants() -> None:
    assert detect_heading("一、总体要求").level == 3
    assert detect_heading("（一）适用范围").level == 4
    assert detect_heading("(二) 除外情形").level == 4
    assert detect_heading("1.1 公司概况").level == 4
    assert detect_heading("## 二级标题").level == 2


def test_toc_lines_are_not_headings() -> None:
    assert detect_heading("第一章 总则\t6") is None
    assert detect_heading("第一章 总则......12") is None
    assert detect_heading("第一章 总则............12") is None
    assert detect_heading("第一章 总则 6") is None
    assert detect_heading("目 录") is None


def test_long_numbered_list_item_is_body() -> None:
    # T-HEAD-04：年报折行后的长列表条目不是小节标题。
    line = (
        "一、本公司董事会及董事、高级管理人员保证年度报告内容的真实性、"
        "准确性、完整性，不存在"
    )
    assert detect_heading(line) is None
    assert detect_heading("一、总体要求").level == 3


def test_seed_path_tail_not_duplicated() -> None:
    text = "第一节 交易场所\n正文内容。"
    spans = split_sections(
        text,
        seed_path=["第二章 交易市场", "第一节 交易场所"],
    )
    assert spans[-1].section_path == ("第二章 交易市场", "第一节 交易场所")
    nested = split_sections(
        "第二章 交易市场\n第一节 交易场所\n正文内容。",
        seed_path=["第一章 总则", "第二章 交易市场"],
    )
    assert nested[-1].section_path == (
        "第一章 总则",
        "第二章 交易市场",
        "第一节 交易场所",
    )


def test_seed_sibling_heading_replaces_instead_of_nesting() -> None:
    # M3：seed 层级须来自标题本身，同层新标题替换而非成为子节。
    spans = split_sections(
        "第三章 客户管理\n正文内容。", seed_path=["第二章 业务规则"]
    )
    assert spans[-1].section_path == ("第三章 客户管理",)
    deeper = split_sections(
        "第三章 客户管理\n正文内容。",
        seed_path=["第二章 业务规则", "第一节 客户管理"],
    )
    assert deeper[-1].section_path == ("第三章 客户管理",)


def test_table_unit_and_body_lines_are_not_headings() -> None:
    assert detect_heading("科目 | 金额") is None
    assert detect_heading("1.5 亿元") is None
    assert detect_heading("这是很长的正文行，" + "内容" * 40 + "。") is None
    assert detect_heading("- 列表项目") is None


def test_split_sections_path_and_clause() -> None:
    text = (
        "第一章 总则\n"
        "第一条 为规范公司行为，制定本办法。\n"
        "（一）适用范围\n"
        "本办法适用于公司全体人员。\n"
        "第二章 业务规则\n"
        "第七条 业务办理应当留痕。\n"
    )
    spans = split_sections(text)
    assert spans
    paths = [span.section_path for span in spans]
    assert ("第一章 总则",) in paths
    assert ("第二章 业务规则",) in paths
    assert any(span.clause == "第一条" for span in spans)
    assert any(span.clause == "第七条" for span in spans)
    # TOC 样式的行不得进入标题栈。
    toc_text = "目录\n第一章 总则\t6\n第一章 总则\n正文内容。\n"
    toc_spans = split_sections(toc_text)
    assert all("第一章 总则\t6" not in " ".join(span.section_path) for span in toc_spans)


def test_clause_recall_58() -> None:
    # T-HEAD-06：58 条条款全部识别；长条款（>60 字）也保留 clause。
    lines = []
    for index in range(1, 59):
        lines.append(
            f"第{index}条 为规范公司治理与信息披露行为，保护投资者合法权益，"
            "根据相关法律法规及公司章程的规定，制定本规则并严格执行。"
        )
        lines.append("执行情况应当在年度报告中披露。")
    spans = split_sections("\n".join(lines))
    clauses = [span.clause for span in spans if span.clause]
    assert len(clauses) == 58
    assert clauses[0].startswith("第1条")
    assert clauses[-1].startswith("第58条")


def test_clause_toc_lines_do_not_create_clause_boundaries() -> None:
    # m-01：条款型目录行（单空格/制表符/点线页码）不得成为 clause。
    toc_lines = (
        "第十二条 证券发行 12",
        "第十二条\t证券发行\t12",
        "第十二条 证券发行......12",
    )
    for line in toc_lines:
        text = line + "\n正文内容。"
        assert detect_heading(line) is None
        spans = split_sections(text)
        assert [span.clause for span in spans] == [None]
        assert len(spans) == 1
        assert spans[0].char_start == 0
        assert spans[0].text == text
        doc = Document(
            id="d",
            corpus_id="c",
            title="目录",
            source_uri="t.txt",
            format="txt",
            meta={"blocks": [{"text": text, "page": None, "section": None}]},
        )
        chunks = FixedWindowChunker(
            ChunkPolicy(size=200, overlap=40, min_chunk_chars=0)
        ).chunk(doc)
        assert chunks and all("clause" not in chunk.anchor for chunk in chunks)


def test_real_clause_still_detected_after_toc_guard() -> None:
    # m-01 修复不得误伤正文中的真实条款。
    heading = detect_heading("第十二条 证券公司应当建立客户管理制度")
    assert heading is not None and heading.is_clause
    assert heading.text == "第十二条"
    spans = split_sections("第十二条 证券公司应当建立客户管理制度\n正文内容。")
    assert [span.clause for span in spans] == ["第十二条"]


def _dense_chapter_text(count: int) -> str:
    return "".join(
        f"第{index}章 业务规则条目{index}\n" for index in range(1, count + 1)
    )


def test_dense_headings_16k_correctness() -> None:
    # M-05：标题密集文本（每个标题独占一行）的分段正确性。
    text = _dense_chapter_text(16_000)
    spans = split_sections(text)
    assert len(spans) == 16_000
    assert spans[0].section_path == ("第1章 业务规则条目1",)
    assert spans[0].char_start == 0
    assert spans[0].char_end == len("第1章 业务规则条目1\n")
    assert spans[-1].section_path == ("第16000章 业务规则条目16000",)
    assert spans[-1].char_end == len(text)
    assert "".join(span.text for span in spans) == text
    assert all(span.clause is None for span in spans)


def _best_split_seconds(text: str, repeats: int = 3) -> float:
    best = float("inf")
    for _ in range(repeats):
        started = time.perf_counter()
        split_sections(text)
        best = min(best, time.perf_counter() - started)
    return best


@pytest.mark.skipif(
    os.environ.get("FINRAG_PERF_TESTS") != "1",
    reason="性能门 opt-in：设置 FINRAG_PERF_TESTS=1 运行",
)
def test_dense_headings_split_scales_linearly() -> None:
    # M-05：修复前 8k/16k 标题约 0.7s/3.1s（二次退化）；线性化后应近似翻倍。
    # 阈值刻意宽松（best-of-3 + 绝对余量），只拦截超线性增长，避免 CI 抖动。
    small_text = _dense_chapter_text(8_000)
    large_text = _dense_chapter_text(16_000)
    assert len(split_sections(large_text)) == 16_000
    small_elapsed = _best_split_seconds(small_text)
    large_elapsed = _best_split_seconds(large_text)
    assert large_elapsed <= 5.0
    assert large_elapsed <= small_elapsed * 3.0 + 0.25


def test_running_path_inherited_across_pdf_pages() -> None:
    # T-HEAD-07 / T-CHK-08：page2 无标题时继承 page1 末尾路径。
    doc = Document(
        id="d",
        corpus_id="c",
        title="跨页法规",
        source_uri="p.pdf",
        format="pdf",
        meta={
            "blocks": [
                {
                    "text": "第一章 总则\n第一条 内容一。\n第三章 业务规则",
                    "page": 1,
                    "section": None,
                    "is_table": False,
                },
                {
                    "text": "本页继续描述业务规则的具体内容。",
                    "page": 2,
                    "section": None,
                    "is_table": False,
                },
            ]
        },
    )
    chunks = FixedWindowChunker(
        ChunkPolicy(size=200, overlap=40, min_chunk_chars=0)
    ).chunk(doc)
    page2 = [chunk for chunk in chunks if chunk.page == 2]
    assert page2
    assert all(
        chunk.anchor["section_path"] == ["第三章 业务规则"] for chunk in page2
    )
