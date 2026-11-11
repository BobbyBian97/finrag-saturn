# -*- coding: utf-8 -*-
"""生成《架构图-企业级金融RAG》两张 PNG（matplotlib 备用渲染）。

与 gen_architecture_map_drawio.py 同一套设计坐标与令牌；.drawio 为图形主源，
本脚本产出的 PNG 为备用渲染（drawio 桌面版导出 PNG 后可替换同名产物）。

用法：
    .venv/Scripts/python.exe scripts/gen_architecture_map.py
依赖：matplotlib（缺失时先执行：
    .venv/Scripts/python.exe -m pip install matplotlib）
输出：docs/架构图-企业级金融RAG-总体架构.png
      docs/架构图-企业级金融RAG-问答时序.png
"""
from pathlib import Path

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import FancyBboxPatch, Ellipse, Circle
except ImportError:
    raise SystemExit("缺少 matplotlib，请先执行：.venv/Scripts/python.exe -m pip install matplotlib")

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

plt.rcParams["font.sans-serif"] = [
    "Microsoft YaHei", "PingFang SC", "Noto Sans SC", "SimHei", "sans-serif",
]
plt.rcParams["axes.unicode_minus"] = False

fig = ax = None


def init(w, h):
    fig, ax = plt.subplots(figsize=(w / 10, h / 10), dpi=150)
    ax.set_xlim(0, w)
    ax.set_ylim(0, h)
    ax.axis("off")
    fig.patch.set_facecolor(C["night"])
    ax.set_facecolor(C["night"])
    return fig, ax


def rbox(x, y, w, h, fc, ec="none", lw=1.2, ls="-", rounding=1.2, z=2):
    ax.add_patch(FancyBboxPatch(
        (x, y), w, h,
        boxstyle=f"round,pad=0,rounding_size={rounding}",
        facecolor=fc, edgecolor=ec, linewidth=lw, linestyle=ls, zorder=z,
    ))


def text(x, y, s, size=10, color=None, weight="normal", ha="center", va="center",
         z=3, rotation=0):
    ax.text(x, y, s, fontsize=size, color=color or C["text"],
            fontweight=weight, ha=ha, va=va, zorder=z, rotation=rotation)


def arrow(p1, p2, color, lw=2.4, ls="-", label=None, label_dx=1.6, label_size=8.5):
    ax.annotate(
        "", xy=p2, xytext=p1,
        arrowprops=dict(
            arrowstyle="-|>", color=color, lw=lw, linestyle=ls,
            mutation_scale=22, shrinkA=0, shrinkB=0,
        ), zorder=4,
    )
    if label:
        text((p1[0] + p2[0]) / 2 + label_dx, (p1[1] + p2[1]) / 2,
             label, size=label_size, color=C["muted"], ha="left")


def gold_bar(x, y, w):
    ax.add_patch(FancyBboxPatch((x, y), w, 0.9, boxstyle="round,pad=0,rounding_size=0.3",
                                facecolor=C["gold"], edgecolor="none", zorder=3))


def brand(cx, cy, scale=1.0):
    ax.add_patch(Circle((cx, cy), 3 * scale, facecolor=C["gold"], edgecolor="none", zorder=3))
    for w_, h_, a_ in ((15.5, 5.0, 0.55), (11.5, 3.8, 0.35)):
        ax.add_patch(Ellipse((cx, cy), w_ * scale, h_ * scale, angle=-16,
                             facecolor="none", edgecolor=C["gold"], alpha=a_,
                             lw=1.2, zorder=3))
    ax.plot([cx, cx], [cy - 5.5 * scale, cy + 5.5 * scale],
            color=C["gold_bright"], lw=1.0, alpha=0.35, zorder=2)


def glow(x, y, r, color, alpha):
    ax.add_patch(Circle((x, y), r, facecolor=color, alpha=alpha, zorder=0))


