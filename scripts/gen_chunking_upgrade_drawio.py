# -*- coding: utf-8 -*-
"""生成《架构图-切片改造方案》drawio 源文件（单页，方案级数据流）。

drawio 为图形主源（app.diagrams.net 或桌面版可直接编辑），PNG 为导出产物。
图中覆盖阶段 1 P0-1..P0-4 与阶段 2 P0-5/P0-6 的完整链路：
上传 → 解析 blocks → 结构识别 → 切分三分支（表格/结构/窗口）
→ anchor 元数据 → 上下文前缀 → embedding / BM25 / prompt → 测试与验收门。
P0-5（生成端预算）与 P0-6（接入前校验）为阶段 2（2026-11-17 已实施），
以冰蓝虚线区分于阶段 1 主链路。

坐标约定：matplotlib 设计坐标（左下原点），S=10 缩放到 drawio 页面像素（Y 翻转）。

用法：
    .venv/Scripts/python.exe scripts/gen_chunking_upgrade_drawio.py
输出：docs/架构图-切片改造方案.drawio
导出 PNG（drawio 桌面版）：
    "C:/Program Files (x86)/draw.io/draw.io.exe" -x -f png -s 1.5 \
        -o "docs/架构图-切片改造方案.png" "docs/架构图-切片改造方案.drawio"
"""
from pathlib import Path
from xml.dom import minidom
from xml.sax.saxutils import escape

# ---------- 设计令牌（docs/设计规格书-深空金环.md） ----------
C = {
    "night": "#0B1220",
    "surface": "#111A2B",
    "surface2": "#162135",
    "text": "#E8EDF7",
    "body": "#D7DEEA",
    "muted": "#93A0B8",
    "gold": "#E3B353",
    "gold_bright": "#F4D68C",
    "gold_deep": "#B9852F",
    "ice": "#8FB7D9",
    "danger": "#E57373",
    "line": "#3A465C",
    "chip_line": "#2A3A55",
}

S = 10          # 设计坐标 → drawio px
FS = 1.39       # matplotlib pt 字号 → drawio px 字号
FONT = "fontFamily=Microsoft YaHei;"


def fs(pt):
    return round(pt * FS)


def esc(value):
    """转义 XML 属性：默认 escape() 不转义引号，会破坏 value 属性。"""
    return escape(value, {'"': "&quot;"})


def card_style(fill, stroke, sw=1.5, dashed=False, arc=14, extra=""):
    s = (
        f"rounded=1;absoluteArcSize=1;arcSize={arc};whiteSpace=wrap;html=1;{FONT}"
        f"fillColor={fill};strokeColor={stroke};strokeWidth={sw};"
    )
    if dashed:
        s += "dashed=1;dashSize=6;"
    if extra:
        s += extra
    return s


def text_style(size, color, weight=False, align="center", extra=""):
    s = (
        f"text;html=1;{FONT}fontSize={size};fontColor={color};"
        f"align={align};verticalAlign=middle;"
    )
    if weight:
        s += "fontStyle=1;"
    if extra:
        s += extra
    return s


def sub(color, size, s):
    """HTML 副行文字（较小字号、单独颜色）。"""
    return f'<font style="font-size:{size}px" color="{color}">{s}</font>'


