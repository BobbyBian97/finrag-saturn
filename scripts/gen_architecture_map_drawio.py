# -*- coding: utf-8 -*-
"""生成《架构图-企业级金融RAG》drawio 源文件（两页：总体架构 / 问答时序）。

drawio 为图形主源（app.diagrams.net 或桌面版可直接编辑），PNG 为导出产物。
布局与设计令牌同《业务需求图》工作流；内容对应 FRS-RA-003 第 2/3/5 章：
  页 1 总体架构：UI → API → services → core → adapters → 基础设施，分层单向依赖；
  页 2 问答时序：QAService.ask 一次调用的完整链路（权限前置→检索→拒答引用→留痕）。

坐标约定：matplotlib 设计坐标（左下原点），S=10 缩放到 drawio 页面像素（Y 翻转）。

用法：
    .venv/Scripts/python.exe scripts/gen_architecture_map_drawio.py
输出：docs/架构图-企业级金融RAG.drawio
导出 PNG（装了 drawio 桌面版时，逐页导出）：
    "C:/Program Files/draw.io/draw.io.exe" -x -f png -s 1.5 \
        -o "docs/架构图-企业级金融RAG-总体架构.png" "docs/架构图-企业级金融RAG.drawio"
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
# 页 1：总体架构（240×160）
# =====================================================================
p1 = Page(240, 160)
p1.bg()
p1.brand(21, 153)
p1.text_cell(44, 154.5, "FinRAG-Saturn · 总体架构图", fs(22), C["text"],
             weight=True, align="left", w=1300, h=50, anchor="left")
p1.text_cell(44, 148.6,
             "模块化单体：核心域库 + FastAPI 服务层 + Streamlit 双端 ｜ FRS-RA-003 第 2/3 章 · 分层单向依赖",
             fs(11), C["muted"], align="left", w=1400, h=30, anchor="left")
p1.text_cell(232, 154.5, "金色描边 = 一期问答核心链路 ｜ M1/M2/M3 = 里程碑（第 13 章）",
             fs(8.5), C["muted"], align="right", w=900, h=30, anchor="right")

# 层带竖排标签
for cy_, s_ in ((137.5, "前端层"), (119.5, "API 层"), (101, "用例层"),
                (64, "核心域"), (27, "适配层"), (10, "基础设施")):
    p1.text_cell(9, cy_, s_, fs(11.5), C["muted"], weight=True, w=160, h=30,
                 extra="rotation=-90;")

# ---- 前端层（y 131..144）----
for x_, title_, s_ in (
    (40, "问答端 · ui/qa_app", "会话 · 引用卡片 · 免责声明 ｜ F-07 / F-13 / F-14"),
    (132, "管理端 · ui/admin_app", "文档接入 · 语料 · 审计 · 评测 ｜ F-09 / F-12"),
):
    p1.rect_cell(x_, 131, 76, 13, C["surface2"], stroke=C["line"], sw=1.2,
                 value=f'<b><font color="{C["text"]}">{title_}</font></b><br/>'
                       f'{sub(C["muted"], fs(8.5), s_)}', size=fs(11.5))
p1.text_cell(124, 146.6, "机构内部用户（一期）· 浏览器", fs(8.5), C["muted"],
             w=600, h=24)

# ---- API 服务层（y 112..127）----
p1.rect_cell(16, 112, 216, 15, C["surface"], stroke=C["line"], sw=1.5)
p1.rect_cell(17.2, 126.1, 213.6, 0.9, C["gold"], arc=0)
p1.text_cell(124, 122.8, "FastAPI 服务层 · api/ · REST /api/v1（第 8 章契约）",
             fs(12), C["gold_bright"], weight=True, w=1000, h=36)
p1.text_cell(228, 122.8, "一期鉴权 X-FinRAG-User · pydantic 仅此层（3.2）",
             fs(8.5), C["muted"], align="right", w=620, h=24, anchor="right")
for i, name_ in enumerate(("qa /ask", "qa/sessions", "documents",
                           "audit", "eval", "health")):
    x_ = 20 + i * 35.2
    p1.rect_cell(x_, 113.6, 32, 5.2, C["surface2"], stroke=C["chip_line"], sw=1,
                 value=name_, size=fs(9.5), weight=False, arc=10)

# ---- 用例层（y 94..108）----
for x_, t_, s_, core_ in (
    (16, "QAService", "M2 · 问答+文档回复（一期核心）", True),
    (60, "IngestService", "M1 · F-01~03 接入状态机", False),
    (104, "CorpusService", "M1/M3 · F-09 语料生命周期", False),
    (148, "SessionService", "M2 · F-07 会话与多轮", False),
    (192, "EvalService", "二期 · F-12 评测", False),
):
    p1.rect_cell(x_, 95, 40, 11, C["surface2"],
                 stroke=C["gold_deep"] if core_ else C["line"],
                 sw=2 if core_ else 1,
                 value=f'<b><font color="{C["gold_bright"] if core_ else C["text"]}">'
                       f"{t_}</font></b><br/>{sub(C['muted'], fs(8.3), s_)}",
                 size=fs(10.5))

# ---- 核心域（y 38..90）----
p1.rect_cell(16, 38, 216, 52, C["surface"], stroke=C["line"], sw=1.5)
p1.rect_cell(17.2, 89.1, 213.6, 0.9, C["gold"], arc=0)
p1.text_cell(124, 85.8,
             "核心域 core/ · 框架无关（禁止 import fastapi / streamlit / pydantic — 3.2 分层规则，测试固化）",
             fs(12), C["gold_bright"], weight=True, w=1800, h=36)
p1.rect_cell(19, 76.5, 210, 7.5, C["surface2"], stroke=C["gold_deep"], sw=1.5,
             value="<b>QAPipeline 问答主链路（5.2）</b>：Authorizer 权限前置 → "
                   "Retriever 混合检索 → Reranker 精排 → Generator（拒答 F-08 + "
                   "引用 F-06）→ SessionStore / AuditLogger",
             size=fs(10), color=C["body"])
domains = (
    (19, "core/ingest", "知识接入域 F-01~03",
     ("LoaderRegistry 格式路由", "FixedWindowChunker 切片", "ChunkPolicy 表格整体不切")),
    (73, "core/retrieval", "检索生成域 F-04/05",
     ("HybridRetriever 双路召回", "rrf_fuse · RRF 融合", "RerankStage 可关（F-05）")),
    (127, "core/generation", "可信生成 F-06/08",
     ("GroundedGenerator", "RefusalPolicy 三条件拒答", "CitationBuilder [n] 对齐",
      "prompts 定界 · 注入隔离")),
    (181, "core/security", "企业治理域 F-10/11",
     ("RoleBasedAuthorizer", "· 检索前置过滤（R-03）", "AuditService 事件留痕")),
)
for x_, pkg, tag, lines in domains:
    value = (f'<b><font color="{C["gold_bright"]}">{pkg}</font></b><br/>'
             f'{sub(C["ice"], fs(8), tag)}<br/>'
             + "<br/>".join(sub(C["body"], fs(8.3), ln) for ln in lines))
    p1.rect_cell(x_, 47, 48, 25.5, C["surface2"], stroke=C["chip_line"], sw=1,
                 value=value, size=fs(10.5))
p1.rect_cell(19, 40, 210, 5, C["surface"], stroke=C["chip_line"], sw=1,
             dashed=True, arc=10,
             value="protocols 契约层：Loader · Chunker · Indexer · Retriever · Reranker · "
                   "Generator · ChatProvider · EmbeddingProvider · Authorizer · "
                   "AuditLogger · SessionStore ｜ NF-08 可替换",
             size=fs(8.5), color=C["muted"], weight=False)

# ---- 适配层（y 20..34）----
for x_, t_, lines in (
    (16, "adapters/openai_compat ｜ M2",
     ("chat 流式（NF-01）· embedding 批量 · rerank 可关", "对接 OpenAI 兼容端点（内网网关）")),
    (90, "adapters/stores ｜ M1/M3",
     ("sqlite_store · WAL：元数据 / 会话 / 审计", "vector_numpy 向量（TQ-4 可换 Milvus/PG）")),
    (164, "adapters/parsers ｜ M1",
     ("pdf · docx · html · excel · csv · txt", "ofd → UnsupportedFormatError（显式不支持）")),
):
    value = (f'<b><font color="{C["text"]}">{t_}</font></b><br/>'
             + "<br/>".join(sub(C["muted"], fs(8.3), ln) for ln in lines))
    p1.rect_cell(x_, 20, 68, 14, C["surface"], stroke=C["line"], sw=1.2,
                 value=value, size=fs(10))

# ---- 基础设施（y 4..16）----
for x_, t_, s_ in (
    (16, "SQLite（WAL）", "NF-02 · 并发超限换 PG"),
    (71, "numpy 向量索引", "万级~十万级切片"),
    (126, "内网 LLM 网关", "OpenAI 兼容 · 不出域 NF-05"),
    (181, "文件与数据目录", "data/ · 数据分级存储"),
):
    p1.rect_cell(x_, 4, 51, 11, C["surface2"], stroke=C["line"], sw=1,
                 value=f'<b><font color="{C["text"]}">{t_}</font></b><br/>'
                       f'{sub(C["muted"], fs(8), s_)}', size=fs(10))

# 层间箭头（单向向下）
for y1_, y2_, label_ in ((130.6, 127.6, "HTTPS · REST /api/v1"),
                         (111.4, 108.6, "进程内调用"),
                         (94.4, 90.6, "core 接口"),
                         (37.4, 34.6, "Protocol 实现"),
                         (19.4, 15.6, "调用 / IO")):
    p1.edge((p1.X(124), p1.Y(y1_)), (p1.X(124), p1.Y(y2_)),
            f"endArrow=blockThin;endFill=1;strokeColor={C['gold_deep']};"
            f"strokeWidth=3;{FONT}fontSize={fs(8.5)};fontColor={C['muted']};",
            value=label_)

p1.text_cell(232, 1.8, "FRS-RA-003 v0.2 · 2026-11-11 · 总体架构（第 2/3 章）",
             fs(8.5), C["muted"], align="right", w=1400, h=30, anchor="right")

# ====================================================================
# 页 2：问答主链路时序（240×120）
# =====================================================================
p2 = Page(240, 120)
p2.bg()
p2.brand(21, 110, scale=0.85)
p2.text_cell(42, 111.5, "FinRAG-Saturn · 问答主链路时序图", fs(19), C["text"],
             weight=True, align="left", w=1300, h=50, anchor="left")
p2.text_cell(42, 106,
             "一次 QAService.ask 的完整链路（FRS-RA-003 5.2）· 权限前置 → 混合检索 → 拒答与引用 → 留痕",
             fs(10.5), C["muted"], align="left", w=1500, h=30, anchor="left")

actors = (
    (24, "用户", "问答端 / 管理端"),
    (53, "QAService", "services"),
    (83, "Authorizer", "F-10 权限"),
    (112, "Retriever", "F-04 混合检索"),
    (142, "Reranker", "F-05 可选"),
    (171, "Generator", "F-06 / F-08"),
    (201, "SessionStore", "F-07 会话"),
    (226, "AuditLogger", "F-11 审计"),
)
for x_, name_, tag_ in actors:
    p2.rect_cell(x_ - 13, 96, 26, 8, C["surface2"], stroke=C["line"], sw=1.2,
                 value=f'<b><font color="{C["text"]}">{name_}</font></b><br/>'
                       f'{sub(C["muted"], fs(7.5), tag_)}', size=fs(9.5), arc=10)
    p2.edge((p2.X(x_), p2.Y(95.5)), (p2.X(x_), p2.Y(14)),
            f"endArrow=none;dashed=1;dashSize=4;strokeColor={C['muted']};"
            "strokeWidth=1;strokeOpacity=45;")


def msg(p, x1, x2, y, label, kind="call"):
    style = {
        "call": (f"endArrow=blockThin;endFill=1;strokeColor={C['gold_deep']};"
                 f"strokeWidth=2.5;{FONT}fontSize={fs(8.5)};fontColor={C['body']};"),
        "ret": (f"endArrow=blockThin;endFill=1;dashed=1;strokeColor={C['muted']};"
                f"strokeWidth=1.5;{FONT}fontSize={fs(8)};fontColor={C['muted']};"),
        "final": (f"endArrow=blockThin;endFill=1;strokeColor={C['gold']};"
                  f"strokeWidth=3;{FONT}fontSize={fs(8.5)};"
                  f"fontColor={C['gold_bright']};"),
        "audit": (f"endArrow=blockThin;endFill=1;strokeColor={C['ice']};"
                  f"strokeWidth=2.5;{FONT}fontSize={fs(8.5)};fontColor={C['ice']};"),
    }[kind]
    p.edge((p.X(x1), p.Y(y)), (p.X(x2), p.Y(y)), style, value=label)


msg(p2, 24, 53, 90, "1 ask（question, user, session_id）")
msg(p2, 53, 83, 84, "2 access_filter（user）")
msg(p2, 83, 53, 80, "AccessFilter（语料×分级 · 最小权限 R-03）", "ret")
msg(p2, 53, 112, 74, "3 retrieve（query, top_k, access）")
msg(p2, 112, 53, 70, "候选 hits（BM25+向量 · RRF 融合 · 权限前置过滤）", "ret")
msg(p2, 53, 142, 64, "4 rerank（可配置关闭 F-05）")
msg(p2, 142, 53, 60, "Top-K 精排结果", "ret")
msg(p2, 53, 171, 54, "5 generate（question, hits, history）")
msg(p2, 171, 53, 36, "Answer（refused 或 content + citations [n]）", "ret")

# Generator 内部说明（右侧便笺）
p2.rect_cell(147, 38, 52, 13, C["surface"], stroke=C["ice"], sw=1.3, arc=10,
             value=(f'<b><font color="{C["gold_bright"]}">Generator 内部</font></b><br/>'
                    f'{sub(C["danger"], fs(8), "拒答三条件（F-08）：空 / 低分 / 无依据")}<br/>'
                    f'{sub(C["body"], fs(8), "引用对齐（F-06）：[n] ↔ Citation")}<br/>'
                    f'{sub(C["body"], fs(8), "流式输出（NF-01 首字≤3s）")}'),
             size=fs(9.5))

msg(p2, 53, 201, 28, "6a append_message（citations · refused · latency）")
msg(p2, 53, 226, 23, "6b log（ANSWER ｜ REFUSAL — 拒答同样入审计）", "audit")
msg(p2, 53, 24, 17, "7 返回答案 + 免责声明（引用一键核验 NF-09）", "final")

p2.text_cell(232, 3, "FRS-RA-003 v0.2 · 2026-11-11 · 问答主链路（5.2）· M2 里程碑点亮",
             fs(8.5), C["muted"], align="right", w=1400, h=30, anchor="right")

# ---------- 组装双页 mxfile ----------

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
    + diagram_xml(p1, "finrag-arch-001", "总体架构")
    + diagram_xml(p2, "finrag-arch-002", "问答时序")
    + "</mxfile>"
)

minidom.parseString(xml)  # 校验 XML 良构

OUT = Path(__file__).resolve().parents[1] / "docs" / "架构图-企业级金融RAG.drawio"
OUT.write_text(xml, encoding="utf-8")
print(f"已生成：{OUT}（总体架构 {len(p1.parts)} 元素 + 问答时序 {len(p2.parts)} 元素）")