def card(x, y, w, h, title, subs, fc, ec, lw=1.2, ts=11.5, tc=None, ss=8.5, sc=None,
         gap=3.8, ls="-", rounding=1.2):
    """标题 + 若干副行，垂直居中。subs 为 (文本, 颜色) 或纯文本。"""
    rbox(x, y, w, h, fc, ec, lw, ls, rounding)
    tc = tc or C["text"]
    sc = sc or C["muted"]
    rows = [(title, ts, tc, "bold")] + [
        (s if isinstance(s, str) else s[0], ss, s[1] if not isinstance(s, str) else sc,
         "normal") for s in subs
    ]
    span = (len(rows) - 1) * gap
    top = y + h / 2 + span / 2
    for i, (s, size, color, weight) in enumerate(rows):
        text(x + w / 2, top - i * gap, s, size=size, color=color, weight=weight)


# ====================================================================
# 页 1：总体架构（240×160）
# =====================================================================
fig, ax = init(240, 160)
glow(238, 158, 30, C["gold"], 0.04)
brand(21, 153)

text(44, 154.5, "FinRAG-Saturn · 总体架构图", size=22, weight="bold", ha="left")
text(44, 148.6,
     "模块化单体：核心域库 + FastAPI 服务层 + Streamlit 双端 ｜ FRS-RA-003 第 2/3 章 · 分层单向依赖",
     size=11, color=C["muted"], ha="left")
text(232, 154.5, "金色描边 = 一期问答核心链路 ｜ M1/M2/M3 = 里程碑（第 13 章）",
     size=8.5, color=C["muted"], ha="right")

# 层带竖排标签
for cy_, s_ in ((137.5, "前端层"), (119.5, "API 层"), (101, "用例层"),
                (64, "核心域"), (27, "适配层"), (10, "基础设施")):
    text(9, cy_, s_, size=11.5, color=C["muted"], weight="bold", rotation=90)

# ---- 前端层（y 131..144）----
card(40, 131, 76, 13, "问答端 · ui/qa_app",
     ["会话 · 引用卡片 · 免责声明 ｜ F-07 / F-13 / F-14"],
     C["surface2"], C["line"], lw=1.2, ts=11.5, gap=4.4)
card(132, 131, 76, 13, "管理端 · ui/admin_app",
     ["文档接入 · 语料 · 审计 · 评测 ｜ F-09 / F-12"],
     C["surface2"], C["line"], lw=1.2, ts=11.5, gap=4.4)
text(124, 146.6, "机构内部用户（一期）· 浏览器", size=8.5, color=C["muted"])

# ---- API 服务层（y 112..127）----
rbox(16, 112, 216, 15, C["surface"], C["line"], lw=1.5)
gold_bar(17.2, 126.1, 213.6)
text(124, 122.8, "FastAPI 服务层 · api/ · REST /api/v1（第 8 章契约）",
     size=12, color=C["gold_bright"], weight="bold")
text(228, 122.8, "一期鉴权 X-FinRAG-User · pydantic 仅此层（3.2）",
     size=8.5, color=C["muted"], ha="right")
for i, name_ in enumerate(("qa /ask", "qa/sessions", "documents",
                           "audit", "eval", "health")):
    x_ = 20 + i * 35.2
    rbox(x_, 113.6, 32, 5.2, C["surface2"], C["chip_line"], lw=1, rounding=1.0)
    text(x_ + 16, 116.2, name_, size=9.5)

# ---- 用例层（y 94..108）----
for x_, t_, s_, core_ in (
    (16, "QAService", "M2 · 问答+文档回复（一期核心）", True),
    (60, "IngestService", "M1 · F-01~03 接入状态机", False),
    (104, "CorpusService", "M1/M3 · F-09 语料生命周期", False),
    (148, "SessionService", "M2 · F-07 会话与多轮", False),
    (192, "EvalService", "二期 · F-12 评测", False),
):
    card(x_, 95, 40, 11, t_, [s_], C["surface2"],
         C["gold_deep"] if core_ else C["line"], lw=2 if core_ else 1,
         ts=10.5, tc=C["gold_bright"] if core_ else C["text"], ss=8.3, gap=3.8)