class Page:
    """一页 drawio：独立设计坐标高度 H 与单元格集合。"""

    def __init__(self, w, h):
        self.W, self.H = w, h
        self.parts = []
        self.n = 0

    def _id(self):
        self.n += 1
        return f"n{self.n}"

    def X(self, u):
        return round(u * S)

    def Y(self, u):
        return round((self.H - u) * S)

    def box(self, x, y, w, h):
        return self.X(x), self.Y(y + h), round(w * S), round(h * S)

    def vertex(self, x, y, w, h, style, value=""):
        i = self._id()
        geo = f'<mxGeometry x="{x}" y="{y}" width="{w}" height="{h}" as="geometry"/>'
        self.parts.append(
            f'<mxCell id="{i}" value="{esc(value)}" style="{style}" '
            f'vertex="1" parent="1">{geo}</mxCell>'
        )
        return i

    def edge(self, p1, p2, style, value="", points=()):
        i = self._id()
        waypoints = "".join(
            f'<mxPoint x="{px}" y="{py}"/>' for px, py in points
        )
        geo = (
            '<mxGeometry relative="1" as="geometry">'
            f'<mxPoint x="{p1[0]}" y="{p1[1]}" as="sourcePoint"/>'
            f'<mxPoint x="{p2[0]}" y="{p2[1]}" as="targetPoint"/>'
            + (f'<Array as="points">{waypoints}</Array>' if waypoints else "")
            + "</mxGeometry>"
        )
        self.parts.append(
            f'<mxCell id="{i}" value="{esc(value)}" style="{style}" '
            f'edge="1" parent="1">{geo}</mxCell>'
        )
        return i

    def rect_cell(self, x, y, w, h, fill, stroke="none", sw=0, value="", size=15,
                  color=None, weight=True, align="center", arc=14, dashed=False,
                  extra_style="", spacing_left=0):
        style = card_style(
            fill, stroke, sw=sw, dashed=dashed, arc=arc,
            extra=f"fontSize={size};fontColor={color or C['text']};"
                  f"align={align};verticalAlign=middle;"
                  + ("fontStyle=1;" if weight else "")
                  + (f"spacingLeft={spacing_left};" if spacing_left else "")
                  + extra_style)
        dx, dy, dw, dh = self.box(x, y, w, h)
        return self.vertex(dx, dy, dw, dh, style, value)

    def text_cell(self, cx, cy, value, size, color, weight=False, align="center",
                  w=400, h=30, extra="", anchor=None):
        """anchor=None: 中心；'left'/'right': (cx,cy) 为左/右边缘中点。"""
        if anchor == "left":
            x, y = self.X(cx), self.Y(cy) - h // 2
        elif anchor == "right":
            x, y = self.X(cx) - w, self.Y(cy) - h // 2
        else:
            x, y = self.X(cx) - w // 2, self.Y(cy) - h // 2
        return self.vertex(x, y, w, h,
                           text_style(size, color, weight=weight, align=align,
                                      extra=extra), value)

    def brand(self, cx, cy, scale=1.0):
        """品牌符号：金色行星 + 双轨道（-16°）+ 竖脊。"""
        self.edge((self.X(cx), self.Y(cy + 5.5 * scale)),
                  (self.X(cx), self.Y(cy - 5.5 * scale)),
                  f"endArrow=none;strokeColor={C['gold_bright']};strokeWidth=1;"
                  "strokeOpacity=35;")
        for w_, h_, op in ((15.5, 5.0, 55), (11.5, 3.8, 35)):
            ex, ey, ew, eh = self.box(cx - w_ * scale / 2, cy - h_ * scale / 2,
                                      w_ * scale, h_ * scale)
            self.vertex(ex, ey, ew, eh,
                        f"ellipse;rotation=-16;fillColor=none;strokeColor={C['gold']};"
                        f"strokeWidth=1.5;strokeOpacity={op};")
        px_, py_, pw_, ph_ = self.box(cx - 3 * scale, cy - 3 * scale,
                                      6 * scale, 6 * scale)
        self.vertex(px_, py_, pw_, ph_,
                    f"ellipse;fillColor={C['gold']};strokeColor=none;")

    def bg(self):
        self.rect_cell(0, 0, self.W, self.H, C["night"], arc=0)
        self.vertex((self.W - 36) * S, 0, 360, 360,   # 右上角金色微光 4%
                    f"ellipse;fillColor={C['gold']};strokeColor=none;fillOpacity=4;")


