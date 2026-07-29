"""tests/performance/ 共享 conftest。

仅做 sys.path 注入,让 pytest_benchmark_template.py 能 import backend 模块。
独立于 tests/backend/conftest.py,避免 scope 冲突。
"""

from __future__ import annotations

import sys
from pathlib import Path

_BACKEND_ROOT = Path(__file__).resolve().parents[2] / "backend"
if _BACKEND_ROOT.is_dir() and str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))
