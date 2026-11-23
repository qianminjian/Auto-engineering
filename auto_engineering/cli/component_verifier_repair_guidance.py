"""组件设计验证 Result 被 Core 拒绝后的同 Action 修复提示。"""

from __future__ import annotations


def component_verifier_repair_guidance(
    error_code: str,
    rejection_message: str,
) -> str:
    """引导 Verifier 按活动 Action 的白名单修复覆盖结果。"""

    if error_code != "COMPONENT_VERIFICATION_SCOPE_INVALID":
        return ""
    if "当前 Action 的 " in rejection_message:
        return (
            "Core 指出当前 Action 自身的 verification_scope 不合法，不是项目实现或覆盖结果错误。"
            "不要猜测、修改或扩大 component、design_item_ids、file_targets；"
            "保持当前 Action 与已有证据不变，并将该范围错误作为当前 Action 的阻塞原因交回 Core。"
        )
    return (
        "Core 拒绝了当前 component_verifier 的 coverage_map。只修正 coverage_map，按当前 Action 的 "
        "verification_scope 和 result_rejection.message 修正此覆盖结果：component 必须等于 "
        "verification_scope.component；design_item 必须逐项且仅来自 "
        "verification_scope.design_item_ids，每项只出现一次；file 只能使用 "
        "verification_scope.file_targets 中的路径，IMPLEMENTED/DIVERGED 项必须绑定其中一个文件。"
        "不得重新启动 Worker，也不得扩大范围或修改项目实现；保持当前 Action 身份，"
        "修正后继续该 Action 绑定的 finalize、validate、submit。"
    )


__all__ = ["component_verifier_repair_guidance"]