# ---- 核心域（y 38..90）----
rbox(16, 38, 216, 52, C["surface"], C["line"], lw=1.5)
gold_bar(17.2, 89.1, 213.6)
text(124, 85.8,
     "核心域 core/ · 框架无关（禁止 import fastapi / streamlit / pydantic — 3.2 分层规则，测试固化）",
     size=12, color=C["gold_bright"], weight="bold")
rbox(19, 76.5, 210, 7.5, C["surface2"], C["gold_deep"], lw=1.5)
text(124, 81.4,
     "QAPipeline 问答主链路（5.2）：Authorizer 权限前置 → Retriever 混合检索 → Reranker 精排",
     size=10, color=C["text"], weight="bold")
text(124, 78.4,
     "→ Generator（拒答 F-08 + 引用 F-06）→ SessionStore / AuditLogger",
     size=10, color=C["body"])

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
    rbox(x_, 47, 48, 25.5, C["surface2"], C["chip_line"], lw=1)
    text(x_ + 24, 68.8, pkg, size=10.5, color=C["gold_bright"], weight="bold")
    text(x_ + 24, 65.2, tag, size=8, color=C["ice"])
    y_ = 61.4
    for ln in lines:
        text(x_ + 24, y_, ln, size=8.3, color=C["body"])
        y_ -= 3.7

rbox(19, 40, 210, 5, C["surface"], C["chip_line"], lw=1, ls=(0, (4, 3)), rounding=1.0)
text(124, 42.5,
     "protocols 契约层：Loader · Chunker · Indexer · Retriever · Reranker · Generator · "
     "ChatProvider · EmbeddingProvider · Authorizer · AuditLogger · SessionStore ｜ NF-08 可替换",
     size=8.5, color=C["muted"])

# ---- 适配层（y 20..34）----
for x_, t_, lines in (
    (16, "adapters/openai_compat ｜ M2",
     ("chat 流式（NF-01）· embedding 批量 · rerank 可关", "对接 OpenAI 兼容端点（内网网关）")),
    (90, "adapters/stores ｜ M1/M3",
     ("sqlite_store · WAL：元数据 / 会话 / 审计", "vector_numpy 向量（TQ-4 可换 Milvus/PG）")),
    (164, "adapters/parsers ｜ M1",
     ("pdf · docx · html · excel · csv · txt", "ofd → UnsupportedFormatError（显式不支持）")),
):
    card(x_, 20, 68, 14, t_, list(lines), C["surface"], C["line"],
         lw=1.2, ts=10, ss=8.3, gap=3.8)

# ---- 基础设施（y 4..16）----
for x_, t_, s_ in (
    (16, "SQLite（WAL）", "NF-02 · 并发超限换 PG"),
    (71, "numpy 向量索引", "万级~十万级切片"),
    (126, "内网 LLM 网关", "OpenAI 兼容 · 不出域 NF-05"),
    (181, "文件与数据目录", "data/ · 数据分级存储"),
):
    card(x_, 4, 51, 11, t_, [s_], C["surface2"], C["line"], lw=1, ts=10, ss=8, gap=4.2)

# 层间箭头（单向向下）
for y1_, y2_, label_ in ((130.6, 127.6, "HTTPS · REST /api/v1"),
                         (111.4, 108.6, "进程内调用"),
                         (94.4, 90.6, "core 接口"),
                         (37.4, 34.6, "Protocol 实现"),
                         (19.4, 15.6, "调用 / IO")):
    arrow((124, y1_), (124, y2_), C["gold_deep"], lw=2.6, label=label_)

text(232, 1.8, "FRS-RA-003 v0.2 · 2026-11-11 · 总体架构（第 2/3 章）",
     size=8.5, color=C["muted"], ha="right")

