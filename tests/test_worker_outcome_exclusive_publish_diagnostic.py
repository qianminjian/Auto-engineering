"""只在隔离目录探测 macOS 原生禁止覆盖目录发布能力。"""

from __future__ import annotations

import ctypes
import errno
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.subprocess_env import build_test_subprocess_env


def _rename_exclusive(source: Path, destination: Path) -> int:
    libc = ctypes.CDLL(None, use_errno=True)
    renamex_np = libc.renamex_np
    renamex_np.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
    renamex_np.restype = ctypes.c_int
    ctypes.set_errno(0)
    # macOS SDK sys/stdio.h: RENAME_EXCL = 0x00000004.
    result = renamex_np(bytes(source), bytes(destination), 0x00000004)
    return 0 if result == 0 else ctypes.get_errno()


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS 原生 API 隔离诊断")
def test_exclusive_rename_preserves_an_existing_empty_directory(
    tmp_path: Path,
) -> None:
    prepared = tmp_path / "prepared"
    prepared.mkdir()
    (prepared / "outcome.json").write_text("new", encoding="utf-8")
    published = tmp_path / "published"
    published.mkdir()

    assert _rename_exclusive(prepared, published) == errno.EEXIST
    assert prepared.is_dir()
    assert (prepared / "outcome.json").read_text(encoding="utf-8") == "new"
    assert list(published.iterdir()) == []


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS 原生 API 隔离诊断")
def test_exclusive_rename_publishes_prepared_pair_together(tmp_path: Path) -> None:
    prepared = tmp_path / "prepared"
    prepared.mkdir()
    (prepared / "outcome.json").write_text("{}", encoding="utf-8")
    (prepared / "receipt.json").write_text("{}", encoding="utf-8")
    published = tmp_path / "published"

    assert _rename_exclusive(prepared, published) == 0
    assert not prepared.exists()
    assert {entry.name for entry in published.iterdir()} == {
        "outcome.json",
        "receipt.json",
    }


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS 原生 API 隔离诊断")
def test_exclusive_rename_preserves_a_dangling_destination_symlink(
    tmp_path: Path,
) -> None:
    prepared = tmp_path / "prepared"
    prepared.mkdir()
    published = tmp_path / "published"
    published.symlink_to("missing-directory", target_is_directory=True)

    assert _rename_exclusive(prepared, published) == errno.EEXIST
    assert prepared.is_dir()
    assert published.is_symlink()
    assert published.readlink() == Path("missing-directory")


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS 原生 API 隔离诊断")
def test_published_pair_remains_visible_after_publisher_sigkill(
    tmp_path: Path,
) -> None:
    code = (
        "import os, signal, sys\n"
        "from pathlib import Path\n"
        "from tests.test_worker_outcome_exclusive_publish_diagnostic "
        "import _rename_exclusive\n"
        "root = Path(sys.argv[1])\n"
        "prepared = root / 'prepared'\n"
        "prepared.mkdir()\n"
        "(prepared / 'outcome.json').write_text('{}', encoding='utf-8')\n"
        "(prepared / 'receipt.json').write_text('{}', encoding='utf-8')\n"
        "assert _rename_exclusive(prepared, root / 'published') == 0\n"
        "os.kill(os.getpid(), signal.SIGKILL)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path)],
        cwd=Path(__file__).parents[1],
        env=build_test_subprocess_env(),
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )

    assert result.returncode == -signal.SIGKILL
    published = tmp_path / "published"
    assert {entry.name for entry in published.iterdir()} == {
        "outcome.json",
        "receipt.json",
    }
    assert not (tmp_path / "prepared").exists()


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS 原生 API 隔离诊断")
@pytest.mark.parametrize("include_receipt", (False, True))
def test_sigkill_before_publication_never_exposes_a_package(
    tmp_path: Path, include_receipt: bool
) -> None:
    code = (
        "import os, signal, sys\n"
        "from pathlib import Path\n"
        "root = Path(sys.argv[1])\n"
        "prepared = root / 'prepared'\n"
        "prepared.mkdir()\n"
        "(prepared / 'outcome.json').write_text('{}', encoding='utf-8')\n"
        "if sys.argv[2] == 'with-receipt':\n"
        "    (prepared / 'receipt.json').write_text('{}', encoding='utf-8')\n"
        "os.kill(os.getpid(), signal.SIGKILL)\n"
    )
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            code,
            str(tmp_path),
            "with-receipt" if include_receipt else "without-receipt",
        ],
        cwd=Path(__file__).parents[1],
        env=build_test_subprocess_env(),
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )

    assert result.returncode == -signal.SIGKILL
    assert not (tmp_path / "published").exists()
    assert {entry.name for entry in (tmp_path / "prepared").iterdir()} == (
        {"outcome.json", "receipt.json"}
        if include_receipt
        else {"outcome.json"}
    )


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS 原生 API 隔离诊断")
def test_two_publishers_cannot_replace_each_others_result(tmp_path: Path) -> None:
    code = (
        "import sys, time\n"
        "from pathlib import Path\n"
        "from tests.test_worker_outcome_exclusive_publish_diagnostic "
        "import _rename_exclusive\n"
        "root, label = Path(sys.argv[1]), sys.argv[2]\n"
        "prepared = root / ('prepared-' + label)\n"
        "prepared.mkdir()\n"
        "(prepared / 'outcome.json').write_text(label, encoding='utf-8')\n"
        "(prepared / 'receipt.json').write_text(label, encoding='utf-8')\n"
        "(root / ('ready-' + label)).touch()\n"
        "deadline = time.monotonic() + 5\n"
        "while not (root / 'go').exists() and time.monotonic() < deadline:\n"
        "    time.sleep(0.01)\n"
        "if not (root / 'go').exists():\n"
        "    raise SystemExit(2)\n"
        "print(_rename_exclusive(prepared, root / 'published'), flush=True)\n"
    )
    processes: list[subprocess.Popen[str]] = []
    try:
        for label in ("A", "B"):
            processes.append(
                subprocess.Popen(
                    [sys.executable, "-c", code, str(tmp_path), label],
                    cwd=Path(__file__).parents[1],
                    env=build_test_subprocess_env(),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
            )
        deadline = time.monotonic() + 5
        while not all((tmp_path / f"ready-{label}").exists() for label in ("A", "B")):
            assert time.monotonic() < deadline
            assert all(process.poll() is None for process in processes)
            time.sleep(0.01)
        (tmp_path / "go").touch()
        results = [process.communicate(timeout=10) for process in processes]
        assert [process.returncode for process in processes] == [0, 0]
        assert sorted(int(stdout.strip()) for stdout, _ in results) == [0, errno.EEXIST]
        published = tmp_path / "published"
        winner = (published / "outcome.json").read_text(encoding="utf-8")
        assert winner in {"A", "B"}
        assert (published / "receipt.json").read_text(encoding="utf-8") == winner
        loser = "B" if winner == "A" else "A"
        assert (tmp_path / f"prepared-{loser}" / "outcome.json").read_text(
            encoding="utf-8"
        ) == loser
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
                process.communicate(timeout=5)
