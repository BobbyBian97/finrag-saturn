"""管理端专属展示组件：影响说明、状态徽章、深色数据表与操作闭环。

只负责呈现层，复用 ``theme.py`` 的 ``--fs-*`` 令牌；业务与 API 调用
保留在 ``admin_app.py``。管理端更密、更工具化，但不引入第二套视觉。
"""
from __future__ import annotations

import html
from collections.abc import Sequence
from typing import Any

import streamlit as st

ADMIN_CSS = """
/* ---------- 管理端：页面标题 ---------- */
.fs-page-head { margin: 0.1rem 0 1rem; }
.fs-page-head__eyebrow {
  color: var(--fs-gold);
  font-size: 0.66rem;
  font-weight: 600;
  letter-spacing: 0.22em;
  text-transform: uppercase;
}
.fs-page-head__title {
  margin: 0.32rem 0 0;
  color: var(--fs-text);
  font-size: 1.45rem;
  font-weight: 600;
  line-height: 1.3;
  letter-spacing: -0.01em;
}
.fs-page-head__desc {
  max-width: 74ch;
  margin: 0.3rem 0 0;
  color: var(--fs-muted);
  font-size: 0.86rem;
  line-height: 1.65;
}

/* ---------- 管理端：对问答端的影响 ---------- */
.fs-impact {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  margin: 0 0 1.15rem;
  padding: 12px 15px;
  border: 1px solid var(--fs-line);
  border-left: 2px solid var(--fs-ice);
  border-radius: var(--fs-radius-card);
  background: linear-gradient(
    135deg,
    rgba(143, 183, 217, 0.075) 0%,
    rgba(11, 18, 32, 0.55) 100%
  );
}
.fs-impact__label {
  flex: 0 0 auto;
  padding: 2px 9px;
  border: 1px solid rgba(143, 183, 217, 0.3);
  border-radius: var(--fs-radius-pill);
  color: var(--fs-ice);
  font-size: 0.64rem;
  font-weight: 600;
  letter-spacing: 0.1em;
  white-space: nowrap;
}
.fs-impact__text {
  margin: 0;
  color: var(--fs-text-body);
  font-size: 0.86rem;
  line-height: 1.65;
}

/* ---------- 管理端：面板与表单分区 ---------- */
[class*="st-key-fs-panel-"] {
  margin-bottom: 1rem;
  padding: 1rem 1.1rem;
  border: 1px solid var(--fs-line);
  border-radius: var(--fs-radius-card);
  background: rgba(17, 26, 43, 0.45);
}
[class*="st-key-fs-panel-"] [data-testid="stForm"] {
  padding: 0;
  border: 0;
  background: transparent;
}
.fs-form-section {
  margin: 0.15rem 0 0.75rem;
  color: var(--fs-muted);
  font-size: 0.66rem;
  font-weight: 600;
  letter-spacing: 0.18em;
  text-transform: uppercase;
}
.fs-form-section b {
  margin-right: 0.45rem;
  color: var(--fs-gold);
  font-weight: 600;
}
.fs-form-hint {
  margin: -0.15rem 0 0.65rem;
  color: var(--fs-muted);
  font-size: 0.75rem;
  line-height: 1.55;
}

/* ---------- 管理端：状态徽章 ---------- */
.fs-badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 8px;
  border: 1px solid var(--fs-line-strong);
  border-radius: var(--fs-radius-pill);
  color: var(--fs-muted);
  font-size: 0.68rem;
  font-weight: 500;
  line-height: 1.6;
  letter-spacing: 0.04em;
  white-space: nowrap;
}
.fs-badge::before {
  content: "";
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: currentColor;
  opacity: 0.9;
}
.fs-badge--ok {
  color: var(--fs-gold-bright);
  border-color: rgba(227, 179, 83, 0.32);
  background: var(--fs-gold-soft);
}
.fs-badge--warn {
  color: var(--fs-ice);
  border-color: rgba(143, 183, 217, 0.32);
  background: var(--fs-ice-soft);
}
.fs-badge--muted {
  color: var(--fs-muted);
  border-color: var(--fs-line-strong);
  background: rgba(147, 160, 184, 0.06);
}
.fs-badge--danger {
  color: var(--fs-danger);
  border-color: rgba(229, 115, 115, 0.34);
  background: rgba(229, 115, 115, 0.08);
}
.fs-badge--ice {
  color: var(--fs-ice);
  border-color: rgba(143, 183, 217, 0.32);
  background: var(--fs-ice-soft);
}

/* ---------- 管理端：深色卡片表格 ---------- */
.fs-table-card {
  margin: 0.3rem 0 1rem;
  overflow: hidden;
  border: 1px solid var(--fs-line);
  border-radius: var(--fs-radius-card);
  background: linear-gradient(
    160deg,
    rgba(22, 33, 53, 0.72) 0%,
    rgba(11, 18, 32, 0.6) 100%
  );
}
.fs-table-card__head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  padding: 0.8rem 1rem;
  border-bottom: 1px solid var(--fs-line);
}
.fs-table-card__title {
  color: var(--fs-text);
  font-size: 0.9rem;
  font-weight: 600;
}
.fs-table-card__meta {
  color: var(--fs-muted);
  font-family: var(--fs-font-mono);
  font-size: 0.7rem;
  letter-spacing: 0.02em;
}
.fs-table-wrap { max-height: 560px; overflow: auto; }
.fs-table {
  width: 100%;
  min-width: 680px;
  border-collapse: collapse;
  font-size: 0.82rem;
}
.fs-table th {
  position: sticky;
  top: 0;
  z-index: 1;
  padding: 0.55rem 0.9rem;
  border-bottom: 1px solid var(--fs-line-strong);
  background: var(--fs-surface);
  color: var(--fs-muted);
  font-size: 0.64rem;
  font-weight: 600;
  letter-spacing: 0.14em;
  text-align: left;
  text-transform: uppercase;
  white-space: nowrap;
}
.fs-table td {
  padding: 0.62rem 0.9rem;
  border-bottom: 1px solid var(--fs-line);
  color: var(--fs-text-body);
  line-height: 1.5;
  vertical-align: top;
}
.fs-table tr:last-child td { border-bottom: 0; }
.fs-table tbody tr:hover td { background: rgba(227, 179, 83, 0.035); }
.fs-doc-title {
  color: var(--fs-text);
  font-size: 0.84rem;
  font-weight: 600;
  line-height: 1.45;
  overflow-wrap: anywhere;
}
.fs-doc-path,
.fs-mono {
  color: var(--fs-muted);
  font-family: var(--fs-font-mono);
  font-size: 0.7rem;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.fs-doc-error {
  margin-top: 2px;
  color: var(--fs-danger);
  font-size: 0.72rem;
  line-height: 1.45;
  overflow-wrap: anywhere;
}
.fs-num {
  color: var(--fs-ice);
  font-family: var(--fs-font-mono);
  font-size: 0.78rem;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.fs-context {
  max-width: 58ch;
  color: var(--fs-text-body);
  font-size: 0.8rem;
  line-height: 1.55;
  overflow-wrap: anywhere;
}
.fs-context__meta {
  margin-top: 2px;
  color: var(--fs-muted);
  font-family: var(--fs-font-mono);
  font-size: 0.68rem;
  line-height: 1.5;
}

/* ---------- 管理端：指标卡 ---------- */
.fs-statgrid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(168px, 1fr));
  gap: 10px;
  margin: 0.2rem 0 1.1rem;
}
.fs-stat {
  padding: 12px 14px;
  border: 1px solid var(--fs-line);
  border-radius: var(--fs-radius-card);
  background: linear-gradient(
    160deg,
    rgba(22, 33, 53, 0.8) 0%,
    rgba(12, 20, 34, 0.68) 100%
  );
}
.fs-stat__label {
  color: var(--fs-muted);
  font-size: 0.64rem;
  font-weight: 600;
  letter-spacing: 0.16em;
  text-transform: uppercase;
}
.fs-stat__value {
  margin-top: 5px;
  color: var(--fs-gold-bright);
  font-family: var(--fs-font-mono);
  font-size: 1.35rem;
  font-weight: 600;
  line-height: 1.2;
  font-variant-numeric: tabular-nums;
  overflow-wrap: anywhere;
}
.fs-stat__value--ice { color: var(--fs-ice); }
.fs-stat__value--danger { color: var(--fs-danger); }
.fs-stat__value--muted { color: var(--fs-muted); }
.fs-stat__hint {
  margin-top: 4px;
  color: var(--fs-muted);
  font-size: 0.72rem;
  line-height: 1.5;
}

/* ---------- 管理端：操作闭环 ---------- */
.fs-success {
  margin: 0.3rem 0 1rem;
  padding: 16px 18px 4px;
  border: 1px solid rgba(227, 179, 83, 0.28);
  border-left: 2px solid var(--fs-gold);
  border-radius: var(--fs-radius-card);
  background: linear-gradient(
    135deg,
    rgba(227, 179, 83, 0.07) 0%,
    rgba(11, 18, 32, 0.6) 100%
  );
}
.fs-success__head {
  display: flex;
  align-items: center;
  gap: 9px;
  color: var(--fs-text);
  font-size: 0.95rem;
  font-weight: 600;
}
.fs-success__tag {
  margin-left: auto;
  padding: 2px 9px;
  border: 1px solid rgba(227, 179, 83, 0.35);
  border-radius: var(--fs-radius-pill);
  color: var(--fs-gold-bright);
  font-size: 0.64rem;
  font-weight: 500;
  letter-spacing: 0.1em;
  white-space: nowrap;
}
.fs-success__body {
  margin: 0.55rem 0 0.8rem;
  color: var(--fs-text-body);
  font-size: 0.84rem;
  line-height: 1.65;
  overflow-wrap: anywhere;
}
.fs-flow {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
  gap: 10px;
  margin: 0.3rem 0 1rem;
}
.fs-flow__step {
  padding: 13px 14px;
  border: 1px solid var(--fs-line);
  border-radius: var(--fs-radius-card);
  background: rgba(17, 26, 43, 0.6);
}
.fs-flow__step--next {
  border-color: rgba(227, 179, 83, 0.3);
  background: var(--fs-gold-soft);
}
.fs-flow__num {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 1.45rem;
  padding: 0 0.35rem;
  border: 1px solid rgba(227, 179, 83, 0.32);
  border-radius: 7px;
  color: var(--fs-gold-bright);
  font-family: var(--fs-font-mono);
  font-size: 0.68rem;
  font-weight: 700;
  line-height: 1.6;
}
.fs-flow__label {
  margin-top: 7px;
  color: var(--fs-text);
  font-size: 0.84rem;
  font-weight: 600;
  line-height: 1.45;
}
.fs-flow__text {
  margin-top: 3px;
  color: var(--fs-muted);
  font-size: 0.76rem;
  line-height: 1.55;
}

/* ---------- 管理端：危险与确认 ---------- */
.fs-danger-note {
  margin: 0.5rem 0 0.7rem;
  padding: 0.6rem 0.75rem;
  border: 1px solid rgba(229, 115, 115, 0.25);
  border-left: 2px solid var(--fs-danger);
  border-radius: 10px;
  background: rgba(229, 115, 115, 0.06);
  color: var(--fs-text-body);
  font-size: 0.78rem;
  line-height: 1.6;
}
.fs-danger-note b { color: var(--fs-danger); font-weight: 600; }
.fs-confirm-note {
  margin: 0.5rem 0 0.7rem;
  padding: 0.6rem 0.75rem;
  border: 1px solid rgba(227, 179, 83, 0.22);
  border-left: 2px solid var(--fs-gold-deep);
  border-radius: 10px;
  background: var(--fs-gold-soft);
  color: var(--fs-text-body);
  font-size: 0.78rem;
  line-height: 1.6;
}
.fs-confirm-note b { color: var(--fs-gold-bright); font-weight: 600; }

/* ---------- 管理端：空态 / 警示 / 评测 ---------- */
.fs-emptycard {
  margin: 0.3rem 0 1rem;
  padding: 1.1rem 1.2rem;
  border: 1px dashed var(--fs-line-strong);
  border-radius: var(--fs-radius-card);
  background: rgba(17, 26, 43, 0.4);
}
.fs-emptycard__title {
  color: var(--fs-text);
  font-size: 0.92rem;
  font-weight: 600;
}
.fs-emptycard__text {
  margin: 0.35rem 0 0;
  color: var(--fs-muted);
  font-size: 0.82rem;
  line-height: 1.65;
}
.fs-warncard {
  margin: 0.3rem 0 1rem;
  padding: 0.9rem 1.05rem;
  border: 1px solid rgba(143, 183, 217, 0.24);
  border-left: 2px solid var(--fs-ice);
  border-radius: var(--fs-radius-card);
  background: rgba(143, 183, 217, 0.055);
}
.fs-warncard__title {
  color: var(--fs-text);
  font-size: 0.88rem;
  font-weight: 600;
}
.fs-warncard__text {
  margin: 0.35rem 0 0;
  color: var(--fs-text-body);
  font-size: 0.8rem;
  line-height: 1.6;
}
.fs-warncard__list {
  margin: 0.4rem 0 0;
  padding-left: 1.1rem;
  color: var(--fs-muted);
  font-size: 0.76rem;
  line-height: 1.6;
}
.fs-eval-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(230px, 1fr));
  gap: 12px;
  margin: 0.4rem 0 1.2rem;
}
.fs-eval-card {
  padding: 15px 16px;
  border: 1px solid var(--fs-line);
  border-left: 2px solid var(--fs-line-strong);
  border-radius: var(--fs-radius-card);
  background: linear-gradient(
    160deg,
    rgba(22, 33, 53, 0.7) 0%,
    rgba(11, 18, 32, 0.58) 100%
  );
}
.fs-eval-card__metric {
  color: var(--fs-text);
  font-size: 0.95rem;
  font-weight: 600;
}
.fs-eval-card__def {
  margin: 0.4rem 0 0.7rem;
  color: var(--fs-text-body);
  font-size: 0.79rem;
  line-height: 1.6;
}
.fs-eval-card__meta {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  padding-top: 0.55rem;
  border-top: 1px dashed var(--fs-line);
  color: var(--fs-muted);
  font-size: 0.68rem;
  line-height: 1.5;
}
.fs-eval-card__pending {
  color: var(--fs-gold);
  font-family: var(--fs-font-mono);
  font-size: 0.66rem;
  letter-spacing: 0.06em;
  white-space: nowrap;
}

/* ---------- 管理端：文档详情 / 审计详情 ---------- */
.fs-detail {
  margin: 0.3rem 0 0.8rem;
  padding: 13px 15px;
  border: 1px solid var(--fs-line);
  border-left: 2px solid rgba(227, 179, 83, 0.55);
  border-radius: var(--fs-radius-card);
  background: rgba(17, 26, 43, 0.55);
}
.fs-detail__head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  color: var(--fs-text);
  font-size: 0.9rem;
  font-weight: 600;
}
.fs-detail__meta {
  margin-top: 5px;
  color: var(--fs-muted);
  font-family: var(--fs-font-mono);
  font-size: 0.7rem;
  line-height: 1.55;
  overflow-wrap: anywhere;
}
.fs-detail__grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
  gap: 8px 16px;
  margin-top: 9px;
}
.fs-detail__item { min-width: 0; }
.fs-detail__label {
  color: var(--fs-muted);
  font-size: 0.64rem;
  font-weight: 600;
  letter-spacing: 0.12em;
  text-transform: uppercase;
}
.fs-detail__value {
  margin-top: 2px;
  color: var(--fs-text-body);
  font-size: 0.8rem;
  line-height: 1.55;
  overflow-wrap: anywhere;
}
.fs-audit-detail__q {
  margin: 0 0 0.55rem;
  color: var(--fs-text);
  font-size: 0.86rem;
  line-height: 1.65;
  overflow-wrap: anywhere;
}
.fs-audit-detail__q b { color: var(--fs-gold); font-weight: 600; }
.fs-audit-detail__row {
  display: flex;
  gap: 10px;
  padding: 4px 0;
  border-top: 1px dashed var(--fs-line);
  font-size: 0.78rem;
  line-height: 1.55;
}
.fs-audit-detail__label {
  flex: 0 0 88px;
  color: var(--fs-muted);
}
.fs-audit-detail__value {
  color: var(--fs-text-body);
  overflow-wrap: anywhere;
}

/* ---------- 管理端：侧栏导航与健康摘要 ---------- */
.fs-nav-group {
  margin: 0.9rem 0 0.35rem;
  color: var(--fs-muted);
  font-size: 0.64rem;
  font-weight: 600;
  letter-spacing: 0.2em;
  text-transform: uppercase;
}
.fs-nav-group__hint {
  margin-left: 7px;
  color: var(--fs-muted);
  font-size: 0.62rem;
  font-weight: 400;
  letter-spacing: 0.03em;
  text-transform: none;
  opacity: 0.8;
}
[class*="st-key-fs-nav-"] { margin-bottom: 2px; }
[class*="st-key-fs-nav-"] button {
  justify-content: flex-start;
  height: 2.15rem;
  border: 1px solid transparent;
  border-radius: 10px;
  background: transparent;
  color: var(--fs-text-body);
  transition: background var(--fs-ease), color var(--fs-ease),
    border-color var(--fs-ease);
}
[class*="st-key-fs-nav-"] button > div { justify-content: flex-start; }
[class*="st-key-fs-nav-"] button p {
  color: inherit;
  font-size: 0.84rem;
}
[class*="st-key-fs-nav-"] button:hover {
  border-color: rgba(227, 179, 83, 0.2);
  background: var(--fs-gold-soft);
  color: var(--fs-gold-bright);
}
.fs-health {
  margin: 0.6rem 0 0.4rem;
  padding: 11px 12px;
  border: 1px solid var(--fs-line);
  border-radius: var(--fs-radius-control);
  background: rgba(17, 26, 43, 0.55);
}
.fs-health__head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 0.55rem;
}
.fs-health__title {
  color: var(--fs-text);
  font-size: 0.78rem;
  font-weight: 600;
  letter-spacing: 0.06em;
}
.fs-health__stamp {
  color: var(--fs-muted);
  font-family: var(--fs-font-mono);
  font-size: 0.6rem;
  letter-spacing: 0.02em;
}
.fs-health__row {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  padding: 5px 0;
  border-top: 1px dashed var(--fs-line);
}
.fs-health__row:first-of-type { border-top: 0; }
.fs-health__label {
  color: var(--fs-muted);
  font-size: 0.72rem;
  line-height: 1.45;
}
.fs-health__value {
  color: var(--fs-text);
  font-family: var(--fs-font-mono);
  font-size: 0.78rem;
  line-height: 1.45;
  text-align: right;
  font-variant-numeric: tabular-nums;
}
.fs-health__dot {
  display: inline-block;
  width: 6px;
  height: 6px;
  margin-right: 5px;
  border-radius: 50%;
  background: var(--fs-muted);
  vertical-align: middle;
}
.fs-health__dot--ok { background: var(--fs-gold); }
.fs-health__dot--warn { background: var(--fs-ice); }
.fs-health__dot--bad { background: var(--fs-danger); }
.fs-health__hint {
  margin-top: 5px;
  color: var(--fs-muted);
  font-size: 0.66rem;
  line-height: 1.5;
}

/* ---------- 管理端：登录门禁补充 ---------- */
.fs-gate__notice {
  margin-top: 0.8rem;
  padding: 0.55rem 0.8rem;
  border: 1px solid rgba(227, 179, 83, 0.28);
  border-left: 2px solid var(--fs-gold);
  border-radius: 10px;
  background: var(--fs-gold-soft);
  color: var(--fs-gold-bright);
  font-size: 0.82rem;
  line-height: 1.6;
  text-align: left;
}
.fs-gate__form-hint {
  margin: 0.2rem 0 0.9rem;
  color: var(--fs-muted);
  font-size: 0.74rem;
  line-height: 1.6;
  text-align: left;
}
.fs-side-identity { margin: 0.2rem 0 0.6rem; }
.fs-side-identity__name {
  color: var(--fs-text);
  font-size: 0.9rem;
  font-weight: 600;
  line-height: 1.4;
  overflow-wrap: anywhere;
}
.fs-side-identity__meta {
  margin-top: 2px;
  color: var(--fs-muted);
  font-size: 0.7rem;
  letter-spacing: 0.04em;
}

/* ---------- 管理端：用户与安全 ---------- */
.fs-temp-pass { margin-bottom: 0.55rem; }
.fs-user-cell { min-width: 0; }
.fs-user-cell__name {
  color: var(--fs-text);
  font-size: 0.84rem;
  font-weight: 600;
  line-height: 1.45;
  overflow-wrap: anywhere;
}
.fs-user-cell__meta {
  margin-top: 2px;
  color: var(--fs-muted);
  font-family: var(--fs-font-mono);
  font-size: 0.68rem;
  line-height: 1.5;
}

/* ---------- 管理端：响应式 ---------- */
@media (max-width: 900px) {
  .fs-impact { flex-direction: column; gap: 7px; }
  .fs-impact__label { align-self: flex-start; }
  .fs-page-head__title { font-size: 1.28rem; }
  .fs-table-card__head { align-items: flex-start; flex-direction: column; gap: 3px; }
  [class*="st-key-fs-panel-"] { padding: 0.85rem 0.8rem; }
}
"""

