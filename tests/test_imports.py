"""import 冒烟：全部子模块可导入（含 api/ui，需安装 extras）。"""
from __future__ import annotations

import importlib
import pkgutil

import finrag_saturn


def test_all_modules_importable() -> None:
    failed: list[str] = []
    for mod in pkgutil.walk_packages(finrag_saturn.__path__, prefix="finrag_saturn."):
        try:
            importlib.import_module(mod.name)
        except Exception as exc:  # noqa: BLE001
            failed.append(f"{mod.name}: {exc}")
    assert not failed, "以下模块导入失败：\n" + "\n".join(failed)
