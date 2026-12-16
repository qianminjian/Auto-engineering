"""为测试子进程提供最小环境，避免继承用户凭据。"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping

_INHERITED_ENV_KEYS = (
    "PATH",
    "HOME",
    "TMPDIR",
    "TEMP",
    "TMP",
    "SYSTEMROOT",
    "WINDIR",
    "UV_CACHE_DIR",
)


def build_test_subprocess_env(
    overrides: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """复制运行测试所需的基础变量，再合并调用方明确指定的变量。"""

    environment = {
        key: os.environ[key]
        for key in _INHERITED_ENV_KEYS
        if key in os.environ
    }
    environment.update(overrides or {})
    # 依赖由测试前的 uv sync 准备。临时项目没有版本约束，uv venv
    # 自行选解释器可能切换 Python 小版本，导致已缓存的轮子无法复用。
    environment.update({
        "UV_OFFLINE": "1",
        "UV_PYTHON": sys.executable,
        "UV_PYTHON_DOWNLOADS": "never",
    })
    return environment
