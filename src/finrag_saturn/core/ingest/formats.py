"""上传格式白名单与文件名清洗（API/UI/存储适配器共用）。"""
from __future__ import annotations

from pathlib import Path

# 与 ui/admin_app.py 的 file_uploader 保持一致；OFD 一期明确不支持。
UPLOAD_FORMATS = frozenset({"pdf", "docx", "html", "htm", "xlsx", "csv", "txt", "md"})

_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{index}" for index in range(1, 10)}
    | {f"LPT{index}" for index in range(1, 10)}
)
_INVALID_CHARS = frozenset('<>:"/\\|?*')
_MAX_NAME_LENGTH = 120


def filename_extension(name: str) -> str:
    """返回小写、无点的扩展名；无扩展名返回空串。"""
    return Path(str(name or "")).suffix.lstrip(".").lower()


def sanitize_filename(name: str, *, default: str = "upload") -> str:
    """清洗展示/下载用文件名：去路径、控制字符、Windows 非法字符与保留设备名。"""
    candidate = str(name or "").replace("\\", "/").split("/")[-1]
    candidate = "".join(
        char for char in candidate if char >= " " and char not in _INVALID_CHARS
    ).strip().strip(".")
    if not candidate:
        return default
    stem = Path(candidate).stem
    suffix = Path(candidate).suffix
    if stem.split(".")[0].upper() in _RESERVED_NAMES:
        stem = f"_{stem}"
    budget = max(_MAX_NAME_LENGTH - len(suffix), 1)
    return f"{stem[:budget]}{suffix}"