# 解析状态：中文标签 + 徽章语义（不只依赖颜色）。
_PARSE_STATUS: dict[str, tuple[str, str]] = {
    "indexed": ("已索引", "ok"),
    "pending": ("待处理", "muted"),
    "parsing": ("解析中", "warn"),
    "indexing": ("索引中", "warn"),
    "failed": ("失败", "danger"),
}

_DATA_LEVEL: dict[str, tuple[str, str]] = {
    "public": ("公开", "ice"),
    "internal": ("内部", "muted"),
    "sensitive": ("敏感", "ok"),
}

_ACTION: dict[str, tuple[str, str]] = {
    "QUERY": ("提问", "ice"),
    "ANSWER": ("回答", "ok"),
    "REFUSAL": ("拒答", "muted"),
    "DOC_UPLOAD": ("文档接入", "ice"),
    "DOC_DELETE": ("文档删除", "danger"),
    "DOC_READ": ("文档查看", "muted"),
    "INDEX_REBUILD": ("索引重建", "ok"),
    "INDEX_READ": ("索引查看", "muted"),
    "AUTH_DENY": ("权限拒绝", "danger"),
    "AUDIT_VIEW": ("审计查看", "muted"),
    "AUTH_LOGIN": ("登录", "ok"),
    "AUTH_LOGOUT": ("退出登录", "muted"),
    "LOGIN_FAILED": ("登录失败", "danger"),
    "ACCOUNT_LOCKED": ("账号锁定", "danger"),
    "PASSWORD_CHANGE": ("修改密码", "ice"),
    "PASSWORD_RESET": ("重置密码", "warn"),
    "USER_CREATE": ("创建用户", "ice"),
    "USER_UPDATE": ("更新用户", "muted"),
    "ACCOUNT_UNLOCK": ("解锁账号", "ok"),
}

