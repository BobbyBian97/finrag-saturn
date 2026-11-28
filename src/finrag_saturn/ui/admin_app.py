"""管理端入口（Streamlit）：登录门禁 + 文档接入 / 语料管理 / 索引状态 /
评测看板 / 审计检索 / 用户与安全。

管理端是问答端的支撑轨道：每个页面都说明「对问答端的影响」，
关键操作给出下一步与问答端结果。全部数据仍经 REST API 获取；
三员账号通过 Bearer 会话访问 API，页面按角色双重限制。

启动：
    python -m streamlit run src/finrag_saturn/ui/admin_app.py
"""
from __future__ import annotations

import hashlib
import html
import inspect
import json
import time
from typing import Any

import streamlit as st

from finrag_saturn.config import Settings, load_app_settings
from finrag_saturn.core.ingest.formats import UPLOAD_FORMATS
from finrag_saturn.ui import browser_state, theme
from finrag_saturn.ui.api_client import api_error_message, api_request
from finrag_saturn.ui.components import admin_ui, brand
from finrag_saturn.ui.monitor_view import (
    HELP_MARKDOWN,
    build_waterfall,
    chain_flows_html,
    extract_stage_metrics,
    glossary_rows,
    metric_chart_rows,
    metric_table_rows,
    monitor_css,
    stage_overlay,
    trace_rows,
    trace_table_rows,
    waterfall_html,
)
from finrag_saturn.ui.session_vault import default_vault, ttl_seconds_from_settings

_SUPPORTED = sorted(UPLOAD_FORMATS)
_DATA_LEVELS = ("internal", "public", "sensitive")
_MANAGED_ROLES = ("sysadmin", "secadmin", "auditor")
# secadmin 管理端只可创建/管理业务账号；特权角色由运维 CLI 管理。
_SECADMIN_MANAGEABLE_ROLES = ("analyst", "guest")
# T0-4：管理 token 不再写入 JS 可读 Cookie，仅存服务端内存；
# 保留 Cookie 名仅用于清理历史遗留值（login/logout 时下发清除脚本）。
_ADMIN_COOKIE = "finrag_admin_token"
# 刷新保持登录：浏览器只存不透明 SID（会话 Cookie），token 留服务端句柄表。
# 句柄表单例必须取自被导入的库模块：Streamlit 每轮 rerun 都会重执行本入口
# 脚本，脚本内直接构造的 SessionVault 每轮都是空表（刷新必回登录页）。
_ADMIN_SESSION_COOKIE = "fs_admin_sid"
_SESSION_VAULT = default_vault()
_ACTION_OPTIONS = [
    "",
    "QUERY",
    "ANSWER",
    "REFUSAL",
    "FILE_UPLOAD",
    "DOC_UPLOAD",
    "DOC_DELETE",
    "DOC_READ",
    "INDEX_REBUILD",
    "INDEX_READ",
    "AUDIT_VIEW",
    "AUTH_DENY",
    "AUTH_LOGIN",
    "AUTH_LOGOUT",
    "LOGIN_FAILED",
    "ACCOUNT_LOCKED",
    "PASSWORD_CHANGE",
    "PASSWORD_RESET",
    "USER_CREATE",
    "USER_UPDATE",
    "ACCOUNT_UNLOCK",
    "TOTP_ENROLL",
    "TOTP_ENABLE",
    "TOTP_DISABLE",
]

_NAV_GROUPS: tuple[tuple[str, str, tuple[tuple[str, str, str], ...]], ...] = (
    (
        "供给",
        "让知识进入系统",
        (
            ("ingest", "文档接入", ":material/upload:"),
            ("documents", "语料管理", ":material/folder:"),
        ),
    ),
    ("就绪", "让知识可被检索", (("index", "索引状态", ":material/layers:"),)),
    ("质量", "证明问答可信", (("eval", "评测看板", ":material/query_stats:"),)),
    ("观测", "看清问答链路的每一步", (("monitor", "链路监控", ":material/monitoring:"),)),
    ("反馈", "回看真实问答", (("audit", "审计检索", ":material/manage_search:"),)),
    (
        "安全",
        "三员分立 · 账号治理",
        (
            ("users", "用户与安全", ":material/manage_accounts:"),
            ("totp", "双因素认证", ":material/security:"),
        ),
    ),
)

# 双层限制的前端一半：服务端按角色鉴权，UI 同时过滤导航并校验 dispatch。
# 「monitor」页可见角色必须 ⊆ api/routers/monitor.py::_VIEWER_ROLES
# （监控查看权 = sysadmin + auditor；secadmin 只管账号治理，不看链路），
# tests/test_observability.py 锚定该一致性——合并冲突时勿给 secadmin 开 monitor。
_ROLE_PAGES: dict[str, frozenset[str]] = {
    "sysadmin": frozenset({"ingest", "documents", "index", "eval", "totp", "monitor"}),
    "secadmin": frozenset({"users", "totp"}),
    "auditor": frozenset({"audit", "monitor"}),
}
_ROLE_DEFAULT_PAGE = {
    "sysadmin": "ingest",
    "secadmin": "users",
    "auditor": "audit",
}
_ROLE_HEADER = {
    "sysadmin": {
        "tagline": "维护语料与索引，让问答端持续可信",
        "chips": ("语料供给", "索引就绪", "质量评测"),
    },
    "secadmin": {
        "tagline": "守护账号与权限边界，让三员各司其职",
        "chips": ("三员分立", "账号治理", "口令策略"),
    },
    "auditor": {
        "tagline": "回看真实问答与操作留痕，验证合规",
        "chips": ("审计回看", "防篡改", "留存合规"),
    },
}

_LEVEL_OPTION_LABELS = {
    "internal": "内部 · internal",
    "public": "公开 · public",
    "sensitive": "敏感 · sensitive",
}


# ---------------------------------------------------------------------------
# 状态与通用工具
# ---------------------------------------------------------------------------
def _init_state() -> None:
    st.session_state.setdefault("admin_page", None)
    st.session_state.setdefault("admin_token", None)
    st.session_state.setdefault("admin_identity", None)
    st.session_state.setdefault("admin_expires", None)
    st.session_state.setdefault("admin_must_change", False)
    st.session_state.setdefault("admin_ingest_result", None)
    st.session_state.setdefault("admin_ingest_job", None)
    st.session_state.setdefault("admin_ingest_failure", None)
    st.session_state.setdefault("admin_rebuild_result", None)
    st.session_state.setdefault("admin_doc_status", None)
    st.session_state.setdefault("admin_audit_result", None)
    # T0-4：token 仍只留服务端；刷新恢复靠不透明 SID（admin_sid）而非 token。
    # 历史遗留的 finrag_admin_token Cookie 由登录/退出脚本移除。


def _queue_admin_cookie_clear() -> None:
    """排队清除历史遗留的管理 token Cookie（仅 delete，不再写入）。"""
    st.session_state["_admin_cookie_clear"] = True


def _queue_sid_cookie_op(mode: str, sid: str = "") -> None:
    """排队 SID Cookie 写/清脚本（回调里的 rerun 需下一轮才能下发）。"""
    st.session_state["_admin_sid_cookie_op"] = (mode, sid)


def _flush_admin_cookie_op() -> None:
    """渲染 Cookie 维护脚本；脚本随本次页面下发后由浏览器执行。"""
    if st.session_state.pop("_admin_cookie_clear", None):
        browser_state.delete_cookie(_ADMIN_COOKIE)
    op = st.session_state.pop("_admin_sid_cookie_op", None)
    if isinstance(op, tuple) and len(op) == 2:
        mode, sid = op
        if mode == "set" and sid:
            browser_state.set_cookie(_ADMIN_SESSION_COOKIE, str(sid))
        elif mode == "delete":
            browser_state.delete_cookie(_ADMIN_SESSION_COOKIE)


def _persist_admin_session(settings: Settings, token: str) -> None:
    """登录成功：服务端登记 token，浏览器只写 SID（会话 Cookie）。"""
    sid = _SESSION_VAULT.issue(
        token, ttl_seconds=ttl_seconds_from_settings(settings)
    )
    st.session_state.admin_sid = sid
    _queue_sid_cookie_op("set", sid)


def _drop_persisted_admin_session() -> None:
    """退出/失效：吊销服务端句柄并排队清除浏览器 SID Cookie。"""
    sid = str(st.session_state.pop("admin_sid", "") or "")
    if sid:
        _SESSION_VAULT.revoke(sid)
    _queue_sid_cookie_op("delete")


def _set_page(page: str) -> None:
    st.session_state.admin_page = page
    if page != "totp":
        # TOTP 绑定材料（secret/otpauth）只服务双因素页当轮 enroll→verify
        # 流程：任何离开该页的导航立即清除，防止跨页面驻留（R4 复测
        # 加固；verify/disable 成功、退出登录另有清理，main() 对 URL
        # 直达他页的场景再兜底一次）。
        st.session_state.pop("admin_totp_material", None)
    _sync_page_param(page)


def _sync_page_param(page: str) -> None:
    """把当前管理页写入 URL，刷新后回到同一页（仍按角色二次校验）。"""
    if str(st.query_params.get("page") or "") != page:
        st.query_params["page"] = page


def _set_flash(title: str, body: str, *, tag: str = "已完成") -> None:
    st.session_state["admin_flash"] = {"title": title, "body": body, "tag": tag}


def _render_flash() -> None:
    flash = st.session_state.pop("admin_flash", None)
    if isinstance(flash, dict):
        admin_ui.render_success(
            title=str(flash.get("title") or "操作完成"),
            body=str(flash.get("body") or ""),
            tag=str(flash.get("tag") or "已完成"),
        )


def _identity() -> dict[str, Any]:
    identity = st.session_state.get("admin_identity")
    return identity if isinstance(identity, dict) else {}


def _identity_username() -> str:
    return str(_identity().get("username") or "anonymous")


def _identity_role() -> str:
    return str(_identity().get("role") or "")


def _set_gate_notice(text: str) -> None:
    st.session_state["admin_gate_notice"] = text


def _render_gate_notice() -> None:
    notice = st.session_state.pop("admin_gate_notice", None)
    if notice:
        st.markdown(
            f'<div class="fs-gate__notice" role="status">{html.escape(str(notice))}</div>',
            unsafe_allow_html=True,
        )


def _clear_all_admin_state() -> None:
    for key in [item for item in st.session_state if str(item).startswith("admin_")]:
        del st.session_state[key]


def _clear_login_widget_state() -> None:
    """清空登录门表单的 widget 状态（含明文口令输入值）。

    nonce 推进后旧表单不再渲染，但孤儿键仍可能留在服务端 session_state
    （R4 复测加固）：凡离开登录门——登录成功、退出登录——都显式清除
    ``fs-login-*``（username/password/totp 三个输入框的当前值）。
    """
    for key in [item for item in st.session_state if str(item).startswith("fs-login-")]:
        del st.session_state[key]


def _abandon_totp_second_step(nonce: int) -> None:
    """「返回账号密码登录」：清除暂存口令与表单输入值后回到第一步。"""
    st.session_state.pop("admin_totp_pending", None)
    # 口令暂存与表单输入值（含口令框）一并清除：返回后需重新输入，
    # 不留任何服务端残留。
    _clear_login_widget_state()
    st.session_state["_gate_form_nonce"] = nonce + 1


def _clear_health_cache() -> None:
    _fetch_health_snapshot.clear()


def _api(
    settings: Settings,
    method: str,
    path: str,
    *,
    user: str | None = None,
    **kwargs: Any,
) -> tuple[int, Any]:
    """管理端统一 API 调用：自动注入 Bearer 会话；401 时回登录页。"""
    token = st.session_state.get("admin_token")
    status, payload = api_request(
        settings,
        method,
        path,
        user=user or _identity_username(),
        token=token,
        **kwargs,
    )
    if status == 401:
        _queue_admin_cookie_clear()
        _drop_persisted_admin_session()
        _clear_all_admin_state()
        _clear_health_cache()
        _set_gate_notice("会话已失效，请重新登录。")
        st.rerun()
    return status, payload


