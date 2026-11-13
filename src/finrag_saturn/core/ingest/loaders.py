"""文档加载路由（F-01）：按格式分发到 Loader 实现（adapters/parsers）。"""
from __future__ import annotations

from finrag_saturn.core.exceptions import UnsupportedFormatError
from finrag_saturn.core.protocols import Loader


class LoaderRegistry:
    """格式 → Loader 注册表（R-01 多引擎位：同格式可后注册覆盖）。"""

    def __init__(self) -> None:
        self._loaders: dict[str, Loader] = {}

    def register(self, loader: Loader) -> None:
        """注册 Loader；formats 冲突时后注册者覆盖。"""
        for fmt in loader.formats:
            self._loaders[fmt.lower().lstrip(".")] = loader

    def loader_for(self, fmt: str) -> Loader:
        """按格式取 Loader；无匹配抛 UnsupportedFormatError。"""
        key = fmt.lower().lstrip(".")
        loader = self._loaders.get(key)
        if loader is None:
            raise UnsupportedFormatError(
                f"不支持的文档格式：{fmt or '(空)'}；已支持：{', '.join(self.supported())}"
            )
        return loader

    def supported(self) -> list[str]:
        return sorted(self._loaders)