# 三权分立角色：中文名 + 展示语义。
_ROLE: dict[str, tuple[str, str]] = {
    "sysadmin": ("系统管理员", "ok"),
    "secadmin": ("安全管理员", "ice"),
    "auditor": ("安全审计员", "muted"),
}

_REFUSAL_REASON: dict[str, str] = {
    "no_evidence": "未检索到可用依据",
    "low_score": "检索相关度低于阈值",
    "generator_no_basis": "生成端未找到可引用依据",
}


def inject_admin_css() -> None:
    """在 ``theme.inject_theme()`` 之后注入管理端补充样式。"""
    st.markdown(f"<style>{ADMIN_CSS}</style>", unsafe_allow_html=True)


def esc(value: Any) -> str:
    return html.escape("" if value is None else str(value))


def _truncate(value: Any, limit: int = 120) -> str:
    text = "" if value is None else str(value)
    return text if len(text) <= limit else f"{text[: limit - 1]}…"


def _short_ts(value: Any) -> str:
    text = "" if value is None else str(value)
    if not text:
        return "—"
    return text.replace("T", " ").replace("+00:00", " UTC")


def parse_status_label(value: Any) -> tuple[str, str]:
    return _PARSE_STATUS.get(str(value or ""), (str(value or "未知"), "muted"))


