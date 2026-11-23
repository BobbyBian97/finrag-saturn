"""品牌资产与页头渲染：问答端 Hero、管理端页头共用同一套符号逻辑。

品牌资产位于仓库 ``assets/brand/``，以 base64 data URI 内联，
不发起额外网络请求；文件缺失时回退到 🪐，不影响页面运行。
"""
from __future__ import annotations

import base64
import html
import os
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path

import streamlit as st

# 品牌资产默认取仓库 assets/brand；容器内非 editable 安装时由
# FINRAG_ASSETS_DIR 指向镜像里的 /app/assets/brand。
_BRAND_DIR = Path(
    os.environ.get("FINRAG_ASSETS_DIR")
    or Path(__file__).resolve().parents[4] / "assets" / "brand"
)
_MARK_SVG = _BRAND_DIR / "saturn-mark.svg"
_LOGO_ON_DARK_SVG = _BRAND_DIR / "saturn-logo-on-dark.svg"
_APP_ICON_PNG = _BRAND_DIR / "saturn-app-icon-128.png"

_MIME_BY_SUFFIX = {
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


@lru_cache(maxsize=8)
def _asset_data_uri(path: str) -> str:
    """读取本地品牌资产并转成 data URI；读取失败返回空串。"""
    file_path = Path(path)
    try:
        raw = file_path.read_bytes()
    except OSError:
        return ""
    mime = _MIME_BY_SUFFIX.get(file_path.suffix.lower(), "application/octet-stream")
    return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"


def mark_data_uri() -> str:
    """透明底品牌符号（saturn-mark.svg）的 data URI。"""
    return _asset_data_uri(str(_MARK_SVG))


def logo_data_uri() -> str:
    """深色背景横向组合标志（saturn-logo-on-dark.svg）的 data URI。"""
    return _asset_data_uri(str(_LOGO_ON_DARK_SVG))


def app_icon() -> str:
    """Streamlit ``page_icon``：优先位图，缺失时回退 🪐。"""
    return str(_APP_ICON_PNG) if _APP_ICON_PNG.exists() else "🪐"


def app_icon_data_uri() -> str:
    """应用图标位图的 data URI（小尺寸优先，避免细环丢失）。"""
    return _asset_data_uri(str(_APP_ICON_PNG))


def mark_img(*, css_class: str = "fs-mark", alt: str = "FinRAG Saturn 品牌符号") -> str:
    """返回品牌符号 HTML（data URI 内联）；缺失时回退为装饰性字符。"""
    uri = mark_data_uri()
    class_attr = html.escape(css_class, quote=True)
    alt_attr = html.escape(alt, quote=True)
    if uri:
        return f'<img class="{class_attr}" src="{uri}" alt="{alt_attr}"/>'
    return (
        f'<span class="{class_attr} {class_attr}--fallback" role="img" '
        f'aria-label="{alt_attr}">🪐</span>'
    )


def render_brand_header(
    *,
    eyebrow: str = "FINANCE · RETRIEVAL · ANSWERS",
    title_prefix: str = "FinRAG",
    title_accent: str = "Saturn",
    tagline: str = "分层知识 · 多级检索 · 可溯源问答",
    chips: Sequence[str] = ("引用溯源", "拒答机制", "私有化合规"),
    variant: str = "dialogue",
) -> None:
    """渲染深空金环品牌页头（Hero）。

    问答端与管理端共用；标题中的强调词使用亮金色。
    ``variant="console"`` 只切换 class 钩子（``fs-hero--console`` /
    ``fs-chip--console``），由管理端样式接管冰蓝控制台配色；
    默认输出与问答端逐字一致。
    """
    console = variant == "console"
    section_class = "fs-hero fs-hero--console" if console else "fs-hero"
    chip_class = "fs-chip fs-chip--console" if console else "fs-chip"
    chip_html = "".join(
        f'<span class="{chip_class}">{html.escape(str(chip))}</span>' for chip in chips
    )
    st.markdown(
        f"""
        <section class="{section_class}" aria-label="FinRAG Saturn">
          {mark_img(css_class="fs-hero__mark", alt="FinRAG Saturn 品牌符号")}
          <div class="fs-hero__copy">
            <div class="fs-hero__eyebrow">{html.escape(eyebrow)}</div>
            <h1 class="fs-hero__title">{html.escape(title_prefix)}
              <span class="fs-hero__accent">{html.escape(title_accent)}</span></h1>
            <p class="fs-hero__tagline">{html.escape(tagline)}</p>
          </div>
          <div class="fs-hero__chips">{chip_html}</div>
        </section>
        """,
        unsafe_allow_html=True,
        anchors=False,
    )


def render_compact_brand(
    *,
    title_prefix: str = "FinRAG",
    title_accent: str = "Saturn",
    subtitle: str = "金融知识问答",
    variant: str = "dialogue",
) -> None:
    """渲染侧边栏紧凑品牌行（符号 + 字标 + 可选副标题）。

    ``variant="console"`` 使用 ``fs-side-brand--console`` 钩子，
    由管理端样式切换为冰蓝控制台身份；默认输出与问答端逐字一致。
    """
    brand_class = (
        "fs-side-brand fs-side-brand--console"
        if variant == "console"
        else "fs-side-brand"
    )
    subtitle_html = (
        f'<div class="fs-side-brand__sub">{html.escape(subtitle)}</div>'
        if subtitle
        else ""
    )
    icon_uri = app_icon_data_uri()
    if icon_uri:
        mark_html = (
            '<img class="fs-side-brand__mark" '
            f'src="{icon_uri}" alt="FinRAG Saturn 应用图标"/>'
        )
    else:
        mark_html = mark_img(
            css_class="fs-side-brand__mark", alt="FinRAG Saturn 品牌符号"
        )
    st.markdown(
        f'<div class="{brand_class}">'
        f"{mark_html}"
        "<div>"
        f'<div class="fs-side-brand__name">{html.escape(title_prefix)} '
        f"<b>{html.escape(title_accent)}</b></div>"
        f"{subtitle_html}"
        "</div></div>",
        unsafe_allow_html=True,
    )
