# -*- coding: utf-8 -*-
"""生成《时序图-RAG问答链路》PNG（matplotlib 备用渲染）。

与 gen_qa_sequence_drawio.py 同一套设计坐标与令牌；.drawio 为图形主源，
本脚本产出的 PNG 为备用渲染（drawio 桌面版导出 PNG 后可替换同名产物）。

用法：
    .venv/Scripts/python.exe scripts/gen_qa_sequence.py
依赖：matplotlib（缺失时先执行：
    .venv/Scripts/python.exe -m pip install matplotlib）
输出：docs/时序图-RAG问答链路.png
"""
from pathlib import Path

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Circle, Ellipse, FancyBboxPatch, Polygon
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

W, H = 340, 200
fig, ax = plt.subplots(figsize=(W / 10, H / 10), dpi=150)
ax.set_xlim(0, W)
ax.set_ylim(0, H)
ax.axis("off")
fig.patch.set_facecolor(C["night"])
ax.set_facecolor(C["night"])


def rbox(x, y, w, h, fc, ec="none", lw=1.2, ls="-", rounding=1.2, z=2):
    ax.add_patch(FancyBboxPatch(
        (x, y), w, h,
        boxstyle=f"round,pad=0,rounding_size={rounding}",
        facecolor=fc, edgecolor=ec, linewidth=lw, linestyle=ls, zorder=z,
    ))


def text(x, y, s, size=10, color=None, weight="normal", ha="center", va="center",
         z=3, rotation=0, bg=False):
    kw = {}
    if bg:
        kw["bbox"] = dict(facecolor=C["night"], edgecolor="none", pad=0.6)
    ax.text(x, y, s, fontsize=size, color=color or C["text"],
            fontweight=weight, ha=ha, va=va, zorder=z, rotation=rotation, **kw)


def arrow(p1, p2, color, lw=2.4, ls="-", z=4):
    ax.annotate(
        "", xy=p2, xytext=p1,
        arrowprops=dict(
            arrowstyle="-|>", color=color, lw=lw, linestyle=ls,
            mutation_scale=20, shrinkA=0, shrinkB=0,
        ), zorder=z,
    )


def brand(cx, cy, scale=1.0):
    ax.add_patch(Circle((cx, cy), 3 * scale, facecolor=C["gold"], edgecolor="none", zorder=3))
    for w_, h_, a_ in ((15.5, 5.0, 0.55), (11.5, 3.8, 0.35)):
        ax.add_patch(Ellipse((cx, cy), w_ * scale, h_ * scale, angle=-16,
                             facecolor="none", edgecolor=C["gold"], alpha=a_,
                             lw=1.2, zorder=3))
    ax.plot([cx, cx], [cy - 5.5 * scale, cy + 5.5 * scale],
            color=C["gold_bright"], lw=1.0, alpha=0.35, zorder=2)


# ---------- 页头 ----------
ax.add_patch(Circle((H + 18, H + 6), 30, facecolor=C["gold"], alpha=0.04,
                    edgecolor="none", zorder=0))
brand(21, 190, scale=0.85)
text(42, 191.5, "FinRAG-Saturn · RAG 问答链路时序图", size=19, weight="bold", ha="left")
text(42, 186.2,
     "代码实现级：POST /api/v1/qa/ask → QAPipeline 编排 → 权限前置 → 混合检索 → 受控生成 → 会话 / 审计",
     size=10.5, color=C["muted"], ha="left")
text(332, 191.5, "对应 core/pipeline.py:QAPipeline.ask", size=8.5,
     color=C["muted"], ha="right")
text(332, 181.5, "金实线 = 调用 ｜ 灰虚线 = 返回 ｜ 冰蓝 = 审计留痕 ｜ 亮金 = 最终响应",
     size=8.5, color=C["muted"], ha="right")

# ---------- 生命线 ----------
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
    rbox(x_ - 14, 170, 28, 8.4, C["surface2"], C["line"], lw=1.2, rounding=1.0)
    text(x_, 176.6, name_, size=9.5, weight="bold")
    text(x_, 172.9, tag_, size=7.2, color=C["muted"])
    ax.plot([x_, x_], [18, 169.5], color=C["muted"], lw=1,
            ls=(0, (2, 3)), alpha=0.45, zorder=1)


def msg(x1, x2, y, label, kind="call"):
    color, lw, ls, label_color, weight, size = {
        "call": (C["gold_deep"], 2.2, "-", C["body"], "normal", 8.2),
        "ret": (C["muted"], 1.4, (0, (5, 3)), C["muted"], "normal", 7.8),
        "audit": (C["ice"], 2.2, "-", C["ice"], "normal", 8.2),
        "final": (C["gold"], 2.8, "-", C["gold_bright"], "bold", 8.2),
    }[kind]
    arrow((x1, y), (x2, y), color, lw=lw, ls=ls)
    text((x1 + x2) / 2, y + 1.35, label, size=size, color=label_color,
         weight=weight, bg=True, z=5)


def note(cx, y, s, side="right", w=64):
    h = 4.6
    if side == "right":
        x1 = cx + 2.6
        x2 = x1 + w
    else:
        x2 = cx - 2.6
        x1 = x2 - w
    ax.plot([cx, x2 if side == "right" else x1], [y, y],
            color=C["ice"], lw=1, ls=(0, (2, 2)), alpha=0.55, zorder=3)
    rbox(x1, y - h / 2, w, h, C["surface2"], C["ice"], lw=1, rounding=0.6, z=4)
    fold = 2.0
    ax.add_patch(Polygon(
        [(x2 - fold, y + h / 2), (x2, y + h / 2 - fold), (x2, y + h / 2)],
        closed=True, facecolor=C["night"], edgecolor=C["ice"], lw=1, zorder=5,
    ))
    text(x1 + 1.6, y, s, size=7.4, color=C["body"], ha="left", z=5)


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

# ---------- 底部不变量 ----------
chips = (
    (8, "权限前置（R-03）", "allowed_chunk_ids 打分前过滤；无授权 → 空 hits → 拒答"),
    (118, "审计成对留痕（F-11）", "QUERY 先行，ANSWER / REFUSAL 收尾；拒答同样入审计"),
    (228, "可信生成（F-06 / F-08）", "资料定界防注入；[n] → Citation 对齐；免责声明随响应"),
)
for x_, title_, body_ in chips:
    rbox(x_, 4.5, 104, 9, C["surface"], C["chip_line"], lw=1, rounding=1.0)
    text(x_ + 52, 10.2, title_, size=8.8, color=C["gold_bright"], weight="bold")
    text(x_ + 52, 7.0, body_, size=7.2, color=C["body"])

text(332, 1.8,
     "FRS-RA-003 5.2 · 2026-11-12 · 实现核对：core/pipeline.py · core/retrieval/hybrid.py · "
     "core/generation/answer.py",
     size=8.5, color=C["muted"], ha="right")

OUT = Path(__file__).resolve().parents[1] / "docs" / "时序图-RAG问答链路.png"
fig.savefig(OUT, dpi=150, facecolor=C["night"])
plt.close(fig)
print(f"已生成：{OUT}")