def level_label(value: Any) -> tuple[str, str]:
    return _DATA_LEVEL.get(str(value or ""), (str(value or "未知"), "muted"))


def action_label(value: Any) -> tuple[str, str]:
    return _ACTION.get(str(value or ""), (str(value or "未知"), "muted"))


def refusal_reason_label(value: Any) -> str:
    code = str(value or "")
    return _REFUSAL_REASON.get(code, code or "未提供原因")


def role_label(value: Any) -> tuple[str, str]:
    return _ROLE.get(str(value or ""), (str(value or "未知角色"), "muted"))


def user_status(user: dict[str, Any]) -> tuple[str, str]:
    """账号状态：禁用 > 锁定 > 待改密 > 正常。"""
    if user.get("disabled"):
        return "禁用", "danger"
    # locked 由服务端按 locked_until 是否仍在未来计算；locked_until 仅表示
    # 历史上曾锁定（可能已到期），不能单独作为锁定依据。
    if user.get("locked"):
        return "锁定", "danger"
    if user.get("must_change_password"):
        return "待改密", "warn"
    return "正常", "ok"


def badge(label: str, tone: str = "muted") -> str:
    safe_tone = tone if tone in {"ok", "warn", "muted", "danger", "ice"} else "muted"
    return f'<span class="fs-badge fs-badge--{safe_tone}">{esc(label)}</span>'


