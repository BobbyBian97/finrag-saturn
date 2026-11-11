"""文档加载路由（F-01）：按格式分发到 Loader 实现（adapters/parsers）。"""
from __future__ import annotations

from finrag_saturn.core.protocols import Loader


class LoaderRegistry:
    """格式 → Loader 注册表。M1（接入纵切）里程碑实现。"""

    def __init__(self) -> None:
        self._loaders: dict[str, Loader] = {}

    def register(self, loader: Loader) -> None:
        """注册 Loader；formats 冲突时后注册者覆盖。"""
        raise NotImplementedError("M1 接入纵切实现（FRS-RA-003 第 13 章）")

    def loader_for(self, fmt: str) -> Loader:
        """按格式取 Loader；无匹配抛 UnsupportedFormatError。"""
        raise NotImplementedError("M1 接入纵切实现（FRS-RA-003 第 13 章）")
