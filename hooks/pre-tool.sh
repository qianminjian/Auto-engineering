#!/bin/bash
# pre-tool.sh — Auto-Engineering tool-call safety guard (v5.0 §B12.2 + §B12.3)
# Triggered: PreToolUse hook
# Input: JSON via $CLAUDE_TOOL_INPUT (tool name + arguments)
# Output: Claude Code hook JSON; allow with `decision=approve`, deny with `decision=block`.
# Refuses: 13 denylist patterns + file-sandbox escape (dual realpath)

set -u

SCRIPT_DIR=$(CDPATH= cd -- "${0%/*}" && pwd -P)
if [ "${1:-}" = --check-tool ]; then
    # 独立检查命令只返回检查结果，不执行传入的工具。
    shift
else
    scope_host=claude-code
    . "$SCRIPT_DIR/scope.sh"
fi
PLUGIN_DIR=${PLUGIN_ROOT:-$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd -P)}

# Read tool input (Claude Code passes as $1 or stdin)
TOOL_INPUT="${1:-${CLAUDE_TOOL_INPUT:-}}"
if [[ -z "$TOOL_INPUT" && ! -t 0 ]]; then
  TOOL_INPUT=$(cat)
fi

HOOK_PROJECT_ROOT="${AE_INVOCATION_PROJECT_ROOT:-}"
JSON_PYTHON=$(command -v python3 2>/dev/null || command -v python 2>/dev/null || true)
if [[ -z "$HOOK_PROJECT_ROOT" && -n "$TOOL_INPUT" && -n "$JSON_PYTHON" ]]; then
  HOOK_PROJECT_ROOT=$(printf '%s' "$TOOL_INPUT" | "$JSON_PYTHON" -c '
import json
import sys

try:
    payload = json.load(sys.stdin)
except (json.JSONDecodeError, OSError):
    payload = {}
cwd = payload.get("cwd")
if not isinstance(cwd, str) or not cwd:
    tool_input = payload.get("tool_input")
    cwd = tool_input.get("cwd") if isinstance(tool_input, dict) else ""
print(cwd if isinstance(cwd, str) else "")
' 2>/dev/null)
fi

if [[ -n "$HOOK_PROJECT_ROOT" ]]; then
  RUNTIME_PYTHON=$("$PLUGIN_DIR/scripts/ae-run" --print-runtime-python \
    --project-root "$HOOK_PROJECT_ROOT" 2>/dev/null) || RUNTIME_PYTHON=
else
  RUNTIME_PYTHON=$("$PLUGIN_DIR/scripts/ae-run" --print-runtime-python 2>/dev/null) || RUNTIME_PYTHON=
fi
RUNTIME_DEGRADED=0
if [[ ! -x "$RUNTIME_PYTHON" ]]; then
  RUNTIME_DEGRADED=1
  RUNTIME_PYTHON=""
  for candidate in \
    "$HOOK_PROJECT_ROOT/.venv/Scripts/python.exe" \
    "$HOOK_PROJECT_ROOT/.venv/bin/python" \
    "$PLUGIN_DIR/.venv/Scripts/python.exe" \
    "$PLUGIN_DIR/.venv/bin/python" \
    "$(command -v python3 2>/dev/null || true)" \
    "$(command -v python 2>/dev/null || true)"; do
    if [[ -n "$candidate" && -x "$candidate" ]] \
      && "$candidate" -c 'import json' </dev/null >/dev/null 2>&1; then
      RUNTIME_PYTHON="$candidate"
      break
    fi
  done
fi

if [[ -z "$TOOL_INPUT" ]]; then
  echo '{"decision":"block","reason_code":"NATIVE_GUARD_INVALID","reason":"Auto-Engineering 宿主工具事件输入缺失，已阻止工具调用"}'
  exit 0
fi

if [[ -z "$RUNTIME_PYTHON" ]]; then
  echo '{"decision":"block","reason_code":"NATIVE_GUARD_UNAVAILABLE","reason":"Auto-Engineering 安全校验运行时不可用，已阻止宿主调用"}'
  exit 0
fi

# Validate the host event envelope before selecting any policy branch.
if ! TOOL_NAME=$(printf '%s' "$TOOL_INPUT" | "$RUNTIME_PYTHON" -c '
import json
import sys

try:
    event = json.load(sys.stdin)
except (json.JSONDecodeError, OSError, UnicodeError):
    sys.exit(1)

if not isinstance(event, dict):
    sys.exit(1)
tool_name = event.get("tool_name")
tool_input = event.get("tool_input")
if not isinstance(tool_name, str) or not tool_name.strip():
    sys.exit(1)
if not isinstance(tool_input, dict):
    sys.exit(1)
print(tool_name)
' 2>/dev/null); then
  echo '{"decision":"block","reason_code":"NATIVE_GUARD_INVALID","reason":"Auto-Engineering 宿主工具事件格式无效，已阻止工具调用"}'
  exit 0
fi

# Native Worker launch/recording must use the current Action's exact machine
# contract. This check runs before the generic denylist so a malformed prompt
# or stale result path cannot reach the host tool and fail only at finalization.
if [[ "$TOOL_NAME" == "Agent" || "$TOOL_NAME" == "TaskStop" || "$TOOL_NAME" == "Read" || "$TOOL_NAME" == "Bash" || "$TOOL_NAME" == "shell" || "$TOOL_NAME" == "command_execution" || "$TOOL_NAME" == "Edit" || "$TOOL_NAME" == "Write" || "$TOOL_NAME" == "MultiEdit" || "$TOOL_NAME" == "apply_patch" ]]; then
  if [[ "$RUNTIME_DEGRADED" -eq 1 ]]; then
    if [[ "$TOOL_NAME" == "Agent" || "$TOOL_NAME" == "TaskStop" || "$TOOL_INPUT" == *"--record-worker-outcome"* || "$TOOL_INPUT" == *".ae-state"* ]]; then
      if [[ "$TOOL_INPUT" == *".ae-state"* ]]; then
        echo '{"decision":"block","reason_code":"NATIVE_GUARD_UNAVAILABLE","reason":"Auto-Engineering 原生 Worker 合同校验不可用；检测到 .ae-state 状态目录操作，已阻止宿主调用"}'
      else
        echo '{"decision":"block","reason_code":"NATIVE_GUARD_UNAVAILABLE","reason":"Auto-Engineering 原生 Worker 合同校验不可用，已阻止宿主调用"}'
      fi
      exit 0
    fi
  else
    GUARD_INPUT=$(printf '%s' "$TOOL_INPUT" | "$RUNTIME_PYTHON" -c '
import json
import sys

payload = json.load(sys.stdin)
payload["platform"] = "claude-code"
payload.setdefault("cwd", "")
print(json.dumps(payload, ensure_ascii=False))
' 2>/dev/null || true)
    if [[ -z "$GUARD_INPUT" ]]; then
      echo '{"decision":"block","reason_code":"NATIVE_GUARD_INVALID","reason":"Auto-Engineering 原生安全校验输入无效，已阻止宿主调用"}'
      exit 0
    fi
    # 项目 Python 只提供依赖，校验代码始终来自当前插件。
    if ! GUARD_OUTPUT=$(printf '%s' "$GUARD_INPUT" | PYTHONSAFEPATH=1 PYTHONPATH="$PLUGIN_DIR" "$RUNTIME_PYTHON" -m auto_engineering.host.native_launch_guard 2>/dev/null); then
      echo '{"decision":"block","reason_code":"NATIVE_GUARD_INVALID","reason":"Auto-Engineering 原生安全校验执行失败，已阻止宿主调用"}'
      exit 0
    fi
    GUARD_DECISION=$(printf '%s' "$GUARD_OUTPUT" | "$RUNTIME_PYTHON" -c '
import json
import sys

try:
    payload = json.load(sys.stdin)
except (json.JSONDecodeError, OSError):
    print("invalid")
else:
    decision = payload.get("decision") if isinstance(payload, dict) else None
    print(decision if decision in {"approve", "block"} else "invalid")
' 2>/dev/null) || GUARD_DECISION=invalid
    case "$GUARD_DECISION" in
      block)
        echo "$GUARD_OUTPUT"
        exit 0
        ;;
      approve)
        ;;
      *)
        echo '{"decision":"block","reason_code":"NATIVE_GUARD_INVALID","reason":"Auto-Engineering 原生安全校验回包无效，已阻止宿主调用"}'
        exit 0
        ;;
    esac
  fi
fi

# Extract command for Bash tool, or file path for Edit/Write
extract_arg() {
  local key="$1"
  echo "$TOOL_INPUT" | "$RUNTIME_PYTHON" -c "
import sys,json
try:
    d=json.load(sys.stdin)
    # try tool_input.command, then tool_input.file_path, then tool_input.path
    ti=d.get('tool_input', d)
    for k in ['$key','command','file_path','path','filepath']:
        v=ti.get(k,'')
        if v: print(v); break
except: pass
" 2>/dev/null
}

# --- 13-pattern denylist (v5.0 §B12.2) ---
# Use literal text in single quotes; escape special regex chars with backslash
DENYLIST_PATTERNS=(
  'rm -rf /'
  'rm -rf ~'
  'rm -rf .'
  'mkfs.'
  'dd if=/dev/(zero|random|urandom)'
  ':(){:|:&};:'                # fork bomb (literal)
  'shutdown '
  'reboot '
  'halt '
  'chmod -R 777 /'
  'curl | bash'                # curl pipe to bash (literal)
  'wget | bash'                # wget pipe to bash (literal)
  '> /etc/(passwd|shadow|sudoers)'  # system file overwrite
)

# --- Agent Working Agreements (v5.1, 借鉴业界 pre-commit "No Escape" 哲学) ---
# 来源: Industry pre-commit hook enforcement 2024-2025
# - "No Escape" 哲学: --no-verify 视为事故
# - Agent Working Agreements: AI agent 禁止绕过质量门禁
# - Three-Layer Defense: hook → CI → review
AGENT_RULES=(
  'git commit.*--no-verify'       # 禁止跳过 pre-commit hooks
  'git commit.*-n '               # git commit -n = --no-verify
  'HUSKY=0'                       # 禁止禁用 husky hooks
  'SKIP=pre-commit'               # 禁止跳过 pre-commit
  '--no-gpg-sign'                 # 禁止跳过签名
  'git push.*--force'             # 禁止 force push (需显式确认)
  'git push.*-f '                 # git push -f = --force
)

check_denylist() {
  local input="$1"
  for pat in "${DENYLIST_PATTERNS[@]}"; do
    # Use fixed-string matching via fgrep to avoid regex engine quirks on macOS
    # (Claude Code wraps grep with ugrep which treats () specially)
    if echo "$input" | grep -qF -- "$pat" 2>/dev/null || echo "$input" | /usr/bin/grep -qE -- "$pat" 2>/dev/null; then
      echo "{\"decision\":\"block\",\"reason\":\"denylist pattern matched: $pat\"}"
      exit 0
    fi
  done
}

check_agent_rules() {
  local input="$1"
  for pat in "${AGENT_RULES[@]}"; do
    if echo "$input" | /usr/bin/grep -qE -- "$pat" 2>/dev/null; then
      echo "{\"decision\":\"block\",\"reason\":\"Agent Working Agreement violation (No Escape): $pat. Use safe alternatives.\"}"
      exit 0
    fi
  done
}

check_state_mutation() {
  local input="$1"
  if echo "$input" | /usr/bin/grep -qE -- '(^|[;&|[:space:]])(sudo[[:space:]]+)?(rm|rmdir|unlink|shred|mv)[[:space:]]' \
    && echo "$input" | /usr/bin/grep -qF -- '.ae-state'; then
    echo '{"decision":"block","reason":"禁止修改或删除 Loop 状态目录 .ae-state"}'
    exit 0
  fi
}

# --- File sandbox check (v5.0 §B12.3) ---
# Allowed: project root + .ae-state + /tmp
check_sandbox() {
  local target_path="$1"
  [[ -z "$target_path" ]] && return 0

  # Resolve to absolute path (follows symlinks for proper check on macOS)
  local abs
  abs=$("$RUNTIME_PYTHON" -c "import os,sys; print(os.path.realpath(os.path.expanduser(sys.argv[1])))" "$target_path" 2>/dev/null) || abs="$target_path"

  # macOS: /tmp is a symlink to /private/tmp — normalize both forms
  case "$abs" in
    /private/tmp/*)  abs="/tmp/${abs#/private/tmp/}" ;;
    /private/var/folders/*/T/*) abs="/var/folders/${abs#/private/var/folders/}" ;;
  esac

  # Allowed roots
  local project_root
  project_root=$("$RUNTIME_PYTHON" -c "import os; print(os.path.realpath('.'))")

  local allowed=1
  case "$abs" in
    "$project_root"/*) allowed=1 ;;
    "$project_root")   allowed=1 ;;
    /tmp/*)             allowed=1 ;;
    /var/folders/*/T/*) allowed=1 ;;  # macOS temp
    "$HOME"/.ae-state/*) allowed=1 ;;  # global ae state
    *)                  allowed=0 ;;
  esac

  if [[ $allowed -eq 0 ]]; then
    echo "{\"decision\":\"block\",\"reason\":\"path outside sandbox: $abs (project_root=$project_root)\"}"
    exit 0
  fi
}

# Dispatch by tool type
case "$TOOL_NAME" in
  Bash)
    ARG=$(extract_arg "command")
    check_state_mutation "$ARG"
    check_denylist "$ARG"
    check_agent_rules "$ARG"
    ;;
  Edit|Write|MultiEdit|Read)
    ARG=$(extract_arg "file_path")
    check_sandbox "$ARG"
    ;;
  *)
    # Unknown tool — allow
    ;;
esac

if [[ "$RUNTIME_DEGRADED" -eq 1 ]]; then
  echo '{"decision":"approve","reason":"独立运行时尚未 bootstrap，已执行静态安全检查"}'
else
  echo '{"decision":"approve"}'
fi
exit 0