def render_page_header(eyebrow: str, title: str, description: str) -> None:
    st.markdown(
        '<div class="fs-page-head">'
        f'<div class="fs-page-head__eyebrow">{esc(eyebrow)}</div>'
        f'<h2 class="fs-page-head__title">{esc(title)}</h2>'
        f'<p class="fs-page-head__desc">{esc(description)}</p>'
        "</div>",
        unsafe_allow_html=True,
    )


def render_impact(text: str, *, label: str = "对问答端的影响") -> None:
    st.markdown(
        '<div class="fs-impact" role="note">'
        f'<span class="fs-impact__label">{esc(label)}</span>'
        f'<p class="fs-impact__text">{esc(text)}</p>'
        "</div>",
        unsafe_allow_html=True,
    )


def render_stat_cards(items: Sequence[dict[str, str]]) -> None:
    """指标卡：label / value / hint，可选 tone（gold 默认，ice / danger / muted）。"""
    cells = []
    for item in items:
        tone = str(item.get("tone") or "")
        tone_class = f" fs-stat__value--{tone}" if tone in {"ice", "danger", "muted"} else ""
        hint = (
            f'<div class="fs-stat__hint">{esc(item["hint"])}</div>'
            if item.get("hint")
            else ""
        )
        cells.append(
            '<div class="fs-stat">'
            f'<div class="fs-stat__label">{esc(item.get("label", ""))}</div>'
            f'<div class="fs-stat__value{tone_class}">{esc(item.get("value", "—"))}</div>'
            f"{hint}</div>"
        )
    st.markdown(f'<div class="fs-statgrid">{"".join(cells)}</div>', unsafe_allow_html=True)


def render_success(*, title: str, body: str, tag: str = "已完成") -> None:
    st.markdown(
        '<div class="fs-success" role="status">'
        '<div class="fs-success__head">'
        f"<span>{esc(title)}</span>"
        f'<span class="fs-success__tag">{esc(tag)}</span>'
        "</div>"
        f'<p class="fs-success__body">{esc(body)}</p>'
        "</div>",
        unsafe_allow_html=True,
    )


def render_flow(steps: Sequence[tuple[str, str]]) -> None:
    cells = []
    for index, (label, text) in enumerate(steps, start=1):
        next_class = " fs-flow__step--next" if index == 2 else ""
        cells.append(
            f'<div class="fs-flow__step{next_class}">'
            f'<span class="fs-flow__num">{index:02d}</span>'
            f'<div class="fs-flow__label">{esc(label)}</div>'
            f'<div class="fs-flow__text">{esc(text)}</div>'
            "</div>"
        )
    st.markdown(f'<div class="fs-flow">{"".join(cells)}</div>', unsafe_allow_html=True)


def render_empty_card(title: str, text: str) -> None:
    st.markdown(
        '<div class="fs-emptycard">'
        f'<div class="fs-emptycard__title">{esc(title)}</div>'
        f'<p class="fs-emptycard__text">{esc(text)}</p>'
        "</div>",
        unsafe_allow_html=True,
    )


def render_warn_card(title: str, text: str, items: Sequence[str] = ()) -> None:
    list_html = ""
    if items:
        list_html = (
            '<ul class="fs-warncard__list">'
            + "".join(f"<li>{esc(item)}</li>" for item in items)
            + "</ul>"
        )
    st.markdown(
        '<div class="fs-warncard" role="status">'
        f'<div class="fs-warncard__title">{esc(title)}</div>'
        f'<p class="fs-warncard__text">{esc(text)}</p>'
        f"{list_html}</div>",
        unsafe_allow_html=True,
    )


