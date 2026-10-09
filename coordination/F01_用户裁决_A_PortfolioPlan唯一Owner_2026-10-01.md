# F01 用户裁决：方案 A

## 直接依据

- 来源：总调度会话“梳理投资架构前期工作”，ID `01a0f094-00b1-7422-8740-b1933679c5ae`，2026-10-01（Australia/Perth）。
- 本窗口对 PW-06 §34.4 / P-F01-01 的具体两方案发出选择问题；工具调用 `call_Dh5h33KR0EGQKhUinvB2hoEh`，问题序号0。
- 直接用户答复：**A：Portfolio Construction & Risk（推荐）**。这是人类对 F01 方案的明确选择；“继续”消息或 AI 提案均不是本记录的裁决依据。

## 已选职责

1. Portfolio Construction & Risk 是 PortfolioPlan 的唯一逻辑生成与发布者。模块内部责任可细分，但 PortfolioPlan 只有一个权威写入者。
2. Decision 产生不可执行 DecisionProposal 及获准后续阶段的候选交接；不生成或改写 PortfolioPlan。
3. Risk 对精确版本的约束和风险评估负责；Plan Owner 消费并满足约束，不跨权改写风险事实。Risk 是否是独立子域仍须具体契约映射，不由本次选择自动创建新的顶层模块。
4. Approval 消费精确 Plan 版本并形成自己的授权处置，不改写 Plan；旧 Plan 批准不得转给新版本。

## 关闭范围与继续开放事项

- F01 的“PortfolioPlan 唯一逻辑 Owner 二选一”已由用户裁决为 A。
- 具体 Plan/handoff/Risk/Approval Ref、版本、提交/重试/effect、输入与消费政策、实际责任人和 Contract 签认仍需交付与审查。
- 需在 PW-06 决策登记、PW-01 F01 状态与责任表、PA C3 handoff 和后续包 D 候选中落实；旧基线冲突原文作为历史保留，来源修改列表明确记录。
- 本裁决允许继续准备对应 M4 物理设计，不表示整个 M4 已具备进入条件。
- 原完整 M0 未通过，M0-A 未批准。当前不授权编码、数据库实施、迁移、部署、真实交易或券商接入；未确认目标、风险、价格、仓位、PAPER 参数、TTL、RPO/RTO 等数值仍未知。
- 首阶段固定 BYD 四指标及不可执行 Proposal → 人工复核 → STOP、20个验收 ID 和现有16/4设计分类不变。

## 本轮衔接

PW-06 记录人类裁决和具体未闭合契约；PW-01 更新 F01 与跨阶段 Owner 映射；PW-05 保留首阶段禁止越界的负向验收并核对新真实决定；物理会话完成 Part2/C 跨域审查后据 A 准备包 D。PW-09 待本轮实际交付汇合，不将裁决当作整体阶段门通过。
