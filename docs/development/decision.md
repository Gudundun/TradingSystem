# T10 TEST Decision 入口

本入口仅用于用户采用的显式 SYNTHETIC 声明方案。它把实际已发布 Thesis / 必需的 Valuation Branch 和精确 Policy，连同测试操作者业务依据冻结成 DecisionInputSnapshot。结果是正式 TEST `NO_ACTION`，或不可执行 `DecisionProposal` 内的完整 `PortfolioCandidateHandoff`；不是实际投资建议或 PortfolioPlan。

## 使用与输入

沿用已配置的独立 TEST 环境、PostgreSQL 18、CAS 和 T02 工作流；先迁移至 `0011_decision`。不读取真实持仓，不调用外部模型。已有 T06 Fake 调用出处经 T09 原样保存，T10 不新增 ModelResponse。

```powershell
uv run --locked system decision-submit --command-file <TEST命令.json> --key <唯一键> --max-attempts 3 --elapsed-seconds 600 --lease-seconds 30 --backoff-seconds 0 --limit 1
uv run --locked system decision-status --run-id <实际返回run_id>
uv run --locked system decision-resume --run-id <实际返回run_id> --limit 1
```

JSON 结构以 [DecisionCommand](../../src/trading_system/decision/contracts.py) 为准，完整合成输入构造例见 [DecisionHarness.command](../../tests/test_decision_integration.py)。所有 refs 必须来自本 TEST 数据库实际上游发布；示例构造器不会让虚构 refs 绕过 Owner。

- `provenance=SYNTHETIC_TEST`，明确 `decision_id`、精确 `thesis_ref`、`policy_context_ref`（上游 PolicySnapshotRef）、带时区绝对 `expires_at`。
- `portfolio_context` 包含引用、说明和固定 `kind=SYNTHETIC_NON_PORTFOLIO_STATE`。其实际内容保存在本次不可变输入快照中；它不是 Portfolio Owner 发布的 PortfolioState。
- `declaration` 必须明确 actor、READY、支持依据、反证、已完成 challenge 检查、上游 Evidence basis refs 和业务理由。它是独立 TEST 操作者声明，保留上游 UNKNOWN，不给真实 Thesis 补签准入。
- REQUIRED 必须给实际完成的 `valuation_branch_ref`；FORMED 同时保留实际 ResultRef，BNE 保留实际非数值 BranchRef。NOT_REQUIRED 时不附估值。UNKNOWN_REQUIREMENT、失败或 NOT_RUN 不形成成功 Decision。
- NO_ACTION 必须有业务依据且 candidate 为 null；PROPOSAL 必须提供 [完整候选结构](../../src/trading_system/decision/candidate.py)，包含方向、强度、期限、关键未知、失效条件与理由。Candidate 精确保留本次 Thesis、Valuation、Portfolio context、Policy context refs 和期限。

候选不得携带目标仓位、金额、数量、Plan、审批或执行权限；架构守卫禁止 Decision 创建 Plan 类型或依赖 PC&R、Approval、Execution、Portfolio 模块。没有正式 PortfolioState 或下游消费能力也不会伪造它们。

## 重试、恢复与限制

T02 同键同输入复用原运行；不同内容冲突拒绝。Decision Result、Proposal、Publication 与 Outbox 在同一事务原子提交，历史表不可更新或删除。Outbox 在此仅表示本地原子发布记录，不宣称已经交付 PC&R。

新发布重新读取并核验实际上游、Policy、CAS 与当前数据库时间下的期限。恢复先验证精确已发布结果；已有提交允许历史读取、对账补完成，不因后续 Policy 撤销重新发布；尚未发布的运行不得借历史读取绕过撤销或过期。损坏的快照或上游材料阻断恢复。

T10 不判断真实投资阈值，不证明真实 Thesis 有效、估值方法适用、Strict PIT、真实投资资格、组合适配或投资价值；这些继续 UNKNOWN。代码、运行、独审和用户实际价值的证据分开见 [交付记录](../implementation/T10-delivery.md)。