def render_documents_table(documents: Sequence[dict[str, Any]]) -> None:
    rows = []
    for doc in documents:
        status_label, status_tone = parse_status_label(doc.get("parse_status"))
        level_text, level_tone = level_label(doc.get("data_level"))
        error = doc.get("error")
        error_html = (
            f'<div class="fs-doc-error">失败原因：{esc(_truncate(error, 120))}</div>'
            if error
            else ""
        )
        rows.append(
            "<tr>"
            "<td>"
            f'<div class="fs-doc-title">{esc(doc.get("title") or "未命名文档")}</div>'
            f'<div class="fs-doc-path">{esc(doc.get("source_uri") or "")}</div>'
            f"{error_html}</td>"
            f'<td><span class="fs-mono">{esc(doc.get("corpus_id") or "—")}</span></td>'
            f'<td>{esc((doc.get("format") or "—").upper())}</td>'
            f"<td>{badge(level_text, level_tone)}</td>"
            f"<td>{badge(status_label, status_tone)}</td>"
            f'<td class="fs-num">v{esc(doc.get("version", 1))}</td>'
            f'<td><span class="fs-mono">{esc(_short_ts(doc.get("created_at")))}</span></td>'
            "</tr>"
        )
    st.markdown(
        '<div class="fs-table-card">'
        '<div class="fs-table-card__head">'
        '<span class="fs-table-card__title">文档清单</span>'
        f'<span class="fs-table-card__meta">{len(documents)} 份可见文档</span>'
        "</div>"
        '<div class="fs-table-wrap"><table class="fs-table"><thead><tr>'
        "<th>文档 / 来源</th><th>语料库</th><th>格式</th><th>数据分级</th>"
        "<th>状态</th><th>版本</th><th>接入时间</th>"
        "</tr></thead><tbody>"
        f'{"".join(rows)}</tbody></table></div></div>',
        unsafe_allow_html=True,
    )


def render_users_table(users: Sequence[dict[str, Any]]) -> None:
    rows = []
    for user in users:
        role_text, role_tone = role_label(user.get("role"))
        status_text, status_tone = user_status(user)
        extra = ""
        if status_text == "锁定" and user.get("locked_until"):
            extra = (
                '<div class="fs-user-cell__meta">锁定至 '
                f"{esc(_short_ts(user.get('locked_until')))}</div>"
            )
        elif status_text == "待改密":
            extra = (
                '<div class="fs-user-cell__meta">'
                "首次登录或口令重置后须修改</div>"
            )
        rows.append(
            "<tr>"
            f'<td><div class="fs-user-cell__name">{esc(user.get("username") or "—")}</div></td>'
            f"<td>{badge(role_text, role_tone)}</td>"
            f'<td>{esc(user.get("dept") or "—")}</td>'
            f"<td>{badge(status_text, status_tone)}{extra}</td>"
            f'<td><span class="fs-mono">'
            f'{esc(_short_ts(user.get("last_login_at")))}</span></td>'
            f'<td><span class="fs-mono">'
            f'{esc(_short_ts(user.get("password_changed_at")))}</span></td>'
            "</tr>"
        )
    st.markdown(
        '<div class="fs-table-card">'
        '<div class="fs-table-card__head">'
        '<span class="fs-table-card__title">管理端账号</span>'
        f'<span class="fs-table-card__meta">{len(users)} 个账号</span>'
        "</div>"
        '<div class="fs-table-wrap"><table class="fs-table"><thead><tr>'
        "<th>用户名</th><th>角色</th><th>部门</th><th>状态</th>"
        "<th>最近登录</th><th>密码更新时间</th>"
        "</tr></thead><tbody>"
        f'{"".join(rows)}</tbody></table></div></div>',
        unsafe_allow_html=True,
    )


def render_temp_password(
    *, username: str, password: str, action: str = "创建用户"
) -> None:
    """一次性临时密码展示：明确「仅显示一次」，密码单独放入可复制的代码块。"""
    st.markdown(
        '<div class="fs-success fs-temp-pass" role="status">'
        '<div class="fs-success__head">'
        f"<span>{esc(action)}成功 · {esc(username)}</span>"
        '<span class="fs-success__tag">仅显示一次</span>'
        "</div>"
        '<p class="fs-success__body">临时密码只在本次页面打开期间显示，关闭提示或退出登录后'
        "无法再次查看。请通过安全渠道交付账号本人，并要求其首次登录后立即修改；"
        "不要通过群聊或明文邮件传递。</p>"
        "</div>",
        unsafe_allow_html=True,
    )
    st.code(password, language=None)


def render_index_table(stats: Sequence[dict[str, Any]]) -> None:
    rows = []
    for item in stats:
        phase = str(item.get("phase") or "idle")
        phase_label = {
            "indexed": "已就绪",
            "idle": "未建立",
            "partial": "部分就绪",
        }.get(phase, phase)
        phase_tone = "ok" if phase == "indexed" else ("warn" if phase == "partial" else "muted")
        corpus = str(item.get("corpus_id") or "*")
        corpus_text = "全部语料（*）" if corpus == "*" else corpus
        rows.append(
            "<tr>"
            f'<td><span class="fs-mono">{esc(corpus_text)}</span></td>'
            f'<td class="fs-num">{esc(item.get("doc_count", 0))}</td>'
            f'<td class="fs-num">{esc(item.get("chunk_count", 0))}</td>'
            f"<td>{badge(phase_label, phase_tone)}</td>"
            f'<td><span class="fs-mono">{esc(_short_ts(item.get("updated_at")))}</span></td>'
            "</tr>"
        )
    st.markdown(
        '<div class="fs-table-card">'
        '<div class="fs-table-card__head">'
        '<span class="fs-table-card__title">索引统计 · 按语料库</span>'
        f'<span class="fs-table-card__meta">{len(stats)} 条索引状态</span>'
        "</div>"
        '<div class="fs-table-wrap"><table class="fs-table"><thead><tr>'
        "<th>语料库</th><th>文档数</th><th>块数</th><th>状态</th><th>更新时间</th>"
        "</tr></thead><tbody>"
        f'{"".join(rows)}</tbody></table></div></div>',
        unsafe_allow_html=True,
    )


