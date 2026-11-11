# -*- coding: utf-8 -*-
"""生成《业务需求图-企业级金融RAG》drawio 源文件。

drawio 为图形主源（可在 app.diagrams.net 或 drawio 桌面版中直接编辑），
PNG 为导出产物。布局、内容与设计令牌和已定稿的 matplotlib 版一致：
分带式布局 用户层 → 场景层 → 能力层（功能需求域）← 数据源，
底部为非功能需求与高风险横切带，层间单向箭头，零交叉线。

坐标约定：沿用 matplotlib 版设计坐标（240×170，左下原点），
S=10 缩放到 drawio 页面像素（2400×1700，左上原点，Y 翻转）。

用法：
    .venv/Scripts/python.exe scripts/gen_business_requirements_map_drawio.py
输出：docs/业务需求图-企业级金融RAG.drawio
导出 PNG（装了 drawio 桌面版时）：
    "C:/Program Files/draw.io/draw.io.exe" -x -f png -s 1.5 \
        -o "docs/业务需求图-企业级金融RAG.png" "docs/业务需求图-企业级金融RAG.drawio"
"""
from pathlib import Path
from xml.dom import minidom
from xml.sax.saxutils import escape

# ---------- 设计令牌（docs/设计规格书-深空金环.md） ----------
C = {
    "night": "#0B1220",      # 页面主背景
    "surface": "#111A2B",    # 卡片基础层
    "surface2": "#162135",   # 卡片亮端
    "text": "#E8EDF7",       # 主文本
    "body": "#D7DEEA",       # 正文
    "muted": "#93A0B8",      # 次级信息
    "gold": "#E3B353",       # 主强调
    "gold_bright": "#F4D68C",  # 高亮
    "gold_deep": "#B9852F",  # 金色阴影/分隔
    "ice": "#8FB7D9",        # 次级数据/检索
    "danger": "#E57373",     # 风险
    "line": "#3A465C",       # 常规描边
    "chip_line": "#2A3A55",  # 芯片描边
}
# 优先级 → 左侧色条颜色
PRI = {"M": C["gold"], "I": C["ice"], "G": C["muted"]}

W, H = 240, 170     # 设计坐标（左下原点，与 matplotlib 版一致）
S = 10              # 设计坐标 → drawio px
FS = 1.39           # matplotlib pt 字号 → drawio px 字号


def X(u):
    return round(u * S)


def Y(u):
    """设计坐标 y（向上为正）→ drawio 页面 y（向下为正）。"""
    return round((H - u) * S)


def box(x, y, w, h):
    """设计坐标框（左下角 + 宽高）→ drawio 像素框。"""
    return X(x), Y(y + h), round(w * S), round(h * S)


def fs(pt):
    return round(pt * FS)


# ---------- mxCell 构造 ----------

def esc(value):
    """转义 XML 属性：默认 escape() 不转义引号，会破坏 value 属性。"""
    return escape(value, {'"': "&quot;"})


class Cells:
    def __init__(self):
        self.parts = []
        self.n = 0

    def _id(self):
        self.n += 1
        return f"n{self.n}"

    def vertex(self, x, y, w, h, style, value="", as_shape=True):
        i = self._id()
        geo = f'<mxGeometry x="{x}" y="{y}" width="{w}" height="{h}" as="geometry"/>'
        self.parts.append(
            f'<mxCell id="{i}" value="{esc(value)}" style="{style}" vertex="1" parent="1">{geo}</mxCell>'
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
            f'<mxCell id="{i}" value="{esc(value)}" style="{style}" edge="1" parent="1">{geo}</mxCell>'
        )
        return i


CL = Cells()

FONT = "fontFamily=Microsoft YaHei;"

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


def rect_cell(x, y, w, h, fill, stroke="none", sw=0, value="", size=15,
              color=None, weight=True, align="center", arc=14, dashed=False,
              extra_style="", spacing_left=0):
    style = card_style(fill, stroke, sw=sw, dashed=dashed, arc=arc,
                       extra=f"fontSize={size};fontColor={color or C['text']};"
                             f"align={align};verticalAlign=middle;"
                             + ("fontStyle=1;" if weight else "")
                             + (f"spacingLeft={spacing_left};" if spacing_left else "")
                             + extra_style)
    dx, dy, dw, dh = box(x, y, w, h)
    return CL.vertex(dx, dy, dw, dh, style, value)