# ====================================================================
# 切片改造方案（440×272）
# ====================================================================
p = Page(440, 272)
p.bg()
p.brand(19, 262, scale=0.85)
p.text_cell(40, 263, "FinRAG-Saturn · 切片改造方案（P0-1..P0-6）", fs(18), C["text"],
            weight=True, align="left", w=2200, h=50, anchor="left")
p.text_cell(40, 257,
            "上传 → 解析 blocks → 结构识别 → 表格/结构/窗口三分支 → anchor → 上下文前缀 → embedding / BM25 / prompt",
            fs(10.5), C["muted"], align="left", w=2400, h=30, anchor="left")
p.text_cell(430, 264, "Agent2 · 2026-11-16 v2 · 方案：reports/chunking-agent2-plan.md",
            fs(8.5), C["muted"], align="right", w=1300, h=30, anchor="right")
p.text_cell(430, 258,
            "金实线 = 主链路 ｜ 冰蓝细线 = 元数据/前缀 ｜ 冰蓝虚线 = 阶段 2 / 回滚 / 异步",
            fs(8.5), C["muted"], align="right", w=1700, h=30, anchor="right")

# 顶部三条关键约束（决策摘要）
chips = (
    (10, "表格数据源", "现有 table_text 行文本：首部含表头（标题可选前置）+ 单位行 → 行组切分；不新增 rows"),
    (153, "前缀不落库", "context.py 纯函数重建；prefix_enabled 运行期；chunk.text 保持原文"),
    (296, "硬约束", "零新依赖 · 不改 SQLite 表结构 · 不自动重切存量文档"),
)
for x_, title_, body_ in chips:
    p.rect_cell(x_, 241, 134, 10.5, C["surface"], stroke=C["chip_line"], sw=1, arc=10,
                value=f'<b><font color="{C["gold_bright"]}">{title_}</font></b><br/>'
                      f'{sub(C["body"], fs(8), body_)}', size=fs(8.5))

# 阶段标签
p.text_cell(10, 232.5, "① 接入 / 解析", fs(9.5), C["gold"], weight=True,
            align="left", w=200, h=26, anchor="left")
p.text_cell(166, 232.5, "② 结构识别", fs(9.5), C["gold"], weight=True,
            align="left", w=200, h=26, anchor="left")
p.text_cell(248, 232.5, "③ 切分三分支", fs(9.5), C["gold"], weight=True,
            align="left", w=200, h=26, anchor="left")
p.text_cell(365, 232.5, "④ 元数据 → 前缀", fs(9.5), C["gold"], weight=True,
            align="left", w=200, h=26, anchor="left")
p.text_cell(365, 156, "⑤ 索引 / 生成", fs(9.5), C["gold"], weight=True,
            align="left", w=200, h=26, anchor="left")

# ---------------- 异步链路（与同步共用 chunker） ----------------
p.rect_cell(10, 176, 228, 14, C["surface"], stroke=C["ice"], sw=1.0, dashed=True,
            arc=7,
            value=f'<b><font color="{C["gold_bright"]}">异步接入</font></b> '
                  f'/documents/async → 202 · prepare(PENDING) → IngestRunner 单 worker → '
                  f'process()：materialize → parse → chunk → 删旧 → upsert',
            size=fs(7.5), align="left", spacing_left=5)
p.edge((p.X(120), p.Y(190)), (p.X(120), p.Y(194)),
       f"endArrow=blockThin;endFill=1;strokeColor={C['ice']};strokeWidth=1.2;"
       f"dashed=1;dashSize=4;{FONT}fontSize={fs(7)};fontColor={C['ice']};"
       f"labelBackgroundColor={C['night']};")

# ---------------- 回滚开关（虚线） ----------------
p.rect_cell(10, 158, 72, 14, C["surface"], stroke=C["ice"], sw=1.0, dashed=True,
            arc=7,
            value=f'<b>STRUCTURE_ENABLE</b><br/>{sub(C["muted"], fs(7), "false = 仅新接入退回纯窗口")}',
            size=fs(7.5), align="left", spacing_left=4)
