"""运行时/本地文件路径解析：数据与配置不在 git 检出目录内。

仓库 ``finrag-saturn`` 只保存可发布内容；运行时状态（.env、密钥、SQLite、
语料、日志、报告）放在同级的 ``finrag-saturn-local``。默认查找顺序：

1. 环境变量 ``FINRAG_LOCAL_DIR``（显式覆盖，容器/CI 可用）；
2. 仓库同级的 ``finrag-saturn-local``（存在时）；
3. 仓库根目录（本地目录缺失时回退，保证 CI/单测可运行）。

脚本直接执行时 ``sys.path[0]`` 即 ``scripts/``，``import _local_paths`` 可用。
"""
from __future__ import annotations

import os
from pathlib import Path


def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def local_root() -> Path:
    override = os.environ.get("FINRAG_LOCAL_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    sibling = repo_root().parent / "finrag-saturn-local"
    return sibling if sibling.is_dir() else repo_root()


def data_dir() -> Path:
    return local_root() / "data"


def corpus_dir() -> Path:
    return local_root() / "corpus"


def reports_dir() -> Path:
    return local_root() / "reports"


def logs_dir() -> Path:
    return local_root() / "logs"


def config_env() -> Path:
    return local_root() / "config" / ".env"