def text_cell(cx, cy, value, size, color, weight=False, align="center",
              w=400, h=30, extra="", anchor=None):
    """anchor=None: (cx,cy) 为单元格中心；'left'/'right': (cx,cy) 为左/右边缘中点。"""
    if anchor == "left":
        x, y = X(cx), Y(cy) - h // 2
    elif anchor == "right":
        x, y = X(cx) - w, Y(cy) - h // 2
    else:
        x, y = X(cx) - w // 2, Y(cy) - h // 2
    return CL.vertex(x, y, w, h,
                     text_style(size, color, weight=weight, align=align, extra=extra),
                     value)


def sub(color, size, s):
    """HTML 副行文字（较小字号、单独颜色）。"""
    return f'<font style="font-size:{size}px" color="{color}">{s}</font>'


# ---------- 背景 ----------
rect_cell(0, 0, W, H, C["night"], arc=0)                       # 画布底色
CL.vertex(2040, 0, 360, 360,                                    # 右上角金色微光（4%）
          f"ellipse;fillColor={C['gold']};strokeColor=none;fillOpacity=4;")

# ---------- 页头：品牌符号（行星 + 双轨道 -16° + 竖脊） ----------
CL.edge((X(21), Y(168)), (X(21), Y(157)),                       # 竖脊
        f"endArrow=none;strokeColor={C['gold_bright']};strokeWidth=1;"
        "strokeOpacity=35;")
for w_, h_, op in ((15.5, 5.0, 55), (11.5, 3.8, 35)):           # 双轨道环
    ex, ey, ew, eh = box(21 - w_ / 2, 162.5 - h_ / 2, w_, h_)
    CL.vertex(ex, ey, ew, eh,
              f"ellipse;rotation=-16;fillColor=none;strokeColor={C['gold']};"
              f"strokeWidth=1.5;strokeOpacity={op};")
px_, py_, pw_, ph_ = box(18, 159.5, 6, 6)                       # 行星
CL.vertex(px_, py_, pw_, ph_,
          f"ellipse;fillColor={C['gold']};strokeColor=none;")

# 页头标题 / 副标题（左对齐）
text_cell(44, 164.6, "FinRAG-Saturn · 企业级金融 RAG 系统业务需求图",
          fs(25), C["text"], weight=True, align="left", w=1300, h=50, anchor="left")
text_cell(44, 158.8,
          "深空金环 · 金融级可信问答 ｜ 上游文档：《需求调研书-企业级金融RAG》v0.1（2026-11-11）",
          fs(11.5), C["muted"], align="left", w=1300, h=30, anchor="left")

# 优先级图例（右上）
for cx_, s_, key in ((150, "必须", "M"), (174, "重要", "I"), (198, "一般", "G")):
    CL.vertex(X(cx_) - 9, Y(163.4) - 9, 18, 18,
              f"ellipse;fillColor={PRI[key]};strokeColor=none;")
    text_cell(cx_ + 2.2, 163.4, s_, fs(10.5), C["body"], align="left", w=90,
              h=30, anchor="left")

# 差异化主线横幅
rect_cell(16, 151.8, 216, 5.6, C["surface"], stroke=C["gold_deep"], sw=2, arc=10,
          value="差异化主线：金融级可信问答 —— 引用溯源 · 拒答机制 · 私有化合规 · 评测体系",
          size=fs(12.5), color=C["gold_bright"], weight=True)

# ---------- 层带竖排标签 ----------
for cy_, s_ in ((143, "用户层"), (115.5, "场景层"), (69, "能力层"),
                (29.5, "数据层"), (11.5, "非功能与风险")):
    text_cell(9, cy_, s_, fs(11.5), C["muted"], weight=True, w=160, h=30,
              extra="rotation=-90;")

# ---------- 带一：用户层 ----------
roles = [
    ("投研分析师", "日 20+ 次"),
    ("风控合规专员", "日 5-10 次"),
    ("理财经理", "日数次 · 二期"),
    ("知识库管理员", "周数次 · 治理"),
    ("系统管理员", "周数次 · 保障"),
    ("部门管理层", "低频 · 考核统计"),
]
rw, rgap = 34, 2.4
for i, (name, freq) in enumerate(roles):
    x = 16 + i * (rw + rgap)
    rect_cell(x, 136, rw, 14, C["surface2"], stroke=C["line"], sw=1, arc=14,
              value=f"<b>{name}</b><br/>{sub(C['muted'], fs(9), freq)}",
              size=fs(12))