def _count(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


_MD_SPECIAL = frozenset("\\`*_{}[]<>#+-.!|")


def _md_text(value: str) -> str:
    """转义 Markdown 特殊字符：toast 等按 Markdown 渲染的短文本。"""
    return "".join(f"\\{ch}" if ch in _MD_SPECIAL else ch for ch in value)


def _aggregate_stats(stats: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    """优先使用「全部语料（*）」统计，避免与分语料行重复计数。"""
    if not stats:
        return None
    star = next((row for row in stats if str(row.get("corpus_id")) == "*"), None)
    if star is not None:
        return star
    phases = {str(row.get("phase") or "idle") for row in stats}
    phase = "indexed" if phases == {"indexed"} else ("partial" if phases - {"idle"} else "idle")
    updated = [str(row.get("updated_at")) for row in stats if row.get("updated_at")]
    return {
        "corpus_id": "*",
        "doc_count": sum(_count(row.get("doc_count")) for row in stats),
        "chunk_count": sum(_count(row.get("chunk_count")) for row in stats),
        "phase": phase,
        "updated_at": max(updated) if updated else None,
    }


def _phase_label(phase: Any) -> str:
    return {"indexed": "已就绪", "idle": "未建立", "partial": "部分就绪"}.get(
        str(phase or ""), str(phase or "未知")
    )


def _doc_status_options(documents: list[dict[str, Any]]) -> dict[str, int]:
    counts = {"indexed": 0, "unready": 0, "failed": 0}
    for doc in documents:
        status = str(doc.get("parse_status") or "")
        if status == "indexed":
            counts["indexed"] += 1
        elif status == "failed":
            counts["failed"] += 1
            counts["unready"] += 1
        else:
            counts["unready"] += 1
    return counts


def _doc_option_label(documents: list[dict[str, Any]]) -> Any:
    lookup = {str(doc.get("id")): doc for doc in documents}

    def _format(document_id: str) -> str:
        doc = lookup.get(str(document_id), {})
        title = str(doc.get("title") or "未命名文档")
        return f"{title} · {doc.get('corpus_id', '—')} · {str(document_id)[:8]}"

    return _format


# ---------------------------------------------------------------------------
# 登录门禁：登录 / 强制改密 / 会话校验 / 退出
# ---------------------------------------------------------------------------
def _login_error(payload: Any) -> str:
    """登录失败统一提示，不区分「账号不存在 / 口令错误 / 无管理端权限」。"""
    message = api_error_message(payload).strip()
    if not message or message in {"{}", "None"}:
        return "登录失败：用户名或密码错误，或该账号无管理端权限。"
    return message


def _handle_logout(settings: Settings) -> None:
    """退出登录：best-effort 吊销服务端会话，清空管理端状态与健康缓存。"""
    token = st.session_state.get("admin_token")
    if token:
        api_request(settings, "POST", "/api/v1/auth/logout", token=token)
    _queue_admin_cookie_clear()
    _drop_persisted_admin_session()
    _clear_all_admin_state()
    # 登录表单 widget 值（含口令输入框）一并清除，避免孤儿键驻留。
    _clear_login_widget_state()
    _clear_health_cache()
    if "page" in st.query_params:
        del st.query_params["page"]
    st.session_state["_gate_form_nonce"] = (
        int(st.session_state.get("_gate_form_nonce") or 0) + 1
    )
    _set_gate_notice("已退出登录。")
    st.rerun()


def _accept_login_payload(settings: Settings, payload: dict[str, Any]) -> None:
    """登录成功：写入会话并复位门禁表单（账号密码 / TOTP 两步共用）。"""
    identity = payload.get("user")
    st.session_state.admin_token = str(payload["token"])
    st.session_state.admin_identity = identity if isinstance(identity, dict) else {}
    st.session_state.admin_expires = payload.get("expires_at")
    st.session_state.admin_must_change = bool(
        payload.get("must_change_password")
        or (isinstance(identity, dict) and identity.get("must_change_password"))
    )
    if st.session_state.admin_must_change:
        # 改密态不落浏览器 SID（避免刷新跳过强制改密）。
        _drop_persisted_admin_session()
    else:
        _persist_admin_session(settings, str(payload["token"]))
    st.session_state.pop("admin_gate_error", None)
    # TOTP 二次输入态只服务当轮登录，成功即清除。
    st.session_state.pop("admin_totp_pending", None)
    # 登录表单 widget 值（含口令输入框）不再需要：与暂存口令同窗口清除。
    _clear_login_widget_state()
    # T0-4：token 只留服务端；此处仅清除历史遗留 Cookie。
    _queue_admin_cookie_clear()
    st.session_state["_gate_form_nonce"] = (
        int(st.session_state.get("_gate_form_nonce") or 0) + 1
    )
    _clear_health_cache()


def _submit_login(settings: Settings) -> None:
    """登录表单回调：先于 rerun 写入会话，成功时不再重绘登录页。

    登录若写在表单渲染之后，提交触发的 rerun 会先下发一份新的登录卡片，
    随后 ``st.rerun()`` 中止本轮；被中止的一轮不会被前端清理，旧卡片
    重建后即出现双登录表单。
    """
    nonce = int(st.session_state.get("_gate_form_nonce") or 0)
    name = str(st.session_state.get(f"fs-login-username-{nonce}") or "").strip()
    password = str(st.session_state.get(f"fs-login-password-{nonce}") or "")
    if not name or not password:
        st.session_state["admin_gate_error"] = "请输入用户名和密码。"
        return
    status, payload = api_request(
        settings,
        "POST",
        "/api/v1/auth/login",
        json={"username": name, "password": password},
    )
    if status == 200 and isinstance(payload, dict) and payload.get("token"):
        _accept_login_payload(settings, payload)
        return
    if (
        status == 401
        and isinstance(payload, dict)
        and payload.get("code") == "totp_required"
    ):
        # 口令已验证、账号启用 TOTP：进入动态码二次输入。口令仅暂存于
        # 服务端 session_state（不下发浏览器），完成/失败即清除。
        #
        # 【安全取舍（R4 复测记录）】登录 API 协议要求第二次调用携带
        # username+password+totp_code，服务端无「口令已验证」的一次性
        # 凭据机制；在「不改登录协议、不引入新依赖」的约束下，二次
        # 调用必须有明文口令，故此处保留暂存。残余风险与缓解：
        # - 明文口令在 Streamlit 服务端 session_state 存活至二次提交
        #   完成（与已存的 admin_token 同一暴露面，均不进浏览器）；
        # - 清理路径全覆盖：登录成功（_accept_login_payload）、用户点
        #   「返回账号密码登录」（_abandon_totp_second_step）、退出登录
        #   （_clear_all_admin_state 清全部 admin_* 键）、以及非 TOTP 类
        #   失败（口令变更/锁定）；同时清理路径都会连带清除 fs-login-*
        #   表单 widget 值（含口令输入框的孤儿键）；
        # - 仅 invalid_totp/totp_required 保留暂存以便重试动态码，
        #   每次重试都受服务端锁定阈值约束，不可无限盲试。
        st.session_state["admin_totp_pending"] = {
            "username": name,
            "password": password,
        }
        st.session_state.pop("admin_gate_error", None)
        return
    st.session_state["admin_gate_error"] = _login_error(payload)


def _submit_totp_login(settings: Settings) -> None:
    """TOTP 二次登录回调：携带暂存口令 + 动态码完成登录。"""
    pending = st.session_state.get("admin_totp_pending")
    pending = pending if isinstance(pending, dict) else {}
    nonce = int(st.session_state.get("_gate_form_nonce") or 0)
    code = str(st.session_state.get(f"fs-login-totp-{nonce}") or "").strip()
    if not pending.get("username") or not code:
        st.session_state["admin_gate_error"] = "请输入验证器中的 6 位动态验证码。"
        return
    status, payload = api_request(
        settings,
        "POST",
        "/api/v1/auth/login",
        json={
            "username": str(pending["username"]),
            "password": str(pending.get("password") or ""),
            "totp_code": code,
        },
    )
    if status == 200 and isinstance(payload, dict) and payload.get("token"):
        _accept_login_payload(settings, payload)
        return
    if (
        status == 401
        and isinstance(payload, dict)
        and payload.get("code") in {"totp_required", "invalid_totp"}
    ):
        # 动态码错/重放：保留二次输入态，输入新码即可重试。
        st.session_state["admin_gate_error"] = (
            api_error_message(payload).strip() or "动态口令错误或已失效，请重试。"
        )
        return
    # 其余失败（口令已变更/账号锁定等）：退回账号密码表单，同时清除
    # 暂存口令（不再保留二次输入态）。
    st.session_state.pop("admin_totp_pending", None)
    st.session_state["admin_gate_error"] = _login_error(payload)


def _render_login_page(settings: Settings) -> None:
    _left, center, _right = st.columns([1, 1.15, 1])
    with center:
        with st.container(key="fs-gate"):
            st.markdown(
                '<div class="fs-gate fs-gate--console">'
                f'{brand.mark_img(css_class="fs-gate__mark", alt="FinRAG Saturn 品牌符号")}'
                '<div class="fs-gate__eyebrow">ADMIN CONSOLE · ACCESS CONTROL</div>'
                '<h1 class="fs-gate__title">FinRAG '
                '<span class="fs-gate__accent">Saturn</span></h1>'
                '<p class="fs-gate__text">管理端仅面向授权人员。'
                "<br/>请使用三员账号登录，登录与账号操作均记入安全审计。</p>"
                "</div>",
                unsafe_allow_html=True,
                anchors=False,
            )
            _render_gate_notice()
            nonce = int(st.session_state.get("_gate_form_nonce") or 0)
            error = st.session_state.pop("admin_gate_error", None)
            totp_pending = st.session_state.get("admin_totp_pending")
            if isinstance(totp_pending, dict):
                # 第二步：账号口令已验证，等待动态码（RFC 6238，T3）。
                pending_name = html.escape(
                    str(totp_pending.get("username") or "")
                )
                st.markdown(
                    '<div class="fs-gate__eyebrow">MFA · TOTP SECOND STEP</div>'
                    f'<p class="fs-gate__text">账号 <b>{pending_name}</b> '
                    "已启用双因素认证。请打开验证器 App，输入当前的 6 位"
                    "动态验证码完成登录。</p>",
                    unsafe_allow_html=True,
                    anchors=False,
                )
                with st.form(f"fs_admin_totp_form_{nonce}", border=False):
                    st.text_input(
                        "动态验证码",
                        placeholder="6 位动态验证码",
                        key=f"fs-login-totp-{nonce}",
                        label_visibility="collapsed",
                    )
                    st.form_submit_button(
                        "验证并登录",
                        type="primary",
                        width="stretch",
                        on_click=_submit_totp_login,
                        args=(settings,),
                    )
                if st.button(
                    "返回账号密码登录",
                    key=f"fs-login-totp-back-{nonce}",
                    type="tertiary",
                    width="stretch",
                ):
                    _abandon_totp_second_step(nonce)
                    st.rerun()
            else:
                with st.form(f"fs_admin_login_form_{nonce}", border=False):
                    st.text_input(
                        "用户名",
                        placeholder="用户名",
                        key=f"fs-login-username-{nonce}",
                        label_visibility="collapsed",
                    )
                    st.text_input(
                        "密码",
                        type="password",
                        placeholder="密码",
                        key=f"fs-login-password-{nonce}",
                        label_visibility="collapsed",
                    )
                    st.form_submit_button(
                        "登录管理端",
                        type="primary",
                        width="stretch",
                        on_click=_submit_login,
                        args=(settings,),
                    )
            if error:
                st.markdown(
                    f'<div class="fs-gate__error" role="alert">{html.escape(str(error))}</div>',
                    unsafe_allow_html=True,
                )
            session_hours = getattr(settings, "auth_session_hours", 8)
            idle_minutes = getattr(settings, "auth_idle_minutes", 30)
            st.markdown(
                f'<div class="fs-gate__hint">会话最长 {session_hours} 小时 · '
                f"空闲 {idle_minutes} 分钟自动退出 · 连续登录失败将临时锁定账号</div>",
                unsafe_allow_html=True,
            )


def _submit_change_password(settings: Settings) -> None:
    """改密表单回调：成功或会话失效时先清状态，rerun 后不再重绘表单。"""
    token = st.session_state.get("admin_token")
    nonce = int(st.session_state.get("_change_form_nonce") or 0)
    old_password = str(st.session_state.get(f"fs-change-old-{nonce}") or "")
    new_password = str(st.session_state.get(f"fs-change-new-{nonce}") or "")
    confirm_password = str(st.session_state.get(f"fs-change-confirm-{nonce}") or "")
    if not old_password or not new_password or not confirm_password:
        st.session_state["admin_change_error"] = "请完整填写当前密码、新密码与确认新密码。"
        return
    if new_password != confirm_password:
        st.session_state["admin_change_error"] = "两次输入的新密码不一致。"
        return
    if new_password == old_password:
        st.session_state["admin_change_error"] = "新密码不能与当前密码相同。"
        return
    if not token:
        return
    status, payload = api_request(
        settings,
        "POST",
        "/api/v1/auth/change-password",
        token=token,
        json={"old_password": old_password, "new_password": new_password},
    )
    if status == 200 and isinstance(payload, dict) and payload.get("ok"):
        _queue_admin_cookie_clear()
        _clear_all_admin_state()
        _clear_health_cache()
        st.session_state["_change_form_nonce"] = nonce + 1
        st.session_state["_gate_form_nonce"] = (
            int(st.session_state.get("_gate_form_nonce") or 0) + 1
        )
        _set_gate_notice("密码已更新，请使用新密码重新登录。")
        return
    if status == 401:
        _clear_all_admin_state()
        _set_gate_notice("会话已失效，请重新登录。")
        return
    st.session_state["admin_change_error"] = (
        api_error_message(payload).strip() or "修改密码失败，请稍后重试。"
    )


def _render_change_password_page(settings: Settings) -> None:
    token = st.session_state.get("admin_token")
    if not token:
        _render_login_page(settings)
        return
    username = str(_identity().get("username") or "—")
    _left, center, _right = st.columns([1, 1.15, 1])
    with center:
        with st.container(key="fs-gate"):
            st.markdown(
                '<div class="fs-gate fs-gate--console">'
                f'{brand.mark_img(css_class="fs-gate__mark", alt="FinRAG Saturn 品牌符号")}'
                '<div class="fs-gate__eyebrow">SECURITY · PASSWORD ROTATION</div>'
                '<h1 class="fs-gate__title">请设置<span class="fs-gate__accent">新密码</span></h1>'
                f'<p class="fs-gate__text">账号 {html.escape(username)} 首次登录、口令过期或'
                "已被重置，必须先修改密码才能进入管理端。</p>"
                "</div>",
                unsafe_allow_html=True,
                anchors=False,
            )
            st.markdown(
                '<p class="fs-gate__form-hint">新口令至少 12 位，包含大写、小写、数字、'
                "特殊字符中的至少 3 类；不得包含用户名，且不能与最近 5 次口令相同。"
                "修改成功后所有会话将失效，需要重新登录。</p>",
                unsafe_allow_html=True,
            )
            nonce = int(st.session_state.get("_change_form_nonce") or 0)
            error = st.session_state.pop("admin_change_error", None)
            with st.form(f"fs_admin_change_form_{nonce}", border=False):
                st.text_input(
                    "当前密码",
                    type="password",
                    placeholder="当前密码",
                    key=f"fs-change-old-{nonce}",
                    label_visibility="collapsed",
                )
                st.text_input(
                    "新密码",
                    type="password",
                    placeholder="新密码",
                    key=f"fs-change-new-{nonce}",
                    label_visibility="collapsed",
                )
                st.text_input(
                    "确认新密码",
                    type="password",
                    placeholder="再次输入新密码",
                    key=f"fs-change-confirm-{nonce}",
                    label_visibility="collapsed",
                )
                st.form_submit_button(
                    "修改密码并重新登录",
                    type="primary",
                    width="stretch",
                    on_click=_submit_change_password,
                    args=(settings,),
                )
            if error:
                st.markdown(
                    f'<div class="fs-gate__error" role="alert">{html.escape(str(error))}</div>',
                    unsafe_allow_html=True,
                )
            if st.button(
                "取消并退出登录",
                type="tertiary",
                width="stretch",
                key="fs-change-cancel",
            ):
                _handle_logout(settings)
            st.markdown(
                '<div class="fs-gate__hint">修改密码与登录失败均写入安全审计</div>',
                unsafe_allow_html=True,
            )


def _verify_identity(settings: Settings) -> bool:
    """校验缓存会话；401/403 清状态回登录，网络失败沿用缓存身份。"""
    token = st.session_state.get("admin_token")
    if not token:
        return False
    status, payload = api_request(settings, "GET", "/api/v1/auth/me", token=token)
    if status in (401, 403):
        _queue_admin_cookie_clear()
        _drop_persisted_admin_session()
        _clear_all_admin_state()
        _clear_health_cache()
        _set_gate_notice("会话已失效，请重新登录。")
        st.rerun()
        return False
    if status == 200 and isinstance(payload, dict):
        st.session_state.admin_identity = payload
        st.session_state.admin_must_change = bool(payload.get("must_change_password"))
    return True


def _restore_browser_session(settings: Settings) -> bool:
    """刷新后按浏览器 SID 恢复登录态；token 只从服务端句柄表取。

    未知/过期 SID 或角色不符（非三员）一律吊销并清 Cookie，回登录门。
    恢复后仍走 ``_verify_identity`` 复核，避免句柄内 token 已被服务端撤销。
    """
    sid = browser_state.read_cookie(_ADMIN_SESSION_COOKIE)
    if not sid:
        return False
    token = _SESSION_VAULT.resolve(sid)
    if token is None:
        browser_state.delete_cookie(_ADMIN_SESSION_COOKIE)
        return False
    status, payload = api_request(settings, "GET", "/api/v1/auth/me", token=token)
    if status in (401, 403):
        _SESSION_VAULT.revoke(sid)
        browser_state.delete_cookie(_ADMIN_SESSION_COOKIE)
        return False
    if status != 200 or not isinstance(payload, dict):
        # API 暂不可达/异常响应：不吊销句柄，下次刷新仍可恢复。
        return False
    if str(payload.get("role") or "") not in _MANAGED_ROLES:
        _SESSION_VAULT.revoke(sid)
        browser_state.delete_cookie(_ADMIN_SESSION_COOKIE)
        return False
    st.session_state.admin_token = token
    st.session_state.admin_identity = payload
    st.session_state.admin_sid = sid
    st.session_state.admin_must_change = bool(payload.get("must_change_password"))
    return True


def _require_login(settings: Settings) -> bool:
    """门禁：无 token 先按 SID 恢复，再回登录页；强制改密优先于业务页面。"""
    if not st.session_state.get("admin_token"):
        if not _restore_browser_session(settings):
            _render_login_page(settings)
            return False
    if not st.session_state.get("admin_must_change"):
        _verify_identity(settings)
    if st.session_state.get("admin_must_change"):
        _render_change_password_page(settings)
        return False
    return True


# ---------------------------------------------------------------------------
# 侧栏：紧凑品牌 + 分组导航 + 问答端健康
# ---------------------------------------------------------------------------
@st.cache_data(ttl=120, show_spinner=False)
def _fetch_health_snapshot(
    api_base_url: str, timeout: float, token: str
) -> dict[str, Any]:
    """问答端健康摘要：只取现有 API，失败时保留状态码供界面标注占位。"""
    settings = Settings(api_base_url=api_base_url, timeout=timeout)
    doc_status, documents = api_request(
        settings, "GET", "/api/v1/documents", token=token
    )
    index_status, stats = api_request(
        settings, "GET", "/api/v1/index/stats", token=token
    )
    return {
        "documents": {
            "status": doc_status,
            "payload": documents if isinstance(documents, list) else None,
        },
        "index": {
            "status": index_status,
            "payload": stats if isinstance(stats, list) else None,
        },
    }


def _render_health(settings: Settings, token: str) -> None:
    snapshot = _fetch_health_snapshot(settings.api_base_url, settings.timeout, token)
    doc_info = snapshot.get("documents") or {}
    index_info = snapshot.get("index") or {}

    documents = doc_info.get("payload") if doc_info.get("status") == 200 else None
    stats = index_info.get("payload") if index_info.get("status") == 200 else None

    rows: list[dict[str, str]] = []
    if isinstance(documents, list):
        corpora = {str(doc.get("corpus_id") or "") for doc in documents}
        rows.append(
            {
                "label": "语料 / 文档",
                "value": f"{len(corpora)} / {len(documents)}",
                "tone": "ok" if documents else "warn",
                "hint": "当前账号可见范围",
            }
        )
    else:
        rows.append(
            {
                "label": "语料 / 文档",
                "value": "读取失败",
                "tone": "bad",
                "hint": "文档 API 不可达或无权限",
            }
        )

    if isinstance(stats, list):
        aggregate = _aggregate_stats(stats)
        chunks = _count(aggregate.get("chunk_count")) if aggregate else 0
        if not aggregate or chunks == 0:
            rows.append(
                {
                    "label": "索引",
                    "value": "未建立",
                    "tone": "warn",
                    "hint": "问答端暂无可检索内容",
                }
            )
        else:
            indexed = (
                sum(1 for doc in documents if doc.get("parse_status") == "indexed")
                if isinstance(documents, list)
                else None
            )
            total = len(documents) if isinstance(documents, list) else None
            if total is not None and indexed is not None and indexed < total:
                value, tone = "部分就绪", "warn"
                hint = f"{chunks:,} 块 · {total - indexed} 份文档未索引"
            else:
                value, tone = _phase_label(aggregate.get("phase")), "ok"
                hint = f"{chunks:,} 块"
                if total is not None and indexed is not None:
                    hint += f" · {indexed} 份文档已索引"
            rows.append({"label": "索引", "value": value, "tone": tone, "hint": hint})
    elif index_info.get("status") != 200:
        rows.append(
            {
                "label": "索引",
                "value": "读取失败",
                "tone": "bad",
                "hint": "索引 API 不可达或无权限",
            }
        )
    else:
        rows.append(
            {
                "label": "索引",
                "value": "—",
                "tone": "warn",
                "hint": "索引 API 返回异常，暂无法展示",
            }
        )

    # 拒答率依赖审计接口，而审计查询本身会写入 AUDIT_VIEW 留痕；
    # 为避免打开管理端就污染审计日志，这里不自动查询，也不伪造占位指标。
    admin_ui.render_health_summary(
        rows,
        note=(
            "缓存 2 分钟 · 基于文档与索引 API · 当前账号可见范围；"
            "拒答率由安全审计员在审计检索中查看"
        ),
    )
    if st.button(
        "刷新健康摘要",
        icon=":material/refresh:",
        type="tertiary",
        width="stretch",
        key="fs-health-refresh",
    ):
        _clear_health_cache()
        st.rerun()


def _render_sidebar(settings: Settings, role: str, token: str) -> None:
    with st.sidebar:
        brand.render_compact_brand(subtitle="管理端 · 支撑轨道", variant="console")
        identity = _identity()
        username = str(identity.get("username") or "—")
        role_text, _ = admin_ui.role_label(role)
        dept = str(identity.get("dept") or "").strip()
        meta = role_text + (f" · {dept}" if dept else "")
        st.markdown(
            '<div class="fs-session-current">'
            '<span class="fs-session-current__dot"></span>'
            "<div>"
            f'<div class="fs-session-current__title">{html.escape(username)}</div>'
            f'<div class="fs-session-current__meta">{html.escape(meta)}</div>'
            "</div></div>",
            unsafe_allow_html=True,
        )
        if st.button(
            "退出登录",
            icon=":material/logout:",
            type="tertiary",
            width="stretch",
            key="fs-admin-logout",
        ):
            _handle_logout(settings)

        allowed = _ROLE_PAGES.get(role, frozenset())
        current = st.session_state.get("admin_page")
        active_styles: list[str] = []
        for group, hint, items in _NAV_GROUPS:
            visible = [item for item in items if item[0] in allowed]
            if not visible:
                continue
            st.markdown(
                f'<div class="fs-nav-group">{html.escape(group)}'
                f'<span class="fs-nav-group__hint">{html.escape(hint)}</span></div>',
                unsafe_allow_html=True,
            )
            for page_key, label, icon in visible:
                with st.container(key=f"fs-nav-{page_key}"):
                    st.button(
                        label,
                        key=f"fs-nav-btn-{page_key}",
                        icon=icon,
                        width="stretch",
                        on_click=_set_page,
                        args=(page_key,),
                    )
                if page_key == current:
                    active_styles.append(
                        f".st-key-fs-nav-{page_key} button {{"
                        " border-color: var(--fs-admin-accent-line);"
                        " background: var(--fs-admin-accent-soft);"
                        " color: var(--fs-ice);"
                        " box-shadow: inset 2px 0 0 var(--fs-ice);"
                        " }"
                    )
        if active_styles:
            st.markdown(
                f"<style>{''.join(active_styles)}</style>", unsafe_allow_html=True
            )

        if role == "sysadmin":
            st.divider()
            _render_health(settings, token)
        st.markdown(
            f'<div class="fs-side-foot">API · '
            f"<b>{html.escape(settings.api_base_url)}</b></div>",
            unsafe_allow_html=True,
        )


# ---------------------------------------------------------------------------
# 文档接入（供给）
# ---------------------------------------------------------------------------
def _ingest_job_active() -> bool:
    """session_state 中的在飞接入任务标志：用于禁用提交按钮直到终态。"""
    return isinstance(st.session_state.get("admin_ingest_job"), dict)


def _start_ingest_job(payload: dict[str, Any], *, form_nonce: int) -> None:
    """记录异步接入任务并清空上一轮结果，随后由页面轮询终态。"""
    st.session_state.admin_ingest_result = None
    st.session_state.admin_ingest_failure = None
    st.session_state.admin_ingest_dup = None
    st.session_state["admin_ingest_completed_meta"] = None
    st.session_state["admin_ingest_job"] = {
        "id": str(payload.get("id") or ""),
        "title": str(payload.get("title") or "未命名文档"),
        "corpus_id": str(payload.get("corpus_id") or "—"),
        "source_uri": str(payload.get("source_uri") or "—"),
        "parse_status": str(payload.get("parse_status") or "pending"),
        "deduplicated": bool(payload.get("deduplicated")),
        "started_at": time.monotonic(),
        "poll_failures": 0,
    }
    st.session_state.admin_ingest_form_nonce = form_nonce + 1
    _clear_health_cache()


def _find_duplicate_upload(
    settings: Settings,
    user: str,
    *,
    corpus_id: str,
    uploaded: Any,
) -> dict[str, Any] | None:
    """检测同语料库内的同名文件：内容未变化（sha256 一致）或已更新。

    前置检查失败（网络/权限异常）时返回 None，不阻塞正常接入。
    """
    filename = str(getattr(uploaded, "name", "") or "")
    if not filename:
        return None
    digest = hashlib.sha256(uploaded.getvalue()).hexdigest()
    status, payload = _api(
        settings,
        "GET",
        "/api/v1/documents",
        user=user,
        params={"corpus_id": corpus_id},
    )
    if status != 200 or not isinstance(payload, list):
        return None
    same_name = [
        doc
        for doc in payload
        if isinstance(doc, dict)
        and str(doc.get("corpus_id") or "") == corpus_id
        and str(doc.get("original_name") or "").casefold() == filename.casefold()
    ]
    if not same_name:
        return None
    same_name.sort(
        key=lambda doc: (
            str(doc.get("parse_status") or "") == "indexed",
            _count(doc.get("version")),
            str(doc.get("created_at") or ""),
        ),
        reverse=True,
    )
    indexed = [
        doc for doc in same_name if doc.get("parse_status") == "indexed"
    ]
    unchanged = next(
        (doc for doc in indexed if doc.get("sha256") == digest), None
    )
    if unchanged is None and not indexed:
        # 同名文档尚未成功索引：同内容按「重试」直接提交，不打扰用户。
        if any(doc.get("sha256") == digest for doc in same_name):
            return None
    doc = unchanged or same_name[0]
    return {
        "kind": "unchanged" if unchanged is not None else "updated",
        "filename": filename,
        "corpus_id": corpus_id,
        "sha256": digest,
        "count": len(same_name),
        "doc": {
            "id": str(doc.get("id") or ""),
            "title": str(doc.get("title") or "未命名文档"),
            "version": _count(doc.get("version")) or 1,
            "parse_status": str(doc.get("parse_status") or ""),
        },
    }


def _submit_upload_ingest(
    settings: Settings,
    user: str,
    uploaded: Any,
    *,
    corpus_id: str,
    title: str,
    data_level: str,
    form_nonce: int,
) -> tuple[bool, str]:
    """上传文件并提交异步接入；成功时启动任务轮询并返回 (True, "")。"""
    size = getattr(uploaded, "size", None)
    if size is None:
        size = len(uploaded.getvalue())
    if size > settings.max_upload_bytes:
        return (
            False,
            "文件超过大小上限："
            f"{size:,} / {settings.max_upload_bytes:,} 字节。",
        )
    status, payload = _api(
        settings,
        "POST",
        "/api/v1/files",
        user=user,
        files={
            "file": (
                uploaded.name,
                uploaded.getvalue(),
                uploaded.type or "application/octet-stream",
            )
        },
    )
    if status != 200 or not isinstance(payload, dict):
        return False, f"上传失败：{api_error_message(payload)}"
    file_id = str(payload.get("file_id") or "")
    doc_status, doc_payload = _api(
        settings,
        "POST",
        "/api/v1/documents/async",
        user=user,
        json={
            "file_id": file_id,
            "corpus_id": corpus_id,
            "title": title or None,
            "data_level": data_level,
        },
    )
    if doc_status == 202 and isinstance(doc_payload, dict):
        _start_ingest_job(doc_payload, form_nonce=form_nonce)
        return True, ""
    return (
        False,
        f"文件已保存(file_id={file_id})，提交接入失败："
        f"{api_error_message(doc_payload)}",
    )


def _render_ingest_failure() -> None:
    failure = st.session_state.get("admin_ingest_failure")
    if not isinstance(failure, dict):
        return
    error_type = str(failure.get("error_type") or "Unknown")
    error = str(failure.get("error") or "未提供失败原因")
    preserved = bool(failure.get("preserved_previous"))
    if preserved:
        title = "本次重提失败，已保留上一成功版本"
        body = f"失败类型：{error_type}；原因：{error}"
        hints = (
            f"文档：{failure.get('title') or '未命名文档'}"
            f" · 语料库 {failure.get('corpus_id') or '—'}",
            "旧版本与其切片未被删除，问答端仍可检索上一成功版本；"
            "修正来源或文件后可重新提交，系统不会自动重试。",
        )
    else:
        title = "接入失败"
        body = f"失败类型：{error_type}；原因：{error}"
        hints = (
            f"文档：{failure.get('title') or '未命名文档'}"
            f" · 语料库 {failure.get('corpus_id') or '—'}",
            "修正来源或文件后可重新提交；重新提交会复用文档 ID 并递增版本，"
            "系统不会自动重试。",
        )
    admin_ui.render_warn_card(title, body, hints)
    if st.button(
        "关闭失败提示",
        type="tertiary",
        width="stretch",
        key="fs-ingest-failure-dismiss",
    ):
        st.session_state.admin_ingest_failure = None
        st.rerun()


@st.fragment(run_every="2s")
def _poll_ingest_job(settings: Settings, user: str) -> None:
    """每 2 秒轮询状态；连续失败或手动停止时只停 UI 轮询，后台任务继续。"""
    job = st.session_state.get("admin_ingest_job")
    if not isinstance(job, dict):
        return
    document_id = str(job.get("id") or "")
    if not document_id:
        st.session_state.admin_ingest_job = None
        return
    if "started_at" not in job:
        # 兼容旧会话：从首次轮询开始计耗时。
        job["started_at"] = time.monotonic()
        job["poll_failures"] = 0
        st.session_state["admin_ingest_job"] = job

    status, payload = _api(
        settings,
        "GET",
        f"/api/v1/documents/{document_id}/status",
        user=user,
    )
    if status == 404:
        st.session_state.admin_ingest_job = None
        st.session_state.admin_ingest_failure = {
            "title": job.get("title"),
            "corpus_id": job.get("corpus_id"),
            "error_type": "NotFoundError",
            "error": "文档已不存在（可能已在「语料管理」中删除）。",
        }
        st.rerun(scope="app")
        return
    if status != 200 or not isinstance(payload, dict):
        # 网络或服务异常：有限重试；连续 5 次失败停止轮询并恢复提交按钮。
        failures = _count(job.get("poll_failures")) + 1
        job["poll_failures"] = failures
        st.session_state["admin_ingest_job"] = job
        if failures >= 5:
            st.session_state.admin_ingest_job = None
            st.session_state.admin_ingest_failure = {
                "title": job.get("title"),
                "corpus_id": job.get("corpus_id"),
                "error_type": "StatusPollingError",
                "error": (
                    f"连续 {failures} 次状态查询失败（HTTP {status}）："
                    f"{api_error_message(payload)}；已停止页面轮询，"
                    "后台任务可能仍在执行。"
                ),
            }
            _clear_health_cache()
            st.rerun(scope="app")
            return
        admin_ui.render_warn_card(
            "正在接入 · 状态暂时不可读",
            f"第 {failures}/5 次查询失败，HTTP {status}：{api_error_message(payload)}",
            ("连续 5 次失败将停止轮询并恢复提交按钮；不会自动重新提交。",),
        )
        return

    job["poll_failures"] = 0
    state = str(payload.get("parse_status") or "pending")
    if state == "indexed" and payload.get("error"):
        # 重提在解析阶段失败：旧成功版本仍在（status 回到 indexed），本次错误可查。
        st.session_state.admin_ingest_job = None
        st.session_state.admin_ingest_failure = {
            **payload,
            "preserved_previous": True,
        }
        _clear_health_cache()
        st.rerun(scope="app")
        return
    if state == "indexed":
        started_at = job.get("started_at")
        elapsed = (
            max(0.0, time.monotonic() - float(started_at))
            if isinstance(started_at, (int, float))
            else None
        )
        st.session_state.admin_ingest_job = None
        st.session_state.admin_ingest_result = payload
        st.session_state["admin_ingest_completed_meta"] = {
            "fresh": True,
            "elapsed_seconds": elapsed,
            "deduplicated": bool(job.get("deduplicated")),
        }
        _clear_health_cache()
        st.rerun(scope="app")
        return
    if state == "failed":
        st.session_state.admin_ingest_job = None
        st.session_state.admin_ingest_failure = payload
        _clear_health_cache()
        st.rerun(scope="app")
        return

    job["parse_status"] = state
    job["title"] = str(payload.get("title") or job.get("title") or "未命名文档")
    st.session_state["admin_ingest_job"] = job
    status_label, _ = admin_ui.parse_status_label(state)
    dedupe_note = (
        "服务端识别为重复提交，复用同一文档、不会重复解析。"
        if job.get("deduplicated")
        else ""
    )
    admin_ui.render_success(
        title=f"已提交：{job['title']}",
        tag=f"状态 · {status_label}",
        body=(
            f"语料库 {job.get('corpus_id')} · 来源 {job.get('source_uri')}。"
            "后台单 worker 正在接入（pending → parsing → indexing），"
            f"页面每 2 秒自动刷新。{dedupe_note}"
        ),
    )
    admin_ui.render_flow(
        (
            ("pending 待处理", "文档已登记，等待后台 worker 接取。"),
            ("parsing → indexing", "解析抽取文本后切片，并写入检索索引。"),
            ("indexed / failed", "完成后展示结果；失败会显示错误类型与原因。"),
        )
    )
    started_at = float(job.get("started_at") or time.monotonic())
    if time.monotonic() - started_at > 600:
        st.caption(
            "耗时较长，可继续等待或稍后查看；后台任务不受页面轮询影响。"
        )
    with st.container(key="fs-stop-wait"):
        col_note, col_action = st.columns(
            [2.45, 1], gap="small", vertical_alignment="center"
        )
        with col_note:
            st.markdown(
                '<div class="fs-stop-wait__note" role="note">'
                '<span class="fs-stop-wait__dot" aria-hidden="true"></span>'
                "<p><b>仅停止本页轮询</b>：后台接入任务会继续执行，"
                "可稍后在「语料管理」查看该文档状态与结果。</p>"
                "</div>",
                unsafe_allow_html=True,
            )
        with col_action:
            if st.button(
                "停止等待",
                icon=":material/visibility_off:",
                type="secondary",
                width="stretch",
                key="fs-ingest-stop-wait",
                help="仅停止页面每 2 秒的状态刷新；后台接入任务继续执行。",
            ):
                st.session_state.admin_ingest_job = None
                _set_flash(
                    "已停止等待",
                    "页面不再自动轮询状态；后台接入任务仍会继续执行，"
                    "可稍后在「语料管理」查看文档状态与结果。",
                    tag="后台继续",
                )
                st.rerun(scope="app")


def _render_ingest_result() -> None:
    result = st.session_state.get("admin_ingest_result")
    if not isinstance(result, dict):
        return
    title = str(result.get("title") or "未命名文档")
    version = _count(result.get("version")) or 1
    meta = st.session_state.get("admin_ingest_completed_meta")
    meta = meta if isinstance(meta, dict) else {}
    fresh = bool(meta.get("fresh"))
    chunk_raw = result.get("chunk_count")
    page_raw = result.get("page_count")
    chunk_count = _count(chunk_raw) if chunk_raw is not None else None
    page_count = _count(page_raw) if page_raw is not None else None
    elapsed = meta.get("elapsed_seconds")
    admin_ui.render_ingest_complete(
        title=title,
        corpus_id=str(result.get("corpus_id") or "—"),
        source_uri=str(result.get("source_uri") or "—"),
        version=version,
        format=str(result.get("format") or ""),
        chunk_count=chunk_count,
        page_count=page_count,
        elapsed_seconds=elapsed if isinstance(elapsed, (int, float)) else None,
        deduplicated=bool(meta.get("deduplicated")),
        fresh=fresh,
    )
    if fresh:
        # 完成瞬间只播一次动效与 toast；后续 rerun 切换为静态卡。
        meta["fresh"] = False
        st.session_state["admin_ingest_completed_meta"] = meta
        short_title = title if len(title) <= 16 else f"{title[:16]}…"
        safe_title = _md_text(short_title)
        if chunk_count == 0:
            st.toast(
                f"《{safe_title}》已索引，但未生成切片，请复核文档",
                icon=":material/warning:",
                duration="short",
            )
        else:
            st.toast(
                f"《{safe_title}》已索引，问答端可引用",
                icon=":material/check_circle:",
                duration="short",
            )
    with st.container(key="fs-ingest-complete"):
        col_goto, col_close = st.columns(2)
        with col_goto:
            if st.button(
                "前往索引状态",
                icon=":material/east:",
                type="secondary",
                width="stretch",
                key="fs-ingest-goto-index",
            ):
                _set_page("index")
                st.rerun()
        with col_close:
            if st.button(
                "关闭提示",
                type="tertiary",
                width="stretch",
                key="fs-ingest-dismiss",
            ):
                st.session_state.admin_ingest_result = None
                st.session_state["admin_ingest_completed_meta"] = None
                st.rerun()
        with st.expander("查看接入响应（JSON）"):
            st.json(result)


def _render_duplicate_upload_prompt(
    settings: Settings,
    user: str,
    uploaded: Any,
    duplicate: dict[str, Any],
    *,
    corpus_id: str,
    title: str,
    data_level: str,
    form_nonce: int,
) -> None:
    """同名重复上传的确认提示：文件无变化 / 文件已更新。"""
    doc = duplicate.get("doc") if isinstance(duplicate.get("doc"), dict) else {}
    doc_title = str(doc.get("title") or "未命名文档")
    version = _count(doc.get("version")) or 1
    status_label, _ = admin_ui.parse_status_label(doc.get("parse_status"))
    filename = str(duplicate.get("filename") or getattr(uploaded, "name", ""))
    kind = str(duplicate.get("kind") or "updated")
    count = _count(duplicate.get("count")) or 1

    if kind == "unchanged":
        admin_ui.render_warn_card(
            "检测到重复上传 · 文件无变化",
            f"《{filename}》与已接入文档《{doc_title}》"
            f"（v{version}，{status_label}）的 SHA-256 一致，内容没有变化。",
            (
                "直接重新接入只会让同一文档版本 +1，不会新增内容。",
                "如解析器或切片策略升级、确需重跑，再选择「仍然重新接入」。",
            ),
        )
        confirm_label = "仍然重新接入"
        cancel_label = "取消，不重复接入"
        cancel_title = "已取消重复接入"
        cancel_body = (
            f"《{filename}》内容未变化，未提交新任务；现有文档保持不变。"
        )
    else:
        items = [
            "当前按文件内容标识上传来源：直接接入会新建一个独立文档，"
            "旧文档及其问答引用仍保留。",
            "如需替换旧文档：先在「语料管理」删除旧文档，再重新上传。",
        ]
        if count > 1:
            items.insert(0, f"语料库内现有 {count} 个同名文档。")
        admin_ui.render_warn_card(
            "检测到重复上传 · 文件已更新",
            f"同名文件已接入为《{doc_title}》（v{version}，{status_label}），"
            "但本次文件内容与现有版本不同。",
            tuple(items),
        )
        confirm_label = "作为新文档接入"
        cancel_label = "取消，保留现有文档"
        cancel_title = "已取消本次接入"
        cancel_body = (
            f"未提交《{filename}》；现有文档《{doc_title}》保持不变。"
        )

    col_confirm, col_cancel = st.columns(2)
    with col_confirm:
        if st.button(
            confirm_label,
            type="secondary",
            width="stretch",
            key="fs-ingest-dup-confirm",
        ):
            ok, message = _submit_upload_ingest(
                settings,
                user,
                uploaded,
                corpus_id=corpus_id,
                title=title,
                data_level=data_level,
                form_nonce=form_nonce,
            )
            if ok:
                st.rerun()
            else:
                st.error(message)
    with col_cancel:
        if st.button(
            cancel_label,
            type="tertiary",
            width="stretch",
            key="fs-ingest-dup-cancel",
        ):
            st.session_state.admin_ingest_dup = None
            _set_flash(cancel_title, cancel_body, tag="未提交")
            st.rerun()


def _ingest_page(settings: Settings, user: str) -> None:
    admin_ui.render_page_header(
        "供给 · SUPPLY / 01",
        "文档接入",
        "让知识进入系统：登记来源、归属语料并标注数据分级。",
    )
    admin_ui.render_impact(
        "提交后在 API 后台单 worker 解析与索引；页面每 2 秒轮询状态，"
        "失败会展示错误类型与原因。尚未完成索引的内容不会出现在回答依据中。"
    )
    _render_ingest_result()
    _render_ingest_failure()
    if _ingest_job_active():
        _poll_ingest_job(settings, user)

    with st.container(key="fs-panel-ingest"):
        nonce = st.session_state.setdefault("admin_ingest_form_nonce", 0)
        with st.form(f"fs_ingest_form_{nonce}", border=False):
            st.markdown(
                '<div class="fs-form-section"><b>01</b>文件与来源</div>',
                unsafe_allow_html=True,
            )
            uploaded = st.file_uploader(
                "上传文件",
                type=_SUPPORTED,
                key=f"fs-ingest-file-{nonce}",
                help="支持 PDF / DOCX / HTML / XLSX / CSV / TXT / MD",
            )
            server_path = st.text_input(
                "或登记服务器本地路径（与 API 同机）",
                key=f"fs-ingest-path-{nonce}",
                placeholder="data/reports/2025-annual.pdf",
            )
            st.markdown(
                '<p class="fs-form-hint">上传文件优先于服务器路径；'
                "路径方式要求 API 服务进程可读。重复上传同名文件会先校验并提示："
                "内容未变化可取消重复接入；内容已变化会说明将新建独立文档"
                "（旧文档保留），替换需先在「语料管理」删除旧文档。"
                "提交后立即返回，解析与索引在后台执行；接入期间按钮显示"
                "「后台接入中…」并禁用，完成或失败后自动恢复；服务端按来源去重。</p>",
                unsafe_allow_html=True,
            )

            st.markdown(
                '<div class="fs-form-section"><b>02</b>语料库与标题</div>',
                unsafe_allow_html=True,
            )
            col_corpus, col_title = st.columns([1, 1.2])
            with col_corpus:
                corpus_id = st.text_input(
                    "语料库 ID",
                    value="research",
                    key=f"fs-ingest-corpus-{nonce}",
                    help="语料库与授权矩阵共同决定问答端的可见范围",
                )
            with col_title:
                title = st.text_input(
                    "标题（可选，默认取文件名）",
                    key=f"fs-ingest-title-{nonce}",
                    placeholder="例如：2025 年年度报告",
                )

            st.markdown(
                '<div class="fs-form-section"><b>03</b>数据分级</div>',
                unsafe_allow_html=True,
            )
            data_level = st.selectbox(
                "数据分级",
                _DATA_LEVELS,
                format_func=lambda value: _LEVEL_OPTION_LABELS.get(value, value),
                key=f"fs-ingest-level-{nonce}",
                help="分级决定哪些用户能在问答端检索到该文档",
            )
            st.markdown(
                '<p class="fs-form-hint">分级越敏感，问答端的可见范围越窄；'
                "请与语料授权矩阵保持一致。</p>",
                unsafe_allow_html=True,
            )

            busy = _ingest_job_active()
            ingest_job = st.session_state.get("admin_ingest_job")
            submit_label = "后台接入中…" if busy else "接入文档"
            submitted = st.form_submit_button(
                submit_label, type="primary", width="stretch", disabled=busy
            )
            if busy:
                job_title = ""
                if isinstance(ingest_job, dict):
                    job_title = str(ingest_job.get("title") or "")
                title_note = f"「{html.escape(job_title)}」" if job_title else ""
                st.markdown(
                    '<p class="fs-form-hint fs-form-hint--busy">'
                    f"文档{title_note}已提交，后台正在解析与索引；"
                    "完成（成功或失败）后按钮自动恢复，请勿重复提交。</p>",
                    unsafe_allow_html=True,
                )

        if submitted and busy:
            st.warning("已有文档正在后台接入中，请等待完成或失败后再提交。")
        elif submitted:
            source = server_path.strip()
            if uploaded is not None:
                size = getattr(uploaded, "size", None)
                if size is None:
                    size = len(uploaded.getvalue())
                if size > settings.max_upload_bytes:
                    st.error(
                        "文件超过大小上限："
                        f"{size:,} / {settings.max_upload_bytes:,} 字节。"
                    )
                else:
                    duplicate = _find_duplicate_upload(
                        settings,
                        user,
                        corpus_id=corpus_id,
                        uploaded=uploaded,
                    )
                    if duplicate is not None:
                        st.session_state["admin_ingest_dup"] = {
                            **duplicate,
                            "title": title,
                            "data_level": data_level,
                        }
                        st.rerun()
                    ok, message = _submit_upload_ingest(
                        settings,
                        user,
                        uploaded,
                        corpus_id=corpus_id,
                        title=title,
                        data_level=data_level,
                        form_nonce=nonce,
                    )
                    if ok:
                        st.rerun()
                    else:
                        st.error(message)
            elif source:
                status, payload = _api(
                    settings,
                    "POST",
                    "/api/v1/documents/async",
                    user=user,
                    json={
                        "source_uri": source,
                        "corpus_id": corpus_id,
                        "title": title or None,
                        "format": None,
                        "data_level": data_level,
                    },
                )
                if status == 202 and isinstance(payload, dict):
                    _start_ingest_job(payload, form_nonce=nonce)
                    st.rerun()
                else:
                    st.error(f"提交接入失败：{api_error_message(payload)}")
            else:
                st.warning("请上传文件或填写服务器路径")

    duplicate = st.session_state.get("admin_ingest_dup")
    if isinstance(duplicate, dict):
        if (
            uploaded is None
            or str(getattr(uploaded, "name", ""))
            != str(duplicate.get("filename") or "")
            or corpus_id != str(duplicate.get("corpus_id") or "")
            or _ingest_job_active()
        ):
            st.session_state.admin_ingest_dup = None
        else:
            _render_duplicate_upload_prompt(
                settings,
                user,
                uploaded,
                duplicate,
                corpus_id=corpus_id,
                title=title,
                data_level=data_level,
                form_nonce=nonce,
            )


# ---------------------------------------------------------------------------
# 语料管理（供给）
# ---------------------------------------------------------------------------
def _documents_page(settings: Settings, user: str) -> None:
    admin_ui.render_page_header(
        "供给 · SUPPLY / 02",
        "语料管理",
        "管理知识范围、语料归属与问答端的可见边界。",
    )
    admin_ui.render_impact(
        "这里的语料与分级决定问答端能检索到什么。删除文档会同步移除切片与索引，"
        "问答端将不再引用该文档。"
    )

    with st.container(key="fs-panel-doc-filter"):
        col_corpus, col_keyword = st.columns(2)
        with col_corpus:
            corpus_filter = st.text_input(
                "按语料库筛选（留空为全部）",
                key="fs-doc-corpus-filter",
                placeholder="例如：research",
            )
        with col_keyword:
            keyword = st.text_input(
                "按标题 / 来源筛选",
                key="fs-doc-keyword",
                placeholder="客户端筛选，便于定位",
            )

    params = {"corpus_id": corpus_filter} if corpus_filter else None
    status, payload = _api(
        settings, "GET", "/api/v1/documents", user=user, params=params
    )
    if status != 200:
        st.error(api_error_message(payload))
        return
    documents = payload if isinstance(payload, list) else []
    if not documents:
        admin_ui.render_empty_card(
            "暂无可见文档",
            "当前账号在该筛选范围内没有可见文档。可在「文档接入」补充语料，"
            "或将用户加入对应语料库的授权矩阵。",
        )
        return

    counts = _doc_status_options(documents)
    corpora = {str(doc.get("corpus_id") or "") for doc in documents}
    admin_ui.render_stat_cards(
        (
            {
                "label": "可见文档",
                "value": str(len(documents)),
                "hint": f"{len(corpora)} 个语料库 · 当前账号可见",
                "tone": "ice",
            },
            {
                "label": "已索引",
                "value": str(counts["indexed"]),
                "hint": "可被问答端检索与引用",
            },
            {
                "label": "未就绪",
                "value": str(counts["unready"]),
                "hint": "待处理 / 解析中 / 索引中 / 失败",
                "tone": "ice" if counts["unready"] else "muted",
            },
            {
                "label": "解析失败",
                "value": str(counts["failed"]),
                "hint": "需检查来源文件与解析器",
                "tone": "danger" if counts["failed"] else "muted",
            },
        )
    )

    needle = keyword.strip().lower()
    filtered = [
        doc
        for doc in documents
        if not needle
        or needle
        in f"{doc.get('title') or ''} {doc.get('source_uri') or ''}".lower()
    ]
    if not filtered:
        admin_ui.render_empty_card(
            "没有匹配的文档",
            "试试清空「按标题 / 来源筛选」，或调整语料库筛选。",
        )
        return

    admin_ui.render_documents_table(filtered)

    with st.expander("解析质量报告", expanded=False):
        if not corpus_filter:
            st.caption("填写上方「按语料库筛选」后，可按语料库加载质量报告。")
        else:
            if st.button(
                "加载质量报告",
                icon=":material/query_stats:",
                key="fs-quality-btn",
            ):
                q_status, q_payload = _api(
                    settings,
                    "GET",
                    "/api/v1/documents/quality",
                    user=user,
                    params={"corpus_id": corpus_filter},
                )
                st.session_state.admin_quality = {
                    "corpus_id": corpus_filter,
                    "status": q_status,
                    "payload": q_payload,
                }
            stored_quality = st.session_state.get("admin_quality")
            if (
                isinstance(stored_quality, dict)
                and stored_quality.get("corpus_id") == corpus_filter
            ):
                if stored_quality.get("status") == 200 and isinstance(
                    stored_quality.get("payload"), dict
                ):
                    payload = stored_quality["payload"]
                    st.caption(f"共 {payload.get('total', 0)} 份文档")
                    if payload.get("by_status"):
                        st.write("状态分布", payload["by_status"])
                    if payload.get("failure_reasons"):
                        st.write("失败原因", payload["failure_reasons"])
                    if payload.get("chunk_quality"):
                        st.json(payload["chunk_quality"])
                else:
                    st.error(api_error_message(stored_quality.get("payload")))

    selected_key = "fs-doc-selected"
    valid_ids = {str(doc.get("id")) for doc in filtered}
    if st.session_state.get(selected_key) not in valid_ids:
        st.session_state.pop(selected_key, None)
    selected_id = st.selectbox(
        "选择文档进行状态查看或删除",
        [str(doc.get("id")) for doc in filtered],
        format_func=_doc_option_label(filtered),
        key=selected_key,
    )
    selected_doc = next(
        (doc for doc in filtered if str(doc.get("id")) == str(selected_id)), {}
    )
    admin_ui.render_document_detail(selected_doc)

    with st.expander("切片审计（前 20 条）", expanded=False):
        if st.button(
            "加载切片",
            icon=":material/segment:",
            key="fs-doc-chunks-btn",
        ):
            c_status, c_payload = _api(
                settings,
                "GET",
                f"/api/v1/documents/{selected_id}/chunks",
                user=user,
                params={"limit": 20, "offset": 0},
            )
            st.session_state.admin_doc_chunks = {
                "document_id": selected_id,
                "status": c_status,
                "payload": c_payload,
            }
        stored_chunks = st.session_state.get("admin_doc_chunks")
        if (
            isinstance(stored_chunks, dict)
            and str(stored_chunks.get("document_id")) == str(selected_id)
        ):
            if stored_chunks.get("status") == 200 and isinstance(
                stored_chunks.get("payload"), list
            ):
                st.dataframe(
                    [
                        {
                            "seq": item.get("seq"),
                            "page": item.get("page"),
                            "section": item.get("section"),
                            "table": item.get("is_table"),
                            "text": item.get("text"),
                        }
                        for item in stored_chunks["payload"]
                        if isinstance(item, dict)
                    ],
                    width="stretch",
                    hide_index=True,
                )
            else:
                st.error(api_error_message(stored_chunks.get("payload")))

    col_status, col_delete = st.columns(2)
    with col_status:
        if st.button(
            "查看完整状态",
            icon=":material/visibility:",
            type="secondary",
            width="stretch",
            key="fs-doc-status-btn",
        ):
            status_code, result = _api(
                settings,
                "GET",
                f"/api/v1/documents/{selected_id}/status",
                user=user,
            )
            st.session_state.admin_doc_status = {
                "document_id": selected_id,
                "status": status_code,
                "payload": result,
            }
    with col_delete:
        corpus_id = str(selected_doc.get("corpus_id") or "—")
        peers = sum(
            1 for doc in documents if str(doc.get("corpus_id")) == corpus_id
        )
        participates = selected_doc.get("parse_status") == "indexed"
        # 非终态（pending/parsing/indexing）服务端会拒绝删除（409），前端同步禁用。
        delete_blocked = selected_doc.get("parse_status") not in {"indexed", "failed"}
        with st.popover(
            "删除文档",
            icon=":material/delete:",
            width="stretch",
            key="fs-delete-popover",
            help="删除后不可恢复",
        ):
            st.markdown(
                '<div class="fs-danger__title">危险操作 · 不可恢复</div>',
                unsafe_allow_html=True,
            )
            st.caption(f"文档：{selected_doc.get('title') or '未命名文档'}")
            st.markdown(
                '<div class="fs-danger-note">'
                f"<b>影响范围</b> · 语料库 {html.escape(corpus_id)} 中的 1 / {peers} 份文档。"
                f"该文档当前{'参与' if participates else '未参与'}问答端检索；删除后其切片与索引"
                "同步移除，问答端将不再引用该内容，其他文档不受影响。"
                "</div>",
                unsafe_allow_html=True,
            )
            confirmed = st.checkbox(
                "我确认删除该文档及其索引",
                key=f"fs-delete-check-{selected_id}",
            )
            if delete_blocked:
                st.caption("接入进行中，完成或失败后才能删除")
            if st.button(
                "确认删除",
                key="fs-delete-confirm-button",
                width="stretch",
                disabled=not confirmed or delete_blocked,
            ):
                status_code, result = _api(
                    settings,
                    "DELETE",
                    f"/api/v1/documents/{selected_id}",
                    user=user,
                )
                if status_code == 200:
                    _clear_health_cache()
                    st.session_state.admin_doc_status = None
                    _set_flash(
                        f"已删除：{selected_doc.get('title') or selected_id}",
                        "该文档的切片与索引已同步移除，问答端不再引用其内容；"
                        "其他文档与语料库不受影响。下一步：如需重新启用该知识，"
                        "请重新接入文档并重建索引。",
                        tag="已同步索引",
                    )
                    st.rerun()
                else:
                    st.error(api_error_message(result))

    stored = st.session_state.get("admin_doc_status")
    if isinstance(stored, dict) and str(stored.get("document_id")) == str(selected_id):
        if stored.get("status") == 200:
            with st.expander("完整状态（API 返回）", expanded=True):
                st.json(stored.get("payload"))
        else:
            st.error(api_error_message(stored.get("payload")))


# ---------------------------------------------------------------------------
# 索引状态（就绪）
# ---------------------------------------------------------------------------
def _render_rebuild_result() -> None:
    result = st.session_state.get("admin_rebuild_result")
    if not isinstance(result, dict):
        return
    corpus_id = str(result.get("corpus_id") or "*")
    doc_count = _count(result.get("doc_count"))
    chunk_count = _count(result.get("chunk_count"))
    admin_ui.render_success(
        title="索引重建完成",
        tag=f"phase · {_phase_label(result.get('phase'))}",
        body=(
            f"范围 {corpus_id} · {doc_count} 份文档 / {chunk_count:,} 个块。"
            "问答端已按新索引提供检索。"
        ),
    )
    admin_ui.render_flow(
        (
            ("重建完成", "索引结构与块统计已刷新。"),
            ("下一步：问答端验证", "用真实问题验证引用是否命中新语料。"),
            ("持续观察", "拒答与引用情况由安全审计员在审计检索中复核。"),
        )
    )
    col_goto, col_close = st.columns(2)
    with col_goto:
        if st.button(
            "前往语料管理",
            icon=":material/east:",
            type="secondary",
            width="stretch",
            key="fs-rebuild-goto-documents",
        ):
            _set_page("documents")
            st.rerun()
    with col_close:
        if st.button(
            "关闭提示",
            type="tertiary",
            width="stretch",
            key="fs-rebuild-dismiss",
        ):
            st.session_state.admin_rebuild_result = None
            st.rerun()
    with st.expander("查看重建响应"):
        st.json(result)


def _index_page(settings: Settings, user: str) -> None:
    admin_ui.render_page_header(
        "就绪 · READINESS / 03",
        "索引状态",
        "让知识可被检索：查看覆盖率、块数与未索引盲区。",
    )
    admin_ui.render_impact(
        "索引是问答端可检索的前提；未索引或解析失败的文档等于问答盲区。"
        "重建范围会直接影响问答端可引用的内容。"
    )
    _render_rebuild_result()

    doc_status, doc_payload = _api(
        settings, "GET", "/api/v1/documents", user=user
    )
    stats_status, stats_payload = _api(
        settings, "GET", "/api/v1/index/stats", user=user
    )
    documents = (
        doc_payload
        if doc_status == 200 and isinstance(doc_payload, list)
        else None
    )
    stats = (
        stats_payload
        if stats_status == 200 and isinstance(stats_payload, list)
        else None
    )

    if documents is None and stats is None:
        st.error(
            "索引与文档数据均不可用："
            f"{api_error_message(doc_payload)}；{api_error_message(stats_payload)}"
        )
    elif documents is None:
        st.warning(f"文档统计不可用：{api_error_message(doc_payload)}")
    elif stats is None:
        st.warning(f"索引统计不可用：{api_error_message(stats_payload)}")

    aggregate = _aggregate_stats(stats)
    chunks = _count(aggregate.get("chunk_count")) if aggregate else 0
    total = len(documents) if documents is not None else None
    indexed = (
        sum(1 for doc in documents if doc.get("parse_status") == "indexed")
        if documents is not None
        else None
    )
    unready_docs = (
        [doc for doc in documents if doc.get("parse_status") != "indexed"]
        if documents is not None
        else []
    )
    coverage = (
        f"{indexed / total:.0%}"
        if total and indexed is not None
        else ("—" if documents is not None else "未知")
    )
    coverage_hint = (
        "已索引文档 / 当前账号可见文档"
        if total
        else ("暂无可计算的文档" if documents is not None else "文档统计不可用")
    )
    admin_ui.render_stat_cards(
        (
            {
                "label": "索引覆盖率",
                "value": coverage,
                "hint": coverage_hint,
            },
            {
                "label": "已索引文档",
                "value": f"{indexed} / {total}" if indexed is not None else "—",
                "hint": "索引完成后才可被问答端检索",
                "tone": "ice",
            },
            {
                "label": "索引块数",
                "value": f"{chunks:,}" if aggregate else "—",
                "hint": "检索与引用的最小单元",
                "tone": "ice",
            },
            {
                "label": "未索引文档",
                "value": str(len(unready_docs)) if documents is not None else "—",
                "hint": "这些文档当前是问答盲区",
                "tone": "danger" if unready_docs else "muted",
            },
        )
    )

    if unready_docs:
        preview = []
        for doc in unready_docs[:5]:
            label, _ = admin_ui.parse_status_label(doc.get("parse_status"))
            preview.append(
                f"{doc.get('title') or doc.get('id')} · {label}"
                + (f" · {doc.get('error')}" if doc.get("error") else "")
            )
        admin_ui.render_warn_card(
            f"{len(unready_docs)} 份文档尚未进入索引",
            "这些文档不会出现在问答端的检索结果中。请到「语料管理」检查解析失败原因，"
            "或在「文档接入」补充来源后重建索引。",
            preview,
        )
        if st.button(
            "前往语料管理查看",
            icon=":material/folder:",
            type="secondary",
            key="fs-index-goto-documents",
        ):
            _set_page("documents")
            st.rerun()

    if stats:
        admin_ui.render_index_table(stats)
    elif stats is not None:
        admin_ui.render_empty_card(
            "索引尚未建立",
            "接入文档后重建索引，问答端才会有可检索的知识块。",
        )

    with st.container(key="fs-panel-rebuild"):
        rebuild_nonce = st.session_state.setdefault("admin_rebuild_nonce", 0)
        st.markdown(
            '<div class="fs-form-section"><b>04</b>重建索引</div>',
            unsafe_allow_html=True,
        )
        corpus_id = st.text_input(
            "重建范围（语料库 ID，* 为全部）",
            value="*",
            key="fs-rebuild-corpus",
            help="重建只刷新索引，不删除原始文档",
        )
        scope = (corpus_id or "*").strip()
        if documents is None:
            affected = "无法计算可见文档数"
        elif scope in {"", "*"}:
            affected = f"{len(documents)} 份可见文档"
        else:
            affected = (
                f"{sum(1 for doc in documents if str(doc.get('corpus_id')) == scope)}"
                " 份可见文档"
            )
        st.caption(f"影响范围：{scope} · {affected}。重建期间问答端可能暂时检索不到最新内容。")
        with st.popover(
            "重建索引",
            icon=":material/restart_alt:",
            type="primary",
            width="stretch",
            key="fs-rebuild-popover",
        ):
            st.markdown(
                '<div class="fs-confirm-note">'
                f"<b>确认影响</b> · 将重建范围 <code>{html.escape(scope)}</code> 的索引"
                f"（{html.escape(affected)}）。重建不会删除原始文档；完成后问答端会按新索引"
                "提供检索与引用。"
                "</div>",
                unsafe_allow_html=True,
            )
            confirmed = st.checkbox(
                "我确认重建该范围的索引", key=f"fs-rebuild-check-{rebuild_nonce}"
            )
            if st.button(
                "确认重建",
                type="primary",
                key="fs-rebuild-confirm-button",
                width="stretch",
                disabled=not confirmed,
            ):
                status_code, result = _api(
                    settings,
                    "POST",
                    "/api/v1/index/rebuild",
                    user=user,
                    json={"corpus_id": corpus_id or "*"},
                    # 重建是同步长任务：不能用通用 60s 超时，
                    # 否则 UI 报错但服务端仍在重建，用户重试会叠加。
                    timeout=600.0,
                )
                if status_code == 200:
                    st.session_state.admin_rebuild_result = result
                    st.session_state.admin_rebuild_nonce = rebuild_nonce + 1
                    _clear_health_cache()
                    st.rerun()
                else:
                    st.error(api_error_message(result))


# ---------------------------------------------------------------------------
# 评测看板（质量）
# ---------------------------------------------------------------------------
_EVAL_EXAMPLE = json.dumps(
    [
        {
            "question": "2025 年三季报营业收入是多少？",
            "expected_doc_ids": ["替换为真实文档 ID"],
            "expect_refusal": False,
            "expected_terms": ["12.5亿元"],
        }
    ],
    ensure_ascii=False,
    indent=2,
)


def _eval_metric(value: Any) -> str:
    if value is None:
        return "—"
    try:
        return f"{float(value) * 100:.1f}%"
    except (TypeError, ValueError):
        return "—"


def _render_eval_run(run: dict[str, Any]) -> None:
    metrics = run.get("metrics") if isinstance(run.get("metrics"), dict) else {}
    st.caption(
        f"运行 {str(run.get('id', ''))[:8]} · {run.get('mode')} · "
        f"{run.get('case_count')} 条 · {run.get('created_at', '')}"
    )
    cols = st.columns(4)
    cols[0].metric("Hit@K", _eval_metric(metrics.get("hit_rate")))
    cols[1].metric("MRR", _eval_metric(metrics.get("mrr")))
    cols[2].metric("召回率", _eval_metric(metrics.get("recall")))
    cols[3].metric("错误用例", str(metrics.get("error_count", 0)))
    if run.get("mode") == "full":
        cols = st.columns(4)
        cols[0].metric("拒答准确率", _eval_metric(metrics.get("refusal_accuracy")))
        cols[1].metric("引用精确率", _eval_metric(metrics.get("citation_precision")))
        cols[2].metric("引用召回率", _eval_metric(metrics.get("citation_recall")))
        cols[3].metric("关键项覆盖", _eval_metric(metrics.get("term_coverage")))
    rows = []
    for item in run.get("results") or []:
        if not isinstance(item, dict):
            continue
        rows.append(
            {
                "问题": str(item.get("question") or "")[:80],
                "命中": item.get("hit"),
                "RR": item.get("reciprocal_rank"),
                "拒答": item.get("refused"),
                "引用召回": item.get("citation_recall"),
                "错误": item.get("error") or "",
            }
        )
    if rows:
        st.dataframe(rows, width="stretch", hide_index=True)


def _eval_page(settings: Settings, user: str) -> None:
    admin_ui.render_page_header(
        "质量 · QUALITY / 04",
        "评测看板",
        "用真实运行数据证明问答可信：召回、引用与拒答。",
    )
    admin_ui.render_impact(
        "评测用例的 expected_doc_ids / expect_refusal / expected_terms 分别对应"
        "检索命中、拒答正确性与关键数值覆盖；结果只来自真实运行，不填充样例。"
    )

    with st.container(key="fs-panel-eval-run"):
        raw = st.text_area(
            "评测用例（JSON 数组）",
            value=st.session_state.get("admin_eval_cases", _EVAL_EXAMPLE),
            height=220,
            key="fs-eval-cases",
        )
        col_mode, col_topk = st.columns(2)
        with col_mode:
            mode = st.radio(
                "模式",
                ("retrieval", "full"),
                horizontal=True,
                format_func=lambda value: (
                    "仅检索（快，不调用 LLM）"
                    if value == "retrieval"
                    else "完整问答（含引用/拒答）"
                ),
                key="fs-eval-mode",
            )
        with col_topk:
            top_k = st.number_input(
                "Top K", min_value=1, max_value=50, value=5, step=1,
                key="fs-eval-topk",
            )
        if st.button("运行评测", type="primary", key="fs-eval-run"):
            try:
                cases = json.loads(raw)
            except ValueError as exc:
                st.error(f"用例 JSON 解析失败：{exc}")
                cases = None
            if isinstance(cases, list):
                st.session_state["admin_eval_cases"] = raw
                status, payload = _api(
                    settings,
                    "POST",
                    "/api/v1/eval/runs",
                    user=user,
                    json={"cases": cases, "mode": mode, "top_k": int(top_k)},
                    timeout=600.0,
                )
                if status == 200 and isinstance(payload, dict):
                    st.session_state["admin_eval_last"] = payload
                else:
                    st.error(api_error_message(payload))
            elif cases is not None:
                st.error("用例必须是 JSON 数组。")

    last = st.session_state.get("admin_eval_last")
    if isinstance(last, dict):
        st.subheader("本次运行")
        _render_eval_run(last)

    status, payload = _api(
        settings, "GET", "/api/v1/eval/runs?limit=10", user=user
    )
    if status == 200 and isinstance(payload, list) and payload:
        st.subheader("最近运行")
        st.dataframe(
            [
                {
                    "运行": str(item.get("id", ""))[:8],
                    "时间": item.get("created_at", ""),
                    "模式": item.get("mode", ""),
                    "用例数": item.get("case_count", 0),
                    "Hit@K": _eval_metric((item.get("metrics") or {}).get("hit_rate")),
                    "拒答准确率": _eval_metric(
                        (item.get("metrics") or {}).get("refusal_accuracy")
                    ),
                }
                for item in payload
                if isinstance(item, dict)
            ],
            width="stretch",
            hide_index=True,
        )
        selected = st.selectbox(
            "查看运行详情",
            [str(item.get("id", "")) for item in payload if isinstance(item, dict)],
            format_func=lambda value: value[:8],
            key="fs-eval-run-select",
        )
        if selected:
            detail_status, detail = _api(
                settings, "GET", f"/api/v1/eval/runs/{selected}", user=user
            )
            if detail_status == 200 and isinstance(detail, dict):
                _render_eval_run(detail)
            else:
                st.error(api_error_message(detail))
    else:
        admin_ui.render_empty_card(
            "尚无评测运行",
            "填写上方 JSON 用例并运行；检索模式不调用 LLM，适合快速回归。",
        )

    admin_ui.render_eval_cards(
        (
            {
                "metric": "Recall@K · 召回率",
                "definition": (
                    "评测问题集中，标准依据被检索结果召回的比例；"
                    "用于发现语料与索引盲区。"
                ),
            },
            {
                "metric": "引用覆盖率",
                "definition": "回答中附带可核验引用的比例；衡量问答端的可溯源程度。",
            },
            {
                "metric": "拒答率",
                "definition": "问答请求中返回拒答的比例；结合原因分布校准语料、权限与阈值。",
            },
            {
                "metric": "P95 时延",
                "definition": "95% 问答请求的端到端耗时；衡量问答端的响应稳定性。",
            },
        )
    )
    admin_ui.render_warn_card(
        "指标接入后将如何反哺问答端",
        "评测结果会进入同一套「深空金环」视图：只呈现真实运行数据，并与审计检索中的真实问答互相印证。",
        (
            "定位语料盲区：召回率下降时，回到语料管理与索引覆盖率。",
            "校准拒答：结合拒答原因与真实问答语境，避免误拒与漏拒。",
            "验证引用可信：引用覆盖率与审计中的 citation_doc_ids 对照。",
            "发现性能退化：P95 时延变化对应问答端响应体验。",
        ),
    )
    st.caption("审计与问答事件回看由安全审计员执行；系统管理员无审计查看权限。")


# ---------------------------------------------------------------------------
# 审计检索（反馈）
# ---------------------------------------------------------------------------
def _action_option(value: str) -> str:
    if not value:
        return "全部动作"
    label, _ = admin_ui.action_label(value)
    return f"{label}（{value}）"


def _audit_page(settings: Settings, user: str) -> None:
    admin_ui.render_page_header(
        "反馈 · FEEDBACK / 05",
        "审计检索",
        "回看真实问答、拒答与操作留痕。",
    )
    admin_ui.render_impact(
        "审计检索帮助定位问答端答不上来的原因：语料缺失、权限限制或检索阈值。"
        "这里的每条问答事件都来自问答端的真实请求。"
    )

    with st.container(key="fs-panel-audit-filter"):
        with st.form("fs_audit_form", border=False):
            st.markdown(
                '<div class="fs-form-section"><b>01</b>检索范围</div>',
                unsafe_allow_html=True,
            )
            col_user, col_action, col_since = st.columns(3)
            with col_user:
                filter_user = st.text_input(
                    "用户 ID（留空不限）", key="fs-audit-user"
                )
            with col_action:
                action = st.selectbox(
                    "动作",
                    _ACTION_OPTIONS,
                    format_func=_action_option,
                    key="fs-audit-action",
                )
            with col_since:
                since = st.text_input(
                    "起始时间（ISO，如 2026-11-01）",
                    key="fs-audit-since",
                )
            st.markdown(
                '<p class="fs-form-hint">时间按事件 ts 倒序返回；'
                "审计查看行为本身也会留痕。</p>",
                unsafe_allow_html=True,
            )
            col_limit, col_submit = st.columns([1, 2])
            with col_limit:
                limit = st.number_input(
                    "返回条数",
                    min_value=1,
                    max_value=1000,
                    value=100,
                    key="fs-audit-limit",
                )
            with col_submit:
                st.write("")
                submitted = st.form_submit_button(
                    "查询事件", type="secondary", width="stretch"
                )

        if submitted:
            params: dict[str, Any] = {"limit": int(limit)}
            if filter_user:
                params["user_id"] = filter_user
            if action:
                params["action"] = action
            if since:
                params["since"] = since
            status_code, result = _api(
                settings,
                "GET",
                "/api/v1/audit/events",
                user=user,
                params=params,
            )
            st.session_state.admin_audit_result = {
                "status": status_code,
                "payload": result,
                "params": params,
            }

    stored = st.session_state.get("admin_audit_result")
    if not isinstance(stored, dict):
        admin_ui.render_empty_card(
            "尚未查询审计事件",
            "选择用户、动作或时间范围后查询。默认返回最近 100 条事件。",
        )
        return

    status_code = stored.get("status")
    payload = stored.get("payload")
    if status_code != 200:
        st.error(api_error_message(payload))
        return
    events = payload if isinstance(payload, list) else []
    if not events:
        admin_ui.render_empty_card(
            "没有匹配的审计事件",
            "可扩大时间范围或减少筛选条件。问答端产生提问、回答或拒答后，"
            "事件会出现在这里。",
        )
        return

    qa_events = [
        event for event in events if event.get("action") in {"ANSWER", "REFUSAL", "QUERY"}
    ]
    refusals = [event for event in events if event.get("action") == "REFUSAL"]
    denies = [event for event in events if event.get("action") == "AUTH_DENY"]
    admin_ui.render_stat_cards(
        (
            {
                "label": "返回事件",
                "value": str(len(events)),
                "hint": "按时间倒序",
                "tone": "ice",
            },
            {
                "label": "问答事件",
                "value": str(len(qa_events)),
                "hint": "提问 / 回答 / 拒答",
            },
            {
                "label": "拒答",
                "value": str(len(refusals)),
                "hint": "问答端证据不足时的真实反馈",
                "tone": "muted" if not refusals else "ice",
            },
            {
                "label": "权限拒绝",
                "value": str(len(denies)),
                "hint": "越权访问尝试",
                "tone": "danger" if denies else "muted",
            },
        )
    )
    admin_ui.render_audit_table(events)

    if qa_events:
        st.markdown(
            '<div class="fs-form-section">问答与拒答语境</div>',
            unsafe_allow_html=True,
        )
        st.caption("仅展示接口返回的字段；回答正文若未写入审计，则不在这里补造。")
        for index, event in enumerate(qa_events[:20]):
            label, _ = admin_ui.action_label(event.get("action"))
            context, _ = admin_ui.audit_context(event)
            with st.expander(
                f"{label} · {event.get('user_id') or '—'} · {context}",
                expanded=index == 0,
            ):
                admin_ui.render_audit_detail(event)
                st.json(event)


# ---------------------------------------------------------------------------
# 用户与安全（安全管理员）
# ---------------------------------------------------------------------------
def _render_temp_password_notice() -> None:
    temp = st.session_state.get("admin_temp_password")
    if not isinstance(temp, dict) or not temp.get("password"):
        return
    admin_ui.render_temp_password(
        username=str(temp.get("username") or "—"),
        password=str(temp.get("password") or ""),
        action=str(temp.get("action") or "创建用户"),
    )
    if st.button(
        "已保存，关闭提示",
        icon=":material/check:",
        type="tertiary",
        key="fs-temp-pass-dismiss",
    ):
        st.session_state.pop("admin_temp_password", None)
        st.rerun()


def _render_create_user_form(settings: Settings, user: str) -> None:
    with st.container(key="fs-panel-user-create"):
        nonce = st.session_state.setdefault("admin_user_form_nonce", 0)
        with st.form(f"fs_user_create_form_{nonce}", border=False):
            st.markdown(
                '<div class="fs-form-section"><b>01</b>创建账号</div>',
                unsafe_allow_html=True,
            )
            col_name, col_dept = st.columns(2)
            with col_name:
                username = st.text_input(
                    "用户名",
                    key=f"fs-user-name-{nonce}",
                    placeholder="例如：zhangsan",
                )
            with col_dept:
                dept = st.text_input(
                    "部门（可选）",
                    key=f"fs-user-dept-{nonce}",
                    placeholder="例如：信息科技部",
                )
            role = st.selectbox(
                "角色",
                _SECADMIN_MANAGEABLE_ROLES,
                index=0,
                format_func=lambda value: admin_ui.role_label(value)[0],
                key=f"fs-user-role-new-{nonce}",
                help="管理端仅可创建业务账号（analyst/guest）；"
                "特权角色请由运维通过 CLI 创建。",
            )
            st.markdown(
                '<p class="fs-form-hint">创建成功后生成一次性临时密码；账号首次登录必须'
                "修改密码。创建、改角色、禁用、重置与解锁均写入安全审计。</p>",
                unsafe_allow_html=True,
            )
            submitted = st.form_submit_button(
                "创建用户", type="primary", width="stretch"
            )
        if submitted:
            name = username.strip()
            if not name:
                st.warning("请填写用户名。")
                return
            body: dict[str, Any] = {"username": name, "role": role}
            if dept.strip():
                body["dept"] = dept.strip()
            status, payload = _api(
                settings,
                "POST",
                "/api/v1/users",
                user=user,
                json=body,
            )
            if status == 200 and isinstance(payload, dict):
                created = payload.get("user")
                created = created if isinstance(created, dict) else {}
                role_text, _ = admin_ui.role_label(role)
                st.session_state.admin_temp_password = {
                    "username": str(created.get("username") or name),
                    "password": str(payload.get("temporary_password") or ""),
                    "action": "创建用户",
                }
                st.session_state.admin_user_form_nonce = nonce + 1
                _set_flash(
                    f"已创建账号：{created.get('username') or name}",
                    f"角色 {role_text} · 部门 {dept.strip() or '—'}。"
                    "请将一次性临时密码通过安全渠道交付本人；"
                    "该账号首次登录必须修改密码。",
                    tag="待改密",
                )
                st.rerun()
            else:
                st.error(api_error_message(payload))


def _user_option_label(users: list[dict[str, Any]]) -> Any:
    lookup = {str(item.get("id")): item for item in users}

    def _format(user_id: str) -> str:
        item = lookup.get(str(user_id), {})
        role_text, _ = admin_ui.role_label(item.get("role"))
        status_text, _ = admin_ui.user_status(item)
        return f"{item.get('username') or '—'} · {role_text} · {status_text}"

    return _format


def _render_user_actions(
    settings: Settings, user: str, users: list[dict[str, Any]]
) -> None:
    if not users:
        return
    selected_id = st.selectbox(
        "选择账号进行管理",
        [str(item.get("id")) for item in users],
        format_func=_user_option_label(users),
        key="fs-user-selected",
    )
    target = next(
        (item for item in users if str(item.get("id")) == str(selected_id)), {}
    )
    if not target:
        return
    identity = _identity()
    is_self = str(target.get("id")) == str(identity.get("id") or "")
    target_name = str(target.get("username") or "—")
    role_text, _ = admin_ui.role_label(target.get("role"))
    status_text, _ = admin_ui.user_status(target)
    current_role = str(target.get("role") or "")
    manageable = current_role in _SECADMIN_MANAGEABLE_ROLES

    with st.container(key="fs-panel-user-actions"):
        st.markdown(
            '<div class="fs-form-section"><b>02</b>账号操作</div>',
            unsafe_allow_html=True,
        )
        st.markdown(
            '<div class="fs-detail__meta">'
            f"目标 · {html.escape(target_name)} · {html.escape(role_text)}"
            f" · 状态 {html.escape(status_text)}</div>",
            unsafe_allow_html=True,
        )
        if is_self:
            st.caption("当前登录账号不可在此修改角色、禁用或重置口令。")
        elif not manageable:
            st.caption(
                "特权账号（sysadmin/secadmin/auditor）由运维 CLI 管理；"
                "管理端不可改角色、禁用、重置或解锁。"
            )

        col_role, col_state = st.columns(2)
        with col_role:
            options = list(_SECADMIN_MANAGEABLE_ROLES)
            index = options.index(current_role) if manageable else 0
            new_role = st.selectbox(
                "角色",
                options,
                index=index,
                format_func=lambda value: admin_ui.role_label(value)[0],
                key=f"fs-user-role-{selected_id}",
                disabled=is_self or not manageable,
            )
            if st.button(
                "更新角色",
                icon=":material/manage_accounts:",
                type="secondary",
                width="stretch",
                key=f"fs-user-role-btn-{selected_id}",
                disabled=is_self or not manageable or new_role == current_role,
            ):
                status_code, result = _api(
                    settings,
                    "PATCH",
                    f"/api/v1/users/{selected_id}",
                    user=user,
                    json={"role": new_role},
                )
                if status_code == 200:
                    new_role_text, _ = admin_ui.role_label(new_role)
                    _set_flash(
                        f"已更新角色：{target_name}",
                        f"角色已调整为 {new_role_text}。该账号下一次请求起按新角色鉴权。",
                        tag="已生效",
                    )
                    st.rerun()
                else:
                    st.error(api_error_message(result))
        with col_state:
            if target.get("disabled"):
                if st.button(
                    "启用账号",
                    icon=":material/lock_open:",
                    type="secondary",
                    width="stretch",
                    key=f"fs-user-enable-{selected_id}",
                    disabled=is_self or not manageable,
                ):
                    status_code, result = _api(
                        settings,
                        "PATCH",
                        f"/api/v1/users/{selected_id}",
                        user=user,
                        json={"disabled": False},
                    )
                    if status_code == 200:
                        _set_flash(
                            f"已启用账号：{target_name}",
                            "账号可重新登录；此前会话不会恢复，登录后按口令策略执行。",
                            tag="已生效",
                        )
                        st.rerun()
                    else:
                        st.error(api_error_message(result))
            else:
                with st.popover(
                    "禁用账号",
                    icon=":material/block:",
                    width="stretch",
                    key=f"fs-user-disable-popover-{selected_id}",
                    disabled=is_self or not manageable,
                ):
                    st.markdown(
                        '<div class="fs-danger-note"><b>禁用影响</b> · '
                        f"账号 {html.escape(target_name)} 将立即无法登录，"
                        "现有全部会话同时失效；该操作写入安全审计。</div>",
                        unsafe_allow_html=True,
                    )
                    confirmed = st.checkbox(
                        "我确认禁用该账号",
                        key=f"fs-user-disable-check-{selected_id}",
                    )
                    if st.button(
                        "确认禁用",
                        key=f"fs-user-disable-confirm-{selected_id}",
                        width="stretch",
                        disabled=not confirmed,
                    ):
                        status_code, result = _api(
                            settings,
                            "PATCH",
                            f"/api/v1/users/{selected_id}",
                            user=user,
                            json={"disabled": True},
                        )
                        if status_code == 200:
                            _set_flash(
                                f"已禁用账号：{target_name}",
                                "该账号已无法登录，全部会话已失效。如需恢复，请启用账号。",
                                tag="已吊销会话",
                            )
                            st.rerun()
                        else:
                            st.error(api_error_message(result))

        col_reset, col_unlock = st.columns(2)
        with col_reset:
            with st.popover(
                "重置密码",
                icon=":material/key:",
                width="stretch",
                key=f"fs-user-reset-popover-{selected_id}",
                disabled=is_self or not manageable,
            ):
                st.markdown(
                    '<div class="fs-confirm-note"><b>重置影响</b> · '
                    f"为账号 {html.escape(target_name)} 生成一次性临时密码，"
                    "其全部会话立即失效，下次登录必须修改密码。</div>",
                    unsafe_allow_html=True,
                )
                confirmed = st.checkbox(
                    "我确认重置该账号密码",
                    key=f"fs-user-reset-check-{selected_id}",
                )
                if st.button(
                    "确认重置",
                    key=f"fs-user-reset-confirm-{selected_id}",
                    width="stretch",
                    disabled=not confirmed,
                ):
                    status_code, result = _api(
                        settings,
                        "POST",
                        f"/api/v1/users/{selected_id}/reset-password",
                        user=user,
                    )
                    if status_code == 200 and isinstance(result, dict):
                        reset_user = result.get("user")
                        reset_user = (
                            reset_user if isinstance(reset_user, dict) else target
                        )
                        st.session_state.admin_temp_password = {
                            "username": str(
                                reset_user.get("username") or target_name
                            ),
                            "password": str(
                                result.get("temporary_password") or ""
                            ),
                            "action": "重置密码",
                        }
                        _set_flash(
                            f"已重置密码：{target_name}",
                            "该账号全部会话已失效。请通过安全渠道交付一次性临时密码，"
                            "并要求下次登录立即修改。",
                            tag="待改密",
                        )
                        st.rerun()
                    else:
                        st.error(api_error_message(result))
        with col_unlock:
            if st.button(
                "解锁账号",
                icon=":material/lock_open:",
                type="secondary",
                width="stretch",
                key=f"fs-user-unlock-{selected_id}",
                disabled=is_self or not manageable or status_text != "锁定",
            ):
                status_code, result = _api(
                    settings,
                    "POST",
                    f"/api/v1/users/{selected_id}/unlock",
                    user=user,
                )
                if status_code == 200:
                    _set_flash(
                        f"已解锁账号：{target_name}",
                        "登录失败计数已清零，账号可使用正确口令重新登录。",
                        tag="已解锁",
                    )
                    st.rerun()
                else:
                    st.error(api_error_message(result))
            if status_text != "锁定":
                st.caption("仅锁定状态账号可执行解锁。")


def _users_page(settings: Settings, user: str) -> None:
    admin_ui.render_page_header(
        "安全 · SECURITY / 06",
        "用户与安全",
        "三员分立：维护管理端账号、角色与口令生命周期。",
    )
    admin_ui.render_impact(
        "账号与角色决定问答端可见语料范围；禁用、重置口令与解锁会立即改变该账号的"
        "访问能力，全部操作写入安全审计。",
        label="对权限与审计的影响",
    )
    _render_temp_password_notice()

    status, payload = _api(settings, "GET", "/api/v1/users", user=user)
    if status != 200:
        st.error(api_error_message(payload))
        return
    users = payload if isinstance(payload, list) else []
    if not users:
        admin_ui.render_empty_card(
            "暂无管理端账号",
            "当前没有可管理的账号。请先通过 API 或 CLI 创建首名安全管理员，"
            "再由安全管理员维护三员账号。",
        )
        _render_create_user_form(settings, user)
        return

    disabled = sum(1 for item in users if item.get("disabled"))
    locked = sum(
        1 for item in users if admin_ui.user_status(item)[0] == "锁定"
    )
    pending = sum(
        1 for item in users if admin_ui.user_status(item)[0] == "待改密"
    )
    secadmins = sum(1 for item in users if item.get("role") == "secadmin")
    admin_ui.render_stat_cards(
        (
            {
                "label": "账号总数",
                "value": str(len(users)),
                "hint": "管理端可治理账号",
                "tone": "ice",
            },
            {
                "label": "安全管理员",
                "value": str(secadmins),
                "hint": "用户管理职责；至少保留一名可用账号",
                "tone": "muted" if not secadmins else "",
            },
            {
                "label": "禁用 / 锁定",
                "value": f"{disabled} / {locked}",
                "hint": "禁用账号 / 锁定期账号",
                "tone": "danger" if disabled or locked else "muted",
            },
            {
                "label": "待改密",
                "value": str(pending),
                "hint": "首次登录或口令重置后",
                "tone": "ice" if pending else "muted",
            },
        )
    )
    admin_ui.render_users_table(users)
    _render_create_user_form(settings, user)
    _render_user_actions(settings, user, users)


# ---------------------------------------------------------------------------
# 双因素认证（T3，TOTP）：enroll / 验证启用 / 禁用
# ---------------------------------------------------------------------------
def _submit_totp_verify(settings: Settings) -> None:
    """验证启用表单回调：6 位码正确即 enabled=true。"""
    token = st.session_state.get("admin_token")
    code = str(st.session_state.get("fs-totp-verify-code") or "").strip()
    if not token or not code:
        st.session_state["admin_totp_error"] = "请输入验证器中的 6 位动态验证码。"
        return
    status, payload = _api(
        settings, "POST", "/api/v1/auth/totp/verify", json={"code": code}
    )
    if status == 200:
        st.session_state.pop("admin_totp_material", None)
        st.session_state.pop("admin_totp_error", None)
        _set_flash(
            "双因素已启用",
            "TOTP 绑定完成。下次登录除账号口令外，还需输入动态验证码。",
        )
        return
    if status == 401:
        st.session_state["admin_totp_error"] = (
            api_error_message(payload).strip() or "动态口令错误或已失效，请重试。"
        )
        return
    st.session_state["admin_totp_error"] = (
        api_error_message(payload).strip() or "启用失败，请稍后重试。"
    )


def _submit_totp_disable(settings: Settings) -> None:
    """禁用表单回调：需当前有效动态码。"""
    token = st.session_state.get("admin_token")
    code = str(st.session_state.get("fs-totp-disable-code") or "").strip()
    if not token or not code:
        st.session_state["admin_totp_error"] = "请输入验证器中的 6 位动态验证码。"
        return
    status, payload = _api(
        settings, "POST", "/api/v1/auth/totp/disable", json={"code": code}
    )
    if status == 200:
        st.session_state.pop("admin_totp_material", None)
        st.session_state.pop("admin_totp_error", None)
        _set_flash("双因素已禁用", "TOTP 绑定已解除，登录恢复为账号口令单因素。")
        return
    if status == 401:
        st.session_state["admin_totp_error"] = (
            api_error_message(payload).strip() or "动态口令错误或已失效，请重试。"
        )
        return
    st.session_state["admin_totp_error"] = (
        api_error_message(payload).strip() or "禁用失败，请稍后重试。"
    )


def _render_totp_error() -> None:
    error = st.session_state.pop("admin_totp_error", None)
    if error:
        st.error(str(error))


def _render_totp_enroll_flow(settings: Settings, *, pending: bool) -> None:
    material = st.session_state.get("admin_totp_material")
    if not isinstance(material, dict) or not material.get("secret"):
        if pending:
            st.info(
                "该账号曾生成过绑定密钥但尚未完成验证；重新生成将覆盖旧密钥。"
            )
        else:
            st.info(
                "该账号尚未绑定双因素。绑定后登录须额外输入验证器 App 中的"
                " 6 位动态码（RFC 6238，30 秒一换）。"
            )
        if st.button(
            "生成绑定密钥",
            key="fs-totp-enroll",
            type="primary",
        ):
            status, payload = _api(settings, "POST", "/api/v1/auth/totp/enroll")
            if status == 200 and isinstance(payload, dict) and payload.get("secret"):
                # 绑定材料须跨本轮 rerun 存续到验证完成；仅存服务端
                # session_state，验证成功或禁用时立即清除，绝不写日志。
                st.session_state["admin_totp_material"] = {
                    "secret": str(payload["secret"]),
                    "otpauth_url": str(payload.get("otpauth_url") or ""),
                }
                st.rerun()
            else:
                st.error(
                    f"生成密钥失败：{api_error_message(payload).strip() or '服务不可用'}"
                )
        return

    secret = str(material.get("secret") or "")
    otpauth = str(material.get("otpauth_url") or "")
    st.success(
        "密钥已生成。请立即导入验证器 App（扫码或手动输入），完成后输入"
        "当前动态码启用。密钥仅此一次完整展示，启用或刷新前请完成绑定。"
    )
    with st.container(border=True):
        st.caption("Base32 密钥 · 验证器手动输入用")
        st.code(secret, language=None)
        st.caption("otpauth 绑定串 · 扫码导入用")
        st.code(otpauth, language=None)
    with st.form("fs_totp_verify_form", border=False):
        st.text_input(
            "6 位动态码",
            placeholder="验证器当前显示的 6 位数字",
            key="fs-totp-verify-code",
        )
        st.form_submit_button(
            "验证并启用",
            type="primary",
            width="stretch",
            on_click=_submit_totp_verify,
            args=(settings,),
        )
    _render_totp_error()


def _render_totp_disable_flow(settings: Settings) -> None:
    st.warning(
        "该账号已启用双因素：登录时须输入动态验证码。如需解绑，请输入"
        "当前验证器中的 6 位动态码确认。"
    )
    with st.form("fs_totp_disable_form", border=False):
        st.text_input(
            "6 位动态码",
            placeholder="验证器当前显示的 6 位数字",
            key="fs-totp-disable-code",
        )
        st.form_submit_button(
            "校验并禁用",
            type="primary",
            width="stretch",
            on_click=_submit_totp_disable,
            args=(settings,),
        )
    _render_totp_error()


def _totp_page(settings: Settings, user: str) -> None:
    admin_ui.render_page_header(
        "安全 · MFA / 06",
        "双因素认证",
        "为账号绑定 TOTP 动态口令（RFC 6238）：口令之外再加一道验证器码。",
    )
    admin_ui.render_impact(
        "双因素开启后，仅凭口令无法登录管理端；验证器码 30 秒一换、"
        "同一步只能使用一次（防重放）。仅系统管理员与安全管理员可绑定。"
    )

    status, payload = _api(settings, "GET", "/api/v1/auth/totp/status")
    if status == 404:
        admin_ui.render_warn_card(
            "双因素认证未启用",
            "服务端未开启 TOTP（FINRAG_TOTP_ENABLE=false）。"
            "开启后本页可绑定动态口令。",
        )
        return
    if status == 403:
        admin_ui.render_warn_card(
            "无权管理双因素认证",
            "仅系统管理员与安全管理员可绑定 TOTP；当前账号角色不适用。",
        )
        return
    if status != 200 or not isinstance(payload, dict):
        st.error(
            "绑定状态不可用："
            f"{api_error_message(payload).strip() or f'HTTP {status}'}"
        )
        return

    enabled = bool(payload.get("enabled"))
    pending = bool(payload.get("pending"))
    confirmed_at = str(payload.get("confirmed_at") or "")
    issuer = str(payload.get("issuer") or "FinRAG-Saturn")
    if enabled:
        state_label, tone, hint = "已启用", "", "登录须输入动态验证码"
    elif pending:
        state_label, tone, hint = "待验证", "muted", "已生成密钥，尚未启用"
    else:
        state_label, tone, hint = "未绑定", "muted", "登录仅凭账号口令"
    admin_ui.render_stat_cards(
        (
            {"label": "绑定状态", "value": state_label, "hint": hint, "tone": tone},
            {
                "label": "启用时间",
                "value": confirmed_at.replace("T", " ")[:19] or "—",
                "hint": "验证启用时刻（UTC）",
                "tone": "ice",
            },
            {
                "label": "验证器应用名",
                "value": issuer,
                "hint": "otpauth 绑定串中的展示名",
                "tone": "ice",
            },
        )
    )

    if enabled:
        _render_totp_disable_flow(settings)
    else:
        _render_totp_enroll_flow(settings, pending=pending)


# ---------------------------------------------------------------------------
# 链路监控（观测）
# ---------------------------------------------------------------------------
def _monitor_page(settings: Settings, user: str) -> None:
    token = str(st.session_state.get("admin_token") or "")
    admin_ui.render_page_header(
        "观测 · OBSERVABILITY / 07",
        "链路监控",
        "看清问答全链路的阶段耗时、慢点与缺失点位。",
    )
    admin_ui.render_impact(
        "链路监控回看问答端的真实请求：每个阶段的耗时与缺失点位一目了然，"
        "用于定位变慢或答不出的环节。监控未开启时不会采集任何数据。"
    )
    status, payload = api_request(settings, "GET", "/api/v1/monitor/status", token=token)
    if status != 200:
        st.error(api_error_message(payload))
        return
    if not payload.get("enabled"):
        st.info("链路监控未启用（FINRAG_MONITORING_ENABLE=false）。")
        return
    slow_ms = int(payload.get("slow_ms") or 0)
    st.caption(
        f"环境 {payload.get('env')} · 采样率 {payload.get('sample_rate')} · 慢阈值 {slow_ms} ms · "
        f"缓存链路 {payload.get('trace_count')} 条 · Prometheus {payload.get('prometheus_path')}"
    )

    # 「最近链路」快照 + 手动刷新：仅在首次进入或点击刷新时请求，
    # 其余 rerun 复用快照，保证表格行号与 trace_id 的映射稳定。
    if "fsm_traces" not in st.session_state:
        status, payload = api_request(
            settings, "GET", "/api/v1/monitor/traces", token=token, params={"limit": 100}
        )
        if status != 200:
            st.error(api_error_message(payload))
            return
        st.session_state["fsm_traces"] = (
            payload.get("traces", []) if isinstance(payload, dict) else []
        )
    if "fsm_table_epoch" not in st.session_state:
        st.session_state["fsm_table_epoch"] = 0
    if "fsm_trace_failed" not in st.session_state:
        st.session_state["fsm_trace_failed"] = set()

    traces = st.session_state["fsm_traces"]
    rows = trace_rows(traces)
    row_ids = {row.trace_id for row in rows}
    selected = str(st.session_state.get("fsm_trace_id") or "")
    if selected and selected not in row_ids:
        selected = ""
        st.session_state.pop("fsm_trace_id", None)
    detail: dict[str, Any] = {}
    waterfall = None
    overlay: dict[str, str] = {}
    if selected:
        status, detail = api_request(
            settings, "GET", f"/api/v1/monitor/traces/{selected}", token=token
        )
        if status == 200:
            spans = detail.get("spans", [])
            waterfall = build_waterfall(spans, slow_ms, total_ms=detail.get("duration_ms"))
            overlay = stage_overlay(spans, slow_ms, waterfall)
        else:
            st.error(api_error_message(detail))
            st.session_state.pop("fsm_trace_id", None)
            # 记住取详情失败的链路，避免表格选择事件反复触发 rerun 死循环。
            st.session_state["fsm_trace_failed"].add(selected)
            detail = {}
    map_kind = waterfall.kind if waterfall is not None else ""
    st.markdown("#### 全链路流程图")
    st.html(monitor_css() + chain_flows_html(overlay, kind=map_kind))
    st.markdown("#### 最近链路")
    if st.button("刷新链路数据"):
        status, payload = api_request(
            settings, "GET", "/api/v1/monitor/traces", token=token, params={"limit": 100}
        )
        if status != 200:
            st.error(api_error_message(payload))
        else:
            fresh = payload.get("traces", []) if isinstance(payload, dict) else []
            st.session_state["fsm_traces"] = fresh
            st.session_state["fsm_table_epoch"] = (
                int(st.session_state["fsm_table_epoch"]) + 1
            )
            st.session_state["fsm_trace_failed"] = set()
            fresh_ids = {row.trace_id for row in trace_rows(fresh)}
            if st.session_state.get("fsm_trace_id") not in fresh_ids:
                st.session_state.pop("fsm_trace_id", None)
            st.rerun()
    if rows:
        epoch = st.session_state["fsm_table_epoch"]
        event = st.dataframe(
            trace_table_rows(rows), hide_index=True, use_container_width=True,
            on_select="rerun", selection_mode="single-row",
            key=f"fsm_trace_table_{epoch}",
        )
        picked = getattr(getattr(event, "selection", None), "rows", None) or []
        picked_id = ""
        if picked and 0 <= int(picked[0]) < len(rows):
            picked_id = rows[int(picked[0])].trace_id
        if (
            picked_id
            and picked_id not in st.session_state["fsm_trace_failed"]
            and picked_id != st.session_state.get("fsm_trace_id", "")
        ):
            st.session_state["fsm_trace_id"] = picked_id
            st.rerun()
    else:
        st.info("暂无链路数据，先在问答端发起一次提问。")
    st.markdown("#### 单链路阶段瀑布")
    if waterfall is None:
        st.caption("在上方表格选择一条链路，查看阶段瀑布与缺失点位。")
    else:
        st.html(waterfall_html(waterfall))
    status, snapshot = api_request(
        settings, "GET", "/api/v1/monitor/metrics", token=token
    )
    if status != 200:
        st.error(api_error_message(snapshot))
        return
    metrics = extract_stage_metrics(snapshot)
    st.markdown("#### 点位聚合耗时")
    if metrics:
        st.dataframe(metric_table_rows(metrics), hide_index=True, use_container_width=True)
        chart_rows = metric_chart_rows(metrics)
        # P95 横向柱状图按链路顺序排列而非按数值排序；Altair 不可用时退回原生 bar_chart。
        try:
            import altair as alt
            import pandas as pd

            labels = [row["点位"] for row in chart_rows]
            chart = (
                alt.Chart(pd.DataFrame(chart_rows))
                .mark_bar()
                .encode(
                    x=alt.X("P95（毫秒）:Q", title="P95（毫秒）"),
                    y=alt.Y("点位:N", sort=labels, title=None),
                    tooltip=["点位:N", "P95（毫秒）:Q"],
                )
            )
            st.altair_chart(chart, use_container_width=True)
        except Exception:
            if "horizontal" in inspect.signature(st.bar_chart).parameters:
                st.bar_chart(chart_rows, x="P95（毫秒）", y="点位", horizontal=True)
            else:
                st.bar_chart(chart_rows, x="P95（毫秒）", y="点位")
    else:
        st.info("暂无点位耗时指标，先发起一次请求。")
    st.markdown(HELP_MARKDOWN)
    st.markdown("#### 点位术语表")
    st.dataframe(glossary_rows(), hide_index=True, use_container_width=True)
    raw_items = [("原始数据：链路列表", traces), ("原始数据：指标快照", snapshot)]
    if detail:
        raw_items.insert(1, ("原始数据：spans", detail.get("spans", [])))
    for title, raw in raw_items:
        with st.expander(title):
            st.json(raw)


# ---------------------------------------------------------------------------
# 页面入口
# ---------------------------------------------------------------------------
def main() -> None:
    st.set_page_config(
        page_title="FinRAG-Saturn · 管理端",
        page_icon=brand.app_icon(),
        layout="wide",
        initial_sidebar_state="auto",
    )
    theme.inject_theme()
    admin_ui.inject_admin_css()
    settings = load_app_settings()
    _init_state()
    _flush_admin_cookie_op()
    if not _require_login(settings):
        return

    role = _identity_role()
    token = str(st.session_state.get("admin_token") or "")
    allowed = _ROLE_PAGES.get(role, frozenset())
    if not allowed:
        with st.sidebar:
            brand.render_compact_brand(subtitle="管理端 · 支撑轨道", variant="console")
            if st.button(
                "退出登录",
                icon=":material/logout:",
                type="tertiary",
                width="stretch",
                key="fs-admin-logout-no-role",
            ):
                _handle_logout(settings)
        brand.render_brand_header(
            eyebrow="ADMIN CONSOLE",
            title_prefix="FinRAG",
            title_accent="Saturn",
            tagline="当前账号无管理端角色",
            chips=("访问受限",),
            variant="console",
        )
        admin_ui.render_warn_card(
            "当前账号无管理端权限",
            "该账号角色不在系统管理员、安全管理员、安全审计员范围内，"
            "无法进入管理端页面。请联系安全管理员核对账号角色。",
        )
        return

    requested = str(st.query_params.get("page") or "")
    page = requested if requested in allowed else st.session_state.get("admin_page")
    if page not in allowed:
        page = _ROLE_DEFAULT_PAGE[role]
    st.session_state.admin_page = page
    if page != "totp":
        # TOTP 绑定材料（secret/otpauth）只服务双因素页当轮 enroll→verify
        # 流程；不在该页（切走/直达他页/角色默认页）立即清除，防止跨页面
        # 在 session_state 驻留（R4 复测加固；verify/disable 成功、退出
        # 登录另有清理）。
        st.session_state.pop("admin_totp_material", None)
    _sync_page_param(page)

    _render_sidebar(settings, role, token)
    header = _ROLE_HEADER.get(
        role,
        {
            "tagline": "维护语料与索引，让问答端持续可信",
            "chips": ("语料供给", "索引就绪", "质量评测"),
        },
    )
    brand.render_brand_header(
        eyebrow="ADMIN CONSOLE",
        title_prefix="FinRAG",
        title_accent="Saturn",
        tagline=str(header["tagline"]),
        chips=header["chips"],
        variant="console",
    )
    _render_flash()

    # dispatch 二次校验：非法页面回落到该角色默认页。
    page = st.session_state.get("admin_page")
    if page not in allowed:
        page = _ROLE_DEFAULT_PAGE[role]
        _set_page(page)
    user = _identity_username()

    if page == "ingest":
        _ingest_page(settings, user)
    elif page == "documents":
        _documents_page(settings, user)
    elif page == "index":
        _index_page(settings, user)
    elif page == "eval":
        _eval_page(settings, user)
    elif page == "users":
        _users_page(settings, user)
    elif page == "totp":
        _totp_page(settings, user)
    elif page == "monitor":
        _monitor_page(settings, user)
    else:
        _audit_page(settings, user)


# streamlit run 以 __main__ 执行本脚本（见 script_runner._new_module）；
# 标准 guard 让测试可安全 import 本模块驱动各回调的敏感状态清理路径。
if __name__ == "__main__":
    main()
