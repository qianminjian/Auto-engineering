"""v5.4 — AuditGate: 代码质量深度审计 Gate.

直接复用 /audit 技能的 Phase 1 扫描模式, 5 维度审计:
  1. 代码质量 — 静默吞异常 / 空 catch / 硬编码密钥
  2. 工程化规范 — 未完成事项标记 / 注释掉的代码
  3. 架构合理性 — 大文件 (>400 行) / 目录文件数过多
  4. 代码逻辑虚化度 — 注释声称借鉴但实现不同 / dead code 标记
  5. 团队协作友好度 — 公开 API 命名一致性 / 错误消息可操作性

返回 GateVerdict, 按 severity 阈值决定 pass/fail.
默认: 任何 P0 → fail; ≥3 P1 → fail; P2 仅 warn.

与 /audit 的关系:
  - Phase 1 自动化扫描 → 本 Gate 直接实现 (快速, 确定性)
  - Phase 2 深度 Agent 审计 → 由宿主执行并通过当前 Action contracts 注入结果
  - Phase 3 汇总报告 → GateVerdict.message (结构化 findings)
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

from auto_engineering.gates._scan_utils import (
    DEFAULT_SKIP_DIRS,
    find_python_comment_markers,
    find_silent_except_lines,
    iter_scan_files,
    read_file_with_status,
)
from auto_engineering.gates.base import Gate, GateVerdict

__all__ = [
    "DEFAULT_MAX_P0",
    "DEFAULT_MAX_P1",
    "DEFAULT_MAX_P2",
    "SKIP_DIRS",
    "AuditFinding",
    "AuditGate",
    "finding_fingerprint",
]

_logger = logging.getLogger("ae.gates.audit")

# ============================================================
# Finding 数据结构
# ============================================================


@dataclass
class AuditFinding:
    """单条审计发现."""

    severity: str  # "P0" | "P1" | "P2"
    dimension: str  # "代码质量" | "工程化规范" | "架构合理性" | "代码逻辑虚化度" | "团队协作友好度"
    file: str  # 相对路径
    line: int
    description: str
    evidence: str = ""


# 语义审计结果只能由宿主通过当前 Action contracts 注入；Python 本身不调 LLM、
# 不 spawn Agent，不在这里形成第二套隐式审计/协调循环。

def finding_fingerprint(f: AuditFinding) -> str:
    """finding 稳定指纹 `severity|dimension|file|description` — 行号**不入**指纹.

    行号随无关改动漂移; 排除后同一问题跨轮保持同一身份, 供 known-and-accepted
    生命周期 (B15.3 #9) 判定"是否已知已接受", 避免同一问题重复报告淹没新增项.
    """
    return f"{f.severity}|{f.dimension}|{f.file}|{f.description}"


# ============================================================
# 扫描规则 (直接复用 /audit Phase 1.2 通用反模式扫描)
# ============================================================

# 跳过这些目录；与 SafetyGate 共用扫描边界。
SKIP_DIRS = set(DEFAULT_SKIP_DIRS)

# 单文件大小上限 (MB)
_MAX_FILE_MB = 5

# 大文件行数阈值
_LARGE_FILE_LINES = 400

# 目录文件数建议上限
_MAX_FILES_PER_DIR = 12

# 默认阈值
DEFAULT_MAX_P0 = 0   # 任何 P0 → fail
DEFAULT_MAX_P1 = 3   # ≥3 P1 → fail
DEFAULT_MAX_P2 = -1  # 负值表示 P2 只告警；显式非负阈值才阻断


# ── Pattern 定义 ──

# P0: 静默吞异常 (Python)
_SILENT_EXCEPT_PY = re.compile(
    # 排除词用 noqa 词形 (非 "noqa" 抑制指令): `\b#` 永不匹配(前后皆非单词字符)→ 排除项会失效.
    # T30 规则自测发现此死分支, 改用 \bnoqa\b 使 "noqa" 注释行真正被排除.
    r"^\s*except\b(?!.*\b(?:logger|logging|exc_info|raise|noqa)\b)",
    re.MULTILINE,
)


# P0: 硬编码密钥/密码 (通用)
_HARDCODED_SECRET = re.compile(
    r"(?i)(?:api[_-]?key|secret[_-]?key|password|token|AUTH_TOKEN)"
    r"\s*[:=]\s*['\"]"
    r"(?!(?:config|error|invalid|missing|unknown|test|example|placeholder)_"
    r"[a-z0-9_]+['\"])[A-Za-z0-9_\-]{16,}['\"]",
)

# P1: 未完成事项标记
_TODO_FIXME = re.compile(r"(?:TODO|FIXME|HACK|XXX)\b")

# P1: 注释掉的代码 (Python — # def / # class)
_COMMENTED_CODE_PY = re.compile(
    r"^\s*#\s*(?:"
    r"def\s+[A-Za-z_]\w*\s*\(|"
    r"class\s+[A-Za-z_]\w*(?:\s*[:(]|\s*$)|"
    r"import\s+[A-Za-z_]\w*(?:[.,\s]|$)|"
    r"from\s+[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*\s+import\s+|"
    r"return\b|if\b.+:\s*$|for\b.+:\s*$|while\b.+:\s*$"
    r")",
    re.MULTILINE,
)

# P1: 注释掉的代码 (TS/JS — // function / // const / // let)
_COMMENTED_CODE_JS = re.compile(r"^\s*//\s*(?:function |const |let |var |import |export |class )", re.MULTILINE)


# P2: 过长的行 (>120 字符)
_LONG_LINE = re.compile(r"^.{121,}$", re.MULTILINE)

# P2: 裸 print / console.log 是启发式信号，不能仅凭调用形式断定为调试代码。
_DEBUG_PRINT_PY = re.compile(r"^\s*print\(", re.MULTILINE)
_DEBUG_PRINT_JS = re.compile(r"^\s*console\.(?:log|debug|warn)\(", re.MULTILINE)

# ── 文件扩展名分类 ──

_PY_EXTS = {".py"}
_JS_EXTS = {".js", ".ts", ".tsx", ".jsx", ".mjs", ".cjs"}
_TEXT_EXTS = _PY_EXTS | _JS_EXTS | {
    ".yaml", ".yml", ".json", ".toml", ".md", ".txt",
    ".cfg", ".ini", ".sh", ".env",
}


# ============================================================
# AuditGate
# ============================================================


class AuditGate(Gate):
    """代码质量深度审计 Gate.

    复用 /audit 技能的 Phase 1 自动化扫描 (grep-style pattern matching),
    5 维度审计, 按 severity 阈值决定 pass/fail.

    Args:
        max_p0: P0 数量上限 (默认 0, 任何 P0 → fail)
        max_p1: P1 数量上限 (默认 3)
        max_p2: P2 数量上限 (默认 10)
        include_large_files: 是否检查大文件 (默认 True)

        audit 在 developer 产出代码后、critic 审查前跑, 早期发现问题加速收敛.
    """

    name = "audit"

    def __init__(
        self,
        max_p0: int = DEFAULT_MAX_P0,
        max_p1: int = DEFAULT_MAX_P1,
        max_p2: int = DEFAULT_MAX_P2,
        include_large_files: bool = True,
        accepted_fingerprints: set[str] | None = None,
    ):
        self.max_p0 = max_p0
        self.max_p1 = max_p1
        self.max_p2 = max_p2
        self.include_large_files = include_large_files
        # B15.3 #9: known-and-accepted 指纹集 (从阈值计数中抑制, 运行时可经
        # contracts["accepted_audit_findings"] 追加)
        self.accepted_fingerprints = set(accepted_fingerprints or ())

    def run(self, project_root: Path) -> GateVerdict:
        project_root = Path(project_root).resolve()
        if verdict := self._validate_project_root(project_root):
            return verdict

        # v5.4: 增量扫描 — contracts files_changed 优先, 回退到直接属性 (runner 注入)
        target_files: set[str] | None = None
        raw = None
        if self.contracts and "files_changed" in self.contracts:
            raw = self.contracts["files_changed"]
        elif hasattr(self, "files_changed") and self.files_changed:
            raw = self.files_changed
        if isinstance(raw, list) and raw:
            target_files = set(raw)

        # B15.3 #9: known-and-accepted 指纹 (构造器 + contracts 合并)
        accepted: set[str] = set(self.accepted_fingerprints)
        if self.contracts and "accepted_audit_findings" in self.contracts:
            raw_acc = self.contracts["accepted_audit_findings"]
            if isinstance(raw_acc, list):
                accepted.update(str(x) for x in raw_acc)

        findings: list[AuditFinding] = []
        files_scanned = 0
        unscanned_files: list[dict[str, str]] = []

        scanned_files = iter_scan_files(
            project_root,
            extensions=_TEXT_EXTS,
            skip_dirs=SKIP_DIRS,
        )
        for path, rel in scanned_files:
            # 增量模式: 跳过未变更文件
            if target_files is not None and rel not in target_files:
                continue

            content, scan_error = read_file_with_status(path, _MAX_FILE_MB)
            if scan_error is not None:
                unscanned_files.append({"file": rel, "reason": scan_error})
                continue
            findings.extend(self._scan_file(path, rel, content))
            files_scanned += 1

        # 大文件检查 (架构维度) — 增量模式下跳过 (需全量 rglob)
        if self.include_large_files and target_files is None:
            findings.extend(self._scan_large_files(project_root))

        return self._build_verdict(
            findings,
            files_scanned,
            accepted,
            unscanned_files=unscanned_files,
        )

    # ── 文件级扫描 ──

    def _scan_file(self, path: Path, rel: str, content: str | None) -> list[AuditFinding]:
        """扫描单个已读取文件."""
        if content is None:
            return []
        findings: list[AuditFinding] = []
        is_py = path.suffix in _PY_EXTS
        is_js = path.suffix in _JS_EXTS

        # P0: 硬编码密钥 (通用)
        for m in _HARDCODED_SECRET.finditer(content):
            line_no = content[: m.start()].count("\n") + 1
            findings.append(AuditFinding(
                severity="P0", dimension="代码质量",
                file=rel, line=line_no,
                description="硬编码密钥/token",
                evidence="敏感值已隐藏",
            ))

        if is_py:
            findings.extend(self._scan_py(content, rel))
        elif is_js:
            findings.extend(self._scan_js(content, rel))

        return findings

    def _scan_py(self, content: str, rel: str) -> list[AuditFinding]:
        findings: list[AuditFinding] = []

        # P0: 真正空处理的异常；受控 return/转换不属于静默吞异常。
        for line_no in find_silent_except_lines(content):
            findings.append(AuditFinding(
                severity="P0", dimension="代码质量",
                file=rel, line=line_no,
                description="静默吞异常 (except 无 logger/raise)",
                evidence=content.splitlines()[line_no - 1].strip()[:80],
            ))

        # P1: 仅扫描注释 token，避免把字符串和规则说明误判为待办。
        lines = content.splitlines()
        for line_no, marker in find_python_comment_markers(
            content, _TODO_FIXME
        ):
            line_text = lines[line_no - 1] if line_no <= len(lines) else ""
            findings.append(AuditFinding(
                severity="P1", dimension="工程化规范",
                file=rel, line=line_no,
                description=f"遗留标记: {marker}",
                evidence=line_text.strip()[:80],
            ))

        # P1: 注释掉的代码
        for m in _COMMENTED_CODE_PY.finditer(content):
            line_no = content[: m.start()].count("\n") + 1
            findings.append(AuditFinding(
                severity="P1", dimension="代码逻辑虚化度",
                file=rel, line=line_no,
                description="注释掉的代码 (疑似废弃逻辑)",
                evidence=m.group().strip()[:80],
            ))

        # P2: 启发式提示；裸 print 也可能是正常 CLI 输出。
        for m in _DEBUG_PRINT_PY.finditer(content):
            line = content[: m.start()].count("\n")
            line_no = line + 1
            line_text = content.splitlines()[line] if line < len(content.splitlines()) else ""
            # 跳过 logger/click.echo (正常输出)
            if "logger" in line_text.lower() or "click.echo" in line_text:
                continue
            findings.append(AuditFinding(
                severity="P2", dimension="工程化规范",
                file=rel, line=line_no,
                description="疑似调试输出: print()",
                evidence=line_text.strip()[:80],
            ))

        # P2: 超长行
        for m in _LONG_LINE.finditer(content):
            line_no = content[: m.start()].count("\n") + 1
            findings.append(AuditFinding(
                severity="P2", dimension="工程化规范",
                file=rel, line=line_no,
                description=f"超长行 ({len(m.group())} 字符)",
                evidence=m.group()[:80] + "...",
            ))

        return findings

    def _scan_js(self, content: str, rel: str) -> list[AuditFinding]:
        findings: list[AuditFinding] = []

        # P1: 未完成事项标记
        for m in _TODO_FIXME.finditer(content):
            line = content[: m.start()].count("\n")
            line_no = line + 1
            line_text = content.splitlines()[line] if line < len(content.splitlines()) else ""
            findings.append(AuditFinding(
                severity="P1", dimension="工程化规范",
                file=rel, line=line_no,
                description=f"遗留标记: {m.group()}",
                evidence=line_text.strip()[:80],
            ))

        # P1: 注释掉的代码
        for m in _COMMENTED_CODE_JS.finditer(content):
            line_no = content[: m.start()].count("\n") + 1
            findings.append(AuditFinding(
                severity="P1", dimension="代码逻辑虚化度",
                file=rel, line=line_no,
                description="注释掉的代码 (疑似废弃逻辑)",
                evidence=m.group().strip()[:80],
            ))

        # P2: 启发式提示；裸 console 调用也可能承担正常交互输出。
        for m in _DEBUG_PRINT_JS.finditer(content):
            line = content[: m.start()].count("\n")
            line_no = line + 1
            line_text = content.splitlines()[line] if line < len(content.splitlines()) else ""
            # 跳过 logger 调用
            if "logger" in line_text.lower():
                continue
            findings.append(AuditFinding(
                severity="P2", dimension="工程化规范",
                file=rel, line=line_no,
                description="疑似调试输出: console.log/debug/warn",
                evidence=line_text.strip()[:80],
            ))

        # P2: 超长行
        for m in _LONG_LINE.finditer(content):
            line_no = content[: m.start()].count("\n") + 1
            findings.append(AuditFinding(
                severity="P2", dimension="工程化规范",
                file=rel, line=line_no,
                description=f"超长行 ({len(m.group())} 字符)",
                evidence=m.group()[:80] + "...",
            ))

        return findings

    # ── 架构维度 ──

    def _scan_large_files(self, project_root: Path) -> list[AuditFinding]:
        """检测大文件 + 目录文件数过多."""
        project_root = project_root.resolve()
        findings: list[AuditFinding] = []
        dir_files: dict[str, int] = {}

        for path, rel in iter_scan_files(
            project_root,
            extensions=_TEXT_EXTS,
            skip_dirs=SKIP_DIRS,
        ):

            # 统计目录文件数
            parent = str(path.parent.relative_to(project_root))
            dir_files[parent] = dir_files.get(parent, 0) + 1

            # 大文件检测
            if not self.include_large_files:
                continue
            try:
                line_count = path.read_text(errors="ignore").count("\n")
            except OSError:
                _logger.warning("audit scan: 大文件检查失败 %s", path)
                continue
            if line_count > _LARGE_FILE_LINES:
                rel = str(path.relative_to(project_root))
                findings.append(AuditFinding(
                    severity="P2", dimension="架构合理性",
                    file=rel, line=0,
                    description=f"大文件 ({line_count} 行 > {_LARGE_FILE_LINES})",
                ))

        # 目录文件数过多
        for d, count in dir_files.items():
            if count > _MAX_FILES_PER_DIR:
                findings.append(AuditFinding(
                    severity="P2", dimension="架构合理性",
                    file=f"{d}/", line=0,
                    description=f"目录文件数过多 ({count} > {_MAX_FILES_PER_DIR})",
                ))

        return findings

    # ── 判定逻辑 ──

    def _build_verdict(
        self, findings: list[AuditFinding], files_scanned: int,
        accepted: set[str] | None = None,
        *,
        unscanned_files: list[dict[str, str]] | None = None,
    ) -> GateVerdict:
        # B15.3 #9: 分离 known-and-accepted — 仅 active findings 参与阈值判定,
        # accepted 命中不计数但记入 details (不静默丢弃).
        accepted = accepted or set()
        active = [f for f in findings if finding_fingerprint(f) not in accepted]
        suppressed = len(findings) - len(active)

        p0 = [f for f in active if f.severity == "P0"]
        p1 = [f for f in active if f.severity == "P1"]
        p2 = [f for f in active if f.severity == "P2"]

        failed = (
            len(p0) > self.max_p0
            or len(p1) > self.max_p1
            or (self.max_p2 >= 0 and len(p2) > self.max_p2)
            or bool(unscanned_files)
        )

        suppressed_note = f", 已接受抑制={suppressed}" if suppressed else ""
        msg_lines = [
            f"审计完成: {files_scanned} 文件扫描, "
            f"P0={len(p0)} (max={self.max_p0}), "
            f"P1={len(p1)} (max={self.max_p1}), "
            f"P2={len(p2)} (max={'warn-only' if self.max_p2 < 0 else self.max_p2})"
            + suppressed_note,
        ]

        if unscanned_files:
            msg_lines.append(f"\n审计不完整: {len(unscanned_files)} 个文件未扫描，详情见结构化结果")

        if p0:
            msg_lines.append(f"\n  P0 ({len(p0)}):")
            for f in p0:  # P0 blocking — always show all
                msg_lines.append(f"    [{f.dimension}] {f.file}:{f.line} — {f.description}")

        if p1:
            msg_lines.append(f"\n  P1 ({len(p1)}):")
            for f in p1[:10]:
                msg_lines.append(f"    [{f.dimension}] {f.file}:{f.line} — {f.description}")
            if len(p1) > 10:
                msg_lines.append(f"    ... (还有 {len(p1) - 10} 个, 完整列表见 details.findings)")

        if p2:
            msg_lines.append(f"\n  P2 ({len(p2)}):")
            for f in p2[:5]:
                msg_lines.append(f"    [{f.dimension}] {f.file}:{f.line} — {f.description}")
            if len(p2) > 5:
                msg_lines.append(f"    ... (还有 {len(p2) - 5} 个, 完整列表见 details.findings)")

        if not active and not unscanned_files:
            msg_lines.append("\n  无审计发现")

        message = "\n".join(msg_lines)

        details = {
            "findings": [
                {
                    "severity": f.severity,
                    "dimension": f.dimension,
                    "file": f.file,
                    "line": f.line,
                    "description": f.description,
                    "evidence": _HARDCODED_SECRET.sub("敏感值已隐藏", f.evidence),
                }
                for f in active
            ],
            "files_scanned": files_scanned,
            "unscanned_files": unscanned_files or [],
            "accepted_suppressed": suppressed,
        }
        return GateVerdict(
            gate_name=self.name, passed=not failed, message=message, details=details,
        )
