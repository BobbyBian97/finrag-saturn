"""章节/条款识别（P0-3）：标题层级、条款边界、TOC 排除。

识别只依赖文本行与可选的 DOCX 样式名，不引入新依赖。标题/条款来自
法规与年报的常见编号形式；TOC 行（点线、省略号、制表符/连续空格 + 页码）
不得进入标题栈。
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

MAX_HEADING_CHARS = 60
SECTION_MAX_DEPTH = 4
SECTION_MAX_CHARS = 40
CLAUSE_MAX_CHARS = 40
# 列表式编号（一、/（一））多为段内条目：超长行按正文处理，避免年报
# 折行后的整段陈述被误判为小节标题（T-HEAD-04）。
LIST_HEADING_MAX_CHARS = 30

_CN_ORDINAL_RE = re.compile(r"^[一二三四五六七八九十]+、")
_CN_PAREN_ORDINAL_RE = re.compile(r"^[（(][一二三四五六七八九十]+[）)]")
_HEADING_RULES: tuple[tuple[re.Pattern[str], int], ...] = (
    (re.compile(r"^第[一二三四五六七八九十百千零〇0-9]+编"), 1),
    (re.compile(r"^第[一二三四五六七八九十百千零〇0-9]+章"), 2),
    (re.compile(r"^第[一二三四五六七八九十百千零〇0-9]+节"), 3),
    (_CN_ORDINAL_RE, 3),
    (_CN_PAREN_ORDINAL_RE, 4),
    (re.compile(r"^\d+(?:\.\d+){1,3}\s+"), 4),
    (
        re.compile(
            r"^(?:PART|ITEM|ARTICLE|SECTION)\s+[IVXLC0-9]+", re.IGNORECASE
        ),
        2,
    ),
)
_CLAUSE_RE = re.compile(
    r"^第[一二三四五六七八九十百千零〇0-9]+条(?:之[一二三四五六七八九十]+)?"
)
_MD_RE = re.compile(r"^(#{1,6})\s+(\S.*)$")
# 点线/省略号/中间点，或制表符/连续空白 + 页码。
_TOC_RE = re.compile(r"(?:\.{3,}|…{2,}|·{3,}|\t|\s{2,})\s*\d+\s*$")
# 目录条目也可能只用一个空格连接页码（部分 Word 模板）；仅用于排除标题，
# 不用于进入目录区域，避免误伤以数字结尾的正文标题。
_TOC_ENTRY_RE = re.compile(r"(?:[.…·]{3,}|\s+)\s*\d+\s*$")
_TOC_MARKER_RE = re.compile(r"^目\s*录$")
_UNIT_SUFFIX_RE = re.compile(
    r"^(?:亿元|万元|千元|百万元|元|%|％|股|人|家|项)"
)


@dataclass(frozen=True)
class Heading:
    text: str
    level: int
    is_clause: bool = False


@dataclass(frozen=True)
class SectionSpan:
    text: str
    char_start: int
    char_end: int
    section_path: tuple[str, ...]
    clause: str | None


def normalize_heading(text: str) -> str:
    """折叠空白并截断标题，保证 anchor 体积可控。"""
    return " ".join(text.split())[:SECTION_MAX_CHARS]


def is_toc_paragraph(style_name: str | None, text: str) -> bool:
    """DOCX/HTML 解析器共用：toc* 样式、目录标题、点线/制表符页码行。"""
    if style_name and style_name.lower().startswith("toc"):
        return True
    s = text.strip()
    return bool(_TOC_MARKER_RE.match(s) or _TOC_RE.search(s))


def is_toc_entry(text: str) -> bool:
    """带页码后缀的目录条目（含单空格页码）；不进入标题栈。"""
    return bool(_TOC_ENTRY_RE.search(text.strip()))


def detect_heading(line: str) -> Heading | None:
    """识别一行是否为标题或条款；TOC 行、表格行与正文长句返回 None。"""
    s = line.strip()
    if not s or " | " in s:
        return None
    if _TOC_MARKER_RE.match(s) or _TOC_RE.search(s):
        return None
    if s.startswith(("- ", "•", "·", "－ ")):
        return None
    # TOC/行尾页码判断必须先于条款匹配：条款型目录行（单空格页码等）
    # 既不是标题也不是条款，不得产生 clause 边界（m-01）。其余路径仍
    # 保持 Markdown 标题优先，避免把“## 2024”这类标题当作目录条目。
    toc_entry = is_toc_entry(s)
    # 条款判断必须前移：长条款（含句号、超过 60 字）也要产出 clause。
    clause = _CLAUSE_RE.match(s)
    if clause and not toc_entry:
        return Heading(clause.group(0)[:CLAUSE_MAX_CHARS], 0, is_clause=True)
    if len(s) > MAX_HEADING_CHARS or "。" in s:
        return None
    if len(s) > LIST_HEADING_MAX_CHARS and (
        _CN_ORDINAL_RE.match(s) or _CN_PAREN_ORDINAL_RE.match(s)
    ):
        return None
    if s.endswith(("，", ",", "、", "；", ";", "：", ":")):
        return None
    digits = sum(ch.isdigit() for ch in s)
    if digits and digits / len(s) > 0.6:
        return None
    md = _MD_RE.match(s)
    if md:
        return Heading(normalize_heading(md.group(2)), len(md.group(1)))
    if toc_entry:
        return None
    for pattern, level in _HEADING_RULES:
        m = pattern.match(s)
        if not m:
            continue
        rest = s[m.end() :].strip()
        if rest and _UNIT_SUFFIX_RE.match(rest):
            return None
        return Heading(normalize_heading(s), level)
    return None


def split_sections(
    text: str,
    *,
    seed_path: Sequence[str] = (),
    seed_clause: str | None = None,
    enabled: bool = True,
) -> list[SectionSpan]:
    """按标题/条款边界切分文本；span 含标题行本身，路径在块内按层级维护。"""
    if not enabled:
        return [
            SectionSpan(
                text,
                0,
                len(text),
                tuple(normalize_heading(p) for p in seed_path)[
                    -SECTION_MAX_DEPTH:
                ],
                seed_clause[:CLAUSE_MAX_CHARS] if seed_clause else None,
            )
        ]

    spans: list[SectionSpan] = []
    # 层级与标题成对保存：同层新标题（如第二个“章”）必须替换旧同层项，
    # 不能按列表位置截断，否则 path 会同时出现两章（T-HEAD-07）。
    # seed 层级必须来自标题本身：按 enumerate 伪造会让“第三章”被当成
    # “第二章”的子节而无法同层替换。无法识别的标题按父级 +1 递推。
    path_entries: list[tuple[int, str]] = []
    for raw in [item for item in seed_path if item][-SECTION_MAX_DEPTH:]:
        title = normalize_heading(raw)
        detected_seed = detect_heading(title)
        if detected_seed is not None and not detected_seed.is_clause:
            level = detected_seed.level
        else:
            level = path_entries[-1][0] + 1 if path_entries else 1
        path_entries.append((level, title))
    clause = seed_clause[:CLAUSE_MAX_CHARS] if seed_clause else None
    start = 0
    offset = 0
    # 增量维护“此前是否出现过非空白字符”，等价于 not text[:offset].strip()，
    # 但避免每个标题都按偏移复制前缀（M-05：原实现 O(标题数×文本长度)）。
    seen_non_ws = False
    for raw in text.splitlines(keepends=True):
        heading = detect_heading(raw)
        if heading is not None and offset > start:
            spans.append(
                SectionSpan(
                    text[start:offset],
                    start,
                    offset,
                    tuple(title for _, title in path_entries),
                    clause,
                )
            )
            start = offset
        if heading is not None:
            if heading.is_clause:
                clause = heading.text[:CLAUSE_MAX_CHARS]
            else:
                # 解析器已把块首标题写入 section_path，块文本又保留标题行：
                # 块首同名标题视为同一节，避免 path 尾重复（DOCX/HTML 回归）。
                at_block_start = not seen_non_ws
                repeated = (
                    at_block_start
                    and bool(path_entries)
                    and heading.text == path_entries[-1][1]
                )
                if not repeated:
                    path_entries = [
                        entry
                        for entry in path_entries
                        if entry[0] < heading.level
                    ][-SECTION_MAX_DEPTH:]
                    path_entries.append((heading.level, heading.text))
                    path_entries = path_entries[-SECTION_MAX_DEPTH:]
                clause = None
        if raw.strip():
            seen_non_ws = True
        offset += len(raw)
    if start < len(text) or not spans:
        spans.append(
            SectionSpan(
                text[start:],
                start,
                len(text),
                tuple(title for _, title in path_entries),
                clause,
            )
        )
    return spans