def audit_context(event: dict[str, Any]) -> tuple[str, str]:
    """返回（语境正文, 语境元信息），用于审计表格扫描。"""
    detail = event.get("detail") if isinstance(event.get("detail"), dict) else {}
    action = str(event.get("action") or "")
    meta_parts: list[str] = []

    if detail.get("question"):
        text = f"问题：{_truncate(detail.get('question'), 140)}"
    elif detail.get("answer"):
        text = f"回答：{_truncate(detail.get('answer'), 140)}"
    elif action == "REFUSAL":
        text = f"拒答：{refusal_reason_label(detail.get('refusal_reason'))}"
    elif action == "ANSWER":
        citations = detail.get("citation_doc_ids") or []
        text = f"回答已生成 · 引用 {len(citations)} 份文档"
    elif action == "DOC_UPLOAD":
        text = f"接入：{_truncate(detail.get('title'), 80) or event.get('resource') or '文档'}"
    elif action == "DOC_DELETE":
        text = f"删除：{_truncate(detail.get('title'), 80) or event.get('resource') or '文档'}"
    elif action == "INDEX_REBUILD":
        text = (
            f"重建索引 · {detail.get('doc_count', '—')} 份文档 / "
            f"{detail.get('chunk_count', '—')} 个块"
        )
    elif action == "AUTH_DENY":
        text = f"尝试动作：{detail.get('attempted_action') or event.get('resource') or '—'}"
    elif action in {"AUTH_LOGIN", "AUTH_LOGOUT", "LOGIN_FAILED"}:
        account = detail.get("username") or event.get("user_id") or "—"
        reason = detail.get("reason")
        text = f"账号：{account}" + (f" · {_truncate(reason, 90)}" if reason else "")
    elif action in {
        "ACCOUNT_LOCKED",
        "ACCOUNT_UNLOCK",
        "PASSWORD_CHANGE",
        "PASSWORD_RESET",
        "USER_CREATE",
        "USER_UPDATE",
    }:
        account = (
            detail.get("username")
            or detail.get("target")
            or event.get("resource")
            or "—"
        )
        text = f"账号：{account}"
    elif action == "AUDIT_VIEW":
        text = "查看审计事件"
    else:
        text = event.get("resource") or "—"

    if detail.get("ip"):
        meta_parts.append(f"IP {detail.get('ip')}")
    if detail.get("session_id"):
        meta_parts.append(f"session {str(detail.get('session_id'))[:8]}")
    latency = detail.get("latency_ms")
    if isinstance(latency, (int, float)) and latency > 0:
        meta_parts.append(f"{latency:.0f} ms")
    if detail.get("corpus_id"):
        meta_parts.append(str(detail.get("corpus_id")))
    if detail.get("data_level"):
        meta_parts.append(str(detail.get("data_level")))
    if detail.get("chunks") is not None:
        meta_parts.append(f"{detail.get('chunks')} 块")
    if action == "AUDIT_VIEW" and detail.get("filters"):
        meta_parts.append(_truncate(detail.get("filters"), 70))
    return str(text), " · ".join(meta_parts)


def render_audit_table(events: Sequence[dict[str, Any]]) -> None:
    rows = []
    for event in events:
        label, tone = action_label(event.get("action"))
        ctx, meta = audit_context(event)
        outcome = str(event.get("outcome") or "ok")
        outcome_label = {"ok": "正常", "denied": "已拒绝"}.get(outcome, outcome)
        outcome_tone = "danger" if outcome == "denied" else "muted"
        meta_html = f'<div class="fs-context__meta">{esc(meta)}</div>' if meta else ""
        rows.append(
            "<tr>"
            f'<td><span class="fs-mono">{esc(_short_ts(event.get("ts")))}</span></td>'
            f'<td><span class="fs-mono">{esc(event.get("user_id") or "—")}</span></td>'
            f"<td>{badge(label, tone)}</td>"
            f'<td><div class="fs-context">{esc(ctx)}{meta_html}</div></td>'
            f"<td>{badge(outcome_label, outcome_tone)}</td>"
            "</tr>"
        )
    st.markdown(
        '<div class="fs-table-card">'
        '<div class="fs-table-card__head">'
        '<span class="fs-table-card__title">审计事件 · 按时间倒序</span>'
        f'<span class="fs-table-card__meta">{len(events)} 条返回事件</span>'
        "</div>"
        '<div class="fs-table-wrap"><table class="fs-table"><thead><tr>'
        "<th>时间</th><th>用户</th><th>动作</th><th>问答语境 / 操作对象</th><th>结果</th>"
        "</tr></thead><tbody>"
        f'{"".join(rows)}</tbody></table></div></div>',
        unsafe_allow_html=True,
    )


