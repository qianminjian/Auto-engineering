"""持续失败诊断缓存的确定性行为。"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType, SimpleNamespace


def _load_conftest() -> ModuleType:
    path = Path(__file__).with_name("conftest.py")
    spec = importlib.util.spec_from_file_location("isolated_test_conftest", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("测试配置文件无法加载")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_successful_test_clears_stale_failure_count(tmp_path) -> None:
    conftest = _load_conftest()

    cache = tmp_path / "failures.json"
    conftest._FAILURE_CACHE = cache
    conftest._write_failures({"tests/test_example.py::test_case": 4})

    conftest.pytest_runtest_logreport(
        SimpleNamespace(
            when="call",
            nodeid="tests/test_example.py::test_case",
            failed=False,
            passed=True,
        )
    )

    assert conftest._read_failures() == {}


def test_failed_test_increments_failure_count(tmp_path) -> None:
    conftest = _load_conftest()

    cache = tmp_path / "failures.json"
    conftest._FAILURE_CACHE = cache
    conftest._write_failures({"tests/test_example.py::test_case": 1})

    conftest.pytest_runtest_logreport(
        SimpleNamespace(
            when="call",
            nodeid="tests/test_example.py::test_case",
            failed=True,
            passed=False,
        )
    )

    assert conftest._read_failures() == {"tests/test_example.py::test_case": 2}
