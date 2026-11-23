from __future__ import annotations

from tests.subprocess_env import build_test_subprocess_env


def test_subprocess_environment_excludes_unlisted_parent_variables(
    monkeypatch,
) -> None:
    monkeypatch.setenv("PATH", "/test/bin")
    monkeypatch.setenv("AE_TEST_UNRELATED_SECRET", "synthetic-secret")

    environment = build_test_subprocess_env()

    assert environment["PATH"] == "/test/bin"
    assert "AE_TEST_UNRELATED_SECRET" not in environment
