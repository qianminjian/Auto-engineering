# T968：Claude 逐次尝试费用证据设计与实施计划

状态：T968 本地实现与验证完成；不安装插件、不调用付费模型、不改变 D78 单 Tick 架构。真实 L3/L4 产品验收仍待执行。

## 问题与方案

`ae-host-run --auto-resume` 把各次宿主 stdout 直接拼接。T967 可累加已出现的 `result`，但不能发现某次尝试完全没有 `result`，因此可能少计费用。选用与原始输出相邻的 `${OUTPUT}.attempts.json` 清单，不在 Claude 原文中插入事件。备选的内联边界事件会污染原始输出，故不采用。

适配器在启动每次宿主进程前，原子写入 `started` 记录；进程退出并追加 stdout 后，将该记录原子更新为 `finished`，保存序号、连续字节区间、该段 SHA-256 与退出码。开始下一次尝试前，上一条必须完成且当前汇总文件必须与已记录区间一致。崩溃、写盘失败、截断、篡改、缺项都保持未完成或失配状态，不得自动继续或通过 L4。

采集器与验收器读取同一原始文件及清单，重算完整文件和逐段摘要。每段必须恰有一个含完整 `total_cost_usd`/usage 的 Claude `result`；零个或多个均拒绝。清单本身以路径、字节数和 SHA-256 绑定到产品 artifact，验收器从项目根重新读取，不能只相信声明数字或可改写的摘要。非零退出但有完整费用回包仍计入总费用；是否可发布继续由既有终态和业务门禁判定。

## EARS 验收

- While `ae-host-run` starts an attempt, when the host has not returned, the adapter shall persist a pending attempt before process launch; when its stdout is appended, it shall persist the exact byte range, SHA-256 and exit status.
- While a Claude product artifact is collected or evaluated, when any recorded attempt has no complete single `result`, a pending record, a gap/overlap, or a raw/manifest digest mismatch, the gate shall reject the evidence without estimating missing cost.
- While all attempts have one complete result, when acceptance validates the artifact, it shall sum every attempt's native cost and match the declared cost and configured budget.
- While evidence is absent or invalid, when the adapter or gate fails, the Loop shall preserve the original output and active Action; it shall not mark business success or retry a Worker on this evidence alone.

## 实施步骤

1. 在 `tests/test_host_usage_attestation.py` 先写逐段解析的 RED 测试：两段完整结果费用相加；中间空段、未完成段、重叠和多结果段拒绝。运行 `uv run pytest tests/test_host_usage_attestation.py -q --no-cov --timeout=60`，确认失败原因是缺少逐次校验。
2. 新增 `auto_engineering/host/attempt_manifest.py`，负责清单的原子 `start`/`finish` 和逐段事实校验；`auto_engineering/host/usage_attestation.py` 仅复用原生结果解析，不承载适配器状态。重跑第 1 步测试直到通过。
3. 在 `tests/test_host_process_exit.py` 先写 fake `claude` 黑盒 RED 测试，断言适配器在进程执行前记录开始、退出后记录连续原始字节；再最小修改 `scripts/ae-host-run`，任一清单写入失败须有界退出且不得声称验收成功。
4. 在 `tests/test_product_evidence_collector.py` 先写 RED 测试，覆盖缺清单、缺一次 `result`、篡改清单和有效多次费用；再修改 `scripts/collect_product_evidence.py` 与 `scripts/product_acceptance.py`，把清单与原始输出双重内容寻址绑定。
5. 串行运行相关测试、全量 pytest/覆盖率、Ruff、改动文件 mypy、静态与 L2 场景门禁；更新测试基线、BEACON/跟踪表/Runbook；构建同一候选并分别运行 Codex/Claude 离线 archive smoke。`product_install` 仍必须报告 `not_run`。

不提交、不推送；真实产品安装及付费真跑另行征得授权。

## 本轮验证（2026-10-04）

- fake Claude 黑盒测试确认进程启动前存在 `started`，退出后清单覆盖原始字节；缺任一结果、多结果、清单缺失/篡改均被拒绝。
- 定向 `140 passed`，新增清单篡改复核 `15 passed`；全量 `3161 passed, 1 skipped`，覆盖率约 90.5%；Ruff、相关 mypy、shell 语法、静态子门禁与 L2 场景 `20/20` 均通过。
- 候选 Build `5.8.0-rc.5+sha256.c56b77b0e8d62de2`，Codex/Claude archive smoke 同身份通过；两边 `product_install: not_run`。本轮没有真实宿主产品安装、付费调用或 L4 Voice Clone Gate。
