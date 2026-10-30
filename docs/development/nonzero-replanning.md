# 非零 State 的限定再规划入口

仅适用于单标的 002594.SZ、BUY-only、SYNTHETIC/TEST/SHADOW。它让已有真实 Owner Fill 入账后的 State 再被新 Plan 消费；不自动产生业务意图，不执行 SELL/多资产再平衡、Replay 或真实交易，不表示 T17 已完成。当前版本、测试、独审和远端状态以[阶段交付记录](../implementation/nonzero-state-replanning.md)为准。

## 使用顺序

1. 按[原账务入口](portfolio-accounting.md)创建正式 Genesis 并在首次 Plan 前 OPEN 登记独立 HUMAN/AUTO PortfolioRun。旧共享 Run/Fill 不隐式迁入。
2. Governance 的 Portfolio policy 使用明确方法 `portfolio-constraint-replanning@2` 和原 typed PortfolioConstraintParameters，仍为 10% 单标的/风险资产上限、90% 现金下限。沿既有 `PortfolioPolicyStore.register/approve_test/activate_test` 生命周期操作，不直写数据库。新规划还必须指定 exact ExecutionPolicySnapshot，用其中已存在的比例费税、允许价格偏移及价格年龄参数。原 `portfolio-constraint@1` 和旧构建方法保持 V0 行为。
3. D&E 正式发布合成行情、规则与日历。Portfolio Owner 通过下述命令形成规划读快照；不能手填持仓、市值、权益、可用现金或“零占用”。
4. 由操作人显式提交独立 DecisionProposal，随后提交新版本 PC&R 请求。首次 V0 和后续 V1 都用新方法进行含费构建；新 Proposal、Plan、Action、批准、授权和 Fill 均有独立引用。
5. 使用 `approval-replanning-policy` 登记、批准并激活新权限策略；其余 HUMAN/AUTO 审批入口沿用原命令，输入必须为 `approval.decide@2`。HUMAN 仍先展示 exact Plan 再做显式处置；AUTO 仍逐项绑定 exact Plan/Action/State，不推导真实自动交易权限。
6. `execution-fill` 输入明确选择 `execution.target-opening-fill@2`，消费新授权及真实可得合成 opening。Execution 在发布 Fill 前复核合法价格、费用预算及交易后风险/现金；不能改变批准股数。Portfolio BOOK_FILL 再按真实费用事实推进 State，最后通过原 rebuild 入口核对。

## Portfolio PlanningSnapshot

```powershell
uv run --locked system portfolio-planning --command-file <planning.json>
```

`planning.json` 仅含 `state_ref`（object_id 加非负整数 version）、`market_ref`（exact D&E snapshot ref）及带时区的 `as_of`。返回 `planning_snapshot_ref` 和 `execution_authority=false`。接口也可通过 `PlanningStore.create/read_snapshot/assert_current` 在同一现有组合根中使用。

Snapshot 是 Portfolio Owner 的不可变读投影缓存，不是新账务事实或独立业务运行：引用已认证的 State/Ledger 与 D&E 市场数据，计算当前市值、确认现金、可用现金、权益和明确 OperationalContext。正式 PC&R 的 T02 请求冻结、发布和恢复实际消费这一 exact Snapshot；不建立另一套审批/授权生命周期。

已有持仓以 exact 当前合法价格估值，不以成本代市值。快照保留完整 D&E 成员和其 price/available_at/system_available_at/market_at、用途及 cutoff；PC&R 还验证价格在冻结 cutoff 的年龄。保守预算价格 `P=p*(1+m)` 只是风险上界，不伪称为已观察价格。

## 显式版本与兼容

新 PC&R 请求在原字段基础上明确使用 `contract_version=pcr.construct@2`、`method=pcr.single-buy-replanning@2`，新增 exact `planning_snapshot_ref` 与 `execution_policy_ref`。`state_ref`、market 与快照必须一致；`expected_base_version` 同时指定 State 和前一 Plan head。结果为 `pcr.plan@2`。

新 Approval Policy 为 `approval.synthetic-replanning-opening@3` / `ReplanningApprovalParameters`，绑定新的非零 AUTO StateRef。新请求为 `approval.decide@2`，结果授权为 `approval.replanning-opening-authorization@3`（authorization ref version 为字符串 `"3"`）。新 Execution expected DTO 只在 `execution.target-opening-fill@2` 中启用。原请求类、旧 V0 DTO/JSON/hash、原 @1/@2 授权模型和历史算法不隐式迁移。

T02 operation/lease/publication 图未改变，因此继续使用既有工作流 definition；领域输入 ContractVersion 和计算 Method 则显式 opt-in。恢复按冻结输入的版本重新核对，不能从恢复记录重新取得当前资格。

## 拒绝、并发与恢复

任何未消费且未过期/撤销的授权视为已知占用；有 Fill 但尚无 Portfolio receipt 为确认效果待入账；来源不可得、发布不完整或 receipt 对不上不能变成零。此限定阶段拒绝这些情形，不实现复杂的在途订单资金分摊。

每次提交、批准和消费重新检查 exact State/Plan。过时规划只能保留为历史，不能覆盖当前 head 或继续授权/执行。各 Owner 在 Policy 读取前经 Portfolio 公共端口取得同一 Run 的事务锁；跨 Owner 的父引用先做只读匹配预检，避免错 Run 引用先锁住另一 Run。Governance 消费端用共享行锁保证政策在消费事务结束前不被撤销；政策生命周期仍用排他行锁。原 Portfolio CAS、Fill 全局唯一 receipt、HUMAN/AUTO Run-path 和 SHADOW/REAL 隔离保持独立。

重复 Fill 返回原经济事件；事务回滚不留下局部 Ledger/State/receipt；丢 completion 通过原 publication/outbox 对账恢复。历史 Ledger 与新权限分开：审计/重建原事实不等于再次获准交易。拒绝或无法构建不伪造为业务 NO_ACTION，也不会伪造 T15 stale。

## 限制与研究接口

只验收本阶段正式两次 BUY 的最小链。原始行情/费率/日历均为合成测试向量，真实来源许可、账户、资金、Strict PIT、生产 AUTO、投资效果及完整 Action Loop 仍未验证。纯 sizing 接口的输入精度边界见函数契约；Portfolio 入账仍保留 Execution 原始费用精度，不因规划失败重写已确认事实。

T17 后续研究可参考 exact StateRef/PlanningReader、Run fence/current eligibility、OperationalContext 拒绝原因、含费预算和原账务恢复端口。需要继续研究的故障面包括来源不可用、未结效果/对账冲突、State/Plan 推进、预算/价格不合法和恢复后的新资格。以上仅供后续研究，不启动 T17 或新增范围。
