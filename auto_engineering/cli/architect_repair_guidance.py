"""Architect 结果拒绝后的确定性修复提示。"""

from __future__ import annotations

import re
from collections.abc import Sequence


def architect_repair_guidance(
    rejection_message: str,
    rejection_violations: object,
) -> str:
    """把 Architect 校验错误转换为不重跑 Worker 的机器修复指导。"""

    guidance: list[str] = []
    if "COORDINATOR_RESULT_INVALID:缺少必填字段 'plan'" in rejection_message:
        guidance.append(
            "这是 Architect Result 必填字段缺失，不是 Worker 失败。"
            "只在当前 coordinator-result 中补充至少 50 个字符的 Markdown plan，"
            "并按当前 Action 的 expected_format 保留其它必填字段；"
            "不得重新启动 Worker，也不得读取 spawn.invocations[].prompt_ref 或 Worker prompt 正文。"
            "Coordinator 只能使用当前 Action 中的 native_launch_prompt 和已提交 Worker outcome。"
        )
    if (
        "COORDINATOR_RESULT_INVALID:batch_plan 或 plan_patch" in rejection_message
        or "COORDINATOR_RESULT_INVALID:plan_patch.add_batches" in rejection_message
    ):
        guidance.append(
            "这是 Architect 批次计划结构校验，不是 Worker 失败。"
            "按当前 Action 的 expected_format 补交计划：初始规划提供非空 batch_plan；"
            "计划修订提供 plan_patch.add_batches，且其中至少一个非空 batch。"
            "不要省略计划字段或提交空批次；保持当前 Action 身份，不重新 spawn Worker，"
            "修好后继续执行当前 Action 的 finalize、validate、submit。"
        )
    if "BATCH_DESIGN_ITEM_SCOPE" in rejection_message:
        guidance.append(
            "这是机器设计项范围校验，不需要用户输入或重新启动 Worker。"
            "直接从 result_rejection.message 中‘有效 design_item_refs’后的列表"
            "逐字复制到对应 batch 的 design_item_refs；不得使用章节号、标题或 slug。"
        )
    if "OBLIGATION_UPDATE_REQUIRED" in rejection_message:
        guidance.append(
            "这是已有 Research/设计义务的增量更新校验。不得在 obligations 中"
            "重写已有 source_ref；保留历史 obligation，只在当前"
            "plan_patch.obligation_updates 中使用，并以 source_ref 精确匹配后追加实现、验证或 contract"
            "目标。没有新增目标时不要改写该义务。"
        )
    if "必须同时覆盖实现和验证任务" in rejection_message:
        source_match = re.search(r"obligation\s+([^\s:;，。]+)", rejection_message)
        source_ref = source_match.group(1) if source_match else "当前缺少目标的义务"
        guidance.append(
            f"这是 Architect 义务 {source_ref} 的任务映射不完整。保留该义务及其 source_ref；"
            "implementation_targets 必须引用当前 batch_plan 中真实存在的 implementation task id，"
            "verification_targets 必须引用真实存在且 kind 为 test/contract_test 的 task id。"
            "若计划中没有对应任务，先在当前 batch_plan 补充带明确 file_targets 的实现或验证任务，"
            "再填写映射；不得编造 task id、删除义务或降低 Core 校验。保持同一 Action，"
            "不得重新启动 Worker，修复后继续 finalize、validate、submit。"
        )
    topology_details = [
        item for item in rejection_violations
        if isinstance(item, str)
        and item.startswith("ARCHITECT_TEST_IMPLEMENTATION_ORDER_INVALID")
    ] if isinstance(rejection_violations, Sequence) and not isinstance(
        rejection_violations, (str, bytes)
    ) else []
    if (
        "ARCHITECT_TEST_IMPLEMENTATION_ORDER_INVALID" in rejection_message
        or topology_details
    ):
        guidance.append(
            "这是 Architect 的 TDD 批次拓扑错误，不是 Worker 失败。"
            "同批次正确示例：在同一个 B<n> 中放 B<n>-T1(test) 与 "
            "B<n>-T2(implementation, depends_on=[B<n>-T1])；实际输出必须替换为本次真实 ID。"
            "若测试会导入对应实现，必须把测试 task 与实现 task 放入同一 batch，"
            "保持实现 task 的 depends_on 指向测试 task；只有独立且不导入未来实现的"
            "契约测试才可放在更早 batch。禁止把实现拆到后续 batch。"
            "修复时可在现有 batch 之间移动连续任务以调整批次边界；必须保持 batch_id 列表、"
            "task.id 全局顺序及所有任务内容不变，每批最多 5 个 task，不得新增/删除 batch 或 task。"
            "不得只移动一项后丢弃被挤出的任务；需要时沿后续现有 batch 连续顺延边界。"
            "不得重新 spawn、重做或读取已完成 Worker。"
        )
        for detail in topology_details:
            match = re.fullmatch(
                r"ARCHITECT_TEST_IMPLEMENTATION_ORDER_INVALID:test="
                r"([A-Za-z0-9._-]+),implementation=([A-Za-z0-9._-]+)",
                detail,
            )
            if match:
                test_id, implementation_id = match.groups()
                guidance.append(
                    f"精确修正关系：测试任务 {test_id} 的 depends_on 中删除 "
                    f"{implementation_id}；实现任务 {implementation_id} 的 "
                    f"depends_on 添加 {test_id}。若两者不在同一 batch，移到同一 batch；"
                    "保持任务 ID、kind 和 file_targets 不变。"
                )
            missing_tests = re.fullmatch(
                r"ARCHITECT_TEST_IMPLEMENTATION_ORDER_INVALID:missing_tests="
                r"([A-Za-z0-9._,-]+)",
                detail,
            )
            if missing_tests:
                test_ids = [item for item in missing_tests.group(1).split(",") if item]
                if test_ids and all(
                    re.fullmatch(r"[A-Za-z0-9._-]+", item) for item in test_ids
                ):
                    ids = "、".join(test_ids)
                    guidance.append(
                        f"Core 定位到缺少实现依赖的测试任务：{ids}。保留这些测试任务 ID；"
                        "删除测试任务对实现任务的 depends_on；在同一 batch 中，"
                        "为每个对应的实现任务添加 depends_on，引用其实际测试任务 ID。"
                        "保持任务 ID、kind、file_targets 和 batch/task 总数不变。"
                    )
        if topology_details:
            guidance.append("Core 定位到的任务：" + "；".join(topology_details))
    coverage_violations = [
        str(item)
        for item in rejection_violations
        if isinstance(item, str) and item.startswith("ARCHITECT_RESULT_")
    ] if isinstance(rejection_violations, Sequence) and not isinstance(
        rejection_violations, (str, bytes)
    ) else []
    if coverage_violations or "ARCHITECT_RESULT_COVERAGE" in rejection_message:
        details = "；".join(coverage_violations)
        if topology_details:
            coverage_rule = (
                "身份覆盖的例外仅限修复上述 TDD 跨批次错误：可移动连续任务来调整现有批次边界，"
                "但必须保持原 batch_id 列表、全局 task.id 顺序和全部任务，且每批不超过 5 项；"
                "逐项补回缺失任务，不能因顺延而丢弃任何任务。"
            )
        else:
            coverage_rule = (
                "Worker outcome 中的 batch_id 和 task.id 是唯一权威身份，必须逐字复制；"
                "并保持 Worker 原始 batch/task 顺序不变；即使 ID 集合完全相同，调换顺序也会被拒绝。"
            )
        guidance.append(
            "这是 Architect 计划身份覆盖校验，不是 Worker 失败。"
            f"{coverage_rule}不得把身份改成新编号、删除批次、不得重新 spawn 或再次读取/执行"
            "Worker。只修复当前 coordinator-result 的语义字段，然后沿用当前 Action 的"
            "finalize、validate、submit。Core 已给出的身份差异如下："
            f"{details or rejection_message}。"
            "若存在 MISSING_BATCHES/MISSING_TASKS，必须补回这些原始身份；"
            "若存在 EXTRA_BATCHES/EXTRA_TASKS，必须删除新增身份。"
        )
    return "".join(guidance)


__all__ = ["architect_repair_guidance"]