OUT1 = Path(__file__).resolve().parents[1] / "docs" / "架构图-企业级金融RAG-总体架构.png"
fig.savefig(OUT1, dpi=150, facecolor=C["night"])
plt.close(fig)
print(f"已生成：{OUT1}")

# ====================================================================
# 页 2：问答主链路时序（240×120）
# =====================================================================
fig, ax = init(240, 120)
glow(238, 118, 24, C["gold"], 0.04)
brand(21, 110, scale=0.85)

text(42, 111.5, "FinRAG-Saturn · 问答主链路时序图", size=19, weight="bold", ha="left")
text(42, 106,
     "一次 QAService.ask 的完整链路（FRS-RA-003 5.2）· 权限前置 → 混合检索 → 拒答与引用 → 留痕",
     size=10.5, color=C["muted"], ha="left")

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
    card(x_ - 13, 96, 26, 8, name_, [tag_], C["surface2"], C["line"],
         lw=1.2, ts=9.5, ss=7.5, gap=3.5, rounding=1.0)
    ax.plot([x_, x_], [14, 95.5], color=C["muted"], lw=1,
            ls=(0, (2, 3)), alpha=0.45, zorder=1)


def seq(x1, x2, y, label, kind="call"):
    style = {
        "call": (C["gold_deep"], 2.2, "-", C["body"], "normal", 8.3),
        "ret": (C["muted"], 1.4, (0, (5, 3)), C["muted"], "normal", 8.0),
        "final": (C["gold"], 2.8, "-", C["gold_bright"], "bold", 8.3),
        "audit": (C["ice"], 2.2, "-", C["ice"], "normal", 8.3),
    }[kind]
    color, lw, ls, lc, weight, size = style
    arrow((x1, y), (x2, y), color, lw=lw, ls=ls)
    text((x1 + x2) / 2, y + 1.4, label, size=size, color=lc, weight=weight)


seq(24, 53, 90, "1 ask（question, user, session_id）")
seq(53, 83, 84, "2 access_filter（user）")
seq(83, 53, 80, "AccessFilter（语料×分级 · 最小权限 R-03）", "ret")
seq(53, 112, 74, "3 retrieve（query, top_k, access）")
seq(112, 53, 70, "候选 hits（BM25+向量 · RRF 融合 · 权限前置过滤）", "ret")
seq(53, 142, 64, "4 rerank（可配置关闭 F-05）")
seq(142, 53, 60, "Top-K 精排结果", "ret")
seq(53, 171, 54, "5 generate（question, hits, history）")
seq(171, 53, 36, "Answer（refused 或 content + citations [n]）", "ret")

# Generator 内部说明（便笺）
rbox(147, 38, 52, 13, C["surface"], C["ice"], lw=1.3, rounding=1.0)
text(173, 47.8, "Generator 内部", size=9.5, color=C["gold_bright"], weight="bold")
text(173, 44.2, "拒答三条件（F-08）：空 / 低分 / 无依据", size=8, color=C["danger"])
text(173, 41.2, "引用对齐（F-06）：[n] 对应 Citation", size=8, color=C["body"])
text(173, 38.3, "流式输出（NF-01 首字≤3s）", size=8, color=C["body"])

seq(53, 201, 28, "6a append_message（citations · refused · latency）")
seq(53, 226, 23, "6b log（ANSWER ｜ REFUSAL — 拒答同样入审计）", "audit")
seq(53, 24, 17, "7 返回答案 + 免责声明（引用一键核验 NF-09）", "final")

text(232, 3, "FRS-RA-003 v0.2 · 2026-11-11 · 问答主链路（5.2）· M2 里程碑点亮",
     size=8.5, color=C["muted"], ha="right")

OUT2 = Path(__file__).resolve().parents[1] / "docs" / "架构图-企业级金融RAG-问答时序.png"
fig.savefig(OUT2, dpi=150, facecolor=C["night"])
plt.close(fig)
print(f"已生成：{OUT2}")