CL.edge((X(124), Y(135)), (X(124), Y(128.6)),
        f"endArrow=blockThin;endFill=1;strokeColor={C['gold_deep']};strokeWidth=3;"
        f"{FONT}fontSize={fs(9)};fontColor={C['muted']};",
        value="自然语言提问")

# ---------- 带二：场景层 ----------
scenes = [
    ("S1 投研知识问答", "跨文档综合 · 时间线 · 观点对比", "诉求：快 · 准 · 可溯源", False),
    ("S2 公告财报要素提取", "精确数值 · 出处可查", "诉求：数值严谨", False),
    ("S3 法规合规检索", "现行有效 · 逐字引用", "诉求：时效 · 留痕", False),
    ("S4 内部制度知识库", "权限隔离 · 更新及时", "诉求：安全分级", False),
    ("S5 客服话术辅助", "低延迟 · 合规兜底", "二期评估 · 首响≤3s", True),
]
sw_, sgap = 40, 4
for i, (title, needs, ask, dim) in enumerate(scenes):
    x = 16 + i * (sw_ + sgap)
    tc = C["muted"] if dim else C["gold_bright"]
    nc = C["muted"] if dim else C["body"]
    ac = C["muted"] if dim else C["ice"]
    rect_cell(
        x, 107, sw_, 20, C["surface"],
        stroke=C["line"] if dim else C["gold_deep"], sw=1.5, dashed=dim,
        value=(f"<b><font color=\"{tc}\">{title}</font></b><br/>"
               f"{sub(nc, fs(9), needs)}<br/>{sub(ac, fs(9), ask)}"),
        size=fs(12))

CL.edge((X(80), Y(106)), (X(80), Y(98.5)),
        f"endArrow=blockThin;endFill=1;strokeColor={C['gold_deep']};strokeWidth=3;"
        f"{FONT}fontSize={fs(9)};fontColor={C['muted']};",
        value="场景驱动能力")

# ---------- 带三：能力层（功能需求域） ----------
domain_x = [16, 60, 104, 148, 192]

def domain_panel(x, title, items):
    """items: (编号名, 优先级M/I/G) 列表"""
    rect_cell(x, 41, 40, 56, C["surface"], stroke=C["line"], sw=1.5, arc=14)
    rect_cell(x + 1.2, 95.4, 37.6, 0.9, C["gold"], arc=0)          # 顶部金色条
    text_cell(x + 20, 92.2, title, fs(13), C["gold_bright"], weight=True,
              w=400, h=40)
    y = 85.0
    for label, pri in items:
        rect_cell(x + 2.5, y, 35, 8.5, C["surface2"], stroke=C["chip_line"],
                  sw=1, value=label, size=fs(10.5), weight=False,
                  align="left", arc=10, spacing_left=36)
        rect_cell(x + 2.5, y + 0.6, 0.8, 7.3, PRI[pri], arc=0)     # 优先级色条
        y -= 10.6

domain_panel(domain_x[0], "知识接入域", [
    ("F-01 多格式文档接入", "M"),
    ("F-02 解析与切片", "M"),
    ("F-03 索引管理", "M"),
])
domain_panel(domain_x[1], "检索生成域", [
    ("F-04 混合检索 BM25+向量", "M"),
    ("F-05 重排序 Rerank", "M"),
    ("F-06 引用溯源", "M"),
    ("F-08 拒答机制", "M"),
])
domain_panel(domain_x[2], "问答交互域", [
    ("F-07 多轮对话", "M"),
    ("F-13 高亮定位", "I"),
    ("F-14 结构化输出", "I"),
])
domain_panel(domain_x[3], "企业治理域", [
    ("F-09 语料管理后台", "M"),
    ("F-10 权限隔离", "M"),
    ("F-11 全链路审计", "M"),
    ("F-15 开放 API", "I"),
])
domain_panel(domain_x[4], "运营增值域", [
    ("F-12 评测工作台", "I"),
    ("F-16 订阅推送", "G"),
    ("F-17 多模态理解", "G"),
])

# 链上箭头（接入 → 检索生成 → 交互）
for x1, x2 in ((55.6, 60.4), (99.6, 104.4)):
    CL.edge((X(x1), Y(78)), (X(x2), Y(78)),
            f"endArrow=blockThin;endFill=1;strokeColor={C['gold']};strokeWidth=3;")