p.rect_cell(86, 158, 74, 14, C["surface"], stroke=C["ice"], sw=1.0, dashed=True,
            arc=7,
            value=f'<b>CONTEXT_PREFIX_ENABLE</b><br/>{sub(C["muted"], fs(7), "false = 运行期停用；旧向量需重建")}',
            size=fs(7.5), align="left", spacing_left=4)
p.rect_cell(164, 158, 74, 14, C["surface"], stroke=C["ice"], sw=1.0, dashed=True,
            arc=7,
            value=f'<b>KEEP_TABLE_WHOLE</b><br/>{sub(C["muted"], fs(7), "false = 旧窗口 size/overlap")}',
            size=fs(7.5), align="left", spacing_left=4)

# ---------------- 主链路 A：接入 / 解析 / 结构 ----------------
p.rect_cell(10, 194, 66, 28, C["surface2"], stroke=C["line"], sw=1.2, arc=10,
            value=f'<b>上传 / 本地路径</b><br/>'
                  f'{sub(C["body"], fs(8), "Storage：Local / MinIO")}<br/>'
                  f'{sub(C["muted"], fs(8), "LoaderRegistry 格式路由")}', size=fs(9.5))
p.rect_cell(86, 194, 70, 28, C["surface2"], stroke=C["line"], sw=1.2, arc=10,
            value=f'<b>Parser → blocks</b><br/>'
                  f'{sub(C["body"], fs(8), "text · page · section")}<br/>'
                  f'{sub(C["muted"], fs(8), "section_path · is_table · table_text")}', size=fs(9.5))
p.rect_cell(166, 194, 72, 28, C["surface2"], stroke=C["line"], sw=1.2, arc=10,
            value=f'<b>headings.py 结构识别</b><br/>'
                  f'{sub(C["body"], fs(8), "第X章/节/条 · 一、（一）· 1.1")}<br/>'
                  f'{sub(C["muted"], fs(8), "Markdown # · PART/ITEM · TOC 排除")}', size=fs(9.5))

# A1 → A2 → A3（设计坐标 → px）
main_arrow = (
    f"endArrow=blockThin;endFill=1;strokeColor={C['gold_deep']};strokeWidth=2.2;"
    f"{FONT}fontSize={fs(8)};fontColor={C['body']};"
    f"labelBackgroundColor={C['night']};"
)
p.edge((p.X(76), p.Y(208)), (p.X(86), p.Y(208)), main_arrow)
p.edge((p.X(156), p.Y(208)), (p.X(166), p.Y(208)), main_arrow)

# A3 → 三分支（带条件标签）
branch_style = (
    f"endArrow=blockThin;endFill=1;strokeColor={C['gold']};strokeWidth=1.8;"
    f"dashed=1;dashSize=5;"
    f"{FONT}fontSize={fs(7.5)};fontColor={C['gold_bright']};"
    f"labelBackgroundColor={C['night']};"
)
p.edge((p.X(238), p.Y(212)), (p.X(248), p.Y(220)), branch_style, "is_table")
p.edge((p.X(238), p.Y(208)), (p.X(248), p.Y(192)), branch_style, "标题/条款")
p.edge((p.X(238), p.Y(201)), (p.X(248), p.Y(164)), branch_style, "长段兜底")

# ---------------- 三分支 ----------------
branch_fill = C["surface"]
p.rect_cell(248, 210, 118, 20, branch_fill, stroke=C["gold_deep"], sw=1.3, arc=8,
            value=f'<b>表格分支 · tables.py</b><br/>'
                  f'{sub(C["body"], fs(8), "首部含表头（标题行可选前置）· 单位行/标题行识别 · 行组 ≤ table_max_rows")}<br/>'
                  f'{sub(C["muted"], fs(8), "重复表头+单位 · data/header/title span + char_exact；单元格切分 cell_part")}',
            size=fs(9), align="left", spacing_left=6)
