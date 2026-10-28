# Final Implementation Specification V1｜完整原文与实施入口

2026-10-21 同步。**IP-6D = COMPLETE；它是当前完整 V1 Implementation Specification（最终实施规格）。后续实现以 IP-6D + 冻结架构 + 当前正式不变量为依据，不直接照搬旧 IP-6B Draft WBS。** 此结论由本轮用户直接确认。

用户在本轮后续提供了 IP-6D 正文，现已完整保存为 [IP-6D 正式原文](sources/ip-6d-final-spec-user-20261021.md)。**原文按附件字节保存，没有改写或用摘要替代。** 本文件继续作为阅读索引、批准结论和语义差异登记入口。T01 独立完整任务包仍见 [T01 入口](T01-bootstrap.md)；后续票的精确依赖与验收不从 Spec 的批次顺序推导。

## 原始版本身份

源文件保留原题 `AI 投资系统 V1 — Final Implementation Specification`、阶段 `IP-6D`、原状态 `FINAL SPEC — AUTHORING COMPLETE`、范围 `V1 第一垂直切片至 Production Shadow`、首标的 `002594.SZ` 及首 Evidence `2026Q1 公告 2026-019`。原文未给出额外版本编号；不自行编造。来源是本会话用户明确提供的 `pasted-text.txt`，项目内原文保留其原始字节；原聊天消息 ID 和原始编写时间继续 UNKNOWN，文件名日期表示接收/保存记录，不冒充原始版本日期。

## 完整规格阅读索引

原文共 1,250 行、35,536 字节，8 个主章节、78 条 User Stories（用户故事）、43 项 Implementation Decisions（实施决定）、11 节 Testing Decisions（测试要求）。来源为用户此次附件 `pasted-text.txt`，SHA-256（字节内容指纹）为 `2f79ad7017db8214ba5bf8d127e67549e0512b4f26ccd3c6f8eee9ed82b007b3`。该指纹证明项目内副本与本次附件一致，不声称恢复了原聊天的消息身份；原消息 ID 及原始编写时间 UNKNOWN。

