# -*- coding: utf-8 -*-
"""生成《业务需求图-企业级金融RAG》PNG。

分带式布局：用户层 → 场景层 → 能力层（功能需求域）← 数据源，
底部为非功能需求与高风险横切带。层间单向箭头，零交叉线。

用法：
    .venv/Scripts/python.exe scripts/gen_business_requirements_map.py
依赖：matplotlib（缺失时先执行：
    .venv/Scripts/python.exe -m pip install matplotlib）
输出：docs/业务需求图-企业级金融RAG.png
"""
from pathlib import Path

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import FancyBboxPatch, Rectangle, Ellipse, Circle
except ImportError:
    raise SystemExit("缺少 matplotlib，请先执行：.venv/Scripts/python.exe -m pip install matplotlib")

# ---------- 设计令牌（docs/设计规格书-深空金环.md） ----------
C = {
    "night": "#0B1220",      # 页面主背景
    "void": "#070C16",       # 最深层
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
}
# 优先级 → 左侧色条颜色
PRI = {"M": C["gold"], "I": C["ice"], "G": C["muted"]}

plt.rcParams["font.sans-serif"] = [
    "Microsoft YaHei", "PingFang SC", "Noto Sans SC", "SimHei", "sans-serif",
]
plt.rcParams["axes.unicode_minus"] = False

W, H = 240, 170  # 画布坐标
fig, ax = plt.subplots(figsize=(24, 17), dpi=150)
ax.set_xlim(0, W)
ax.set_ylim(0, H)
ax.axis("off")
fig.patch.set_facecolor(C["night"])
ax.set_facecolor(C["night"])

# ---------- 基础绘制函数 ----------

def rbox(x, y, w, h, fc, ec, lw=1.2, ls="-", alpha=1.0, rounding=1.4, z=2):
    ax.add_patch(FancyBboxPatch(
        (x, y), w, h,
        boxstyle=f"round,pad=0,rounding_size={rounding}",
        facecolor=fc, edgecolor=ec, linewidth=lw, linestyle=ls,
        alpha=alpha, zorder=z,
    ))

def text(x, y, s, size=10, color=None, weight="normal", ha="center", va="center",
         z=3, rotation=0):
    ax.text(x, y, s, fontsize=size, color=color or C["text"],
            fontweight=weight, ha=ha, va=va, zorder=z, rotation=rotation)

def arrow(p1, p2, color, lw=2.4, ls="-", label=None, label_dx=2.0, label_size=9):
    ax.annotate(
        "", xy=p2, xytext=p1,
        arrowprops=dict(
            arrowstyle="-|>", color=color, lw=lw, linestyle=ls,
            mutation_scale=26, shrinkA=0, shrinkB=0,
        ), zorder=4,
    )
    if label:
        text((p1[0] + p2[0]) / 2 + label_dx, (p1[1] + p2[1]) / 2,
             label, size=label_size, color=C["muted"], ha="left")

def band_label(y, s):
    text(9, y, s, size=11.5, color=C["muted"], weight="bold", rotation=90)

def glow(x, y, r, color, alpha):
    ax.add_patch(Circle((x, y), r, facecolor=color, alpha=alpha, zorder=0))

# ---------- 背景氛围光 ----------
# 仅右上角落一处金色微光，避开图例与正文区域
glow(238, 168, 30, C["gold"], 0.04)

# ---------- 页头 ----------
# 品牌符号：金色行星 + 双轨道（-16°）+ 竖脊
text_x = 44
ax.add_patch(Circle((21, 162.5), 3.0, facecolor=C["gold"], edgecolor="none", zorder=3))
for w_, h_, a_ in ((15.5, 5.0, 0.55), (11.5, 3.8, 0.35)):
    ax.add_patch(Ellipse((21, 162.5), w_, h_, angle=-16,
                         facecolor="none", edgecolor=C["gold"], alpha=a_, lw=1.2, zorder=3))
ax.plot([21, 21], [157.0, 168.0], color=C["gold_bright"], lw=1.0, alpha=0.35, zorder=2)

