#!/bin/sh
# 只读判断，禁止在这里调用 ae-run 或加载项目依赖。
scope_python=$(command -v python3 || command -v python || true)
[ -n "$scope_python" ] || exit 0
scope_input=$(cat)
scope_root=$(printf '%s' "$scope_input" | "$scope_python" -ISB "$SCRIPT_DIR/scope.py" "$scope_host" 2>/dev/null) || exit 0
[ -n "$scope_root" ] || exit 0
CDPATH= cd -- "$scope_root" || exit 0
export AE_INVOCATION_PROJECT_ROOT="$scope_root"
unset CLAUDE_TOOL_INPUT
exec 0<<AE_EVENT
$scope_input
AE_EVENT
