"""分层断言（FRS-RA-003 3.2/12.2）：

core/ 不得 import fastapi/streamlit/pydantic，也不得 import 本包的 api/ui/adapters。
以 AST 静态扫描固化，防止后续里程碑违规。
"""
from __future__ import annotations

import ast
from pathlib import Path

import finrag_saturn

CORE = Path(finrag_saturn.__file__).resolve().parent / "core"
FORBIDDEN_ROOTS = {"fastapi", "streamlit", "pydantic"}
FORBIDDEN_PREFIXES = ("finrag_saturn.api", "finrag_saturn.ui", "finrag_saturn.adapters")


def _imported_roots(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_core_layering_rules() -> None:
    violations: list[str] = []
    for py in sorted(CORE.rglob("*.py")):
        tree = ast.parse(py.read_text(encoding="utf-8"))
        for name in _imported_roots(tree):
            root = name.split(".")[0]
            if root in FORBIDDEN_ROOTS or name.startswith(FORBIDDEN_PREFIXES):
                violations.append(f"{py.relative_to(CORE)}: import {name}")
    assert not violations, "core/ 分层违规：\n" + "\n".join(violations)