text(text_x, 164.6, "FinRAG-Saturn · 企业级金融 RAG 系统业务需求图",
     size=25, weight="bold", ha="left")
text(text_x, 158.8,
     "深空金环 · 金融级可信问答 ｜ 上游文档：《需求调研书-企业级金融RAG》v0.1（2026-11-11）",
     size=11.5, color=C["muted"], ha="left")

# 优先级图例（右上）
lx = 150
for s, key, col in (("必须", "M", C["gold"]), ("重要", "I", C["ice"]), ("一般", "G", C["muted"])):
    ax.add_patch(Circle((lx, 163.4), 0.9, facecolor=col, edgecolor="none", zorder=3))
    text(lx + 2.2, 163.4, s, size=10.5, color=C["body"], ha="left")
    lx += 24

# 差异化主线横幅
rbox(16, 151.8, 216, 5.6, fc=C["surface"], ec=C["gold_deep"], lw=1.4, alpha=0.95)
text(124, 154.6,
     "差异化主线：金融级可信问答 —— 引用溯源 · 拒答机制 · 私有化合规 · 评测体系",
     size=12.5, color=C["gold_bright"], weight="bold")

# ---------- 带一：用户层 ----------
band_label(143, "用户层")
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
    rbox(x, 136, rw, 14, fc=C["surface2"], ec=(232, 237, 247, 0.15) and "#3A465C", lw=1.0)
    text(x + rw / 2, 144.2, name, size=12, weight="bold")
    text(x + rw / 2, 139.4, freq, size=9, color=C["muted"])

arrow((124, 135), (124, 128.6), C["gold_deep"], label="自然语言提问", label_dx=2)

# ---------- 带二：场景层 ----------
band_label(115.5, "场景层")
scenes = [
    ("S1 投研知识问答", "跨文档综合 · 时间线 · 观点对比", "诉求：快 · 准 · 可溯源", False),
    ("S2 公告财报要素提取", "精确数值 · 出处可查", "诉求：数值严谨", False),
    ("S3 法规合规检索", "现行有效 · 逐字引用", "诉求：时效 · 留痕", False),
    ("S4 内部制度知识库", "权限隔离 · 更新及时", "诉求：安全分级", False),
    ("S5 客服话术辅助", "低延迟 · 合规兜底", "二期评估 · 首响≤3s", True),
]
sw, sgap = 40, 4
for i, (title, needs, ask, dim) in enumerate(scenes):
    x = 16 + i * (sw + sgap)
    rbox(x, 107, sw, 20,
         fc=C["surface"], ec=C["gold_deep"] if not dim else "#3A465C",
         lw=1.3, ls="--" if dim else "-")
    tc = C["muted"] if dim else C["gold_bright"]
    nc = C["muted"] if dim else C["body"]
    ac = C["muted"] if dim else C["ice"]
    text(x + sw / 2, 122.2, title, size=12, weight="bold", color=tc)
    text(x + sw / 2, 116.6, needs, size=9, color=nc)
    text(x + sw / 2, 111.6, ask, size=9, color=ac)

arrow((80, 106), (80, 98.5), C["gold_deep"], label="场景驱动能力", label_dx=2)

# ---------- 带三：能力层（功能需求域） ----------
band_label(69, "能力层")

def domain_panel(x, title, items):
    """items: (编号名, 优先级M/I/G) 列表"""
    rbox(x, 41, 40, 56, fc=C["surface"], ec="#3A465C", lw=1.2)
    ax.add_patch(Rectangle((x + 1.2, 95.4), 37.6, 0.9,
                           facecolor=C["gold"], edgecolor="none", zorder=3))
    text(x + 20, 92.2, title, size=13, weight="bold", color=C["gold_bright"])
    y = 85.0
    for label, pri in items:
        rbox(x + 2.5, y, 35, 8.5, fc=C["surface2"], ec=(0.16 and "#2A3A55"),
             lw=0.8, rounding=1.0)
        ax.add_patch(Rectangle((x + 2.5, y + 0.6), 0.8, 7.3,
                               facecolor=PRI[pri], edgecolor="none", zorder=3))
        text(x + 5.6, y + 4.25, label, size=10.5, ha="left")
        y -= 10.6

