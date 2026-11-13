# -*- coding: utf-8 -*-
"""生成《时序图-RAG问答链路》drawio 源文件（单页，代码实现级时序）。

drawio 为图形主源（app.diagrams.net 或桌面版可直接编辑），PNG 为导出产物。
与《架构图》页 2 的设计级时序互补：本图逐步对应实际调用栈
（api/routers/qa.py → core/pipeline.py:QAPipeline.ask → core/retrieval → core/generation），
包含鉴权依赖、审计先行、会话历史、双路召回与 RRF、精排开关、拒答/引用与响应组装。

坐标约定：matplotlib 设计坐标（左下原点），S=10 缩放到 drawio 页面像素（Y 翻转）。

用法：
    .venv/Scripts/python.exe scripts/gen_qa_sequence_drawio.py
输出：docs/时序图-RAG问答链路.drawio
导出 PNG（装了 drawio 桌面版时）：
    "C:/Program Files/draw.io/draw.io.exe" -x -f png -s 1.5 \
        -o "docs/时序图-RAG问答链路.png" "docs/时序图-RAG问答链路.drawio"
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

    def edge(self, p1, p2, style, value=""):
        i = self._id()
        geo = (
            '<mxGeometry relative="1" as="geometry">'
            f'<mxPoint x="{p1[0]}" y="{p1[1]}" as="sourcePoint"/>'
            f'<mxPoint x="{p2[0]}" y="{p2[1]}" as="targetPoint"/>'
            "</mxGeometry>"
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
# RAG 问答链路时序（340×200）
# ====================================================================
p = Page(340, 200)
p.bg()
p.brand(21, 190, scale=0.85)
p.text_cell(42, 191.5, "FinRAG-Saturn · RAG 问答链路时序图", fs(19), C["text"],
            weight=True, align="left", w=1600, h=50, anchor="left")
p.text_cell(42, 186.2,
            "代码实现级：POST /api/v1/qa/ask → QAPipeline 编排 → 权限前置 → 混合检索 → 受控生成 → 会话 / 审计",
            fs(10.5), C["muted"], align="left", w=1800, h=30, anchor="left")
p.text_cell(332, 191.5, "对应 core/pipeline.py:QAPipeline.ask",
            fs(8.5), C["muted"], align="right", w=900, h=30, anchor="right")
p.text_cell(332, 181.5,
            "金实线 = 调用 ｜ 灰虚线 = 返回 ｜ 冰蓝 = 审计留痕 ｜ 亮金 = 最终响应",
            fs(8.5), C["muted"], align="right", w=1200, h=30, anchor="right")

actors = (
    (20, "用户 · 问答端", "qa_app → api_client"),
    (52, "FastAPI · qa 路由", "POST /api/v1/qa/ask"),
    (86, "QAService · QAPipeline", "用例 → 链路编排"),
    (120, "SqliteStore", "会话 / 审计 / 用户"),
    (152, "Authorizer", "F-10 权限前置"),
    (186, "HybridRetriever", "BM25 + 向量 + RRF"),
    (218, "EmbeddingProvider", "openai_compat"),
    (250, "RerankStage", "F-05 可关"),
    (284, "GroundedGenerator", "拒答 + 引用"),
    (316, "ChatProvider", "内网 LLM 网关"),
)
for x_, name_, tag_ in actors:
    p.rect_cell(x_ - 14, 170, 28, 8.4, C["surface2"], stroke=C["line"], sw=1.2,
                value=f'<b><font color="{C["text"]}">{name_}</font></b><br/>'
                      f'{sub(C["muted"], fs(7.5), tag_)}', size=fs(9.5), arc=10)
    p.edge((p.X(x_), p.Y(169.5)), (p.X(x_), p.Y(18)),
           f"endArrow=none;dashed=1;dashSize=4;strokeColor={C['muted']};"
           "strokeWidth=1;strokeOpacity=45;")


def msg(x1, x2, y, label, kind="call"):
    color, width, dashed, label_color, size = {
        "call": (C["gold_deep"], 2.5, False, C["body"], fs(8.5)),
        "ret": (C["muted"], 1.5, True, C["muted"], fs(8)),
        "audit": (C["ice"], 2.5, False, C["ice"], fs(8.5)),
        "final": (C["gold"], 3, False, C["gold_bright"], fs(8.5)),
    }[kind]
    style = (
        f"endArrow=blockThin;endFill=1;"
        + ("dashed=1;dashSize=6;" if dashed else "")
        + f"strokeColor={color};strokeWidth={width};{FONT}"
        f"fontSize={size};fontColor={label_color};"
        f"labelBackgroundColor={C['night']};"
    )
    p.edge((p.X(x1), p.Y(y)), (p.X(x2), p.Y(y)), style, value=label)


def note(cx, y, text, side="right", w=64):
    """浮注：便笺 + 指向所属生命线的细虚线。"""
    h = 4.6
    if side == "right":
        x1 = cx + 2.6
        x2 = x1 + w
    else:
        x2 = cx - 2.6
        x1 = x2 - w
    p.edge((p.X(cx), p.Y(y)), (p.X(x2 if side == "right" else x1), p.Y(y)),
           f"endArrow=none;dashed=1;dashSize=3;strokeColor={C['ice']};"
           "strokeWidth=1;strokeOpacity=55;")
    style = (
        f"shape=note;whiteSpace=wrap;html=1;size=6;{FONT}"
        f"fontSize={fs(8)};fontColor={C['body']};"
        f"fillColor={C['surface2']};strokeColor={C['ice']};strokeWidth=1;"
        "align=left;verticalAlign=middle;spacingLeft=6;spacingRight=4;"
    )
    x, y_, ww, hh = p.box(x1, y - h / 2, w, h)
    p.vertex(x, y_, ww, hh, style, text)


# 行序列：("msg", kind, x1, x2, label) / ("note", cx, text, side, w)
rows = (
    ("msg", "call", 20, 52, "1  POST /api/v1/qa/ask（question, session_id?）"),
    ("note", 52, "deps.get_current_user：X-FinRAG-User → 本地用户表；禁用 → 401", "right", 64),
    ("msg", "call", 52, 86, "2  container.qa.ask（question, user, session_id）"),
    ("msg", "audit", 86, 120, "3  AuditService.record（QUERY · 问题入审计）"),
    ("msg", "call", 86, 120, "4  [session_id] get_session + history() → 最近 10 条"),
    ("msg", "ret", 120, 86, "history（会话不存在 → NotFoundError）"),
    ("msg", "call", 86, 152, "5  access_filter（user）"),
    ("msg", "ret", 152, 86, "AccessFilter（授权并集；admin → * + 全分级）"),
    ("msg", "call", 86, 186, "6  retrieve（question, top_k=candidate_k=30, access）"),
    ("note", 186, "Bm25Retriever → search_bm25：allowed_chunk_ids 权限前置过滤", "right", 72),
    ("msg", "call", 186, 218, "7  embed_query（question）— 向量路启用时"),
    ("msg", "ret", 218, 186, "query_vector（OpenAI 兼容 embedding）"),
    ("note", 186, "VectorRetriever → search_vector（numpy 余弦）→ rrf_fuse(rrf_k=60)", "right", 72),
    ("msg", "ret", 186, 86, "候选 hits ≤ 30（向量路关闭 → BM25 直取）"),
    ("msg", "call", 86, 250, "8  rerank（question, hits, top_k=5）"),
    ("note", 250, "provider 未启用 → 融合序截断；启用 → RerankProvider 打分", "left", 58),
    ("msg", "ret", 250, 86, "Top-5 hits（route=rerank）"),
    ("msg", "call", 86, 284, "9  generate（question, hits, history）"),
    ("note", 284, "should_refuse：hits 为空 / 最高分 < refusal_min_score → 直接拒答", "left", 52),
    ("msg", "call", 284, 316, "10  chat（messages, stream=False）"),
    ("msg", "ret", 316, 284, "content（system 规则 + 定界资料 + 历史）"),
    ("note", 284, "生成端 [[NO_EVIDENCE]] → 拒答；CitationBuilder.align：[n] → Citation", "left", 52),
    ("msg", "ret", 284, 86, "Answer（content / refused / citations / evidence / latency_ms）"),
    ("msg", "call", 86, 120, "11  [session_id] append_message ×2（user / assistant）"),
    ("msg", "audit", 86, 120, "12  AuditService.record（ANSWER ｜ REFUSAL）"),
    ("msg", "ret", 86, 52, "Answer"),
    ("note", 52, "13  to_ask_response：citations + disclaimer + session_id", "right", 64),
    ("msg", "final", 52, 20, "14  200 AskResponse（answer + citations + 免责声明）"),
)

y = 162.0
for row in rows:
    if row[0] == "msg":
        msg(row[2], row[3], y, row[4], row[1])
    else:
        note(row[1], y, row[2], row[3], row[4])
    y -= 5.0

# 底部不变量（实现核对要点）
chips = (
    (8, "权限前置（R-03）", "allowed_chunk_ids 打分前过滤；无授权 → 空 hits → 拒答"),
    (118, "审计成对留痕（F-11）", "QUERY 先行，ANSWER / REFUSAL 收尾；拒答同样入审计"),
    (228, "可信生成（F-06 / F-08）", "资料定界防注入；[n] → Citation 对齐；免责声明随响应"),
)
for x_, title_, body_ in chips:
    p.rect_cell(x_, 4.5, 104, 9, C["surface"], stroke=C["chip_line"], sw=1, arc=10,
                value=f'<b><font color="{C["gold_bright"]}">{title_}</font></b><br/>'
                      f'{sub(C["body"], fs(8), body_)}', size=fs(9))

p.text_cell(332, 1.8,
            "FRS-RA-003 5.2 · 2026-11-12 · 实现核对：core/pipeline.py · core/retrieval/hybrid.py · "
            "core/generation/answer.py",
            fs(8.5), C["muted"], align="right", w=1800, h=30, anchor="right")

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
    + diagram_xml(p, "finrag-qa-seq-001", "RAG问答链路时序")
    + "</mxfile>"
)

minidom.parseString(xml)  # 校验 XML 良构

OUT = Path(__file__).resolve().parents[1] / "docs" / "时序图-RAG问答链路.drawio"
OUT.write_text(xml, encoding="utf-8")
print(f"已生成：{OUT}（{len(p.parts)} 个元素）")
