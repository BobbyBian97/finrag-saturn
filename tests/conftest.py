"""pytest 共享配置：确保 src/ 在 sys.path（未安装时也可跑测试）。"""
from __future__ import annotations

import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