p.rect_cell(248, 182, 118, 20, branch_fill, stroke=C["gold_deep"], sw=1.3, arc=8,
            value=f'<b>结构分支 · chunkers.py</b><br/>'
                  f'{sub(C["body"], fs(8), "section / clause 边界分段 · 不跨条合并")}<br/>'
                  f'{sub(C["muted"], fs(8), "仅条款内部超长才窗口 + overlap；标题/条款处不重叠")}',
            size=fs(9), align="left", spacing_left=6)
p.rect_cell(248, 154, 118, 20, branch_fill, stroke=C["gold_deep"], sw=1.3, arc=8,
            value=f'<b>窗口分支 · windows.py</b><br/>'
                  f'{sub(C["body"], fs(8), "固定窗口 + 句读回退 · 数字/日期/%/金额守卫")}<br/>'
                  f'{sub(C["muted"], fs(8), "切点回退到 token 起点；块长 ≤ effective_chars")}',
            size=fs(9), align="left", spacing_left=6)

# 分支 → anchor
join_style = (
    f"endArrow=blockThin;endFill=1;strokeColor={C['ice']};strokeWidth=1.8;"
    f"{FONT}fontSize={fs(7.5)};fontColor={C['ice']};"
    f"labelBackgroundColor={C['night']};"
)
p.edge((p.X(366), p.Y(220)), (p.X(374), p.Y(216)), join_style)
p.edge((p.X(366), p.Y(192)), (p.X(374), p.Y(202)), join_style)
p.edge((p.X(366), p.Y(164)), (p.X(374), p.Y(190)), join_style)

# ---------------- anchor + prefix ----------------
p.rect_cell(374, 184, 58, 46, C["surface2"], stroke=C["ice"], sw=1.4, arc=8,
            value=f'<b><font color="{C["gold_bright"]}">anchor（JSON）</font></b><br/>'
                  f'{sub(C["body"], fs(7), "strategy_version=2 · context_version")}<br/>'
                  f'{sub(C["body"], fs(7), "block_kind · page_start · section_path · clause")}<br/>'
                  f'{sub(C["body"], fs(7), "char_start/end · char_exact · warnings")}<br/>'
                  f'{sub(C["body"], fs(7), "data/header/title/unit_char_*（表格行组）")}<br/>'
                  f'{sub(C["muted"], fs(7), "row_start-end · cell_part · table_header/unit")}',
            size=fs(9), align="left", spacing_left=5)
p.rect_cell(374, 158, 58, 22, C["surface"], stroke=C["ice"], sw=1.4, arc=8,
            value=f'<b><font color="{C["gold_bright"]}">context.py 前缀</font></b><br/>'
                  f'{sub(C["body"], fs(7), "≤100 字符 · prefix_enabled 运行期")}<br/>'
                  f'{sub(C["muted"], fs(7), "可重建不落库 · 来源行 [n] 清洗")}',
            size=fs(9), align="left", spacing_left=5)
p.edge((p.X(403), p.Y(184)), (p.X(403), p.Y(180)), join_style)

# 前缀 → 三个消费者
consumer_style = (
    f"endArrow=blockThin;endFill=1;strokeColor={C['gold']};strokeWidth=1.8;"
    f"{FONT}fontSize={fs(7.5)};fontColor={C['gold_bright']};"
    f"labelBackgroundColor={C['night']};"
)
p.edge((p.X(403), p.Y(160)), (p.X(403), p.Y(150)), consumer_style)
p.edge((p.X(403), p.Y(136)), (p.X(403), p.Y(128)), consumer_style, "复用")
p.edge((p.X(403), p.Y(114)), (p.X(403), p.Y(106)), consumer_style, "复用")

p.rect_cell(374, 136, 58, 14, C["surface2"], stroke=C["gold_deep"], sw=1.1, arc=7,
            value=f'<b>Embedding</b>：<font color="{C["body"]}">【前缀】+"\\n"+正文</font>',
            size=fs(8.5))
