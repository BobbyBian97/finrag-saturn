"""深空金环设计令牌与全局样式注入（问答端 / 管理端共用）。

用法：
    st.set_page_config(...)
    theme.inject_theme()

只使用 ``--fs-*`` 令牌，不引入额外调色板；品牌图形由
``finrag_saturn.ui.components.brand`` 负责 base64 内联。
"""
from __future__ import annotations

import streamlit as st

# 设计令牌：与 docs/设计规格书-深空金环.md 第 3 节一致。
TOKENS: dict[str, str] = {
    "void": "#070C16",
    "night": "#0B1220",
    "surface": "#111A2B",
    "surface-2": "#162135",
    "text": "#E8EDF7",
    "text-body": "#D7DEEA",
    "muted": "#93A0B8",
    "gold": "#E3B353",
    "gold-bright": "#F4D68C",
    "gold-deep": "#B9852F",
    "ice": "#8FB7D9",
    "danger": "#E57373",
}

_GLOBAL_CSS = """
:root {
  color-scheme: dark;
  --fs-void: #070C16;
  --fs-night: #0B1220;
  --fs-surface: #111A2B;
  --fs-surface-2: #162135;
  --fs-text: #E8EDF7;
  --fs-text-body: #D7DEEA;
  --fs-muted: #93A0B8;
  --fs-gold: #E3B353;
  --fs-gold-bright: #F4D68C;
  --fs-gold-deep: #B9852F;
  --fs-ice: #8FB7D9;
  --fs-danger: #E57373;

  --fs-line: rgba(232, 237, 247, 0.08);
  --fs-line-strong: rgba(232, 237, 247, 0.15);
  --fs-gold-line: rgba(227, 179, 83, 0.20);
  --fs-gold-soft: rgba(227, 179, 83, 0.07);
  --fs-ice-soft: rgba(143, 183, 217, 0.08);

  --fs-font-sans: Inter, "Segoe UI", "PingFang SC", "Microsoft YaHei",
    "Noto Sans SC", system-ui, sans-serif;
  --fs-font-mono: "JetBrains Mono", "SFMono-Regular", Consolas,
    "Liberation Mono", monospace;

  --fs-radius-hero: 24px;
  --fs-radius-card: 14px;
  --fs-radius-control: 12px;
  --fs-radius-pill: 999px;
  --fs-max-width: 1180px;
  --fs-ease: 150ms ease;
}

/* ---------- 基础画布 ---------- */
html, body, .stApp, [data-testid="stAppViewContainer"] {
  font-family: var(--fs-font-sans);
  color: var(--fs-text);
}
.stApp {
  background:
    radial-gradient(1100px 620px at 88% -12%, rgba(227, 179, 83, 0.13), transparent 62%),
    radial-gradient(900px 560px at -10% 0%, rgba(143, 183, 217, 0.08), transparent 58%),
    linear-gradient(180deg, var(--fs-night) 0%, var(--fs-void) 100%);
  background-attachment: fixed;
}
[data-testid="stHeader"] { background: transparent; }
[data-testid="stAppDeployButton"] { display: none; }

/* ---------- Streamlit 右上角控件中文化 ---------- */
[data-testid="stMainMenuItem-rerun"] [data-testid="stMainMenuItemLabel"],
[data-testid="stMainMenuItem-clearCache"] [data-testid="stMainMenuItemLabel"],
[data-testid="stMainMenuItem-print"] [data-testid="stMainMenuItemLabel"],
[data-testid="stMainMenuItem-recordScreencast"] [data-testid="stMainMenuItemLabel"],
[data-testid="stMainMenuItem-about"] [data-testid="stMainMenuItemLabel"] {
  font-size: 0;
}
[data-testid="stMainMenuItem-rerun"] [data-testid="stMainMenuItemLabel"]::after,
[data-testid="stMainMenuItem-clearCache"] [data-testid="stMainMenuItemLabel"]::after,
[data-testid="stMainMenuItem-print"] [data-testid="stMainMenuItemLabel"]::after,
[data-testid="stMainMenuItem-recordScreencast"] [data-testid="stMainMenuItemLabel"]::after,
[data-testid="stMainMenuItem-about"] [data-testid="stMainMenuItemLabel"]::after {
  font-family: var(--fs-font-sans);
  font-size: 0.875rem;
  font-weight: 500;
  line-height: 1.4;
  white-space: nowrap;
  color: var(--fs-text);
}
[data-testid="stMainMenuItem-rerun"] [data-testid="stMainMenuItemLabel"]::after {
  content: "重新运行";
}
[data-testid="stMainMenuItem-clearCache"] [data-testid="stMainMenuItemLabel"]::after {
  content: "清除缓存";
}
[data-testid="stMainMenuItem-print"] [data-testid="stMainMenuItemLabel"]::after {
  content: "打印";
}
[data-testid="stMainMenuItem-recordScreencast"] [data-testid="stMainMenuItemLabel"]::after {
  content: "录制屏幕";
}
[data-testid="stMainMenuItem-about"] [data-testid="stMainMenuItemLabel"]::after {
  content: "关于";
}
/* 自动重跑是开关项：标签为按钮内的裸文本节点，无 Label 容器可挂伪元素 */
[data-testid="stMainMenuItem-autoRerun"] { font-size: 0; }
[data-testid="stMainMenuItem-autoRerun"]::before {
  content: "自动重跑";
  font-family: var(--fs-font-sans);
  font-size: 0.875rem;
  font-weight: 500;
  line-height: 1.4;
  white-space: nowrap;
  color: var(--fs-text);
}
/* 产品仅提供深色主题：隐藏主题切换器 */
[data-testid="stThemeSwitcher"] { display: none; }
[data-testid="stMainMenuPopover"] div:has(> .stMenuVersionCopyButton) > span {
  font-size: 0;
}
[data-testid="stMainMenuPopover"] div:has(> .stMenuVersionCopyButton) > span::after {
  content: "由 Streamlit 驱动";
  font-family: var(--fs-font-sans);
  font-size: 0.72rem;
  font-weight: 500;
  letter-spacing: 0.02em;
  color: var(--fs-muted);
}
.stMenuVersionCopyButton { display: none; }

/* 运行状态统一隐藏：加载反馈放在交互框上，与问答端一致 */
[data-testid="stStatusWidget"] { display: none !important; }

[data-testid="stMainBlockContainer"],
.block-container {
  width: 100%;
  max-width: var(--fs-max-width);
  padding: calc(3.75rem + 1.25rem) 2.2rem 5.5rem;
  margin: 0 auto;
}

::selection { background: rgba(227, 179, 83, 0.28); color: var(--fs-text); }

/* ---------- 字体与 Markdown ---------- */
h1, h2, h3, h4, h5, h6 {
  color: var(--fs-text);
  font-family: var(--fs-font-sans);
  letter-spacing: -0.01em;
}
[data-testid="stMarkdownContainer"] { font-family: var(--fs-font-sans); }
[data-testid="stMarkdownContainer"] h1,
[data-testid="stMarkdownContainer"] h2,
[data-testid="stMarkdownContainer"] h3,
[data-testid="stMarkdownContainer"] h4,
[data-testid="stMarkdownContainer"] h5,
[data-testid="stMarkdownContainer"] h6 {
  color: var(--fs-text);
  font-family: var(--fs-font-sans);
}
[data-testid="stMarkdownContainer"] p {
  color: var(--fs-text-body);
  font-family: var(--fs-font-sans);
  line-height: 1.65;
}
[data-testid="stMarkdownContainer"] li {
  color: var(--fs-text-body);
  font-family: var(--fs-font-sans);
  line-height: 1.65;
}
[data-testid="stMarkdownContainer"] strong { color: var(--fs-text); }
[data-testid="stMarkdownContainer"] a { color: var(--fs-gold-bright); }
[data-testid="stMarkdownContainer"] a:hover { color: var(--fs-gold); }
[data-testid="stMarkdownContainer"] blockquote {
  border-left: 2px solid var(--fs-gold-deep);
  padding-left: 0.9rem;
  color: var(--fs-muted);
}
[data-testid="stMarkdownContainer"] hr { border-color: var(--fs-line); }
[data-testid="stMarkdownContainer"] table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.9rem;
}
[data-testid="stMarkdownContainer"] th {
  color: var(--fs-muted);
  font-size: 0.76rem;
  font-weight: 600;
  letter-spacing: 0.08em;
  text-align: left;
  border-bottom: 1px solid var(--fs-line-strong);
}
[data-testid="stMarkdownContainer"] td {
  color: var(--fs-text-body);
  border-bottom: 1px solid var(--fs-line);
}
[data-testid="stMarkdownContainer"] code {
  font-family: var(--fs-font-mono);
  font-size: 0.85em;
  color: var(--fs-gold-bright);
  background: var(--fs-gold-soft);
  border-radius: 6px;
  padding: 0.08em 0.34em;
}
[data-testid="stCaptionContainer"] p {
  color: var(--fs-muted);
  font-size: 0.78rem;
  line-height: 1.6;
}

/* ---------- 侧边栏 ---------- */
[data-testid="stSidebar"] {
  border-right: 1px solid var(--fs-line);
  background: linear-gradient(180deg, var(--fs-night) 0%, var(--fs-void) 100%);
}
[data-testid="stSidebar"] [data-testid="stSidebarContent"] { background: transparent; }
[data-testid="stSidebar"] [data-testid="stMarkdownContainer"] p { color: var(--fs-muted); }
[data-testid="stSidebar"] hr { border-color: var(--fs-line); }
[data-testid="stSidebar"] [data-testid="stCaptionContainer"] p { font-size: 0.72rem; }

/* 品牌页头（问答端 Hero 与管理端页头共用） */
.fs-hero {
  position: relative;
  display: flex;
  align-items: center;
  gap: 24px;
  padding: 28px 30px;
  margin: 0 0 1.4rem;
  overflow: hidden;
  border: 1px solid var(--fs-gold-line);
  border-radius: var(--fs-radius-hero);
  background: linear-gradient(
    135deg,
    rgba(22, 33, 53, 0.92) 0%,
    rgba(13, 21, 36, 0.76) 58%,
    rgba(11, 18, 32, 0.62) 100%
  );
  box-shadow: 0 28px 70px -38px rgba(0, 0, 0, 0.95),
    inset 0 1px 0 rgba(255, 255, 255, 0.05);
}
.fs-hero::before,
.fs-hero::after {
  content: "";
  position: absolute;
  right: -120px;
  width: 560px;
  height: 190px;
  border: 1px solid rgba(227, 179, 83, 0.16);
  border-radius: 50%;
  transform: rotate(-14deg);
  pointer-events: none;
}
.fs-hero::before { top: -76px; }
.fs-hero::after { top: 12px; width: 680px; height: 230px; opacity: 0.5; }
.fs-hero > * { position: relative; z-index: 1; }
.fs-hero__mark {
  flex: 0 0 auto;
  width: 112px;
  height: 112px;
  filter: drop-shadow(0 14px 26px rgba(227, 179, 83, 0.14));
}
.fs-hero__mark--fallback {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 3.2rem;
  line-height: 1;
}
.fs-hero__copy { min-width: 0; }
.fs-hero__eyebrow {
  margin-bottom: 0.35rem;
  color: var(--fs-gold);
  font-family: var(--fs-font-sans);
  font-size: 0.68rem;
  font-weight: 600;
  letter-spacing: 0.24em;
  text-transform: uppercase;
}
/* Streamlit 的标题规则（class + h1）特异性高于裸类名，需用复合选择器接管 */
[data-testid="stMarkdownContainer"] .fs-hero__title {
  margin: 0;
  padding: 0;
  color: var(--fs-text);
  font-family: var(--fs-font-sans);
  font-size: clamp(1.9rem, 3.2vw, 2.7rem);
  font-weight: 650;
  line-height: 1.06;
  letter-spacing: -0.02em;
  overflow-wrap: anywhere;
}
.fs-hero__title .fs-hero__accent { color: var(--fs-gold-bright); }
.fs-hero__title [data-testid="stHeaderActionElements"],
.fs-gate__title [data-testid="stHeaderActionElements"] { display: none; }
[data-testid="stMarkdownContainer"] .fs-hero__tagline {
  margin: 0.5rem 0 0;
  color: var(--fs-muted);
  font-family: var(--fs-font-sans);
  font-size: 0.94rem;
  letter-spacing: 0.04em;
}
.fs-hero__chips {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-left: auto;
  max-width: 330px;
  justify-content: flex-end;
}
.fs-chip {
  padding: 6px 11px;
  border: 1px solid rgba(227, 179, 83, 0.25);
  border-radius: var(--fs-radius-pill);
  background: var(--fs-gold-soft);
  color: var(--fs-gold-bright);
  font-family: var(--fs-font-sans);
  font-size: 0.68rem;
  font-weight: 600;
  letter-spacing: 0.12em;
  white-space: nowrap;
}

/* 侧边栏紧凑品牌 */
.fs-side-brand {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 2px 0 14px;
  margin-bottom: 8px;
  border-bottom: 1px solid var(--fs-line);
  font-family: var(--fs-font-sans);
}
.fs-side-brand__mark {
  flex: 0 0 auto;
  width: 34px;
  height: 34px;
  border-radius: 9px;
}
.fs-side-brand__name {
  color: var(--fs-text);
  font-size: 1rem;
  font-weight: 600;
  line-height: 1.3;
  letter-spacing: -0.01em;
}
.fs-side-brand__name b { color: var(--fs-gold-bright); font-weight: 600; }
.fs-side-brand__sub {
  margin-top: 1px;
  color: var(--fs-muted);
  font-size: 0.66rem;
  letter-spacing: 0.16em;
  text-transform: uppercase;
}

/* 访问验证卡片 */
.st-key-fs-gate {
  margin-top: clamp(0.5rem, 9vh, 6rem);
  padding: 2.2rem 2rem 1.6rem;
  border: 1px solid var(--fs-gold-line);
  border-radius: var(--fs-radius-hero);
  background: linear-gradient(
    160deg,
    rgba(22, 33, 53, 0.94) 0%,
    rgba(9, 15, 27, 0.86) 100%
  );
  box-shadow: 0 32px 80px -40px rgba(0, 0, 0, 0.95),
    inset 0 1px 0 rgba(255, 255, 255, 0.04);
}
.fs-gate { text-align: center; }
.fs-gate__mark {
  display: block;
  width: 96px;
  height: 96px;
  margin: 0 auto 14px;
  filter: drop-shadow(0 12px 24px rgba(227, 179, 83, 0.16));
}
.st-key-fs-gate [data-testid="stForm"] {
  padding: 0;
  border: 0;
  background: transparent;
}
.fs-gate__mark--fallback {
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 3rem;
  line-height: 1;
}
.fs-gate__eyebrow {
  color: var(--fs-gold);
  font-size: 0.64rem;
  font-weight: 600;
  letter-spacing: 0.24em;
  text-transform: uppercase;
}
.fs-gate__title {
  margin: 0.4rem 0 0;
  color: var(--fs-text);
  font-size: 1.7rem;
  font-weight: 650;
  letter-spacing: -0.02em;
  line-height: 1.15;
}
.fs-gate__title .fs-gate__accent { color: var(--fs-gold-bright); }
.fs-gate__text {
  margin: 0.7rem 0 1.4rem;
  color: var(--fs-muted);
  font-size: 0.88rem;
  line-height: 1.65;
}
.fs-gate__error {
  margin-top: 0.8rem;
  padding: 0.55rem 0.8rem;
  border: 1px solid rgba(229, 115, 115, 0.28);
  border-left: 2px solid var(--fs-danger);
  border-radius: 10px;
  background: rgba(229, 115, 115, 0.07);
  color: var(--fs-danger);
  font-size: 0.82rem;
  text-align: left;
}
.fs-gate__hint {
  margin-top: 1.1rem;
  padding-top: 0.9rem;
  border-top: 1px solid var(--fs-line);
  color: var(--fs-muted);
  font-size: 0.7rem;
  letter-spacing: 0.06em;
}

/* ---------- 按钮 ---------- */
[data-testid="stBaseButton-primary"],
[data-testid="stBaseButton-primaryFormSubmit"] {
  border: 0;
  background: linear-gradient(135deg, var(--fs-gold-bright), var(--fs-gold));
  color: #1A1204;
  border-radius: 11px;
  font-weight: 600;
  box-shadow: 0 12px 28px -16px rgba(227, 179, 83, 0.85);
  transition: transform var(--fs-ease), box-shadow var(--fs-ease),
    background var(--fs-ease);
}
[data-testid="stBaseButton-primary"] p,
[data-testid="stBaseButton-primaryFormSubmit"] p { color: #1A1204; }
[data-testid="stBaseButton-primary"]:hover,
[data-testid="stBaseButton-primaryFormSubmit"]:hover {
  color: #1A1204;
  transform: translateY(-1px);
  box-shadow: 0 16px 30px -14px rgba(227, 179, 83, 0.9);
}
[data-testid="stBaseButton-primary"]:active,
[data-testid="stBaseButton-primaryFormSubmit"]:active { transform: translateY(0); }

[data-testid="stBaseButton-secondary"],
[data-testid="stBaseButton-secondaryFormSubmit"] {
  border: 1px solid var(--fs-line-strong);
  background: rgba(22, 33, 53, 0.6);
  color: var(--fs-text);
  border-radius: 11px;
  font-weight: 500;
  transition: border-color var(--fs-ease), color var(--fs-ease),
    background var(--fs-ease), transform var(--fs-ease);
}
[data-testid="stBaseButton-secondary"] p,
[data-testid="stBaseButton-secondaryFormSubmit"] p { color: inherit; }
[data-testid="stBaseButton-secondary"]:hover,
[data-testid="stBaseButton-secondaryFormSubmit"]:hover {
  border-color: rgba(227, 179, 83, 0.45);
  color: var(--fs-gold-bright);
  background: var(--fs-gold-soft);
}
[data-testid="stBaseButton-secondary"]:active { transform: translateY(1px); }

[data-testid="stBaseButton-tertiary"] {
  color: var(--fs-muted);
  border-radius: 11px;
  transition: color var(--fs-ease), background var(--fs-ease);
}
[data-testid="stBaseButton-tertiary"] p { color: inherit; }
[data-testid="stBaseButton-tertiary"]:hover {
  color: var(--fs-gold-bright);
  background: var(--fs-gold-soft);
}

[data-testid^="stBaseButton"]:disabled {
  opacity: 0.42;
  transform: none;
  box-shadow: none;
}
[data-testid^="stBaseButton"] { font-family: var(--fs-font-sans); }

/* 删除等危险操作：与主操作明确区分 */
.st-key-fs-delete-popover button { color: var(--fs-muted); }
.st-key-fs-delete-popover button:hover { color: var(--fs-danger); }
.st-key-fs-delete-confirm-button button {
  border: 1px solid rgba(229, 115, 115, 0.38);
  background: rgba(229, 115, 115, 0.07);
  color: var(--fs-danger);
}
.st-key-fs-delete-confirm-button button:hover {
  border-color: rgba(229, 115, 115, 0.6);
  background: rgba(229, 115, 115, 0.12);
  color: var(--fs-danger);
}
.st-key-fs-delete-confirm-button button p { color: inherit; }
.fs-danger__title {
  color: var(--fs-danger);
  font-size: 0.78rem;
  font-weight: 600;
  letter-spacing: 0.12em;
  text-transform: uppercase;
}

/* ---------- 表单与输入 ---------- */
[data-testid="stForm"] {
  border: 1px solid var(--fs-line);
  border-radius: var(--fs-radius-card);
  background: rgba(17, 26, 43, 0.45);
  padding: 1.15rem;
}
[data-baseweb="input"],
[data-baseweb="textarea"],
[data-baseweb="select"] > div {
  background: rgba(8, 13, 23, 0.78) !important;
  border-color: var(--fs-line-strong) !important;
  border-radius: var(--fs-radius-control) !important;
  color: var(--fs-text) !important;
}
[data-baseweb="input"]:focus-within,
[data-baseweb="textarea"]:focus-within,
[data-baseweb="select"] > div:focus-within {
  border-color: rgba(227, 179, 83, 0.55) !important;
  box-shadow: 0 0 0 1px rgba(227, 179, 83, 0.22);
}
[data-testid="stTextInput"] input,
[data-testid="stNumberInput"] input,
[data-testid="stTextArea"] textarea {
  color: var(--fs-text);
  font-family: var(--fs-font-sans);
}
[data-testid="stTextInput"] input::placeholder,
[data-testid="stTextArea"] textarea::placeholder { color: var(--fs-muted); }
[data-testid="stWidgetLabel"] p {
  color: var(--fs-muted);
  font-size: 0.78rem;
  font-weight: 500;
  letter-spacing: 0.04em;
}
[data-baseweb="popover"] [role="listbox"] {
  background: var(--fs-surface);
  border: 1px solid var(--fs-line-strong);
  border-radius: 12px;
}
[data-baseweb="popover"] [role="option"] { color: var(--fs-text-body); }
[data-baseweb="popover"] [role="option"]:hover {
  background: var(--fs-gold-soft);
  color: var(--fs-gold-bright);
}
[data-baseweb="menu"] { background: var(--fs-surface); }

/* ---------- 标签页 / 表格 / 指标 ---------- */
[data-testid="stTabs"] [role="tablist"],
[data-testid="stTabs"] [data-baseweb="tab-list"] {
  gap: 0.4rem;
  border-bottom: 1px solid var(--fs-line);
}
[data-testid="stTabs"] [role="tab"],
[data-testid="stTabs"] button[data-baseweb="tab"] {
  padding: 0.55rem 1.1rem;
  border-radius: 10px 10px 0 0;
  color: var(--fs-muted);
}
[data-testid="stTabs"] [role="tab"][aria-selected="true"],
[data-testid="stTabs"] button[aria-selected="true"] {
  color: var(--fs-gold-bright);
  background: var(--fs-gold-soft);
}
[data-testid="stTabs"] [role="tab"] [data-testid="stMarkdownContainer"] p {
  color: inherit;
}
[data-testid="stTabs"] .react-aria-SelectionIndicator,
[data-testid="stTabs"] [data-baseweb="tab-highlight"] {
  height: 2px;
  background: linear-gradient(90deg, var(--fs-gold-bright), var(--fs-gold));
}
[data-testid="stDataFrame"] {
  overflow: hidden;
  border: 1px solid var(--fs-line);
  border-radius: 12px;
}
[data-testid="stMetric"] {
  padding: 0.8rem 0.95rem;
  border: 1px solid var(--fs-line);
  border-radius: var(--fs-radius-card);
  background: linear-gradient(160deg, rgba(22, 33, 53, 0.8), rgba(12, 20, 34, 0.7));
}
[data-testid="stMetricLabel"] p {
  color: var(--fs-muted);
  font-size: 0.72rem !important;
  letter-spacing: 0.12em;
  text-transform: uppercase;
}
[data-testid="stMetricValue"] {
  color: var(--fs-gold-bright);
  font-variant-numeric: tabular-nums;
}
[data-testid="stSidebar"] [data-testid="stMetric"] { padding: 0.6rem 0.55rem; }
[data-testid="stSidebar"] [data-testid="stMetricValue"] { font-size: 1.2rem; }

/* ---------- 展开器 / 提示 / 上传 ---------- */
[data-testid="stExpander"] {
  border: 1px solid var(--fs-line);
  border-radius: var(--fs-radius-card);
  background: rgba(17, 26, 43, 0.55);
}
[data-testid="stExpander"] details { border: 0; background: transparent; }
[data-testid="stExpander"] summary { color: var(--fs-text); }
[data-testid="stExpander"] summary:hover { color: var(--fs-gold-bright); }
[data-testid="stAlert"] {
  border: 1px solid var(--fs-line);
  border-left-width: 2px;
  border-radius: var(--fs-radius-card);
  background: rgba(17, 26, 43, 0.7);
}
[data-testid="stAlertContainer"] { background: transparent !important; }
[data-testid="stAlert"]:has([data-testid="stAlertContentInfo"]) {
  border-left-color: var(--fs-ice);
}
[data-testid="stAlert"]:has([data-testid="stAlertContentWarning"]),
[data-testid="stAlert"]:has([data-testid="stAlertContentSuccess"]) {
  border-left-color: var(--fs-gold);
}
[data-testid="stAlert"]:has([data-testid="stAlertContentError"]) {
  border-left-color: var(--fs-danger);
}
[data-testid="stFileUploaderDropzone"] {
  border: 1px dashed rgba(227, 179, 83, 0.35);
  border-radius: var(--fs-radius-card);
  background: rgba(227, 179, 83, 0.035);
}
[data-testid="stPopoverBody"] {
  background: var(--fs-surface);
  border: 1px solid var(--fs-line-strong);
  border-radius: var(--fs-radius-card);
}

/* ---------- 对话流 ---------- */
[data-testid="stChatMessage"] {
  gap: 0.9rem;
  padding: 0.4rem 0;
  border: 0;
  background: transparent;
}
[data-testid="stChatMessageContent"] { color: var(--fs-text-body); }
[data-testid="stChatMessageContent"] [data-testid="stMarkdownContainer"] p {
  color: var(--fs-text-body);
}
[data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]) {
  align-items: flex-start;
  max-width: 82%;
  margin-left: auto;
  padding: 0.6rem 0.95rem;
  border: 1px solid var(--fs-line);
  border-radius: var(--fs-radius-card);
  background: rgba(143, 183, 217, 0.055);
}
[data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"])
  [data-testid="stChatMessageAvatarUser"] { display: none; }
[data-testid="stChatMessage"] > img {
  flex: 0 0 auto;
  width: 2rem;
  height: 2rem;
  margin-top: 0.1rem;
  border-radius: 8px;
  object-fit: contain;
}
[data-testid="stChatMessageAvatarCustom"] {
  background: transparent;
  border: 0;
}
[data-testid="stChatInput"] {
  border: 1px solid var(--fs-line-strong);
  border-radius: var(--fs-radius-card);
  background: rgba(8, 13, 23, 0.85);
}
[data-testid="stChatInput"]:focus-within {
  border-color: rgba(227, 179, 83, 0.5);
  box-shadow: 0 0 0 1px rgba(227, 179, 83, 0.2);
}
[data-testid="stChatInput"] textarea { color: var(--fs-text); }
[data-testid="stChatInput"] textarea::placeholder { color: var(--fs-muted); }
[data-testid="stChatInputSubmitButton"] {
  color: var(--fs-gold-bright);
  border-radius: 10px;
  transition: background var(--fs-ease), color var(--fs-ease);
}
[data-testid="stChatInputSubmitButton"]:hover {
  background: var(--fs-gold-soft);
  color: var(--fs-gold);
}
[data-testid="stChatInputSubmitButton"]:disabled {
  color: var(--fs-muted);
  background: transparent;
}
[data-testid="stBottom"] {
  background: linear-gradient(
    180deg,
    rgba(7, 12, 22, 0) 0%,
    rgba(7, 12, 22, 0.86) 38%,
    var(--fs-void) 100%
  );
}
[data-testid="stBottomBlockContainer"] {
  max-width: var(--fs-max-width);
  margin: 0 auto;
  padding-left: 2.2rem;
  padding-right: 2.2rem;
}

/* 助手回答的状态行 */
.fs-answer-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0 0 0.55rem;
  color: var(--fs-muted);
  font-size: 0.72rem;
  line-height: 1.4;
}
.fs-answer-head .fs-dot {
  flex: 0 0 auto;
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--fs-gold);
  box-shadow: 0 0 0 3px rgba(227, 179, 83, 0.12);
}
.fs-answer-head__brand {
  color: var(--fs-gold);
  font-size: 0.66rem;
  font-weight: 600;
  letter-spacing: 0.2em;
}
.fs-answer-head b {
  color: var(--fs-gold-bright);
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}


/* 拒答：中性能力提示，不使用报错样式 */
.fs-refusal {
  padding: 1rem 1.1rem;
  border: 1px solid var(--fs-line-strong);
  border-left: 2px solid var(--fs-ice);
  border-radius: var(--fs-radius-card);
  background: linear-gradient(
    135deg,
    rgba(143, 183, 217, 0.07) 0%,
    rgba(11, 18, 32, 0.6) 100%
  );
}
.fs-refusal__head {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--fs-text);
  font-size: 0.94rem;
  font-weight: 600;
}
.fs-refusal__mark {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 18px;
  height: 18px;
  border: 1px solid rgba(143, 183, 217, 0.4);
  border-radius: 50%;
  color: var(--fs-ice);
  font-size: 0.72rem;
  line-height: 1;
}
.fs-refusal__tag {
  margin-left: auto;
  padding: 2px 9px;
  border: 1px solid rgba(143, 183, 217, 0.32);
  border-radius: var(--fs-radius-pill);
  color: var(--fs-ice);
  font-size: 0.66rem;
  font-weight: 500;
  letter-spacing: 0.1em;
}
.fs-refusal__reason {
  margin: 0.55rem 0 0;
  color: var(--fs-text-body);
  font-size: 0.9rem;
  line-height: 1.65;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.fs-refusal__reason-meta {
  margin-top: 0.45rem;
  color: var(--fs-muted);
  font-size: 0.76rem;
}
.fs-refusal__next {
  margin-top: 0.8rem;
  padding-top: 0.7rem;
  border-top: 1px dashed var(--fs-line-strong);
  color: var(--fs-muted);
  font-size: 0.82rem;
  line-height: 1.7;
}
.fs-refusal__next b { color: var(--fs-text); font-weight: 600; }
.fs-refusal__next ul { margin: 0.3rem 0 0; padding-left: 1.1rem; }

/* 空态示例问题 */
.fs-empty {
  margin-top: 1.2rem;
  padding-top: 1.3rem;
  border-top: 1px solid var(--fs-line);
}
.fs-empty__eyebrow {
  color: var(--fs-gold);
  font-size: 0.68rem;
  font-weight: 600;
  letter-spacing: 0.2em;
  text-transform: uppercase;
}
.fs-empty__text {
  margin: 0.4rem 0 0.9rem;
  color: var(--fs-muted);
  font-size: 0.88rem;
  line-height: 1.65;
}
.st-key-fs-suggestions [data-testid="stBaseButton-secondary"] {
  justify-content: flex-start;
  height: auto;
  min-height: 2.6rem;
  padding: 0.55rem 1rem;
  border: 1px solid var(--fs-line-strong);
  border-radius: var(--fs-radius-pill);
  background: rgba(17, 26, 43, 0.55);
  color: var(--fs-text-body);
  font-weight: 500;
  text-align: left;
  white-space: normal;
}
.st-key-fs-suggestions [data-testid="stBaseButton-secondary"] > div {
  justify-content: flex-start;
}
.st-key-fs-suggestions [data-testid="stBaseButton-secondary"] p {
  color: inherit;
  font-size: 0.84rem;
  line-height: 1.5;
  text-align: left;
}
.st-key-fs-suggestions [data-testid="stBaseButton-secondary"]:hover {
  border-color: rgba(227, 179, 83, 0.45);
  background: var(--fs-gold-soft);
  color: var(--fs-gold-bright);
}

/* 引用卡片 */
.fs-cite-section {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 10px;
  margin: 1.15rem 0 0.6rem;
}
.fs-cite-section__label {
  color: var(--fs-gold);
  font-size: 0.68rem;
  font-weight: 600;
  letter-spacing: 0.2em;
  text-transform: uppercase;
}
.fs-cite-section__hint { color: var(--fs-muted); font-size: 0.76rem; }
[class*="st-key-fs-cite-"] {
  padding: 0.8rem 1rem 0.45rem;
  margin-bottom: 8px;
  border-left: 2px solid rgba(227, 179, 83, 0.7);
  border-radius: var(--fs-radius-card);
  background: linear-gradient(
    135deg,
    rgba(17, 26, 43, 0.92) 0%,
    rgba(7, 12, 22, 0.74) 100%
  );
}
.fs-cite__meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 9px;
  line-height: 1.5;
}
.fs-cite__badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 1.75rem;
  padding: 0.08rem 0.45rem;
  border: 1px solid rgba(227, 179, 83, 0.35);
  border-radius: 8px;
  background: rgba(227, 179, 83, 0.14);
  color: var(--fs-gold-bright);
  font-family: var(--fs-font-mono);
  font-size: 0.76rem;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}
.fs-cite__title {
  color: var(--fs-text);
  font-size: 0.92rem;
  font-weight: 600;
}
.fs-cite__pos { color: var(--fs-muted); font-size: 0.8rem; }
.fs-cite__pos b {
  color: var(--fs-ice);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
}
.fs-cite__doc {
  margin-bottom: 0.35rem;
  color: var(--fs-muted);
  font-family: var(--fs-font-mono);
  font-size: 0.72rem;
  overflow-wrap: anywhere;
}
[class*="st-key-fs-cite-"] [data-testid="stExpander"] {
  margin-top: 0.25rem;
  border: 0;
  background: transparent;
}
[class*="st-key-fs-cite-"] [data-testid="stExpander"] summary {
  color: var(--fs-muted);
  font-size: 0.8rem;
}
[class*="st-key-fs-cite-"] [data-testid="stExpander"] summary:hover {
  color: var(--fs-gold-bright);
}
[data-testid="stCode"] {
  border: 1px solid var(--fs-line);
  border-radius: 10px;
  background: rgba(7, 12, 22, 0.65);
}
[data-testid="stCode"] pre {
  background: transparent !important;
  margin: 0;
}
[data-testid="stCode"] code {
  color: var(--fs-text-body);
  background: transparent;
  padding: 0;
  border-radius: 0;
  font-family: var(--fs-font-mono);
  font-size: 0.82rem;
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
[data-testid="stCode"] button { color: var(--fs-muted); }
[data-testid="stCode"] button:hover { color: var(--fs-gold-bright); }

/* 会话侧栏 */
.fs-side-label {
  margin: 1rem 0 0.45rem;
  color: var(--fs-muted);
  font-size: 0.66rem;
  font-weight: 600;
  letter-spacing: 0.18em;
  text-transform: uppercase;
}
.fs-session-current {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 11px 12px;
  margin: 0.55rem 0 0.7rem;
  border: 1px solid var(--fs-line);
  border-radius: var(--fs-radius-control);
  background: linear-gradient(
    135deg,
    rgba(22, 33, 53, 0.82) 0%,
    rgba(11, 18, 32, 0.55) 100%
  );
}
.fs-session-current__dot {
  flex: 0 0 auto;
  width: 7px;
  height: 7px;
  margin-top: 0.42rem;
  border-radius: 50%;
  background: var(--fs-gold);
  box-shadow: 0 0 0 3px rgba(227, 179, 83, 0.14);
}
.fs-session-current--temp .fs-session-current__dot {
  background: var(--fs-muted);
  box-shadow: none;
}
.fs-session-current__title {
  color: var(--fs-text);
  font-size: 0.88rem;
  font-weight: 600;
  line-height: 1.4;
  overflow-wrap: anywhere;
}
.fs-session-current__meta {
  margin-top: 2px;
  color: var(--fs-muted);
  font-family: var(--fs-font-mono);
  font-size: 0.7rem;
  letter-spacing: 0.02em;
}
.fs-side-foot {
  margin-top: 0.8rem;
  color: var(--fs-muted);
  font-family: var(--fs-font-mono);
  font-size: 0.7rem;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.fs-side-foot b { color: var(--fs-ice); font-weight: 400; }

/* 免责声明与消息元信息 */
.fs-disclaimer {
  display: flex;
  align-items: baseline;
  gap: 9px;
  margin: 0 0 1.15rem;
  color: var(--fs-muted);
  font-size: 0.78rem;
  line-height: 1.6;
}
.fs-disclaimer__label {
  flex: 0 0 auto;
  padding: 1px 8px;
  border: 1px solid var(--fs-line-strong);
  border-radius: var(--fs-radius-pill);
  color: var(--fs-muted);
  font-size: 0.64rem;
  letter-spacing: 0.12em;
  white-space: nowrap;
}
.fs-meta {
  margin-top: 0.4rem;
  color: var(--fs-muted);
  font-family: var(--fs-font-mono);
  font-size: 0.7rem;
  letter-spacing: 0.02em;
}

/* ---------- 焦点与滚动条 ---------- */
:where(button, [role="button"], a, input, textarea, [role="tab"], summary):focus-visible {
  outline: 2px solid rgba(227, 179, 83, 0.65);
  outline-offset: 2px;
}

/* 主内容区（对话流）：滚动条常显、金色高对比，保证多轮问答后仍可滚动查看 */
[data-testid="stAppScrollToBottomContainer"] {
  overflow-y: auto;
  scrollbar-width: auto;
  scrollbar-gutter: stable;
  scrollbar-color: rgba(227, 179, 83, 0.62) rgba(232, 237, 247, 0.07);
}
[data-testid="stAppScrollToBottomContainer"]::-webkit-scrollbar {
  width: 12px;
  height: 12px;
}
[data-testid="stAppScrollToBottomContainer"]::-webkit-scrollbar-track {
  background: rgba(232, 237, 247, 0.06);
}
[data-testid="stAppScrollToBottomContainer"]::-webkit-scrollbar-thumb {
  border: 3px solid transparent;
  border-radius: var(--fs-radius-pill);
  background: rgba(227, 179, 83, 0.62);
  background-clip: padding-box;
}
[data-testid="stAppScrollToBottomContainer"]::-webkit-scrollbar-thumb:hover {
  background: rgba(244, 214, 140, 0.9);
  background-clip: padding-box;
}

/* 其他局部滚动区（引用代码块、侧栏、表格）保持纤细但清晰可见 */
::-webkit-scrollbar { width: 10px; height: 10px; }
::-webkit-scrollbar-track { background: transparent; }
::-webkit-scrollbar-thumb {
  border: 2px solid transparent;
  border-radius: var(--fs-radius-pill);
  background: rgba(147, 160, 184, 0.45);
  background-clip: padding-box;
}
::-webkit-scrollbar-thumb:hover {
  background: rgba(227, 179, 83, 0.55);
  background-clip: padding-box;
}
* { scrollbar-width: thin; scrollbar-color: rgba(147, 160, 184, 0.42) transparent; }

/* ---------- 响应式 ---------- */
@media (max-width: 900px) {
  [data-testid="stMainBlockContainer"],
  .block-container { padding: calc(3.75rem + 0.75rem) 1rem 4.5rem; }
  .fs-hero {
    flex-wrap: wrap;
    gap: 16px;
    padding: 20px;
  }
  .fs-hero__mark { width: 84px; height: 84px; }
  [data-testid="stMarkdownContainer"] .fs-hero__title {
    font-size: clamp(1.7rem, 7vw, 2.2rem);
  }
  .fs-hero__chips {
    margin-left: 0;
    max-width: none;
    justify-content: flex-start;
  }
  .fs-chip { white-space: normal; }
  .st-key-fs-gate {
    margin-top: 2vh;
    padding: 1.6rem 1.2rem 1.2rem;
  }
  .fs-gate__title { font-size: 1.45rem; }
  [data-testid="stBottomBlockContainer"] {
    padding-left: 1rem;
    padding-right: 1rem;
  }
  [data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]) {
    max-width: 92%;
    padding: 0.55rem 0.75rem;
  }
}

@media (max-width: 560px) {
  .fs-hero { border-radius: 18px; }
  .fs-cite__title { font-size: 0.88rem; }
  .fs-disclaimer { flex-direction: column; gap: 4px; }
}

/* ---------- 动效偏好 ---------- */
@media (prefers-reduced-motion: reduce) {
  *,
  *::before,
  *::after {
    animation-duration: 0.01ms !important;
    animation-iteration-count: 1 !important;
    transition-duration: 0.01ms !important;
    scroll-behavior: auto !important;
  }
}
"""


def inject_theme() -> None:
    """在 ``st.set_page_config`` 之后调用，注入深空金环全局样式。"""
    st.markdown(f"<style>{_GLOBAL_CSS}</style>", unsafe_allow_html=True)