def audit_detail_rows(event: dict[str, Any]) -> list[tuple[str, str]]:
    """审计事件详情（只展示接口确实返回的字段，不推断）。"""
    detail = event.get("detail") if isinstance(event.get("detail"), dict) else {}
    rows: list[tuple[str, str]] = []
    if detail.get("question"):
        rows.append(("问题", str(detail["question"])))
    if detail.get("answer"):
        rows.append(("回答", str(detail["answer"])))
    if detail.get("refusal_reason"):
        rows.append(("拒答原因", refusal_reason_label(detail["refusal_reason"])))
    citations = detail.get("citation_doc_ids")
    if isinstance(citations, list):
        cited = " · ".join(map(str, citations))
        rows.append(
            ("引用文档", f"{len(citations)} 份" + (f" · {cited}" if citations else ""))
        )
    latency = detail.get("latency_ms")
    if isinstance(latency, (int, float)) and latency > 0:
        rows.append(("耗时", f"{latency:.0f} ms"))
    if detail.get("session_id"):
        rows.append(("会话", str(detail["session_id"])))
    if detail.get("title"):
        rows.append(("标题", str(detail["title"])))
    if detail.get("corpus_id"):
        rows.append(("语料库", str(detail["corpus_id"])))
    if detail.get("format"):
        rows.append(("格式", str(detail["format"]).upper()))
    if detail.get("chunks") is not None:
        rows.append(("切片", f"{detail['chunks']} 块"))
    if detail.get("attempted_action"):
        rows.append(("尝试动作", str(detail["attempted_action"])))
    if detail.get("role") or detail.get("dept"):
        rows.append(("身份", f"{detail.get('role', '')} · {detail.get('dept', '')}".strip(" ·")))
    if detail.get("username"):
        rows.append(("账号", str(detail["username"])))
    if detail.get("target"):
        rows.append(("目标账号", str(detail["target"])))
    if detail.get("reason"):
        rows.append(("原因", str(detail["reason"])))
    if detail.get("ip"):
        rows.append(("来源 IP", str(detail["ip"])))
    if detail.get("user_agent"):
        rows.append(("User-Agent", _truncate(detail["user_agent"], 160)))
    if detail.get("filters"):
        rows.append(("筛选条件", str(detail["filters"])))
    return rows


def render_audit_detail(event: dict[str, Any]) -> None:
    rows = audit_detail_rows(event)
    detail = event.get("detail")
    question = detail.get("question") if isinstance(detail, dict) else None
    question_html = (
        f'<p class="fs-audit-detail__q"><b>问题</b> · {esc(question)}</p>'
        if question
        else ""
    )
    rows = [row for row in rows if row[0] != "问题"]
    row_html = "".join(
        '<div class="fs-audit-detail__row">'
        f'<span class="fs-audit-detail__label">{esc(label)}</span>'
        f'<span class="fs-audit-detail__value">{esc(value)}</span>'
        "</div>"
        for label, value in rows
    )
    st.markdown(
        f'<div class="fs-detail">{question_html}{row_html}</div>',
        unsafe_allow_html=True,
    )


def render_document_detail(doc: dict[str, Any]) -> None:
    status_label, status_tone = parse_status_label(doc.get("parse_status"))
    level_text, level_tone = level_label(doc.get("data_level"))
    st.markdown(
        '<div class="fs-detail">'
        '<div class="fs-detail__head">'
        f"<span>{esc(doc.get('title') or '未命名文档')}</span>"
        f"{badge(status_label, status_tone)}"
        f"{badge(level_text, level_tone)}"
        "</div>"
        f'<div class="fs-detail__meta">{esc(doc.get("source_uri") or "")}</div>'
        '<div class="fs-detail__grid">'
        '<div class="fs-detail__item"><div class="fs-detail__label">文档 ID</div>'
        f'<div class="fs-detail__value">{esc(doc.get("id") or "—")}</div></div>'
        '<div class="fs-detail__item"><div class="fs-detail__label">语料库</div>'
        f'<div class="fs-detail__value">{esc(doc.get("corpus_id") or "—")}</div></div>'
        '<div class="fs-detail__item"><div class="fs-detail__label">格式 / 版本</div>'
        '<div class="fs-detail__value">'
        f'{esc((doc.get("format") or "—").upper())} · v{esc(doc.get("version", 1))}'
        "</div></div>"
        '<div class="fs-detail__item"><div class="fs-detail__label">接入时间</div>'
        f'<div class="fs-detail__value">{esc(_short_ts(doc.get("created_at")))}</div></div>'
        "</div></div>",
        unsafe_allow_html=True,
    )
    if doc.get("error"):
        st.markdown(
            f'<div class="fs-danger-note"><b>解析失败</b> · {esc(doc.get("error"))}</div>',
            unsafe_allow_html=True,
        )


def render_eval_cards(cards: Sequence[dict[str, str]]) -> None:
    cells = []
    for card in cards:
        cells.append(
            '<div class="fs-eval-card">'
            f'<div class="fs-eval-card__metric">{esc(card.get("metric", ""))}</div>'
            f'<div class="fs-eval-card__def">{esc(card.get("definition", ""))}</div>'
            '<div class="fs-eval-card__meta">'
            f'<span>{esc(card.get("source", "数据源：评测运行（二期）"))}</span>'
            '<span class="fs-eval-card__pending">暂无数据</span>'
            "</div></div>"
        )
    st.markdown(f'<div class="fs-eval-grid">{"".join(cells)}</div>', unsafe_allow_html=True)


def render_health_summary(
    rows: Sequence[dict[str, str]], *, note: str = "摘要缓存 2 分钟 · 仅反映当前账号可见范围"
) -> None:
    row_html = []
    for row in rows:
        tone = str(row.get("tone") or "")
        dot_class = (
            f" fs-health__dot--{tone}" if tone in {"ok", "warn", "bad"} else ""
        )
        dot = f'<span class="fs-health__dot{dot_class}"></span>' if tone else ""
        row_html.append(
            '<div class="fs-health__row">'
            f'<span class="fs-health__label">{esc(row.get("label", ""))}</span>'
            f'<span class="fs-health__value">{dot}{esc(row.get("value", "—"))}</span>'
            "</div>"
        )
    st.markdown(
        '<div class="fs-health" aria-label="问答端健康摘要">'
        '<div class="fs-health__head">'
        '<span class="fs-health__title">问答端健康</span>'
        '<span class="fs-health__stamp">OBSERVED</span>'
        "</div>"
        f'{"".join(row_html)}'
        f'<div class="fs-health__hint">{esc(note)}</div>'
        "</div>",
        unsafe_allow_html=True,
    )