p.rect_cell(374, 114, 58, 14, C["surface2"], stroke=C["gold_deep"], sw=1.1, arc=7,
            value=f'<b>BM25</b>：<font color="{C["body"]}">同一 index_text，评估词频/IDF</font>',
            size=fs(8.5))
p.rect_cell(374, 92, 58, 14, C["surface2"], stroke=C["gold_deep"], sw=1.1, arc=7,
            value=f'<b>Prompt</b>：<font color="{C["body"]}">[n] 原文 + 【来源行】</font>',
            size=fs(8.5))

# ---------------- 阶段 2 / 重入（左侧） ----------------
phase2_style = dict(stroke=C["ice"], sw=1.0, dashed=True, arc=8)
phase2_edge = (
    f"endArrow=blockThin;endFill=1;strokeColor={C['ice']};strokeWidth=1;"
    f"dashed=1;dashSize=4;{FONT}fontSize={fs(7)};fontColor={C['ice']};"
    f"labelBackgroundColor={C['night']};"
)
p.rect_cell(10, 136, 112, 16, C["surface"], **phase2_style,
            value=f'<b><font color="{C["ice"]}">阶段 2（已实施）· P0-6 接入前校验</font></b><br/>'
                  f'{sub(C["body"], fs(7.5), "chunk 数 / 最大 token / 表头 / section 覆盖 / 数值多重集 → 审计 detail")}',
            size=fs(8.5), align="left", spacing_left=6)
p.rect_cell(128, 136, 110, 16, C["surface"], **phase2_style,
            value=f'<b><font color="{C["ice"]}">IngestService.process（删除前）</font></b><br/>'
                  f'{sub(C["body"], fs(7.5), "chunk → audit_chunks → delete_document → upsert")}',
            size=fs(8.5), align="left", spacing_left=5)
p.edge((p.X(122), p.Y(144)), (p.X(128), p.Y(144)), phase2_edge)

p.rect_cell(10, 114, 112, 16, C["surface"], **phase2_style,
            value=f'<b><font color="{C["ice"]}">阶段 2（已实施）· P0-5 生成预算</font></b><br/>'
                  f'{sub(C["body"], fs(7.5), "max_context_chars 裁剪 + 相邻重叠去重 + Citation 对齐")}',
            size=fs(8.5), align="left", spacing_left=6)
p.rect_cell(128, 114, 110, 16, C["surface"], **phase2_style,
            value=f'<b><font color="{C["ice"]}">GroundedGenerator / QAPipeline</font></b><br/>'
                  f'{sub(C["body"], fs(7.5), "budget.fit_hits → dedup_overlap → build_qa_prompt")}',
            size=fs(8.5), align="left", spacing_left=5)
p.edge((p.X(122), p.Y(122)), (p.X(128), p.Y(122)), phase2_edge)

p.rect_cell(10, 94, 112, 16, C["surface"], stroke=C["chip_line"], sw=1.0, arc=8,
            value=f'<b>重入 / 存量</b><br/>'
                  f'{sub(C["body"], fs(7.5), "不自动重切；同源 version+1；strategy_version 标记；P1 原子重索引")}',
            size=fs(8.5), align="left", spacing_left=6)
p.rect_cell(10, 74, 112, 16, C["surface"], stroke=C["chip_line"], sw=1.0, arc=8,
            value=f'<b>兼容锚点</b><br/>'
                  f'{sub(C["body"], fs(7.5), "880 字符测试表仍 1 块；ChunkPolicy(size=200) 行为不变")}',
            size=fs(8.5), align="left", spacing_left=6)

