# -*- coding: utf-8 -*-
"""生成《生产部署拓扑》drawio 源文件并导出 PNG（T0-7）。

drawio 为图形主源（app.diagrams.net / 桌面版可直接编辑），PNG 为导出产物：
优先调用本机 drawio 桌面 CLI（scale 1.5）；未安装时用 matplotlib 以同一套
布局数据渲染同名 PNG 作为导出兜底（布局一次定义、双后端重放）。

内容对应《生产可用整体实施方案》第 3 章目标拓扑与 3.1 网络矩阵：
- 公网（阶段 1 仍 SSH -R 隧道；T1+ Caddy 同源反代，迁云后直连）；
- 宿主 Windows：Streamlit 问答端 8501 / 管理端 8502（仅局域网）/
  FastAPI 8010 + arq worker / SQLite+BM25（T0 现状）/ Ollama（模型 D 盘）；
- WSL Podman（D 盘）：PG17 / Qdrant / Meili / Valkey / MinIO（既有）/
  Xinference（T2b 可选）/ 监控（T3）；
- 网络矩阵标注：宿主→容器 127.0.0.1 发布端口、容器→宿主走 WSL 网关、
  管理端仅局域网 host 级入口。
颜色语义：实线金 = T0 现状；虚线冰蓝 = T1/T2 目标；暗虚线 = T3 规划。

坐标约定：matplotlib 设计坐标（左下原点），S=10 缩放到 drawio 页面像素（Y 翻转）。

用法：
    .venv/Scripts/python.exe scripts/gen_production_topology_drawio.py
输出：docs/生产部署拓扑.drawio + docs/生产部署拓扑.png
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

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
PAGE_W, PAGE_H = 240.0, 165.0

ROOT = Path(__file__).resolve().parents[1]
OUT_DRAWIO = ROOT / "docs" / "生产部署拓扑.drawio"
OUT_PNG = ROOT / "docs" / "生产部署拓扑.png"

# ---------------------------------------------------------------------------
# 布局模型：一次定义，drawio / matplotlib 双后端重放
# ---------------------------------------------------------------------------


def box(x, y, w, h, *, title, sub=(), fill, stroke, sw=1.2, dashed=False,
        title_color=None, tag="", align="center", title_size=10.5, sub_size=8,
        sub_color="body", z=2):
    return {
        "type": "box", "x": x, "y": y, "w": w, "h": h,
        "title": title, "sub": list(sub), "tag": tag,
        "fill": fill, "stroke": stroke, "sw": sw, "dashed": dashed,
        "title_color": title_color or C["text"],
        "align": align, "title_size": title_size, "sub_size": sub_size,
        "sub_color": sub_color, "z": z,
    }


def edge(p1, p2, *, color, lw=2.2, dashed=False, label="", label_at=None,
         label_size=8, label_color=None, label_ha="left", points=()):
    return {
        "type": "edge", "p1": p1, "p2": p2, "color": color, "lw": lw,
        "dashed": dashed, "label": label,
        "label_at": label_at, "label_size": label_size,
        "label_color": label_color, "label_ha": label_ha,
        "points": list(points),
    }


def label(x, y, text, *, size=8.5, color=None, weight=False, ha="center",
          anchor="center"):
    return {
        "type": "label", "x": x, "y": y, "text": text, "size": size,
        "color": color or C["muted"], "weight": weight, "ha": ha,
        "anchor": anchor,
    }


def brand(cx, cy, scale=1.0):
    return {"type": "brand", "cx": cx, "cy": cy, "scale": scale}


GOLD_SOLID = dict(color=C["gold_deep"], dashed=False)
ICE_DASH = dict(color=C["ice"], dashed=True)
MUTED_DASH = dict(color=C["muted"], dashed=True)


def build_layout() -> list[dict]:
    """第 3 章拓扑 + 3.1 网络矩阵（设计坐标，左下原点）。"""
    prims: list[dict] = []

    prims.append(brand(21, 153))
    prims.append(label(44, 154.5, "FinRAG-Saturn · 生产部署拓扑", size=21,
                       color=C["text"], weight=True, ha="left", anchor="left"))
    prims.append(label(
        44, 148.8,
        "方案第 3 章目标拓扑与 3.1 网络矩阵 ｜ 实线金 = T0 现状 · 虚线冰蓝 = T1/T2 目标 · 暗虚线 = T3 规划",
        size=10.5, color=C["muted"], ha="left", anchor="left"))
    prims.append(label(
        232, 154.5, "生产可用实施方案 v1.0 · 2026-11-18",
        size=8.5, color=C["muted"], ha="right", anchor="right"))

    # ---- 入口层（公网 / 局域网）----
    prims.append(box(
        44, 130, 56, 14, title="公网访客",
        sub=("finrag.ai-bong.cn（腾讯云 nginx 反代）",),
        fill=C["surface"], stroke=C["gold_deep"], sw=1.5,
        title_color=C["gold_bright"]))
    prims.append(box(
        146, 130, 64, 14, title="局域网用户",
        sub=("192.168.x / VPN · 与公网共用访问令牌门",),
        fill=C["surface"], stroke=C["gold_deep"], sw=1.5,
        title_color=C["gold_bright"]))

    # ---- 宿主 Windows 大箱 ----
    prims.append(box(14, 68, 212, 58, title="", sub=(),
                     fill=C["surface"], stroke=C["line"], sw=1.5))
    prims.append(box(15.2, 124.1, 209.6, 0.9, title="", sub=(),
                     fill=C["gold"], stroke="none", sw=0))
    prims.append(label(16, 120.5, "宿主 Windows 10（演示机）· 应用与推理 · D 盘",
                       size=11.5, color=C["gold_bright"], weight=True,
                       ha="left", anchor="left"))

    prims.append(box(
        18, 100, 28, 14, title="Caddy",
        sub=("T1/T2 反代", "绑 80/443 · ACME", "安全头到浏览器"),
        fill=C["surface2"], stroke=C["ice"], sw=1.2, dashed=True,
        title_color=C["ice"], sub_size=7.5))
    prims.append(box(
        52, 100, 40, 14, title="问答端 Streamlit",
        sub=("Windows :8501 · 0.0.0.0", "T0 现状 · SSE 流式"),
        fill=C["surface2"], stroke=C["gold_deep"], sw=1.8,
        title_color=C["gold_bright"]))
    prims.append(box(
        98, 100, 40, 14, title="管理端 Streamlit",
        sub=("Windows :8502", "仅局域网 · host 级入口"),
        fill=C["surface2"], stroke=C["gold_deep"], sw=1.8,
        title_color=C["gold_bright"]))
    prims.append(box(
        144, 100, 42, 14, title="FastAPI :8010",
        sub=("uvicorn + arq worker", "T0 现状 · to_thread 接入"),
        fill=C["surface2"], stroke=C["gold_deep"], sw=1.8,
        title_color=C["gold_bright"]))
    prims.append(box(
        190, 100, 32, 14, title="Ollama（宿主）",
        sub=("127.0.0.1:11434", "模型落 D 盘"),
        fill=C["surface2"], stroke=C["gold_deep"], sw=1.8,
        title_color=C["gold_bright"]))

    prims.append(box(
        52, 74, 40, 20, title="访问令牌门",
        sub=("FINRAG_ACCESS_TOKEN", "qa_app 校验", "（T0-3 后叠加登录授权）"),
        fill=C["surface"], stroke=C["gold_deep"], sw=1, dashed=True,
        title_color=C["text"], sub_size=7.5))
    prims.append(box(
        96, 74, 42, 20, title="SQLite + 自研 BM25",
        sub=("T0 现状唯一实现", "data/finrag.db", "断电降级双实现保留"),
        fill=C["surface2"], stroke=C["gold_deep"], sw=1.2,
        title_color=C["gold_bright"], sub_size=7.5))
    prims.append(box(
        144, 74, 42, 20, title="（T1 秘密与备份通道）",
        sub=("secrets 模板 · age 加密备份", "审批 + 恢复演练（T1-4/5）"),
        fill=C["surface"], stroke=C["chip_line"], sw=1, dashed=True,
        title_color=C["muted"], sub_size=7.5))
    prims.append(box(
        190, 74, 32, 20, title="容器 → 宿主",
        sub=("WSL 网关地址", "非 127.0.0.1", "（3.1 矩阵）"),
        fill=C["surface"], stroke=C["muted"], sw=1, dashed=True,
        title_color=C["muted"], sub_size=7.5))

    # ---- WSL Podman 大箱（D 盘）----
    prims.append(box(14, 12, 212, 48, title="", sub=(),
                     fill=C["surface"], stroke=C["line"], sw=1.5))
    prims.append(box(15.2, 59.1, 209.6, 0.9, title="", sub=(),
                     fill=C["gold"], stroke="none", sw=0))
    prims.append(label(
        16, 55.5, "WSL2 Podman（Ubuntu-22.04 · D 盘 ext4.vhdx）· 中间件底座（T1 上栈）",
        size=11.5, color=C["gold_bright"], weight=True, ha="left", anchor="left"))

    prims.append(box(
        18, 30, 40, 20, title="PostgreSQL 17",
        sub=("唯一事实源", "用户/授权/审计/文档/chunks", "连接池 + Alembic"),
        fill=C["surface2"], stroke=C["ice"], sw=1.2, dashed=True,
        title_color=C["ice"], sub_size=7.5))
    prims.append(box(
        62, 30, 40, 20, title="Qdrant",
        sub=("向量 · payload 过滤", "corpus/level/anchor 契约", "1024 维（T0-1）"),
        fill=C["surface2"], stroke=C["ice"], sw=1.2, dashed=True,
        title_color=C["ice"], sub_size=7.5))
    prims.append(box(
        106, 30, 40, 20, title="MeiliSearch",
        sub=("全文 · charabia 中文", "index_text + chunk_id", "自研 BM25 退回开关"),
        fill=C["surface2"], stroke=C["ice"], sw=1.2, dashed=True,
        title_color=C["ice"], sub_size=7.5))
    prims.append(box(
        150, 30, 40, 20, title="Valkey 8",
        sub=("任务触发与重试", "状态以 PG documents 为真源", "arq max_jobs=1"),
        fill=C["surface2"], stroke=C["ice"], sw=1.2, dashed=True,
        title_color=C["ice"], sub_size=7.5))
    prims.append(box(
        194, 30, 28, 20, title="MinIO",
        sub=("既有 · :9000", "文件桶 finrag", "Podman Quadlet 自启"),
        fill=C["surface2"], stroke=C["gold_deep"], sw=1.5,
        title_color=C["gold_bright"], sub_size=7.5))

    prims.append(box(
        18, 14, 40, 14, title="Xinference",
        sub=("T2b 可选 · rerank/推理", "FINRAG_RERANK_BASE_URL"),
        fill=C["surface"], stroke=C["ice"], sw=1, dashed=True,
        title_color=C["ice"], sub_size=7.5))
    prims.append(box(
        62, 14, 84, 14, title="Prometheus + Grafana + Loki",
        sub=("T3 观测栈 · feature/observability 合入", "JSON 日志 / 指标 / 大盘"),
        fill=C["surface"], stroke=C["muted"], sw=1, dashed=True,
        title_color=C["muted"], sub_size=7.5))
    prims.append(box(
        150, 14, 72, 14, title="容器约定",
        sub=("固定镜像 tag · healthcheck 全配 · 卷挂 D 盘 · Quadlet 随 WSL systemd 自启"),
        fill=C["surface"], stroke=C["chip_line"], sw=1,
        title_color=C["text"], sub_size=7.5))

    # ---- 边（3.1 网络矩阵）----
    prims.append(edge((72, 130), (72, 114), **GOLD_SOLID, lw=2.6,
                      label="SSH -R 127.0.0.1:8501（T0 现状）",
                      label_at=(74, 122), label_color=C["gold_bright"]))
    prims.append(edge((52, 130), (32, 114), **ICE_DASH,
                      label="T1+：Caddy 同源反代 → 迁云后直连",
                      label_at=(34, 125), label_color=C["ice"]))
    prims.append(edge((46, 107), (52, 107), **ICE_DASH))
    prims.append(edge(
        (32, 100), (150, 96.5), **ICE_DASH,
        points=((32, 96.5),),
        label="Caddy → API host 级路由（安全头同源直达浏览器）",
        label_at=(52, 95), label_size=7.5, label_color=C["ice"]))
    prims.append(edge((160, 130), (128, 114), **GOLD_SOLID, lw=2.2,
                      label="仅局域网/VPN · 不入公网（阶段 1）",
                      label_at=(132, 125), label_color=C["gold_bright"]))
    prims.append(edge((92, 107), (144, 107), **GOLD_SOLID, lw=2.2,
                      label="127.0.0.1:8010（宿主回环）",
                      label_at=(94, 109.3), label_size=7.5,
                      label_color=C["body"]))
    prims.append(edge((186, 107), (190, 107), **GOLD_SOLID, lw=2.2))
    prims.append(label(185.5, 109.3, "127.0.0.1:11434", size=7.5,
                       color=C["body"], ha="right", anchor="right"))
    prims.append(edge((144, 100), (138, 94), **GOLD_SOLID, lw=2.2,
                      label="T0 现状：SQLite + BM25",
                      label_at=(140, 98.5), label_size=7.5,
                      label_color=C["body"], label_ha="right"))
    prims.append(edge((52, 100), (52, 94), **GOLD_SOLID, lw=1.6))

    # 宿主 → 容器（127.0.0.1 发布端口）
    prims.append(edge((165, 100), (165, 60), **ICE_DASH, lw=3.0,
                      label="宿主 → 容器：127.0.0.1:发布端口（localhostForwarding · MinIO 先例）",
                      label_at=(167, 79), label_size=8, label_color=C["ice"]))
    # 容器 → 宿主（WSL 网关，反向）
    prims.append(edge((200, 60), (200, 74), **MUTED_DASH, lw=1.8,
                      label="反连宿主走网关",
                      label_at=(202, 66), label_size=7.5, label_color=C["muted"]))

    # ---- 图例与页脚 ----
    prims.append(label(16, 6.5, "图例：", size=9, color=C["text"], weight=True,
                       ha="left", anchor="left"))
    prims.append(edge((22, 6.5), (30, 6.5), **GOLD_SOLID, lw=2.4))
    prims.append(label(31, 6.5, "T0 现状已运行", size=8.5, color=C["body"],
                       ha="left", anchor="left"))
    prims.append(edge((48, 6.5), (56, 6.5), **ICE_DASH, lw=2.4))
    prims.append(label(57, 6.5, "T1/T2 目标（Caddy/PG/Qdrant/Meili/Valkey/Xinference）",
                       size=8.5, color=C["body"], ha="left", anchor="left"))
    prims.append(edge((104, 6.5), (112, 6.5), **MUTED_DASH, lw=2.4))
    prims.append(label(113, 6.5, "T3 规划（观测栈）", size=8.5, color=C["body"],
                       ha="left", anchor="left"))
    prims.append(label(
        232, 2.5,
        "无人值守可用性为演示级（WSL 自启依赖 Windows 登录）；宿主→容器/容器→宿主路径为 3.1 冒烟第一项",
        size=8, color=C["muted"], ha="right", anchor="right"))
    return prims


# ---------------------------------------------------------------------------
# drawio 后端（主源）
# ---------------------------------------------------------------------------


def _drawio_esc(value: str) -> str:
    from xml.sax.saxutils import escape

    return escape(value, {'"': "&quot;"})


def _sub_html(color: str, size: int, text: str) -> str:
    return f'<font style="font-size:{size}px" color="{color}">{text}</font>'


def render_drawio(prims: list[dict]) -> str:
    parts: list[str] = []
    counter = 0

    def next_id() -> str:
        nonlocal counter
        counter += 1
        return f"n{counter}"

    def X(u: float) -> int:
        return round(u * S)

    def Y(u: float) -> int:
        return round((PAGE_H - u) * S)

    font = "fontFamily=Microsoft YaHei;"

    def vertex(x, y, w, h, style, value=""):
        geo = (f'<mxGeometry x="{x}" y="{y}" width="{w}" height="{h}" '
               'as="geometry"/>')
        parts.append(
            f'<mxCell id="{next_id()}" value="{_drawio_esc(value)}" '
            f'style="{style}" vertex="1" parent="1">{geo}</mxCell>'
        )

    def edge_cell(p1, p2, style, value="", points=()):
        pts = ""
        if points:
            inner = "".join(
                f'<mxPoint x="{X(px)}" y="{Y(py)}"/>' for px, py in points
            )
            pts = f'<Array as="points">{inner}</Array>'
        geo = (
            '<mxGeometry relative="1" as="geometry">'
            f'<mxPoint x="{X(p1[0])}" y="{Y(p1[1])}" as="sourcePoint"/>'
            f'<mxPoint x="{X(p2[0])}" y="{Y(p2[1])}" as="targetPoint"/>'
            f"{pts}</mxGeometry>"
        )
        parts.append(
            f'<mxCell id="{next_id()}" value="{_drawio_esc(value)}" '
            f'style="{style}" edge="1" parent="1">{geo}</mxCell>'
        )

    # 背景（整页夜空底色；Y(0) 即 round(PAGE_H * S)）
    bg_style = (f"rounded=0;whiteSpace=wrap;html=1;{font}"
                f"fillColor={C['night']};strokeColor=none;")
    vertex(0, 0, X(PAGE_W), Y(0), bg_style)
    glow_id = next_id()
    parts.append(
        f'<mxCell id="{glow_id}" value="" style="ellipse;fillColor={C["gold"]};'
        'strokeColor=none;fillOpacity=4;" vertex="1" parent="1">'
        f'<mxGeometry x="{X(PAGE_W - 38)}" y="0" width="360" height="360" '
        'as="geometry"/></mxCell>'
    )

    for prim in prims:
        kind = prim["type"]
        if kind == "box":
            dashed = "dashed=1;dashSize=6;" if prim["dashed"] else ""
            lines = []
            if prim["title"]:
                lines.append(
                    f'<b><font color="{prim["title_color"]}">{prim["title"]}'
                    "</font></b>"
                )
            if prim["tag"]:
                lines.append(_sub_html(C["ice"], round(prim["sub_size"] * FS), prim["tag"]))
            for text in prim["sub"]:
                color = C["body"] if prim["sub_color"] == "body" else C["muted"]
                lines.append(_sub_html(color, round(prim["sub_size"] * FS), text))
            style = (
                f"rounded=1;absoluteArcSize=1;arcSize=12;whiteSpace=wrap;html=1;{font}"
                f"fillColor={prim['fill']};strokeColor={prim['stroke']};"
                f"strokeWidth={prim['sw']};{dashed}"
                f"fontSize={round(prim['title_size'] * FS)};"
                f"align={prim['align']};verticalAlign=middle;"
            )
            x, y = X(prim["x"]), Y(prim["y"] + prim["h"])
            vertex(x, y, round(prim["w"] * S), round(prim["h"] * S), style,
                   "<br/>".join(lines))
        elif kind == "edge":
            dashed = "dashed=1;dashSize=5;" if prim["dashed"] else ""
            style = (
                f"endArrow=blockThin;endFill=1;strokeColor={prim['color']};"
                f"strokeWidth={prim['lw']};{dashed}{font}"
                f"fontSize={round(prim['label_size'] * FS)};"
                f"fontColor={prim['label_color'] or C['body']};"
            )
            edge_cell(prim["p1"], prim["p2"], style, "", prim["points"])
            if prim["label"]:
                la = prim["label_at"] or (
                    (prim["p1"][0] + prim["p2"][0]) / 2,
                    (prim["p1"][1] + prim["p2"][1]) / 2,
                )
                anchor = "left" if prim["label_ha"] == "left" else "right"
                width = round(0.9 * prim["label_size"] * FS * len(prim["label"]))
                lx = X(la[0]) if anchor == "left" else X(la[0]) - width
                text_style = (
                    f"text;html=1;{font}fontSize={round(prim['label_size'] * FS)};"
                    f"fontColor={prim['label_color'] or C['body']};"
                    f"align={prim['label_ha']};verticalAlign=middle;"
                )
                vertex(lx, Y(la[1]) - round(prim["label_size"] * FS),
                       width, round(2 * prim["label_size"] * FS), text_style,
                       prim["label"])
        elif kind == "label":
            w = round(0.95 * prim["size"] * FS * len(prim["text"]))
            if prim["anchor"] == "left":
                lx, ly = X(prim["x"]), Y(prim["y"]) - round(prim["size"] * FS)
            elif prim["anchor"] == "right":
                lx, ly = (X(prim["x"]) - w, Y(prim["y"]) - round(prim["size"] * FS))
            else:
                lx, ly = (X(prim["x"]) - w // 2, Y(prim["y"]) - round(prim["size"] * FS))
            weight = "fontStyle=1;" if prim["weight"] else ""
            text_style = (
                f"text;html=1;{font}fontSize={round(prim['size'] * FS)};"
                f"fontColor={prim['color']};align={prim['ha']};"
                f"verticalAlign=middle;{weight}"
            )
            vertex(lx, ly, w, round(2 * prim["size"] * FS), text_style,
                   prim["text"])
        elif kind == "brand":
            cx, cy, scale = prim["cx"], prim["cy"], prim["scale"]
            edge_cell((X(cx), Y(cy + 5.5 * scale)), (X(cx), Y(cy - 5.5 * scale)),
                      f"endArrow=none;strokeColor={C['gold_bright']};"
                      "strokeWidth=1;strokeOpacity=35;")
            for w_, h_, opacity in ((15.5, 5.0, 55), (11.5, 3.8, 35)):
                x, y = X(cx - w_ * scale / 2), Y(cy + h_ * scale / 2)
                ring = (
                    "ellipse;rotation=-16;fillColor=none;"
                    f"strokeColor={C['gold']};strokeWidth=1.5;"
                    f"strokeOpacity={opacity};"
                )
                parts.append(
                    f'<mxCell id="{next_id()}" value="" '
                    f'style="{ring}" vertex="1" parent="1">'
                    f'<mxGeometry x="{x}" y="{y}" width="{round(w_ * scale * S)}" '
                    f'height="{round(h_ * scale * S)}" as="geometry"/></mxCell>'
                )
            px, py = X(cx - 3 * scale), Y(cy + 3 * scale)
            parts.append(
                f'<mxCell id="{next_id()}" value="" '
                f'style="ellipse;fillColor={C["gold"]};strokeColor=none;" '
                'vertex="1" parent="1">'
                f'<mxGeometry x="{px}" y="{py}" width="{round(6 * scale * S)}" '
                f'height="{round(6 * scale * S)}" as="geometry"/></mxCell>'
            )

    attrs = (
        'dx="1420" dy="800" grid="0" gridSize="10" guides="1" tooltips="1" '
        'connect="1" arrows="1" fold="1" page="1" pageScale="1" '
        f'pageWidth="{round(PAGE_W * S)}" pageHeight="{round(PAGE_H * S)}" '
        f'math="0" shadow="0" background="{C["night"]}"'
    )
    return (
        '<mxfile host="app.diagrams.net" type="device">'
        f'<diagram id="finrag-topology-001" name="生产部署拓扑">'
        f'<mxGraphModel {attrs}>'
        '<root><mxCell id="0"/><mxCell id="1" parent="0"/>'
        + "".join(parts) +
        "</root></mxGraphModel></diagram></mxfile>"
    )


# ---------------------------------------------------------------------------
# PNG 导出：优先 drawio CLI；matplotlib 兜底（同一布局数据重放）
# ---------------------------------------------------------------------------

_DRAWIO_CANDIDATES = (
    r"C:\Program Files\draw.io\draw.io.exe",
    r"C:\Program Files (x86)\draw.io\draw.io.exe",
)

SCALE = 1.5


def find_drawio_cli() -> str | None:
    env = os.environ.get("DRAWIO_EXE")
    if env and Path(env).is_file():
        return env
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidate = Path(local) / "Programs" / "draw.io" / "draw.io.exe"
        if candidate.is_file():
            return str(candidate)
    for path in _DRAWIO_CANDIDATES:
        if Path(path).is_file():
            return path
    return shutil.which("drawio") or shutil.which("draw.io")


def export_png_with_cli(cli: str) -> bool:
    cmd = [cli, "-x", "-f", "png", "-s", str(SCALE),
           "-o", str(OUT_PNG), str(OUT_DRAWIO)]
    try:
        result = subprocess.run(cmd, capture_output=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and OUT_PNG.is_file()


def export_png_with_matplotlib(prims: list[dict]) -> None:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.patches import Circle, Ellipse, FancyBboxPatch
    except ImportError:
        raise SystemExit(
            "缺少 matplotlib，PNG 兜底导出不可用；请安装 drawio 桌面版或："
            ".venv/Scripts/python.exe -m pip install matplotlib"
        )

    plt.rcParams["font.sans-serif"] = [
        "Microsoft YaHei", "PingFang SC", "Noto Sans SC", "SimHei", "sans-serif",
    ]
    plt.rcParams["axes.unicode_minus"] = False

    dpi = 150 * SCALE
    fig, ax = plt.subplots(figsize=(PAGE_W / 10, PAGE_H / 10), dpi=dpi)
    ax.set_xlim(0, PAGE_W)
    ax.set_ylim(0, PAGE_H)
    ax.axis("off")
    fig.patch.set_facecolor(C["night"])
    ax.set_facecolor(C["night"])

    def rbox(x, y, w, h, fc, ec="none", lw=1.2, ls="-", rounding=1.2, z=2):
        ax.add_patch(FancyBboxPatch(
            (x, y), w, h,
            boxstyle=f"round,pad=0,rounding_size={rounding}",
            facecolor=fc, edgecolor=ec, linewidth=lw, linestyle=ls, zorder=z,
        ))

    def text(x, y, s, size=10, color=None, weight="normal", ha="center",
             z=3):
        ax.text(x, y, s, fontsize=size, color=color or C["text"],
                fontweight=weight, ha=ha, va="center", zorder=z)

    ls_dash = (0, (5, 3))

    # 背景 + 右上角金色微光
    rbox(0, 0, PAGE_W, PAGE_H, C["night"], rounding=0, z=0)
    ax.add_patch(Circle((PAGE_W - 32, PAGE_H - 4), 16,
                        facecolor=C["gold"], alpha=0.04, zorder=1))

    for prim in prims:
        kind = prim["type"]
        if kind == "box":
            ls = ls_dash if prim["dashed"] else "-"
            rbox(prim["x"], prim["y"], prim["w"], prim["h"], prim["fill"],
                 ec=prim["stroke"] if prim["stroke"] != "none" else "none",
                 lw=prim["sw"], ls=ls, z=prim["z"])
            if not prim["title"] and not prim["sub"]:
                continue
            lines = [(prim["title"], prim["title_size"], prim["title_color"],
                      "bold")] if prim["title"] else []
            body_color = C["body"] if prim["sub_color"] == "body" else C["muted"]
            lines += [(t, prim["sub_size"], body_color, "normal")
                      for t in prim["sub"]]
            total = sum(size * 1.55 for _, size, _, _ in lines)
            cy = prim["y"] + prim["h"] / 2 + total / 2
            for line_text, size, color, weight in lines:
                cy -= size * 1.55
                ha = "center"
                x = prim["x"] + prim["w"] / 2
                if prim["align"] == "left":
                    ha, x = "left", prim["x"] + 1.5
                text(x, cy + size * 0.55, line_text, size=size, color=color,
                     weight=weight, ha=ha)
        elif kind == "edge":
            pts = [prim["p1"], *prim["points"], prim["p2"]]
            ls = ls_dash if prim["dashed"] else "-"
            for a, b in zip(pts, pts[1:]):
                ax.plot([a[0], b[0]], [a[1], b[1]], color=prim["color"],
                        lw=prim["lw"] * 0.55, linestyle=ls, zorder=4,
                        solid_capstyle="butt")
            head_from = pts[-2]
            ax.annotate(
                "", xy=pts[-1], xytext=head_from,
                arrowprops=dict(arrowstyle="-|>", color=prim["color"],
                                lw=prim["lw"] * 0.55, linestyle=ls,
                                mutation_scale=16, shrinkA=0, shrinkB=0),
                zorder=5,
            )
            if prim["label"]:
                la = prim["label_at"] or (
                    (pts[0][0] + pts[-1][0]) / 2,
                    (pts[0][1] + pts[-1][1]) / 2,
                )
                text(la[0], la[1], prim["label"], size=prim["label_size"],
                     color=prim["label_color"] or C["body"],
                     ha=prim["label_ha"], z=6)
        elif kind == "label":
            weight = "bold" if prim["weight"] else "normal"
            text(prim["x"], prim["y"], prim["text"], size=prim["size"],
                 color=prim["color"], weight=weight, ha=prim["ha"], z=3)
        elif kind == "brand":
            cx, cy, scale = prim["cx"], prim["cy"], prim["scale"]
            ax.add_patch(Circle((cx, cy), 3 * scale, facecolor=C["gold"],
                                edgecolor="none", zorder=3))
            for w_, h_, a_ in ((15.5, 5.0, 0.55), (11.5, 3.8, 0.35)):
                ax.add_patch(Ellipse((cx, cy), w_ * scale, h_ * scale, angle=-16,
                                     facecolor="none", edgecolor=C["gold"],
                                     alpha=a_, lw=1.2, zorder=3))
            ax.plot([cx, cx], [cy - 5.5 * scale, cy + 5.5 * scale],
                    color=C["gold_bright"], lw=1.0, alpha=0.35, zorder=2)

    fig.savefig(OUT_PNG, dpi=dpi, facecolor=C["night"])
    plt.close(fig)


# ---------------------------------------------------------------------------


def main() -> None:
    prims = build_layout()
    OUT_DRAWIO.parent.mkdir(parents=True, exist_ok=True)

    xml = render_drawio(prims)
    from xml.dom import minidom

    minidom.parseString(xml)  # XML 良构校验
    OUT_DRAWIO.write_text(xml, encoding="utf-8")
    print(f"已生成：{OUT_DRAWIO}（{len(prims)} 个布局元素）")

    cli = find_drawio_cli()
    if cli and export_png_with_cli(cli):
        print(f"已导出 PNG（drawio CLI {cli} · scale {SCALE}）：{OUT_PNG}")
    else:
        export_png_with_matplotlib(prims)
        note = "（drawio CLI 未检测到，使用 matplotlib 兜底渲染）" if not cli \
            else "（drawio CLI 导出失败，使用 matplotlib 兜底渲染）"
        print(f"已导出 PNG{note}：{OUT_PNG}")


if __name__ == "__main__":
    main()
