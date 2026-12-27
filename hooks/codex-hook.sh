#!/bin/sh
# Codex lifecycle hook dispatcher: stdin JSON → HostEvent normalization.

set -u

HOOK_EVENT=${1:-}
case "$HOOK_EVENT" in
    SessionStart|PreToolUse|PostToolUse|Stop|SessionEnd|SubagentStop)
        export AE_CODEX_HOOK_EVENT="$HOOK_EVENT"
        ;;
    *)
        printf '%s\n' "Auto-Engineering Hook 缺少有效事件类型，已拒绝执行。" >&2
        exit 2
        ;;
esac

SCRIPT_DIR=$(CDPATH= cd -- "${0%/*}" && pwd -P)
scope_host=codex
. "$SCRIPT_DIR/scope.sh"
PLUGIN_DIR=${PLUGIN_ROOT:-$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd -P)}
RUNTIME_PYTHON=$("$PLUGIN_DIR/scripts/ae-run" --print-runtime-python 2>/dev/null) || RUNTIME_PYTHON=
if [ -z "$RUNTIME_PYTHON" ]; then
    printf '%s\n' '{"systemMessage":"Auto-Engineering 项目运行时路径不可用，已安全跳过"}'
    exit 0
fi
if [ -x "$RUNTIME_PYTHON" ]; then
    exec "$RUNTIME_PYTHON" -m auto_engineering.host.codex_hooks
fi

if command -v uv >/dev/null 2>&1; then
    exec "$PLUGIN_DIR/scripts/ae-run" --run-module auto_engineering.host.codex_hooks
fi

printf '%s\n' \
    '{"systemMessage":"Auto-Engineering Hook 运行环境不可用，已安全跳过"}'
exit 0
