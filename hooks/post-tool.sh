#!/bin/sh
# Claude PostToolUse/SubagentStop：固化原生返回与 Worker 生命周期观察。

set -u

SCRIPT_DIR=$(CDPATH= cd -- "${0%/*}" && pwd -P)
scope_host=claude-code
. "$SCRIPT_DIR/scope.sh"
PLUGIN_DIR=${PLUGIN_ROOT:-$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd -P)}
RUNTIME_PYTHON=$("$PLUGIN_DIR/scripts/ae-run" --print-runtime-python 2>/dev/null) || RUNTIME_PYTHON=
if [ -z "$RUNTIME_PYTHON" ]; then
    printf '%s\n' '{"systemMessage":"Auto-Engineering Hook 运行环境不可用，未固化原生证据"}'
    exit 0
fi
if [ -x "$RUNTIME_PYTHON" ]; then
    export PYTHONSAFEPATH=1 PYTHONPATH="$PLUGIN_DIR"
    exec "$RUNTIME_PYTHON" -m auto_engineering.host.claude_hooks
fi
exec "$PLUGIN_DIR/scripts/ae-run" --run-module auto_engineering.host.claude_hooks
