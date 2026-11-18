"""HTML 解析（F-01，公告/舆情）：stdlib 提取正文与表格，剔除 script/style。

标题识别：
- 语义标题：h1-h6、``role="heading"`` + ``aria-level``、常见 heading class/id；
- SEC inline-XBRL ``.htm`` 等没有语义标题的文档：保守的短行/样式启发式
  （粗体或下划线、短文本、非链接/目录行），仅在缺乏 h1-h6/role 标题时启用；
- 冒号结尾只过滤固定元数据标签（“索引号：”等），真实章节标题保留。

表格按栈处理嵌套：内层表格文本并入外层单元格，外层行不会因内层结束而丢失。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path

from finrag_saturn.adapters.parsers.common import (
    build_document,
    make_block,
    read_text_file,
    table_text,
)
from finrag_saturn.core.ingest.headings import (
    detect_heading,
    is_toc_entry,
    is_toc_paragraph,
    normalize_heading,
)
from finrag_saturn.core.protocols import Loader
from finrag_saturn.types import Document

_HEADING_TAGS = {f"h{level}": level for level in range(1, 7)}
# 单元格/正文内的块级标签：保留段落边界，布局表格按正文重建时才有行结构。
_BREAK_TAGS = {"p", "div", "br", "li", "section", "article"}
_VOID_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)
_META_HEADING_LABELS = frozenset(
    {
        "索引号",
        "主题分类",
        "发文机关",
        "成文日期",
        "标题",
        "发文字号",
        "发布日期",
        "来源",
        "时效",
    }
)
_META_LABEL_MAX_CHARS = 20
# 无语义标题（SEC Workiva 等）时的短行/样式启发式参数。
_STYLE_HEADING_MAX_CHARS = 120
_STYLE_HEADING_MIN_PT = 9.0
_STYLE_TITLE_MIN_PT = 14.0
_CANDIDATE_MAX_CHARS = 160
_SEMANTIC_HEADING_RE = re.compile(
    r"<h[1-6][\s>/]|role\s*=\s*[\"']?heading", re.IGNORECASE
)
_HIDDEN_STYLE_RE = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*hidden", re.IGNORECASE
)
_FONT_SIZE_RE = re.compile(
    r"font-size\s*:\s*(\d+(?:\.\d+)?)\s*(pt|px|em|rem|%)?", re.IGNORECASE
)
_FONT_WEIGHT_RE = re.compile(r"font-weight\s*:\s*([^;\"']+)", re.IGNORECASE)
_UNDERLINE_RE = re.compile(
    r"text-decoration(?:-line)?\s*:[^;\"']*underline", re.IGNORECASE
)
_NO_UNDERLINE_RE = re.compile(
    r"text-decoration(?:-line)?\s*:\s*none", re.IGNORECASE
)
_TOKEN_RE = re.compile(r"[^0-9a-zA-Z\u4e00-\u9fff]+")
_HEADING_CLASS_TOKENS = frozenset(
    {
        "heading",
        "headline",
        "title",
        "chapter",
        "sectiontitle",
        "articletitle",
        "doctitle",
        "documenttitle",
        "pagetitle",
        "maintitle",
        "newstitle",
        "biaoti",
    }
)
# 导航/分享/页脚中的同名 token 不作为标题（如 share-title、site-header）。
_NON_HEADING_CLASS_TOKENS = frozenset(
    {
        "nav",
        "menu",
        "footer",
        "header",
        "share",
        "comment",
        "related",
        "toolbar",
        "breadcrumb",
        "logo",
        "search",
        "button",
        "btn",
    }
)
_HEADING_CONTAINER_TAGS = frozenset(
    {"div", "p", "span", "section", "article", "main", "li", "td", "th"}
)
# SEC 封面/页眉常见、但不应成为章节路径的短行。
_STYLE_HEADING_STOPWORDS = frozenset(
    {"not applicable", "none", "n/a", "table of contents", "contents"}
)
_ADDRESS_RE = re.compile(
    r"\b(?:street|avenue|road|parkway|park way|suite|floor|drive|"
    r"boulevard|lane|way|p\.?\s*o\.?\s*box)\b",
    re.IGNORECASE,
)
_TOC_EN_RE = re.compile(r"^(?:table\s+of\s+)?contents$", re.IGNORECASE)
_UNDERSCORE_RE = re.compile(r"_{3,}")


def _is_meta_heading(text: str) -> bool:
    """仅固定元数据标签（“索 引 号：”等）不作为章节路径。

    旧实现把所有以冒号结尾的标题都当元数据，会误删真实章节；这里要求
    文本在固定标签集内且足够短，冒号只作为可选后缀。
    """
    compact = "".join(text.split())
    label = compact.rstrip("：:")
    return (
        bool(label)
        and len(compact) <= _META_LABEL_MAX_CHARS
        and label in _META_HEADING_LABELS
    )


def _attrs_map(attrs) -> dict[str, str]:  # noqa: ANN001
    return {key.lower(): (value or "") for key, value in attrs}


def _font_size_pt(value: str, unit: str | None) -> float:
    size = float(value)
    normalized = (unit or "pt").lower()
    if normalized == "px":
        return size * 0.75
    if normalized in {"em", "rem"}:
        return size * 12.0
    if normalized == "%":
        return size * 12.0 / 100
    return size


def _class_id_heading_level(attrs: dict[str, str]) -> int | None:
    """常见 heading class/id：heading、section-title、articleTitle、bt13 等。"""
    value = f"{attrs.get('class', '')} {attrs.get('id', '')}".lower()
    tokens: list[str] = []
    for raw in _TOKEN_RE.split(value):
        if not raw:
            continue
        tokens.append(raw)
        tokens.extend(token for token in re.findall(r"[a-z]+|\d+", raw) if token)
    if not tokens or any(t in _NON_HEADING_CLASS_TOKENS for t in tokens):
        return None
    matched = [t for t in tokens if t in _HEADING_CLASS_TOKENS]
    if not matched:
        matched = [t for t in tokens if re.fullmatch(r"bt\d*|h[1-6]", t)]
        if not matched:
            return None
    for token in tokens:
        level = re.fullmatch(r"h([1-6])", token)
        if level:
            return int(level.group(1))
    return 2


def _attr_heading_level(tag: str, attrs: dict[str, str]) -> int | None:
    if tag not in _HEADING_CONTAINER_TAGS:
        return None
    roles = attrs.get("role", "").lower().split()
    if "heading" in roles:
        raw_level = attrs.get("aria-level", "").strip()
        try:
            level = int(raw_level)
        except ValueError:
            level = 2
        return min(max(level, 1), 6)
    return _class_id_heading_level(attrs)


@dataclass(frozen=True)
class _Style:
    bold: bool = False
    underline: bool = False
    size: float | None = None
    link: bool = False


_BASE_STYLE = _Style()


@dataclass
class _TableState:
    rows: list[list[str]] = field(default_factory=list)
    row_cells: list[str] = field(default_factory=list)
    cell_buf: list[str] | None = None


@dataclass
class _Candidate:
    """SEC 短行/样式标题候选：只缓存前 160 字符，超长直接判负。"""

    tag: str
    buf_start: int
    in_table: bool
    parts: list[tuple[str, bool, bool, float | None, bool]] = field(
        default_factory=list
    )
    chars: int = 0
    complex: bool = False


class _HtmlTextExtractor(HTMLParser):
    """顺序提取正文段落与表格：表格转 " | " 行文本，作为整体块留存。"""

    _SKIP_TAGS = {"script", "style", "noscript"}

    def __init__(self, *, semantic_headings: bool = False) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[dict] = []
        self.title: str = ""
        self._semantic_headings = semantic_headings
        self._skip_depth = 0
        self._hidden_stack: list[str] = []
        self._in_title = False
        self._text_buf: list[str] = []
        self._table_stack: list[_TableState] = []
        self._heading_stack: list[tuple[int, str]] = []
        self._heading_level: int | None = None
        self._heading_depth = 0
        self._heading_buf: list[str] = []
        self._style_stack: list[tuple[str, _Style]] = []
        self._current_style = _BASE_STYLE
        self._candidates: list[_Candidate] = []

    # ------------------------------------------------------------------ 输出
    def _path(self) -> list[str]:
        return [title for _, title in self._heading_stack]

    def _cell_buffer(self) -> list[str] | None:
        if not self._table_stack:
            return None
        return self._table_stack[-1].cell_buf

    def _append_break(self) -> None:
        if self._heading_level is not None or self._in_title:
            return
        cell = self._cell_buffer()
        if cell is not None:
            cell.append("\n")
        elif not self._table_stack:
            self._text_buf.append("\n")
        for candidate in self._candidates:
            self._append_candidate(candidate, "\n", _BASE_STYLE)

    def flush_text(self) -> None:
        text = "\n".join(
            line.strip() for line in "".join(self._text_buf).splitlines() if line.strip()
        )
        if text:
            self.blocks.append(
                make_block(
                    text,
                    section=self._path()[-1] if self._heading_stack else None,
                    section_path=self._path(),
                )
            )
        self._text_buf = []

    # ------------------------------------------------------------ 标题/路径
    def _push_heading(self, level: int, text: str) -> None:
        if _is_meta_heading(text):
            return
        self._heading_stack = [
            entry for entry in self._heading_stack if entry[0] < level
        ]
        self._heading_stack.append((level, text))

    def _begin_heading(self, level: int) -> None:
        self.flush_text()
        self._invalidate_candidates()
        self._heading_level = level
        self._heading_depth = 1
        self._heading_buf = []

    def _finish_heading(self) -> None:
        text = normalize_heading("".join(self._heading_buf))
        level = self._heading_level
        self._heading_level = None
        self._heading_depth = 0
        self._heading_buf = []
        if not text:
            return
        if _is_meta_heading(text):
            # 元数据标签留在正文中，但不进入标题栈。
            if not self._table_stack:
                self._text_buf.append(f"{text}\n")
            return
        self._push_heading(level or 2, text)
        # 表格外的标题文本作为正文块首行保留；表格内标题已写入单元格，
        # 避免在表块之外重复。
        if not self._table_stack:
            self._text_buf.append(f"{text}\n")

    # ------------------------------------------------------------ 样式/候选
    def _push_style(self, tag: str, attrs: dict[str, str]) -> None:
        if tag in _VOID_TAGS:
            return
        base = self._current_style
        bold = base.bold
        underline = base.underline
        size = base.size
        link = base.link or tag == "a"
        style = attrs.get("style", "")
        weight = _FONT_WEIGHT_RE.search(style)
        if weight:
            value = weight.group(1).strip().lower()
            if value in {"bold", "bolder"}:
                bold = True
            elif value in {"normal", "lighter"}:
                bold = False
            else:
                try:
                    bold = float(value) >= 600
                except ValueError:
                    pass
        font_size = _FONT_SIZE_RE.search(style)
        if font_size:
            try:
                size = _font_size_pt(font_size.group(1), font_size.group(2))
            except ValueError:
                pass
        if "text-decoration" in style.lower():
            if _UNDERLINE_RE.search(style):
                underline = True
            elif _NO_UNDERLINE_RE.search(style):
                underline = False
        if tag in {"b", "strong"}:
            bold = True
        if tag in {"u", "ins"}:
            underline = True
        context = _Style(bold=bold, underline=underline, size=size, link=link)
        self._style_stack.append((tag, context))
        self._current_style = context

    def _pop_style(self, tag: str) -> None:
        for index in range(len(self._style_stack) - 1, -1, -1):
            if self._style_stack[index][0] == tag:
                del self._style_stack[index:]
                self._current_style = (
                    self._style_stack[-1][1] if self._style_stack else _BASE_STYLE
                )
                return

    def _invalidate_candidates(self) -> None:
        for candidate in self._candidates:
            candidate.complex = True

    def _append_candidate(self, candidate: _Candidate, data: str, style: _Style) -> None:
        if candidate.complex:
            return
        if candidate.chars + len(data) > _CANDIDATE_MAX_CHARS:
            candidate.complex = True
            candidate.parts = []
            return
        candidate.chars += len(data)
        candidate.parts.append(
            (data, style.bold, style.underline, style.size, style.link)
        )

    def _candidate_styled_heading(
        self, candidate: _Candidate, text: str
    ) -> tuple[str, int] | None:
        compact = " ".join(text.split())
        if not compact or len(compact) > _STYLE_HEADING_MAX_CHARS:
            return None
        if compact.startswith(("•", "- ", "·")):
            return None
        if " | " in compact:
            return None
        if is_toc_paragraph(None, compact) or is_toc_entry(compact):
            return None
        if compact.endswith(("。", "；", ";", "，", ",")):
            return None
        digits = sum(char.isdigit() for char in compact)
        if digits and digits / len(compact) > 0.5:
            return None
        if _UNDERSCORE_RE.search(compact):
            return None
        if compact.startswith(("(", "（")) and compact.endswith((")", "）")):
            return None
        lowered = compact.lower()
        if lowered in _STYLE_HEADING_STOPWORDS or _TOC_EN_RE.match(compact):
            return None
        if _ADDRESS_RE.search(compact):
            return None
        if any(
            "-" in token
            and re.search(r"\d", token)
            and re.search(r"[A-Za-z]", token)
            for token in compact.split()
        ):
            return None
        detected = detect_heading(compact)
        has_lower_or_cjk = any(char.islower() for char in compact) or any(
            "\u4e00" <= char <= "\u9fff" for char in compact
        )
        if detected is None and not has_lower_or_cjk:
            # 全大写封面行（UNITED STATES、FORM 10-Q 等）保守跳过。
            return None
        parts = [
            (part.strip(), bold, underline, size, link)
            for part, bold, underline, size, link in candidate.parts
            if part.strip()
        ]
        if not parts:
            return None
        total = sum(len(part) for part, *_ in parts)
        styled = sum(
            len(part)
            for part, bold, underline, _size, link in parts
            if (bold or underline) and not link
        )
        linked = sum(len(part) for part, *_rest, link in parts if link)
        if total <= 0 or styled / total < 0.9 or linked / total > 0.3:
            return None
        sized = [(len(part), size) for part, _b, _u, size, _l in parts if size]
        max_size: float | None = None
        if sized:
            max_size = max(size for _, size in sized)
            sized_total = sum(length for length, _ in sized)
            readable = sum(
                length for length, size in sized if size >= _STYLE_HEADING_MIN_PT
            )
            if sized_total and readable / sized_total < 0.7:
                return None
        level = detected.level if detected is not None else 2
        # 表格单元内的短粗体多为表头，必须有编号或足够大的字号；
        # 有语义标题（h1-h6/role）的页面同理，只接受编号或文档标题字号。
        # 无语义标题的 SEC .htm 才接受普通短粗体/下划线行。
        if detected is None and (candidate.in_table or self._semantic_headings):
            if (max_size or 0) < _STYLE_TITLE_MIN_PT:
                return None
        return compact, level

    def _close_candidate(self, tag: str) -> None:
        while self._candidates and self._candidates[-1].tag != tag:
            self._candidates.pop()
        if not self._candidates:
            return
        candidate = self._candidates.pop()
        if candidate.complex:
            return
        text = "".join(part[0] for part in candidate.parts)
        built = self._candidate_styled_heading(candidate, text)
        if built is None:
            return
        heading_text, level = built
        if candidate.in_table or candidate.buf_start > len(self._text_buf):
            self._push_heading(level, normalize_heading(heading_text))
            return
        # 表格外的短标题：把标题文本从正文缓冲移出，先 flush 前文，
        # 再把标题作为新块首行，使后续正文继承新路径。
        del self._text_buf[candidate.buf_start :]
        self.flush_text()
        heading_text = normalize_heading(heading_text)
        self._push_heading(level, heading_text)
        self._text_buf.append(f"{heading_text}\n")

    # ---------------------------------------------------------------- 表格
    def _close_table(self) -> None:
        state = self._table_stack.pop()
        rows = state.rows
        tabular_rows = [row for row in rows if sum(1 for cell in row if cell) >= 2]
        if len(tabular_rows) < 2:
            # 布局表格（政府/央行门户常见）：按正文输出并保留段落边界。
            text = "\n".join(
                line.strip()
                for row in rows
                for cell in row
                for line in cell.splitlines()
                if line.strip()
            )
            if not text:
                return
            cell = self._cell_buffer()
            if cell is not None:
                cell.append(f"\n{text}\n")
                return
            self.blocks.append(
                make_block(
                    text,
                    section=self._path()[-1] if self._heading_stack else None,
                    section_path=self._path(),
                )
            )
            return
        body = table_text(rows)
        if not body:
            return
        cell = self._cell_buffer()
        if cell is not None:
            cell.append(f"\n{body}\n")
            return
        self.blocks.append(
            make_block(
                body,
                section=self._path()[-1] if self._heading_stack else None,
                section_path=self._path(),
                is_table=True,
            )
        )

    # ------------------------------------------------------------ 解析回调
    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        if self._hidden_stack:
            if tag not in _VOID_TAGS:
                self._hidden_stack.append(tag)
            return
        attr_map = _attrs_map(attrs)
        if _HIDDEN_STYLE_RE.search(attr_map.get("style", "")) or (
            "hidden" in attr_map
            or attr_map.get("aria-hidden", "").strip().lower() == "true"
        ):
            if tag not in _VOID_TAGS:
                self._hidden_stack.append(tag)
            return
        if tag in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._heading_level is not None:
            if tag not in _VOID_TAGS:
                self._heading_depth += 1
            self._push_style(tag, attr_map)
            return
        if tag == "title":
            self._in_title = True
        elif tag in _HEADING_TAGS:
            self._begin_heading(_HEADING_TAGS[tag])
        elif (level := _attr_heading_level(tag, attr_map)) is not None:
            self._begin_heading(level)
        elif tag == "table":
            self.flush_text()
            self._invalidate_candidates()
            self._table_stack.append(_TableState())
        elif tag == "tr" and self._table_stack:
            self._table_stack[-1].row_cells = []
        elif tag in {"td", "th"} and self._table_stack:
            self._table_stack[-1].cell_buf = []
        elif tag in {"div", "p"}:
            # HTMLParser 不会像浏览器那样为新块级标签隐式闭合 <p>。
            if tag in {"div", "p"}:
                while self._candidates and self._candidates[-1].tag == "p":
                    self._close_candidate("p")
            self._invalidate_candidates()
            self._append_break()
            self._candidates.append(
                _Candidate(
                    tag=tag,
                    buf_start=len(self._text_buf),
                    in_table=bool(self._table_stack),
                )
            )
        elif tag in _BREAK_TAGS:
            self._append_break()
        self._push_style(tag, attr_map)

    def handle_endtag(self, tag: str) -> None:
        if self._hidden_stack:
            if tag in self._hidden_stack:
                index = (
                    len(self._hidden_stack)
                    - 1
                    - self._hidden_stack[::-1].index(tag)
                )
                del self._hidden_stack[index:]
            return
        if self._skip_depth:
            if tag in self._SKIP_TAGS:
                self._skip_depth -= 1
            return
        if self._heading_level is not None and tag not in _VOID_TAGS:
            self._heading_depth -= 1
            if self._heading_depth <= 0:
                self._finish_heading()
        if tag == "title":
            self._in_title = False
        elif tag in {"div", "p"}:
            self._close_candidate(tag)
        if self._heading_level is None:
            if tag in {"td", "th"} and self._table_stack:
                state = self._table_stack[-1]
                if state.cell_buf is not None:
                    state.row_cells.append("".join(state.cell_buf).strip())
                    state.cell_buf = None
            elif tag == "tr" and self._table_stack:
                state = self._table_stack[-1]
                if any(state.row_cells):
                    state.rows.append(state.row_cells)
                state.row_cells = []
            elif tag == "table" and self._table_stack:
                self._close_table()
            elif tag in _BREAK_TAGS:
                self._append_break()
        if tag not in _VOID_TAGS:
            self._pop_style(tag)

    def handle_data(self, data: str) -> None:
        if self._skip_depth or self._hidden_stack:
            return
        if self._in_title:
            self.title += data
            return
        if self._heading_level is not None:
            self._heading_buf.append(data)
            cell = self._cell_buffer()
            if cell is not None:
                cell.append(data)
            return
        for candidate in self._candidates:
            self._append_candidate(candidate, data, self._current_style)
        cell = self._cell_buffer()
        if cell is not None:
            cell.append(data)
        elif not self._table_stack:
            self._text_buf.append(data)


class HtmlLoader(Loader):
    formats = frozenset({"html", "htm"})

    def load(self, source: str | Path, *, meta: dict | None = None) -> Document:
        p = Path(source)
        text = read_text_file(p)
        # SEC Workiva 等 inline-XBRL 文档没有 h1-h6。样式启发式始终收集，
        # 但有语义标题的页面只接受编号标题或大字号文档标题。
        semantic_headings = bool(_SEMANTIC_HEADING_RE.search(text))
        parser = _HtmlTextExtractor(semantic_headings=semantic_headings)
        parser.feed(text)
        parser.close()
        parser.flush_text()

        doc = build_document(
            p, p.suffix.lstrip(".").lower(), title=parser.title.strip() or None, meta=meta
        )
        doc.meta["blocks"] = parser.blocks
        doc.meta["text"] = "\n\n".join(b["text"] for b in parser.blocks)
        return doc
