"""本地文件存储（可选后端）：原子写 + 根目录包含性校验 + 零拷贝 materialize。"""
from __future__ import annotations

import os
import shutil
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath
from typing import BinaryIO

from finrag_saturn.core.exceptions import NotFoundError, ProviderError

_CHUNK_SIZE = 1024 * 1024


class LocalStorage:
    """存储键映射到 root 下的相对路径；键由服务端生成，不接受原始文件名。"""

    backend = "local"

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        try:
            self.root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ProviderError(
                f"本地存储根目录不可用：{self.root}（{exc}）"
            ) from exc
        if not self.root.is_dir() or not os.access(self.root, os.W_OK):
            raise ProviderError(f"本地存储根目录不可写：{self.root}")

    def _resolve(self, key: str) -> Path:
        """拒绝绝对路径、盘符、反斜杠与 .. 段，并校验解析结果仍在 root 内。"""
        # POSIX 下 Path("C:/...").drive 为空，用 PureWindowsPath 兜底，
        # 保证存储键在 Linux/Windows 上都不会被解释为盘符路径。
        if (
            not key
            or Path(key).is_absolute()
            or Path(key).drive
            or PureWindowsPath(key).drive
            or "\\" in key
        ):
            raise ProviderError(f"非法存储键：{key!r}")
        if any(part in {"", ".", ".."} for part in key.split("/")):
            raise ProviderError(f"非法存储键：{key!r}")
        root = self.root.resolve()
        candidate = (root / key).resolve()
        try:
            candidate.relative_to(root)
        except ValueError as exc:
            raise ProviderError(f"存储键越界：{key!r}") from exc
        return candidate

    def put(self, key: str, data: BinaryIO, *, content_type: str = "") -> None:
        """同目录临时文件写完后 os.replace 原子发布；同键已存在时幂等跳过。"""
        target = self._resolve(key)
        if target.is_file():
            return
        temp: Path | None = None
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            temp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.part")
            with open(temp, "wb") as handle:
                shutil.copyfileobj(data, handle, length=_CHUNK_SIZE)
            os.replace(temp, target)
        except OSError as exc:
            if temp is not None:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass
            raise ProviderError(f"写入本地存储失败：{key}（{exc}）") from exc

    def open(self, key: str) -> BinaryIO:
        path = self._resolve(key)
        try:
            return open(path, "rb")
        except FileNotFoundError as exc:
            raise NotFoundError(f"存储文件不存在：{key}") from exc
        except OSError as exc:
            raise ProviderError(f"读取本地存储失败：{key}（{exc}）") from exc

    @contextmanager
    def materialize(
        self,
        key: str,
        dest_dir: str | Path,
        *,
        filename: str | None = None,
    ) -> Iterator[Path]:
        """零拷贝：直接给出存储路径，with 退出时不删除、不修改。"""
        path = self._resolve(key)
        if not path.is_file():
            raise NotFoundError(f"存储文件不存在：{key}")
        yield path

    def delete(self, key: str) -> None:
        path = self._resolve(key)
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            raise ProviderError(f"删除本地存储失败：{key}（{exc}）") from exc

    def exists(self, key: str) -> bool:
        return self._resolve(key).is_file()

    def check_ready(self) -> None:
        try:
            self.root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ProviderError(
                f"本地存储根目录不可用：{self.root}（{exc}）"
            ) from exc
        if not os.access(self.root, os.W_OK):
            raise ProviderError(f"本地存储根目录不可写：{self.root}")
