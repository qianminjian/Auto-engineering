"""在独立目录验证 GitHub 插件市场安装，结果仅代表安装与启动。"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

SOURCE = "https://github.com/qianminjian/Auto-engineering.git"
NAME = "auto-engineering"
CHECKOUT = Path(__file__).resolve().parents[1]


def failure_kind(stderr: bytes) -> str:
    for pattern, category in (
        (b"timed out|timeout", "network_timeout"),
        (b"certificate|tls error", "tls_error"),
        (b"permission denied", "permission_denied"),
        (b"failed to download|failed to fetch|failed to connect", "download_failed"),
        (b"failed to build", "build_failed"),
        (b"modulenotfounderror", "module_missing"),
    ):
        if re.search(pattern, stderr, re.IGNORECASE):
            return category
    return "unknown"


def new_workspace(parent: Path, checkout: Path) -> Path:
    if parent.resolve().is_relative_to(checkout.resolve()):
        raise ValueError("验收目录不能位于开发目录内")
    return Path(tempfile.mkdtemp(prefix="loop-market-", dir=parent.resolve()))


def clean_env(home: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k.lower() in {"https_proxy", "http_proxy", "no_proxy"}}
    dirs = []
    for name in ("uv", "git", "node", "claude", "codex", "python3"):
        executable = shutil.which(name)
        if (executable and not Path(executable).absolute().parent.resolve().is_relative_to(CHECKOUT)
                and not Path(executable).resolve().is_relative_to(CHECKOUT)):
            dirs.append(str(Path(executable).absolute().parent))
    env.update(
        HOME=str(home), CODEX_HOME=str(home / ".codex"), CLAUDE_CONFIG_DIR=str(home / ".claude"),
        UV_CACHE_DIR=str(home / "uv-cache"), GIT_TERMINAL_PROMPT="0", PYTHONNOUSERSITE="1",
        PATH=os.pathsep.join(dict.fromkeys([*dirs, *os.defpath.split(os.pathsep)])),
    )
    return env


def verify_paths(paths: dict[str, str], plugin: Path, runtime: Path) -> None:
    if (
        Path(paths["prefix"]).resolve() != runtime
        or Path(paths["module"]).resolve() != plugin / "auto_engineering/__init__.py"
        or not Path(paths["dependency"]).resolve().is_relative_to(runtime)
    ):
        raise ValueError("加载来源不符合要求")
    for entry in paths["search"].split(os.pathsep):
        path = Path(entry).resolve()
        if path.is_relative_to(CHECKOUT) or (
            "site-packages" in path.parts and not path.is_relative_to(runtime)
        ):
            raise ValueError("检测到外部依赖路径")


PROBE = """
import json, os, sys, auto_engineering, pydantic
print(json.dumps(dict(prefix=sys.prefix, module=auto_engineering.__file__, dependency=pydantic.__file__,
                      search=os.pathsep.join(sys.path), python=sys.version.split()[0])))
"""


def probe(home: Path, host: str, commit: str) -> None:
    project = home / "project"
    project.mkdir()
    env = clean_env(home)
    for folder in (".codex", ".claude"):
        (home / folder).mkdir()

    def record(**fields: object) -> None:
        with (home / "probe.jsonl").open("a", encoding="utf-8") as stream:
            print(json.dumps({"host": host, "commit": commit, **fields}, ensure_ascii=False), file=stream)

    def run(stage: str, *cmd: str) -> str:
        start = time.monotonic()
        print(f"{host} {stage}", flush=True)
        record(stage=stage, status="started")
        try:
            result = subprocess.run(cmd, cwd=project, env=env, capture_output=True, timeout=180)
        except (OSError, subprocess.TimeoutExpired) as exc:
            record(stage=stage, error=type(exc).__name__, seconds=round(time.monotonic() - start, 2))
            raise
        elapsed = round(time.monotonic() - start, 2)
        record(stage=stage, exit_code=result.returncode, seconds=elapsed)
        print(f"耗时 {elapsed} 秒，退出码 {result.returncode}", flush=True)
        if result.returncode:
            category = failure_kind(result.stderr)
            record(stage=stage, error=category)
            print(f"错误分类 {category}", flush=True)
            raise RuntimeError(stage)
        return result.stdout.decode().strip()

    run("初始化空项目", "git", "init", "-q")
    run("下载市场", host, "plugin", "marketplace", "add", SOURCE)
    codex = host == "codex"
    base = home / (".codex" if codex else ".claude")
    market = base / (".tmp" if codex else "plugins") / "marketplaces" / NAME
    if run("核对提交", "git", "-C", str(market), "rev-parse", "HEAD") != commit:
        raise ValueError("下载提交不一致")
    run("安装插件", host, "plugin", "add" if codex else "install", f"{NAME}@{NAME}")
    (plugin,) = (base / "plugins/cache" / NAME / NAME).iterdir()
    if plugin.resolve() != plugin:
        raise ValueError("插件缓存越界")
    tree = run("核对安装文件", "git", "-C", str(market), "ls-tree", "-r", commit, "--",
               "scripts", "auto_engineering", "hooks", "pyproject.toml", "uv.lock")
    if not tree:
        raise ValueError("下载提交缺少插件文件")
    for row in tree.splitlines():
        meta, name = row.split("\t", 1)
        target = plugin / name
        if not target.resolve().is_relative_to(plugin):
            raise ValueError("文件越界")
        data = target.read_bytes()
        digest = hashlib.sha1(f"blob {len(data)}\0".encode() + data, usedforsecurity=False).hexdigest()
        if digest != meta.split()[-1]:
            raise ValueError("安装文件与提交不一致")
    runner = str(plugin / "scripts/ae-run")
    identity = json.loads(run("首次启动", runner, "build-info", "--format", "json"))
    run("检查循环入口", runner, "dev-loop", "--help")
    runtime = project / ".ae-state/.ae-runtime"
    if runtime.resolve() != runtime:
        raise ValueError("运行时目录越界")
    paths = json.loads(run("核对加载路径", str(runtime / "bin/python"), "-c", PROBE))
    verify_paths(paths, plugin, runtime)
    record(stage="安装与启动", status="pass", identity=identity, files=len(tree.splitlines()),
           python=paths["python"], module=str(Path(paths["module"]).relative_to(home)),
           dependency=str(Path(paths["dependency"]).relative_to(home)), runtime=str(runtime.relative_to(home)))
    # 与归档自检相同，仅在 doctor 子进程中模拟宿主信号，绝不作为真实会话证据。
    env.update({"CODEX_THREAD_ID": "install-probe"} if codex else {"CLAUDE_CODE": "1"})
    if "宿主模式已启用" not in run("模拟宿主环境检查", runner, "doctor"):
        raise ValueError("未识别模拟宿主")
    record(stage="模拟宿主环境检查", status="pass", product_acceptance="not_run")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent", type=Path, required=True)
    parser.add_argument("--commit", required=True)
    args = parser.parse_args()
    if not re.fullmatch("[0-9a-f]{40}", args.commit):
        parser.error("需要完整的 Git 提交编号")
    failed = False
    for host in ("codex", "claude"):
        home = new_workspace(args.parent, CHECKOUT)
        print(home, flush=True)
        try:
            probe(home, host, args.commit)
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
            with (home / "probe.jsonl").open("a", encoding="utf-8") as stream:
                print(json.dumps({"status": "failed", "error": type(exc).__name__}), file=stream)
            print(f"{host} 验收失败，错误类别 {type(exc).__name__}", flush=True)
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
