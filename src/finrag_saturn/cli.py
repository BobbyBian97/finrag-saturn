"""命令行运维入口：账号生命周期与审计哈希链校验。

用法::

    python -m finrag_saturn.cli create-user <username> --role secadmin [--dept 安全部]
    python -m finrag_saturn.cli set-password <username>
    python -m finrag_saturn.cli disable-user <username>
    python -m finrag_saturn.cli reset-totp <username>
    python -m finrag_saturn.cli list-users
    python -m finrag_saturn.cli audit-verify

口令经 getpass 交互输入；临时密码仅 create-user 输出一次，不写日志。
"""
from __future__ import annotations

import argparse
import getpass
import sys

from finrag_saturn.bootstrap import Container, build_container
from finrag_saturn.core.exceptions import FinragError
from finrag_saturn.services.user_admin_service import MANAGED_ROLES
from finrag_saturn.types import User

_CLI_ACTOR = User(id="cli", username="cli", role="secadmin")
_CLI_IP = "cli"
_CLI_USER_AGENT = "finrag-saturn-cli"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="finrag-saturn-cli", description="FinRAG-Saturn 运维命令"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    create = subparsers.add_parser("create-user", help="创建账号并输出一次性临时密码")
    create.add_argument("username")
    create.add_argument("--role", required=True, choices=MANAGED_ROLES)
    create.add_argument("--dept", default="")

    set_password = subparsers.add_parser("set-password", help="交互式设定账号口令")
    set_password.add_argument("username")

    disable = subparsers.add_parser("disable-user", help="禁用账号并吊销会话")
    disable.add_argument("username")

    reset_totp = subparsers.add_parser(
        "reset-totp", help="清除账号 TOTP 绑定（验证器丢失/换机）"
    )
    reset_totp.add_argument("username")

    subparsers.add_parser("list-users", help="列出全部账号")
    subparsers.add_parser("audit-verify", help="校验审计事件哈希链")
    return parser


def _find_user(container: Container, username: str) -> User | None:
    return container.store.get_user_by_username(username)


def _cmd_create_user(container: Container, args: argparse.Namespace) -> int:
    result = container.users.create_user(
        args.username,
        role=args.role,
        dept=args.dept,
        actor=_CLI_ACTOR,
        ip=_CLI_IP,
        user_agent=_CLI_USER_AGENT,
        allow_sysadmin=True,  # 运维本地 CLI 是系统管理员账号的唯一创建通道
    )
    print(
        f"已创建用户 {result.profile.user.username}"
        f"（ID {result.profile.user.id}，角色 {result.profile.user.role}）"
    )
    print("临时密码（仅显示一次，首次登录必须修改）：" + result.temporary_password)
    return 0


def _cmd_set_password(container: Container, args: argparse.Namespace) -> int:
    user = _find_user(container, args.username)
    if user is None:
        print(f"用户不存在：{args.username}", file=sys.stderr)
        return 1
    password = getpass.getpass("新口令：")
    confirm = getpass.getpass("确认新口令：")
    if password != confirm:
        print("两次输入不一致", file=sys.stderr)
        return 1
    container.users.set_password_by_admin(
        user.id,
        password,
        actor=_CLI_ACTOR,
        ip=_CLI_IP,
        user_agent=_CLI_USER_AGENT,
        allow_sysadmin=True,
    )
    print(f"已更新 {user.username} 的口令；该账号下次登录须修改密码。")
    return 0


def _cmd_disable_user(container: Container, args: argparse.Namespace) -> int:
    user = _find_user(container, args.username)
    if user is None:
        print(f"用户不存在：{args.username}", file=sys.stderr)
        return 1
    container.users.update_user(
        user.id,
        actor=_CLI_ACTOR,
        disabled=True,
        ip=_CLI_IP,
        user_agent=_CLI_USER_AGENT,
        allow_sysadmin=True,  # 运维本地 CLI 是特权账号的唯一管理通道
    )
    print(f"已禁用 {user.username}，并吊销其全部登录会话。")
    return 0


def _cmd_reset_totp(container: Container, args: argparse.Namespace) -> int:
    user = _find_user(container, args.username)
    if user is None:
        print(f"用户不存在：{args.username}", file=sys.stderr)
        return 1
    container.users.reset_totp(
        user.id,
        actor=_CLI_ACTOR,
        ip=_CLI_IP,
        user_agent=_CLI_USER_AGENT,
    )
    print(f"已清除 {user.username} 的 TOTP 绑定，并吊销其全部会话。")
    return 0


def _cmd_list_users(container: Container) -> int:
    profiles = container.users.list_users()
    if not profiles:
        print("（无账号）")
        return 0
    for profile in profiles:
        user = profile.user
        if user.disabled:
            status = "禁用"
        elif profile.locked:
            status = "锁定"
        elif profile.must_change_password:
            status = "待改密"
        else:
            status = "启用"
        print(
            f"{user.id}\t{user.username}\t{user.role or '-'}\t{user.dept or '-'}\t"
            f"{status}\tlast_login={profile.last_login_at or '-'}\t"
            f"password_changed_at={profile.password_changed_at or '-'}"
        )
    return 0


def _cmd_audit_verify(container: Container) -> int:
    ok, message = container.store.audit_chain_status()
    print(("OK: " if ok else "FAILED: ") + message)
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        container = build_container()
    except FinragError as exc:
        print(f"初始化失败：{exc}", file=sys.stderr)
        return 1
    try:
        if args.command == "create-user":
            return _cmd_create_user(container, args)
        if args.command == "set-password":
            return _cmd_set_password(container, args)
        if args.command == "disable-user":
            return _cmd_disable_user(container, args)
        if args.command == "reset-totp":
            return _cmd_reset_totp(container, args)
        if args.command == "list-users":
            return _cmd_list_users(container)
        if args.command == "audit-verify":
            return _cmd_audit_verify(container)
    except FinragError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    parser.error(f"未知命令：{args.command}")
    return 2  # pragma: no cover


if __name__ == "__main__":
    raise SystemExit(main())
