# -*- coding: utf-8 -*-
"""生成《生产部署拓扑》drawio 源文件并导出 PNG。

drawio 为图形主源（app.diagrams.net / 桌面版可直接编辑），PNG 为导出产物：
优先调用本机 drawio 桌面 CLI（scale 1.5）；未安装时用 matplotlib 以同一套
布局数据渲染同名 PNG 作为导出兜底（布局一次定义、双后端重放）。

内容对应 2026-11-23 全容器化改造后的生产拓扑：
- 公网：https://finrag.ai-bong.cn（腾讯云 nginx TLS 终结）→ 反向 SSH 隧道
  → finrag-tunnel → finrag-caddy:8088 → finrag-qa / finrag-api；
- 局域网：Windows portproxy :8089 → finrag-caddy:8089 → finrag-admin；
- Windows 宿主：只保留原生 Ollama（127.0.0.1:11434）、portproxy/防火墙、
  最高权限登录任务（WSL 保活 + 刷新 portproxy + 启动 17 个 unit）；
- WSL2 Ubuntu-22.04 rootful Podman 4.6.2 + systemd Quadlet：17 个容器、
  2 个网络（finrag-net / finrag-monitor）；
- 运行时配置/密钥/数据/日志/语料集中在仓库同级 finrag-saturn-local（不入 git）。
颜色语义：实线金 = 用户/公网流量与隧道；虚线冰蓝 = 容器间调用（finrag-net
DNS）；暗虚线 = 宿主 ↔ 容器桥接与管理。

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
    """全容器化生产拓扑（设计坐标，左下原点）。"""
    prims: list[dict] = []

    prims.append(brand(21, 153))
    prims.append(label(44, 154.5, "FinRAG-Saturn · 全容器化生产部署拓扑", size=21,
                       color=C["text"], weight=True, ha="left", anchor="left"))
    prims.append(label(
        44, 148.8,
        "腾讯云 nginx TLS 终结 → 反向 SSH 隧道 → finrag-caddy ｜ WSL rootful Podman + systemd Quadlet 编排 17 个容器 ｜ Windows 仅保留原生 Ollama 与网络启动项",
        size=10.5, color=C["muted"], ha="left", anchor="left"))
    prims.append(label(
        232, 154.5, "v0.2.0 · 2026-11-23",
        size=8.5, color=C["muted"], ha="right", anchor="right"))

    # ---- 入口层（公网 / 局域网）----
    prims.append(box(
        14, 132, 76, 14, title="公网访客",
        sub=("https://finrag.ai-bong.cn · 腾讯云 nginx（TLS 终结）",
             "proxy_pass → 服务器 127.0.0.1:8501 → 反向 SSH"),
        fill=C["surface"], stroke=C["gold_deep"], sw=1.5,
        title_color=C["gold_bright"], sub_size=7.2))
    prims.append(box(
        150, 132, 76, 14, title="局域网用户",
        sub=("http://<LAN-IP>:8089 · 仅家庭 LAN",
             "浏览器 → Windows portproxy → WSL:8089"),
        fill=C["surface"], stroke=C["gold_deep"], sw=1.5,
        title_color=C["gold_bright"], sub_size=7.2))

    # ---- 宿主 Windows 大箱（只保留运行底座）----
    prims.append(box(14, 86, 212, 42, title="", sub=(),
                     fill=C["surface"], stroke=C["line"], sw=1.5))
    prims.append(box(15.2, 127.1, 209.6, 0.9, title="", sub=(),
                     fill=C["gold"], stroke="none", sw=0))
    prims.append(label(
        16, 122.3,
        "Windows 10 宿主 · 仅保留运行底座（无 Python / Streamlit / Caddy / ssh）",
        size=11.5, color=C["gold_bright"], weight=True,
        ha="left", anchor="left"))

    prims.append(box(
        18, 102, 44, 14, title="finrag-saturn-local",
        sub=("config/ secrets/ data/ logs/", "corpus/ backups/ reports/ · 不入 git"),
        fill=C["surface2"], stroke=C["chip_line"], sw=1.2,
        title_color=C["text"], title_size=9.5, sub_size=7.2))
    prims.append(box(
        66, 102, 46, 14, title="登录自启任务",
        sub=("FinRAG-Saturn-Local · 最高权限", "WSL 保活 · 启动 17 个 unit"),
        fill=C["surface2"], stroke=C["gold_deep"], sw=1.4,
        title_color=C["gold_bright"], title_size=9.5, sub_size=7.2))
    prims.append(box(
        116, 102, 50, 14, title="portproxy / 防火墙",
        sub=(":8089 → WSL:8089", "WSL-IP:11434 → 127.0.0.1:11434"),
        fill=C["surface2"], stroke=C["gold_deep"], sw=1.4,
        title_color=C["gold_bright"], title_size=9.5, sub_size=7.2))
    prims.append(box(
        170, 102, 52, 14, title="Ollama（Windows 原生）",
        sub=("127.0.0.1:11434 · 模型 D 盘", "生产模型 qwen2.5-8k"),
        fill=C["surface2"], stroke=C["gold_deep"], sw=1.6,
        title_color=C["gold_bright"], title_size=9.5, sub_size=7.2))

    prims.append(label(
        18, 89,
        "宿主只保留三件：Ollama · portproxy/防火墙 · 最高权限登录任务；"
        "Python / Streamlit / Caddy / ssh 已全部迁入容器",
        size=8, color=C["muted"], ha="left", anchor="left"))

    # ---- WSL Podman 大箱（D 盘）----
    prims.append(box(14, 8, 212, 74, title="", sub=(),
                     fill=C["surface"], stroke=C["line"], sw=1.5))
    prims.append(box(15.2, 81.1, 209.6, 0.9, title="", sub=(),
                     fill=C["gold"], stroke="none", sw=0))
    prims.append(label(
        16, 77.0,
        "WSL2 Ubuntu-22.04 · rootful Podman 4.6.2 + systemd Quadlet（D 盘 ext4.vhdx）"
        " · 17 容器 / 2 网络（finrag-net · finrag-monitor）",
        size=11.5, color=C["gold_bright"], weight=True, ha="left", anchor="left"))

    # 上行：边缘与宿主桥接
    prims.append(box(
        18, 62, 52, 12, title="finrag-tunnel",
        sub=("反向 SSH · 指数退避重连", "出站 -R → 腾讯云 127.0.0.1:8501"),
        fill=C["surface2"], stroke=C["gold_deep"], sw=1.4,
        title_color=C["gold_bright"], title_size=9.5, sub_size=7))
    prims.append(box(
        74, 62, 90, 12, title="finrag-caddy",
        sub=(":8088 公网隧道回程 · :8089 局域网入口",
             "/api → finrag-api:8010 ｜ 其余 → qa / admin"),
        fill=C["surface2"], stroke=C["gold_deep"], sw=1.4,
        title_color=C["gold_bright"], title_size=9.5, sub_size=7))
    prims.append(box(
        170, 62, 52, 12, title="finrag-ollama-bridge",
        sub=("host 网络 · socat :11434", "→ Windows 网关 → 原生 Ollama"),
        fill=C["surface2"], stroke=C["muted"], sw=1.2,
        title_color=C["body"], title_size=9.5, sub_size=7))

    # 应用层
    prims.append(box(
        18, 44, 52, 12, title="finrag-api",
        sub=("FastAPI :8010 · 入口 alembic 升级", "发布 127.0.0.1:8010（仅运维）"),
        fill=C["surface2"], stroke=C["gold_deep"], sw=1.4,
        title_color=C["gold_bright"], title_size=9.5, sub_size=7))
    prims.append(box(
        74, 44, 44, 12, title="finrag-worker",
        sub=("arq 异步接入 · 单并发", "状态回写 PG · 支持恢复"),
        fill=C["surface2"], stroke=C["gold_deep"], sw=1.4,
        title_color=C["gold_bright"], title_size=9.5, sub_size=7))
    prims.append(box(
        122, 44, 44, 12, title="finrag-qa",
        sub=("Streamlit :8501", "容器内 · 不发布端口"),
        fill=C["surface2"], stroke=C["gold_deep"], sw=1.4,
        title_color=C["gold_bright"], title_size=9.5, sub_size=7))
    prims.append(box(
        170, 44, 52, 12, title="finrag-admin",
        sub=("Streamlit :8502", "仅经 caddy :8089 暴露"),
        fill=C["surface2"], stroke=C["gold_deep"], sw=1.4,
        title_color=C["gold_bright"], title_size=9.5, sub_size=7))

    # 中间件层（finrag-net）
    mw = (
        (18, "PostgreSQL 17", "finrag-pg:5432", "事实源 · 审计/用户"),
        (52.6, "Qdrant", "finrag-qdrant:6333", "向量 · payload 过滤"),
        (87.2, "Meilisearch", "finrag-meili:7700", "全文 · 中文分词"),
        (121.8, "Valkey 8", "finrag-valkey:6379", "arq 队列 · 持久重试"),
        (156.4, "Xinference", "finrag-xinference:9997", "可选重排 · rerank"),
        (191, "MinIO", "finrag-minio:9000", "对象存储 · 桶 finrag"),
    )
    for x, title, dns, note in mw:
        prims.append(box(
            x, 26, 31, 14, title=title, sub=(dns, note),
            fill=C["surface"], stroke=C["ice"], sw=1.2,
            title_color=C["ice"], title_size=9, sub_size=7))

    # 监控层（finrag-monitor 为主）
    prims.append(box(
        18, 11, 44, 12, title="Prometheus",
        sub=("抓取 finrag-api:8010 /metrics", "finrag-net + finrag-monitor"),
        fill=C["surface"], stroke=C["muted"], sw=1.1,
        title_color=C["muted"], title_size=9, sub_size=7))
    prims.append(box(
        65, 11, 36, 12, title="Grafana",
        sub=(":3000 回环", "看板 · 告警"),
        fill=C["surface"], stroke=C["muted"], sw=1.1,
        title_color=C["muted"], title_size=9, sub_size=7))
    prims.append(box(
        104, 11, 34, 12, title="Loki",
        sub=(":3100 回环", "日志聚合"),
        fill=C["surface"], stroke=C["muted"], sw=1.1,
        title_color=C["muted"], title_size=9, sub_size=7))
    prims.append(box(
        141, 11, 42, 12, title="Promtail",
        sub=("只读 local/logs", "4 个日志 job"),
        fill=C["surface"], stroke=C["muted"], sw=1.1,
        title_color=C["muted"], title_size=9, sub_size=7))
    prims.append(box(
        186, 11, 36, 12, title="finrag-monitor（网络）",
        sub=("监控专用 · prometheus 双归属", "与 finrag-net 隔离"),
        fill=C["surface"], stroke=C["chip_line"], sw=1, dashed=True,
        title_color=C["muted"], title_size=8.5, sub_size=7))

    # ---- 边 ----
    # 公网：从左侧留白绕开宿主箱，强调隧道由容器主动外连、公网无入站端口
    prims.append(edge(
        (14, 139), (18, 66), **GOLD_SOLID, lw=2.4,
        points=((6, 139), (6, 66)),
        label="出站 SSH -R → 腾讯云；公网无入站端口",
        label_at=(18, 84), label_size=7.5, label_color=C["gold_bright"]))
    # 局域网：浏览器 → Windows portproxy → caddy :8089
    prims.append(edge(
        (188, 132), (141, 116), **GOLD_SOLID, lw=2.2,
        label="http://<LAN-IP>:8089", label_at=(152, 123),
        label_size=7.5, label_color=C["gold_bright"]))
    prims.append(edge(
        (141, 102), (119, 74), **GOLD_SOLID, lw=2.2,
        label="portproxy → WSL:8089", label_at=(121, 84.5),
        label_size=7.5, label_color=C["gold_bright"]))
    # 隧道 → caddy
    prims.append(edge((70, 68), (74, 68), **GOLD_SOLID, lw=2.4))
    # caddy 分发到 api / qa / admin（一条汇流总线）
    prims.append(edge(
        (100, 62), (44, 56), **ICE_DASH, lw=2.0,
        points=((100, 58.5), (44, 58.5)),
        label="api:8010", label_at=(52, 60.2), label_size=7,
        label_color=C["ice"]))
    prims.append(edge(
        (115, 62), (144, 56), **ICE_DASH, lw=2.0,
        points=((115, 58.5), (144, 58.5)),
        label="qa", label_at=(126, 60.2), label_size=7,
        label_color=C["ice"]))
    prims.append(edge(
        (130, 62), (196, 56), **ICE_DASH, lw=2.0,
        points=((130, 58.5), (196, 58.5)),
        label="admin（:8089）", label_at=(166, 60.2), label_size=7,
        label_color=C["ice"]))
    # 应用 → 中间件：容器 DNS 直连
    prims.append(edge(
        (44, 44), (103, 40), **ICE_DASH, lw=2.0,
        points=((44, 41.5), (103, 41.5)),
        label="容器 DNS 直连：PG · Qdrant · Meili · Valkey · MinIO",
        label_at=(46, 42.8), label_size=7, label_color=C["ice"]))
    # 容器 → 宿主 Ollama：host.containers.internal 经桥接与 portproxy 回环
    prims.append(edge(
        (196, 74), (196, 102), **GOLD_SOLID, lw=2.2,
        label="host.containers.internal → 网关 :11434（portproxy 回 127.0.0.1）",
        label_at=(198, 90), label_size=7.5, label_color=C["gold_bright"],
        label_ha="right"))

    # ---- 图例与页脚 ----
    prims.append(label(16, 5.8, "图例：", size=9, color=C["text"], weight=True,
                       ha="left", anchor="left"))
    prims.append(edge((22, 5.8), (30, 5.8), **GOLD_SOLID, lw=2.4))
    prims.append(label(31, 5.8, "用户 / 公网流量与隧道", size=8.5, color=C["body"],
                       ha="left", anchor="left"))
    prims.append(edge((58, 5.8), (66, 5.8), **ICE_DASH, lw=2.4))
    prims.append(label(67, 5.8, "容器间调用（finrag-net DNS）", size=8.5,
                       color=C["body"], ha="left", anchor="left"))
    prims.append(edge((100, 5.8), (108, 5.8), **MUTED_DASH, lw=2.4))
    prims.append(label(109, 5.8, "宿主 ↔ 容器桥接与管理", size=8.5,
                       color=C["body"], ha="left", anchor="left"))
    prims.append(label(
        232, 2.4,
        "运行时文件与密钥集中在仓库同级 finrag-saturn-local（不入 git）"
        " · 开机自启依赖 Windows 用户登录的最高权限登录任务",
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
