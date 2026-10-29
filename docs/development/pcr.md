# T12 最小合成 PortfolioPlan

采用依据：[用户限定决定](../decisions/T12_最小合成组合方案_20261029.md)。仅 TEST、单 BUY Candidate、正式 SHADOW Genesis V0。固定测试比例为单标的10%、总风险资产10%、最低现金90%；真实投资政策、上游真实准入和投资价值仍 UNKNOWN。

## 输入与入口

先通过原有 Owner 路径发布 Decision Proposal/Candidate、合成 MarketSnapshot 和 Portfolio Genesis；不能把测试 DTO 或 T10 的非 State portfolio_context 当正式 State。Candidate 以 T10 已存在的精确 `ProposalRef` 定位其唯一候选；PC&R 冻结新输入快照，将这个旧的非 State context 与实际使用的正式 StateRef 分别保留，不改写历史 Candidate。

PortfolioPolicyStore 的公共 API 复用原有 Governance 生命周期。通过现有 TEST 数据库、CAS 和 redactor 构造 `governance.portfolio.infrastructure.PortfolioPolicyStore`，显式传入 `PortfolioConstraintParameters`：

```python
parameters = PortfolioConstraintParameters.model_validate({
    "provenance": "SYNTHETIC_TEST",
    "operator": "TEST:operator",
    "declaration": "SYNTHETIC_CONSTRAINTS_ONLY_NOT_INVESTMENT_POLICY",
    "max_instrument_fraction": "0.10",
    "max_risk_asset_fraction": "0.10",
    "min_cash_fraction": "0.90",
})
policies.register(version, parameters, method="portfolio-constraint@1", actor=actor, reason=reason)
policies.approve_test(version, actor=actor, reason=reason)
snapshot_ref = policies.activate_test(
    version, expected_generation=policies.head().generation, actor=actor, reason=reason
)
```

`approve_test` 是现有合成工程生命周期，不是用户真实投资政策签名。版本/actor/reason 必须实际提供；相同版本内容冲突会拒绝。不得从这里创建生产 Policy。

以实际 Owner 返回值填写命令文件，所有字段必填，禁止 `latest/current`，时间使用带时区 ISO 文本：

```json
{
  "contract_version": "pcr.construct@1",
  "applicability": "SYNTHETIC_TEST_ONLY",
  "plan_id": "<new UUID; retries reuse the same UUID>",
  "candidate_ref": {"object_id": "<actual T10 proposal id>", "version": "1"},
  "market_ref": {"object_id": "<actual published MarketSnapshot id>", "version": "1"},
  "state_ref": {"object_id": "<actual PortfolioRun UUID>", "version": 0},
  "policy_snapshot_ref": {"object_id": "<actual activated snapshot id>", "version": "1"},
  "expected_base_version": {"portfolio_state_version": 0, "plan_version": 0},
  "declaration": {
    "kind": "SYNTHETIC_OPERATOR_ASSERTION",
    "actor": "TEST:operator",
    "input_acceptance": "SYNTHETIC_ENGINEERING_ONLY",
    "operational_exposure": "NONE_CONFIRMED"
  },
  "method": "pcr.single-buy-genesis@1",
  "as_of": "<actual cutoff after all consumed inputs were published>"
}
```

声明是明确的合成运行假设，不能把真实未确认暴露改为零。`UNKNOWN` 暴露、SELL/HOLD、未知/缺失价格、停牌/关闭、未复权语义不满足、规则价格步长不一致、过期和不足一个买入单位均阻断；不形成成功的 NO_ACTION / NO_FEASIBLE_PORTFOLIO。

使用现有 TEST 环境注入方式运行（执行预算由操作者显式给出，与投资风险限额分开）：

```powershell
uv run --locked system pcr-submit --command-file <file> --key <stable-intake-key> --max-attempts 3 --elapsed-seconds 600 --lease-seconds 30 --backoff-seconds 0 --limit 1
uv run --locked system pcr-status --run-id <actual-run-id>
uv run --locked system pcr-resume --run-id <actual-run-id> --limit 1
```

## 构建、发布与恢复

目标上限 = min(正式现金×单标的上限、正式现金×风险资产上限、正式现金×(1−最低现金比例))。从合成快照读取未复权 close、价格步长和买入单位；用精确有理数计算向下取整的单位数，再用已接收的 Governance evaluator 检查完整约束闭包。没有排序、权重、优化器、费用/成交推断或外部模型调用。

`ExpectedBaseVersion` 同时包含正式 State 版本和此前 Plan 版本。当前 State 仅支持 Owner Genesis V0；第一份 Plan 要求前 Plan 版本0，后续重新构建要求明确的前版本。发布时锁定 PC&R 自有 head，在同一数据库事务比较版本、写 target→risk assessment→construction evaluation→Plan/Action/ActionScope、publication/outbox并推进head。两个运行即使同时受理相同基底，也只能有一个发布成功。

受理要求精确的当前 Policy Active Head，随后冻结快照；新版本激活不改写受理输入。撤销阻止未发布结果。只有精确匹配的已发布 completion 能在重启或丢失完成响应后做历史核验并补齐完成，不能借此发布新结果。重试不会产生第二组 Action identity。

输出与治理/研究上游 UNKNOWN 分别保存。`NONE_CONFIRMED` 是本次测试的操作暴露声明，不证明上游研究 readiness/validity 或真实金融准入。Plan 的 `execution_authority=false`；没有 Approval、Authorization、订单、成交、账本变更或 T13。PortfolioState 保持正式 Genesis，发布 Plan 不花掉现金。

验证证据和新候选独审/CI见[T12交付](../implementation/T12-delivery.md)，不能以旧SHA测试或本文说明代替实际运行。
