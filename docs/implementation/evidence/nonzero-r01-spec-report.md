**Spec 轴结论：PASS_WITH_LIMITS（限定通过）。未发现需要修复的 Spec 阻断项。** 对原任务缺失／部分满足、未要求的范围扩张、看似实现但行为错误三类检查，均未形成有源码反例支持的发现；发现 ID、严重性及最小修复项：无。此结论只适用于本阶段 SYNTHETIC／TEST／SHADOW 范围，不代表 T17、远端 CI、PR 或 Premerge 通过。

固定审查对象：

- base：`94cc8aa63b131d7880de3b375974eaeace06e6a2`
- head：`e5a5328878061e2c6aa79bff86e8af1d4bad8b70`
- 已覆盖完整三点差异及 `fc08df9 → 2946eda → 2065238 → e5a5328` 四次提交，共 70 个变更路径，包含契约、源码、协议、迁移、测试与原始回执；没有只审最后提交。
- 实际 cwd/root：`C:\Users\tanghulu\.t3\worktrees\nonzero-state-planning-20261030\t3-7df03e07`；branch：`t3/review-portfolio-state-replanning`。平台返回相同 worktree/branch；projectWorkspaceRoot 为 `D:\TradingSystem_Development\nonzero-state-planning-20261030`，两者归属一致。

以[直接任务原文](docs/implementation/evidence/nonzero-direct-task.md)第 7–17 行为验收来源，主要核查映射如下：

| 契约／要求 | 独立核查结果 |
|---|---|
| exact State、Portfolio Owner 快照、合法市值与权益 | `portfolio/planning/infrastructure.py:56` 核验正式 Run、当前 State、D&E exact 成员、用途、可得时间及 tick；市值按股数×价格，权益按确认现金＋市值计算。 |
| 占用、费用预算、含费增量 BUY | 同文件 `:28` 分别拒绝 UNKNOWN、待入账、冲突和未消费授权；`pcr/replanning.py:17` 消费 Governance 预算；`replanning_math.py:105` 精确计算并向下取整到真实 lot；`execution/fill_application.py:132` 用实际费用重验 10%／90%。 |
| 正式两 BUY、独立意图与再批准 | `tests/test_nonzero_replanning_integration.py:286、394` 经正式 Owner Genesis/OPEN、首次 Fill/Ledger/V1、新 Proposal/Plan/授权、第二 Fill/V2，检查独立引用并调用原 Ledger 重建。未以手改 State、复制 Fill 或伪造 stale 代替。 |
| 旧基线阻断、隔离、去重与恢复 | `pcr/infrastructure.py:184、560`、Approval/Execution 当前资格检查及 Portfolio Run 锁共同约束 State/Plan；原 Fill 唯一性、CAS、Run-path 保留。测试覆盖旧规划并发、V2 回滚、丢 completion、重复入账及错模式拒绝。 |
| 迁移与历史兼容 | `0021_nonzero_planning.py` 仅追加快照表并版本化指定约束；`test_nonzero_planning_migration.py:72` 比对原 109 表结构与行哈希、历史 Fill/State、重入和 health。旧 DTO 保持严格 V0，新请求显式 opt-in；未改 T01–T24 或启动 T17。 |

**验证边界：本审查未新跑测试，复用已保存的分批证据。** `integrated-r8` 原件为 **11 passed / 141.33s**；`unit-r3` 为 **1066 passed / 337 deselected**；precommit 四项通过。`chain-r4`、`owner-r6`、`fence-r7`、policy-lock green 各自仅证明对应批次；`legacy-pg-r0` 的 15 pass 早于最终锁修复，不能充当最终锁完整证据，也未将各批相加。owner-r5 与 policy-lock-red 的原死锁 FAIL 保留。简短成功回执本身未附完整命令与 SHA，故不将其提升为固定新 SHA 的完整 CI 证明。

首尾 `git status --porcelain=v1` 均为空，HEAD 未变；本审查新增／修改路径 **无**，未委派、提交、推送或发送其他会话消息。Issue 专属项 N/A。新 SHA 完整远端 CI、PR、Premerge 留待主执行完成，属于正常流程待办；底层实际模型、Token、费用及可靠总耗时 **UNKNOWN**。