- [§1–2 问题与方案](sources/ip-6d-final-spec-user-20261021.md#1-problem-statement)：完整 V1 的目标、Authority（权威事实）和实现方式。
- [§4 实施决定](sources/ip-6d-final-spec-user-20261021.md#4-implementation-decisions)：Owner、工程、证据、PIT、模型、组合、审批、执行、账本、恢复及生产门。
- [§4.43 批次顺序](sources/ip-6d-final-spec-user-20261021.md#443-implementation-batch-order)：B0–B8 与 PSR（生产影子运行就绪门）；不是逐票依赖图。B0 包含工程启动和最小 Workflow Runtime，不表示全部属于 T01；T01/T02 分票仍按批准任务包。
- [§5 测试要求](sources/ip-6d-final-spec-user-20261021.md#5-testing-decisions)、[§6 非目标](sources/ip-6d-final-spec-user-20261021.md#6-out-of-scope)、[§7 开放项与架构保护](sources/ip-6d-final-spec-user-20261021.md#7-further-notes)。
- [§8 IP-6D 阶段退出记录](sources/ip-6d-final-spec-user-20261021.md#8-ip-6d-exit-status)中的“Ready for coding: NO”“tracker 尚未创建”是该阶段当时状态；后续 IP-7/IP-8 PASS 和现有仓库事实见[当前开工门](code-start-gate-v1.md)，不回退当前门，也不改原文。

## IP-6C — Pre-Dispatch Review（派单前审阅）

状态 COMPLETE。用户确认下列修正已采纳，没有产生需要重新打开冻结架构的 blocker（阻断项）。英文正式名称保留用于后续契约定位；条目未给出的细则仍需原规格。

| 已确认修正 | 对实施的约束 |
|---|---|
| Minimal Governance Bootstrap 前移 | 最小治理基础前移，不把安全政策全部留到后期 |
| Core Workflow Runtime 前移 | 核心工作流运行能力前移 |
| BYD Narrow Financial Evidence Extractor | 比亚迪采用窄范围财务证据抽取器，不扩展成通用财报平台 |
| 正式 Genesis Portfolio State | 初始组合状态必须正式形成，不用测试 fixture 冒充 |
| SHADOW Genesis CNY 1,000,000 | 影子模拟初始本金人民币 100 万元；不是用户真实资产或风险限额 |
| Minimal Daily Market Snapshot | 最小每日市场快照进入 V1 |
| Structured Evidence 首版 Human Verification | 结构化财务证据首版需人工核验；不因此改变未经审计属性 |
| 简单 Model Gateway routing | 模型统一入口采用简单路由；不扩展动态复杂路由 |
| Trading Calendar / Scheduler 分阶段 | 交易日历与调度按阶段实现 |
| Typed Python Policy Evaluator | 使用有类型约束的 Python 政策评估器 |
| Local Operator Identity | 保存本地操作人身份，不把 AI 当作人的签认 |
| NO_ACTION 正式 Business Outcome | 不行动是正式业务结果，与技术失败分开 |
| ValuationRequirement 三态 | IP-6D §4.11 原文列 REQUIRED / NOT_REQUIRED / BUSINESS_NOT_ESTIMABLE；与冻结材料的分轴及 UNKNOWN_REQUIREMENT 表达差异见 VAL-ALIGN-01，暂不定型 |
| CandidateHandoff 不生成 PortfolioPlan | 候选交接不越过组合构建 Owner |
| Shadow Execution 版本化成交模型 | 影子模拟成交模型保留版本 |
| 下一个合法交易日开盘价 | 作为 V1 Shadow 基准；合法交易日由正式规则判断 |
| TransactionCostModel / ZERO_V1 slippage | 显式交易成本模型及 ZERO_V1 滑点版本；不能把未知费用当作零 |
| Execution Freshness Rule | 执行前验证新鲜度，详细阈值不在本轮补定 |
| Stale → Main → Reevaluation | 过期行动正式返回主工作流重评，不直接重试旧行动 |
| Moving Weighted Average Cost Basis | 成本基础采用移动加权平均；历史推荐在此次获明确采用，不反写旧文 |
| Instrument Master + TradingRuleProfile | 证券主数据与交易规则档案分别明确 |
| Market Data 严格 PIT | 行情按当时可得信息取数，避免未来信息；后补数据不冒充历史已知 |
| HUMAN/AUTO Shadow PortfolioRun / Ledger 隔离 | 人工/自动影子组合运行及账本隔离 |
| Production Shadow Readiness Gate | 首次生产影子运行经过独立就绪门 |
| PROD_SHADOW_MANUAL → PROD_SHADOW_AUTOMATED | 先人工生产影子运行，再自动切换 |
| Backup / clean restore 前移 | 首次 PROD Shadow 前完成备份与干净环境恢复 |
| Release Manifest / Migration Maintenance Gate | 发布清单和迁移维护门进入正式约束 |
| Production Safety Conditions | 生产安全条件不能因规划 PASS 而跳过；逐项条件见 [IP-6D §4.41](sources/ip-6d-final-spec-user-20261021.md#441-production-safety)，后续按票落实 |

上述表不生成新的 Owner、schema、默认政策值或模拟成交算法。初轮仅有“三态”的批准摘要时曾按冻结材料登记“需要/不需要/未知”；此次取得正文后已用真实原文更新，并单独登记差异，未擅自选定契约枚举。

## VAL-ALIGN-01｜估值必要性与非数值结果语义待澄清

- IP-6D [§4.11](sources/ip-6d-final-spec-user-20261021.md#411-thesis-and-valuation)将 ValuationRequirement 列为 `REQUIRED / NOT_REQUIRED / BUSINESS_NOT_ESTIMABLE`，随后称 BUSINESS_NOT_ESTIMABLE 是合法非数值完成结果。
- 冻结[物理架构 §3.4](../prebuild/02_契约与物理架构.md#34-估值六分支与无环提交)及 [§3.3](../prebuild/02_契约与物理架构.md#33-状态与消费资格)将必要性、完成后的 Branch/Outcome、技术失败分轴；明确保留 UNKNOWN_REQUIREMENT，且未知不能降格为不需要。具体冻结来源见 prebuild 02 所引物理整合资料。
- 状态：`OPEN / NEEDS_SEMANTIC_CLARIFICATION`。当前附件没有给出对此分轴的明确替代关系；本轮只保存原文，不把 BUSINESS_NOT_ESTIMABLE 擅改成 UNKNOWN_REQUIREMENT，也不删除冻结未知语义。需确认它是阶段摘要用词还是正式契约替代，不能通过普通编码自行决定。
- 影响：暂停相关估值契约的定型与实施（任务目录中 T09 涉及 Thesis / Valuation），不据此推断 T09 的完整依赖或新增全局依赖。本轮原文保存与文档入口可继续；T01 不实现估值业务，不受该局部差异直接影响。
- 此登记不追溯改写 IP-7/IP-8 的批准结论及其当时“已知 Code-Start blocker = 0”，也不宣称已重新执行规划门评审。Original M0 继续 OPEN / Formal PASS NOT CLAIMED。

### 2026-10-28 用户明确采用｜语义已澄清

上述 OPEN 及暂停说明是当时原记录，保留不改。用户本轮明确答复：“确认推荐澄清，授权 T09 按此实施并记录决定”。**当前 VAL-ALIGN-01 = CLARIFIED / ADOPTED**，准确采用：保留冻结的估值必要性、业务结果、技术执行状态分轴及 UNKNOWN_REQUIREMENT；BUSINESS_NOT_ESTIMABLE 是有依据非数值业务完成，仅非数值 Branch，不造数值 Result；FORMED 仅在实际执行形成数值 Result 并先提交 Result 后成立，Branch 引用已提交 Result；FAILED/NOT_RUN 不算业务完成；IP-6D §4.11 三项列表是摘要，不替代冻结契约。

最短决定及实施边界见 [T09估值语义采用记录](../decisions/T09_估值语义澄清_20261028.md)。本决定不启用真实估值假设/外部服务，不采用数值 Method/Parameter/Scenario/具体公式。相关数值部分因方法尚未采用而暂停，与已澄清的 VAL 语义冲突分别记录。历史 source 原始字节不改，不追溯宣称此前已采用。

同日后续用户又明确采用最小SYNTHETIC数值演示 `net_profit/current VALUE × 无量纲10`、TEST_BASE及严格正数/已知币种金额单位边界，并采用指定Method/Scenario的版本化SYNTHETIC_OPERATOR_ASSERTION BNE工程依据。准确内容及历史待决轨迹见同一决定记录后段；两项方法/依据形式已解锁，不代表真实估值认可。币种沿T04→T08→T09的输入契约缺口另行等待范围授权，不与VAL语义冲突混写。

## 冻结约束与读取入口

- [长期架构](../prebuild/01_项目定位与总架构.md)：Evidence、Research、Thesis/Valuation、Decision、PC&R、Approval、Execution、Portfolio、Monitoring、Main、Governance、Learning 分工。
- [物理架构](../prebuild/02_契约与物理架构.md)：Python 模块化单体、PostgreSQL 权威结构化存储、CAS（按内容哈希存原件）、SQLAlchemy 基础设施层、Alembic 迁移、typed refs（精确类型与版本引用）、不可变历史与恢复。
- [当前不变量](../../invariants.md)：证据、时间、隔离、人工控制与逐用途授权。历史研究输出不直接获得 Plan/Approval/Execution/Ledger 权限；完整 V1 由各自 Owner 和独立票据形成这些对象。
- [任务目录](ticket-dependency-graph-v1.md)和[开工门](code-start-gate-v1.md)：控制每次允许实施的范围。

遇到 Owner、Contract（跨模块契约）、PIT、Ledger（权威账本）、Approval（投资审批）冲突时停止相依变更并上报。目录、普通字段、索引、实现内部拆分等普通细节，在已批准票内自主处理，不重开架构。

## 来源与保存完整性

| 来源 | 实际保存内容 | 不代表什么 |
|---|---|---|
| 本轮直接用户任务《TradingSystem 实施基线同步》§三 | IP-6C 修正、IP-6D COMPLETE、24 票标题、IP-7/IP-8 及 M0 状态 | 初轮未含完整正文，后续附件另存 |
| [用户后续提供的 IP-6D 正文](sources/ip-6d-final-spec-user-20261021.md) | 完整 8 章，项目内副本与附件字节一致 | 不包含 T02–T24 的正式逐票依赖/验收；不补造原聊天消息身份 |
| [实施规划快照](../prebuild/sources/conversations/implementation_all.json) | IP-7、IP-8、完整 T01、24 票批准确认 | 文件名含 all 不表示全部历史；实际仅 5 轮 |
| [历史来源完整性记录](../prebuild/04_证据索引与会话归档交接.md#8-来源完整性与归档前核对) | 原来源缺口、截断与 provenance（来源依据）债务 | 不因本次状态同步变成已补齐 |

2026-10-22 后续用户已提供 [IP-6E 原文](sources/ip-6e-ticket-breakdown-user-20261022.md)，24 票交付及完整直接依赖已保存，[任务图](ticket-dependency-graph-v1.md)逐票整理验收边界。原文 DRAFT 与后续批准效力、T24 阶段门命名差异在任务图说明，不改源文。IP-6D/IP-6E 原聊天消息身份不补造；VAL-ALIGN-01 仍待相关估值契约实施前澄清。此次不改历史 source-manifest。