# ---------------- 不变量 ----------------
inv = (
    (10, "表格最小语义单元 = 行", "表头/单位随每个行组重复；82K CSV 不再整块直投"),
    (153, "前缀 = 可重建派生数据", "embedding/BM25 前置；prompt 来源行；snippet 用 chunk.text"),
    (296, "边界优先于长度", "同 section_path + clause 才可合并；表格块永不合并"),
)
for x_, title_, body_ in inv:
    p.rect_cell(x_, 50, 134, 13, C["surface"], stroke=C["chip_line"], sw=1, arc=8,
                value=f'<b><font color="{C["gold_bright"]}">{title_}</font></b> '
                      f'{sub(C["body"], fs(7.5), body_)}',
                size=fs(8.5), align="left", spacing_left=5)

# ---------------- 验收门 ----------------
gates = (
    (10, "回归门", "全量 396 passed · ruff check src 0 告警"),
    (97, "语料门", "82K ≤1275/块 · 表头重复 · 数值 missing=0"),
    (184, "结构门", "DOCX 路径正确 ≥80% · PDF carry ≥60%（99.7%）"),
    (271, "性能门", "真实 10.9MB ≤2s（实测 0.29–0.55s）"),
    (358, "契约/异步门", "p95≤900B · 单条≤2048B · 202→INDEXED"),
)
for x_, title_, body_ in gates:
    p.rect_cell(x_, 28, 78, 14, C["surface2"], stroke=C["gold_deep"], sw=1.1, arc=8,
                value=f'<b><font color="{C["gold_bright"]}">{title_}</font></b><br/>'
                      f'{sub(C["body"], fs(7), body_)}',
                size=fs(8), align="left", spacing_left=4)

# 验收门箭头（从三分支/前缀向下汇聚，示意门禁）
gate_style = (
    f"endArrow=blockThin;endFill=1;strokeColor={C['gold_deep']};strokeWidth=1.2;"
    "dashed=1;dashSize=5;strokeOpacity=70;"
)
p.edge((p.X(307), p.Y(154)), (p.X(291.5), p.Y(42)), gate_style,
       "验收门",
       points=((p.X(291.5), p.Y(154)),))

p.text_cell(430, 12,
            "FRS-RA-003 F-02 · 源文件：core/ingest/{chunkers,headings,context,tokens,tables,windows,quality}.py · "
            "core/generation/budget.py · 方案全文 reports/chunking-agent2-plan.md",
            fs(8), C["muted"], align="right", w=2600, h=26, anchor="right")
p.text_cell(10, 12,
            "阶段 1（必做）：P0-1 表格行组 · P0-2 上下文前缀 · P0-3 结构识别 · P0-4 token 预算；"
            "阶段 2（已实施，虚线）：P0-5 生成预算 · P0-6 接入前校验；异步 /documents/async 与同步共用 chunker",
            fs(8), C["muted"], align="left", w=2800, h=26, anchor="left")


# ---------- 组装 mxfile ----------
def diagram_xml(page, diagram_id, name):
    attrs = (
        'dx="1420" dy="800" grid="0" gridSize="10" guides="1" tooltips="1" '
        'connect="1" arrows="1" fold="1" page="1" pageScale="1" '
        f'pageWidth="{page.W * S}" pageHeight="{page.H * S}" math="0" shadow="0" '
        f'background="{C["night"]}"'
    )
    return (
        f'<diagram id="{diagram_id}" name="{name}">'
        f'<mxGraphModel {attrs}>'
        '<root><mxCell id="0"/><mxCell id="1" parent="0"/>'
        + "".join(page.parts) +
        "</root></mxGraphModel></diagram>"
    )


xml = (
    '<mxfile host="app.diagrams.net" type="device">'
    + diagram_xml(p, "finrag-chunking-upgrade-001", "切片改造方案")
    + "</mxfile>"
)

minidom.parseString(xml)  # 校验 XML 良构

OUT = Path(__file__).resolve().parents[1] / "docs" / "架构图-切片改造方案.drawio"
OUT.write_text(xml, encoding="utf-8")
print(f"已生成：{OUT}（{len(p.parts)} 个元素）")