# 链 / 侧翼分隔虚线
CL.edge((X(146), Y(96)), (X(146), Y(42)),
        f"endArrow=none;dashed=1;dashSize=6;strokeColor={C['muted']};"
        "strokeWidth=1.5;strokeOpacity=45;")
text_cell(146, 99.8, "支撑 · 治理", fs(9), C["muted"], w=200, h=30)

# ---------- 带四：数据层 ----------
data_sources = [
    ("卖方研报", "PDF · 日增百级"),
    ("公告与财报", "PDF/HTML · 日增千级"),
    ("法规库", "PDF/OFD · 万级存量"),
    ("内部制度文件", "DOCX/PDF · 千级"),
    ("舆情资讯", "HTML/API · 实时"),
    ("内部数据库表", "Excel/CSV · 分级"),
]
for i, (name, fmt) in enumerate(data_sources):
    x = 16 + i * (rw + rgap)
    rect_cell(x, 23, rw, 12.5, C["surface2"], stroke=C["line"], sw=1,
              value=f"<b>{name}</b><br/>{sub(C['muted'], fs(8.5), fmt)}",
              size=fs(11))

CL.edge((X(36), Y(36)), (X(36), Y(40.6)),
        f"endArrow=blockThin;endFill=1;strokeColor={C['gold_deep']};strokeWidth=3;"
        f"{FONT}fontSize={fs(9)};fontColor={C['muted']};",
        value="私有化接入")
text_cell(124, 21.5, "数据不出域 · 内网私有化 · 分级授权", fs(9.5), C["muted"],
          w=600, h=30)

# ---------- 带五：非功能与风险（横切） ----------
nfr = [
    ("性能与并发", "NF-01/02 首响≤3s · 50 并发", False),
    ("可用性", "NF-03 核心服务 ≥99.5%", False),
    ("准确性", "NF-04 忠实度 ≥95%", False),
    ("安全与合规", "NF-05/06 不出域 · 审计留存", False),
    ("可维护扩展", "NF-07/08 配置化 · 可替换", False),
    ("易用性", "NF-09 零培训 · 一键核验", False),
    ("一期高风险", "R-01 解析质量 · R-02 幻觉<br>→ 优先验证 F-02 · F-06", True),
]
nw_, ngap = 28.6, 3.0
for i, (title, s_, is_risk) in enumerate(nfr):
    x = 16 + i * (nw_ + ngap)
    sub_color = C["body"] if is_risk else C["muted"]
    rect_cell(
        x, 5, nw_, 13, C["surface"],
        stroke=C["danger"] if is_risk else C["line"],
        sw=2 if is_risk else 1,
        value=(f"<b><font color=\"{C['danger'] if is_risk else C['text']}\">"
               f"{title}</font></b><br/>{sub(sub_color, fs(8.3), s_)}"),
        size=fs(10.5))

# ---------- 页脚 ----------
text_cell(232, 2.2,
          "FRS-RA-002 v0.3 · 2026-11-11 · 编号与《需求调研书-企业级金融RAG》对齐",
          fs(8.5), C["muted"], align="right", w=1400, h=30, anchor="right")

# ---------- 组装 mxfile ----------
model_attrs = (
    'dx="1420" dy="800" grid="0" gridSize="10" guides="1" tooltips="1" '
    'connect="1" arrows="1" fold="1" page="1" pageScale="1" '
    f'pageWidth="{W * S}" pageHeight="{H * S}" math="0" shadow="0" '
    f'background="{C["night"]}"'
)
xml = (
    '<mxfile host="app.diagrams.net" type="device">'
    '<diagram id="finrag-brm-001" name="业务需求图">'
    f'<mxGraphModel {model_attrs}>'
    "<root><mxCell id=\"0\"/><mxCell id=\"1\" parent=\"0\"/>"
    + "".join(CL.parts) +
    "</root></mxGraphModel></diagram></mxfile>"
)

# 校验 XML 良构
minidom.parseString(xml)

OUT = Path(__file__).resolve().parents[1] / "docs" / "业务需求图-企业级金融RAG.drawio"
OUT.write_text(xml, encoding="utf-8")
print(f"已生成：{OUT}（{len(CL.parts)} 个元素）")
