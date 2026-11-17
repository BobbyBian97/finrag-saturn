# -*- coding: utf-8 -*-
"""生成《时序图-管理端文档上传链路》drawio 源文件（单页，代码实现级时序）。

drawio 为图形主源（app.diagrams.net 或桌面版可直接编辑），PNG 为导出产物。
逐步对应实际调用栈：
admin_app.py 上传落盘 → POST /api/v1/documents → deps/Authorizer 鉴权
→ IngestService 状态机 → LoaderRegistry/Parser → FixedWindowChunker
→ HybridIndex（Embedding + SQLite + 内存 BM25/向量）。

坐标约定：matplotlib 设计坐标（左下原点），S=10 缩放到 drawio 页面像素（Y 翻转）。

用法：
    .venv/Scripts/python.exe scripts/gen_admin_ingest_sequence_drawio.py
输出：docs/时序图-管理端文档上传链路.drawio
导出 PNG（装了 drawio 桌面版时）：
    "C:/Program Files (x86)/draw.io/draw.io.exe" -x -f png -s 1.5 \
        -o "docs/时序图-管理端文档上传链路.png" "docs/时序图-管理端文档上传链路.drawio"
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
# 管理端文档上传链路时序（340×240）
# ====================================================================
p = Page(340, 240)
p.bg()
p.brand(21, 230, scale=0.85)
p.text_cell(42, 231.5, "FinRAG-Saturn · 管理端文档上传链路时序图", fs(19), C["text"],
            weight=True, align="left", w=1600, h=50, anchor="left")
p.text_cell(42, 226.2,
            "代码实现级：admin_app 上传落盘 → POST /api/v1/documents → IngestService 状态机 → "
            "解析/切片 → HybridIndex + SQLite",
            fs(10.5), C["muted"], align="left", w=1800, h=30, anchor="left")
p.text_cell(332, 231.5, "对应 admin_app.py:821-910 · documents.py:29-47 · ingest_service.py:36-113",
            fs(8.5), C["muted"], align="right", w=900, h=30, anchor="right")
p.text_cell(332, 221.5,
            "金实线 = 调用 ｜ 灰虚线 = 返回 ｜ 冰蓝 = 审计留痕 ｜ 亮金 = 最终响应",
            fs(8.5), C["muted"], align="right", w=1200, h=30, anchor="right")

actors = (
    (20, "管理员 · 管理端", "admin_app · Streamlit"),
    (52, "本机文件系统", "data/uploads/<原文件名>"),
    (86, "FastAPI · documents", "POST /api/v1/documents"),
    (120, "deps · Authorizer", "Bearer 完整会话 · F-10"),
    (152, "IngestService", "状态机编排 · 同步"),
    (186, "LoaderRegistry · Parser", "pdf/docx/html/…"),
    (218, "FixedWindowChunker", "800 / 120 · F-02"),
    (250, "HybridIndex", "BM25 + numpy + SQLite"),
    (284, "EmbeddingProvider", "openai_compat · batch 32"),
    (316, "SqliteStore", "documents/chunks/vectors"),
)
for x_, name_, tag_ in actors:
    p.rect_cell(x_ - 14, 210, 28, 8.4, C["surface2"], stroke=C["line"], sw=1.2,
                value=f'<b><font color="{C["text"]}">{name_}</font></b><br/>'
                      f'{sub(C["muted"], fs(7.5), tag_)}', size=fs(9.5), arc=10)
    p.edge((p.X(x_), p.Y(209.5)), (p.X(x_), p.Y(18)),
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
    ("msg", "call", 20, 52, "1  file_uploader → write_bytes(data/uploads/<原名>)"),
    ("note", 52, "同名覆盖、无哈希 / 大小校验；上传前无权限判断", "right", 64),
    ("msg", "call", 20, 86, "2  POST /api/v1/documents（JSON: source_uri 为本地绝对路径）"),
    ("note", 86, "Bearer 完整会话（deps:79-90）；改密会话 403；401 → 回登录页", "right", 64),
    ("msg", "call", 86, 120, "3  get_management_user → authorize(DOC_UPLOAD)"),
    ("note", 120, "仅 sysadmin（authz:81-84）；拒绝 → 403 + AUTH_DENY 审计", "right", 58),
    ("msg", "call", 86, 152, "4  container.ingest.ingest(source_uri, …)"),
    ("note", 152, "同步阻塞：请求返回前完成解析 + 索引，无后台任务", "right", 60),
    ("msg", "call", 152, 186, "5  loader_for(format)（loaders:19-27）"),
    ("msg", "ret", 186, 152, "Loader（未知格式 → UnsupportedFormatError → 400）"),
    ("msg", "call", 152, 186, "6  loader.load(source)（ingest_service:58）"),
    ("note", 186, "解析先于 save_document：解析异常不留 failed 记录，直接 500", "right", 66),
    ("msg", "ret", 186, 152, "Document（blocks: page / section / is_table）"),
    ("msg", "call", 152, 316, "7  find_document_by_source(corpus_id, source_uri)"),
    ("msg", "ret", 316, 152, "existing | None"),
    ("note", 152, "同源重入 → 保留 document_id、version+1、created_at（67-72）", "right", 62),
    ("msg", "call", 152, 316, "8  save_document(pending)（73）"),
    ("msg", "call", 152, 316, "9  update_parse_status(parsing)（77）"),
    ("msg", "call", 152, 218, "10  chunk(doc, policy)（78）"),
    ("note", 218, "800 / 120 + 句读边界；表格整块；chunk id = doc_id-seq", "right", 58),
    ("msg", "ret", 218, 152, "chunks（空 → IngestError → 400）"),
    ("msg", "call", 152, 316, "11  update_parse_status(indexing)（82）"),
    ("msg", "call", 152, 250, "12  [重入] delete_document（先删旧切片）"),
    ("msg", "call", 152, 250, "13  upsert(chunks)（85）"),
    ("msg", "call", 250, 284, "14  embed_documents(texts)（batch=32）"),
    ("msg", "ret", 284, 250, "vectors（数量不符 → ProviderError → 502）"),
    ("msg", "call", 250, 316, "15  save_chunks + save_vectors（SQLite）"),
    ("note", 250, "float32 BLOB，逐条 commit；内存 BM25 + numpy 加入；无锁", "right", 62),
    ("msg", "call", 152, 316, "16  update_parse_status(indexed)（87）"),
    ("note", 152, "切片/索引异常 → failed + error/error_type（88-97）", "right", 60),
    ("msg", "audit", 152, 316, "17  AuditService.record(DOC_UPLOAD)（99-112）"),
    ("msg", "ret", 152, 86, "document_id"),
    ("msg", "final", 86, 20, "18  200 DocumentOut（parse_status=indexed）"),
    ("note", 20, "写 session_state + rerun；结果卡提示「需重建索引」（与实现不一致）", "right", 64),
    ("msg", "call", 20, 86, "19  rerun → GET /api/v1/documents（列表实时刷新）"),
    ("msg", "ret", 86, 20, "DocumentOut[]（按 corpus / data_level 权限过滤）"),
)

y = 202.0
for row in rows:
    if row[0] == "msg":
        msg(row[2], row[3], y, row[4], row[1])
    else:
        note(row[1], y, row[2], row[3], row[4])
    y -= 5.0

# 底部不变量（实现核对要点）
chips = (
    (8, "入口契约", "先落盘再传路径（非 multipart）；API 与 UI 须同机共享文件系统"),
    (118, "状态机 · F-01", "pending → parsing → indexing → indexed / failed；解析异常不留痕"),
    (228, "索引语义 · F-03", "upsert 即 indexed；「重建索引」仅内存重载，不重新 embedding"),
)
for x_, title_, body_ in chips:
    p.rect_cell(x_, 4.5, 104, 9, C["surface"], stroke=C["chip_line"], sw=1, arc=10,
                value=f'<b><font color="{C["gold_bright"]}">{title_}</font></b><br/>'
                      f'{sub(C["body"], fs(8), body_)}', size=fs(9))

p.text_cell(332, 1.8,
            "FRS-RA-003 5.3 · 2026-11-16 · 实现核对：ingest_service.py:36-113 · "
            "hybrid_index.py:60-122 · sqlite_store.py:35-81",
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
    + diagram_xml(p, "finrag-admin-ingest-seq-001", "管理端文档上传链路时序")
    + "</mxfile>"
)

minidom.parseString(xml)  # 校验 XML 良构

OUT = Path(__file__).resolve().parents[1] / "docs" / "时序图-管理端文档上传链路.drawio"
OUT.write_text(xml, encoding="utf-8")
print(f"已生成：{OUT}（{len(p.parts)} 个元素）")
