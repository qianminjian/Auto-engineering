"""原生宿主 Guard 的错误类型与可执行拒绝反馈。"""

from __future__ import annotations


class NativeLaunchGuardError(ValueError):
    """原生 Worker 工具调用没有消费当前 Action 的固定字段。"""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def guard_system_message(code: str) -> str:
    """返回宿主能直接执行的拒绝反馈，避免模型沿错误路径继续探查。"""

    messages = {
        "NATIVE_WRITE_OUTSIDE_PROJECT": (
            "已阻止写入项目目录外的文件。请根据当前项目根重新生成相对路径，"
            "检查多余空格、上级目录和符号链接，移动时同时核对源和目标。"
        ),
        "NATIVE_SUBMIT_INTERMEDIATE": (
            "已阻止提交中间文件。请按当前任务的 operations.finalize.argv 生成 result.json，"
            "依次原样执行 operations.validate.argv 和 operations.submit.argv。"
        ),
        "NATIVE_WORKER_PROMPT_READ_FORBIDDEN": (
            "已阻止读取 Worker prompt 正文；Coordinator 必须直接消费当前 Action 的 "
            "action.host_execution.workers[].native_launch_prompt，Worker 才能在 fresh context "
            "内读取 prompt_ref。"
        ),
        "NATIVE_LAUNCH_PROMPT_MISMATCH": (
            "已阻止原生 Worker 启动，但当前 Action 仍可继续：不要报告能力缺失，"
            "请从当前 compact Action 重新读取 action.host_execution.workers[]."
            "native_launch_prompt，并将该字段原样传入同一个 Agent 重试；禁止把 "
            "stage prompt 或 prompt_ref 正文作为 Agent 参数。"
        ),
        "NATIVE_WORKER_ISOLATION_MISMATCH": (
            "已阻止不符合当前 Action 的 Worker 隔离方式；Claude Agent 已提供 fresh context，"
            "不得指定 `isolation=worktree` 或切换项目工作树。请省略 Agent 的可选 isolation 参数，"
            "再使用当前 Action 的 native_launch_prompt 启动。"
        ),
        "NATIVE_WORKER_STOP_FORBIDDEN": (
            "已阻止停止当前 Worker；必须继续对同一个 Agent handle 调用 TaskOutput，"
            "直到 Worker 进入终态。"
        ),
        "NATIVE_WORKER_ALREADY_STARTED": (
            "当前 Worker 已经启动过，系统已保留它的原生结果；不要再启动新的 Worker，"
            "也不要覆盖结果。继续使用原 handle 完成交接；结果无法验证时保留当前 Action 并停止。"
        ),
        "NATIVE_WORKER_EVIDENCE_PATH_INVALID": (
            "当前 Worker 的结果或观察文件路径不安全或不可读取，已阻止再次启动；"
            "保留当前 Action 和现有证据，不要换路径或重启 Worker。"
        ),
        "NATIVE_RESULT_REPAIR_EXHAUSTED": (
            "Core 已判定当前 Action 的结果修复次数用完；不要再 finalize、validate、tick 或 resume，"
            "也不要重写结果。保留现场并停止；只读 status 仍可查询。"
        ),
        "NATIVE_RESULT_REPAIR_STATE_INVALID": (
            "无法确认当前 Action 的结果修复状态，已阻止继续驱动；保留现场并停止，"
            "不要重新启动 Worker 或更改结果文件。"
        ),
        "NATIVE_WAIT_TIMEOUT_MISMATCH": (
            "已阻止短等待：必须使用当前 Action 声明的原生 wait timeout；"
            "普通 wait 到期只能记录心跳，不能让出 CONTINUE Action。"
        ),
        "NATIVE_WORKER_OUTCOME_MUTATION_FORBIDDEN": (
            "已阻止 Coordinator 直接写入 Worker 私有 outcome；必须使用原生 Agent/Task"
            "返回和固定 record-worker-outcome 回写边界，不能手工伪造 Worker 事实。"
        ),
        "NATIVE_WORKER_OUTCOME_PATH_MISMATCH": (
            "无法确认写入范围仅限当前子任务的私有结果文件，已阻止写入。"
            "请核对指定路径，用文件工具单独写入。建目录和读回校验应分开调用。"
        ),
        "NATIVE_ACTIVE_ACTION_UNAVAILABLE": (
            "无法确认当前项目的执行任务，已停止写入。请核对宿主会话与命令的项目根目录"
            "是否一致，并检查原会话状态。不要手工补写结果或重复启动子任务。"
        ),
        "NATIVE_RECORD_ARGUMENTS_MISSING": (
            "已阻止 Worker 回写命令：请原样使用当前 Action 的 record-worker-outcome "
            "argv_template，并把所有占位符替换为字面量；不得用 $VAR、$(...) 或 pwd。"
        ),
        "NATIVE_RESULT_PATH_MISMATCH": (
            "已阻止 Worker 回写命令：--native-result-file 必须逐字使用当前 Action "
            "绑定的路径；只修正这一参数后重试，不得手写 worker-outcomes。"
        ),
        "NATIVE_PROJECT_ROOT_INVALID": (
            "已阻止 Worker 回写命令：--project-root 必须是当前 Action 给出的字面量绝对路径，"
            "不得使用环境变量或命令替换；修正后重试同一命令。"
        ),
        "NATIVE_PROJECT_ROOT_MISMATCH": (
            "已阻止 Worker 回写命令：--project-root 必须逐字匹配当前项目根的字面量绝对路径，"
            "不得使用环境变量或命令替换；修正后重试同一命令。"
        ),
        "NATIVE_WORKER_OBSERVATION_INVALID": (
            "当前 Worker 的宿主观测文件无效或路径不匹配，已停止回写；保留 Action 和证据，"
            "不要手工补写 handle 或重启 Worker。"
        ),
        "NATIVE_WORKER_OBSERVATION_MISMATCH": (
            "宿主观测不属于当前 Action、Worker 或执行代际，已停止回写；保留现场并停止。"
        ),
        "NATIVE_WORKER_OBSERVATION_MISSING": (
            "成功回写缺少当前 Action 的宿主完成观测，已停止回写；不要伪造 handle 或重启 Worker。"
        ),
        "NATIVE_WORKER_HANDLE_MISMATCH": (
            "回写的 Worker handle 与宿主观测不一致，已停止回写；使用当前 Action 的原生 handle。"
        ),
        "NATIVE_WORKER_STATUS_MISMATCH": (
            "回写状态与宿主观测不一致，已停止回写；保留当前 Action 和原始证据。"
        ),
        "NATIVE_WORKER_TEMPLATE_UNAVAILABLE": (
            "已阻止未由当前 Action 声明的原生 Worker；当前 Action 没有可消费的"
            " workers[] 合同。若存在 host_execution.recovery 且 spawn_permitted=false，"
            "必须直接执行 recovery 的 finalize/validate/submit，不能自行发起 Worker；"
            "不得复用上一 Action 的 worker_id、handle、path 或 prompt。"
        ),
        "BINDING_DESIGN_READ_ONLY": (
            "已阻止修改当前 Loop 绑定的设计文档；该文档是只读设计权威。若确需变更，"
            "只能提交 design_change_requests[]，等待 Core 发出用户 Gate 后再执行。"
        ),
        "NATIVE_ASSEMBLER_WORK_FILE_FORBIDDEN": (
            "已阻止宿主直接写入 Core/Assembler 管理的 outcomes.json 或 result.json；"
            "只能写入当前 Action 的 coordinator-result.json，再按绑定的 "
            "finalize → validate → submit 操作生成完整 Result。"
        ),
        "NATIVE_SETUP_TEST_BYPASS_FORBIDDEN": (
            "已阻止绕过测试证明的命令；不得使用 --passWithNoTests，"
            "必须执行一次性测试命令并提交真实结果。"
        ),
    }
    return messages.get(
        code,
        "原生 Worker 调用未消费当前 Action 合同，已阻止执行。",
    )


__all__ = ["NativeLaunchGuardError", "guard_system_message"]