# 处理链：接入 → 检索生成 → 交互
domain_panel(16, "知识接入域", [
    ("F-01 多格式文档接入", "M"),
    ("F-02 解析与切片", "M"),
    ("F-03 索引管理", "M"),
])
domain_panel(60, "检索生成域", [
    ("F-04 混合检索 BM25+向量", "M"),
    ("F-05 重排序 Rerank", "M"),
    ("F-06 引用溯源", "M"),
    ("F-08 拒答机制", "M"),
])
domain_panel(104, "问答交互域", [
    ("F-07 多轮对话", "M"),
    ("F-13 高亮定位", "I"),
    ("F-14 结构化输出", "I"),
])
# 侧翼：治理 + 运营
domain_panel(148, "企业治理域", [
    ("F-09 语料管理后台", "M"),
    ("F-10 权限隔离", "M"),
    ("F-11 全链路审计", "M"),
    ("F-15 开放 API", "I"),
])
domain_panel(192, "运营增值域", [
    ("F-12 评测工作台", "I"),
    ("F-16 订阅推送", "G"),
    ("F-17 多模态理解", "G"),
])

# 链上箭头
arrow((55.6, 78), (60.4, 78), C["gold"], lw=2.2)
arrow((99.6, 78), (104.4, 78), C["gold"], lw=2.2)

# 链 / 侧翼分隔虚线
ax.plot([146, 146], [42, 96], color=C["muted"], lw=1.1, ls=(0, (4, 4)), alpha=0.45, zorder=1)
text(146, 99.8, "支撑 · 治理", size=9, color=C["muted"])

# ---------- 带四：数据层 ----------
band_label(29.5, "数据层")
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
    rbox(x, 23, rw, 12.5, fc=C["surface2"], ec="#3A465C", lw=1.0)
    text(x + rw / 2, 31.4, name, size=11, weight="bold")
    text(x + rw / 2, 26.6, fmt, size=8.5, color=C["muted"])

arrow((36, 36.0), (36, 40.6), C["gold_deep"], label="私有化接入", label_dx=2)
text(124, 21.5, "数据不出域 · 内网私有化 · 分级授权", size=9.5, color=C["muted"])

# ---------- 带五：非功能与风险（横切） ----------
band_label(11.5, "非功能与风险")
nfr = [
    ("性能与并发", "NF-01/02 首响≤3s · 50 并发", False),
    ("可用性", "NF-03 核心服务 ≥99.5%", False),
    ("准确性", "NF-04 忠实度 ≥95%", False),
    ("安全与合规", "NF-05/06 不出域 · 审计留存", False),
    ("可维护扩展", "NF-07/08 配置化 · 可替换", False),
    ("易用性", "NF-09 零培训 · 一键核验", False),
    ("一期高风险", "R-01 解析质量 · R-02 幻觉\n→ 优先验证 F-02 · F-06", True),
]
nw, ngap = 28.6, 3.0
for i, (title, sub, is_risk) in enumerate(nfr):
    x = 16 + i * (nw + ngap)
    ec = C["danger"] if is_risk else "#3A465C"
    rbox(x, 5, nw, 13, fc=C["surface"], ec=ec, lw=1.4 if is_risk else 1.0)
    text(x + nw / 2, 13.6, title, size=10.5, weight="bold",
         color=C["danger"] if is_risk else C["text"])
    text(x + nw / 2, 8.8, sub, size=8.3,
         color=C["body"] if is_risk else C["muted"])

# ---------- 页脚 ----------
text(232, 2.2, "FRS-RA-002 v0.2 · 2026-11-11 · 编号与《需求调研书-企业级金融RAG》对齐",
     size=8.5, color=C["muted"], ha="right")

OUT = Path(__file__).resolve().parents[1] / "docs" / "业务需求图-企业级金融RAG.png"
fig.savefig(OUT, dpi=150, facecolor=C["night"])
print(f"已生成：{OUT}")
