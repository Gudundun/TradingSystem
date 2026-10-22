# AI 投资系统 V1 — Final Implementation Specification

**阶段：IP-6D**  
**状态：FINAL SPEC — AUTHORING COMPLETE**  
**适用范围：V1 第一垂直切片至 Production Shadow**  
**首个验证标的：002594.SZ 比亚迪**  
**首份正式 Evidence：2026Q1 公告 2026-019**

---

# 1. Problem Statement

当前系统已经完成语义架构、逻辑架构和物理架构设计，但还没有进入正式编码。

真正的问题已经从：

> “系统应该长什么样？”

转变为：

> “如何让 Codex 在不破坏冻结架构、不自行猜测关键业务语义、不提前过度建设的情况下，把系统一步一步实现出来？”

V1 必须解决以下工程风险：

1. 模块 Owner 被实现过程偷偷改变；
2. Decision 越权生成 PortfolioPlan；
3. Approval 或 Execution 改写经济目标；
4. 历史 Evidence、Portfolio、Policy 被后续版本覆盖；
5. PIT 被未来数据污染；
6. Retry 导致重复 Action、重复 Fill 或重复 Ledger Posting；
7. Shadow Execution 使用事后价格产生虚假回测；
8. PortfolioState 与 Ledger 不一致；
9. Workflow 因关机、升级或异常中断后无法恢复；
10. LLM 调用不可追踪，无法分析 Token 成本与效果；
11. Production Shadow 在基础恢复能力尚未验证前就积累重要历史；
12. 为未来可能需要的能力提前引入过重基础设施。

因此 V1 的目标不是一次构建一个“完整自动投资平台”，而是构建一个：

**可运行、可解释、可恢复、可重放、可审计、可渐进扩展的最小完整投资系统。**

---

# 2. Solution

采用 Python 模块化单体 + PostgreSQL + 本地内容寻址文件存储，按照一条真实 Vertical Slice 渐进实现。

第一条链以比亚迪 2026Q1 财报为入口：

**Evidence → Research → Thesis/Valuation → Decision → PC&R → Approval → SHADOW Execution → Ledger/PortfolioState → Monitoring/Reevaluation → Review & Learning**

每个模块：

- 只拥有自己的业务 Authority；
- 通过公开 Contract / Ref / Application Port 与其他模块连接；
- 不跨模块直接写数据库；
- 不修改已经发布的历史 Authority；
- 所有关键结果可追溯到输入版本、Policy、Workflow、Prompt、模型和时间上下文。

工程上采用：

- 模块内部 ACID；
- Transactional Outbox；
- at-least-once 传递；
- 消费者幂等；
- ExpectedBaseVersion；
- append-only authority history；
- Current Head 与历史版本分离；
- 正式 Workflow Runtime；
- fail-closed 的生产行动链；
- 可验证 Backup / Restore。

第一版优先 SHADOW，不实现真实自动交易。

---

# 3. User Stories

1. 作为投资者，我希望系统能够保存原始公告，使任何研究结论都能返回原始证据。

2. 作为投资者，我希望同一份公告即使来自多个网站，也不会被错误地计算为多份独立证据。

3. 作为投资者，我希望知道某条信息在当时是否已经真正可获得，从而避免未来信息污染历史判断。

4. 作为投资者，我希望财务数据抽取错误能够被发现，而不是被当成公司“没有披露”。

5. 作为人工核验者，我希望第一份财报中的关键字段可以逐项核对其原始出处。

6. 作为人工核验者，我希望纠正错误时保留原始机器结果，而不是覆盖历史。

7. 作为研究使用者，我希望研究结论中的关键 Claim 能明确指向 Evidence。

8. 作为研究使用者，我希望系统明确记录 Unknown 和 Contradiction，而不是强迫模型给出确定答案。

9. 作为研究使用者，我希望模型不能偷偷使用当前 Context 之外的外部事实形成正式结论。

10. 作为研究使用者，我希望模型发现缺失信息时，可以发起正式 Follow-up 或 Context Expansion。

11. 作为投资者，我希望估值是否需要执行由明确业务状态决定，而不是由调用方临时绕过。

12. 作为投资者，我希望无法合理数值估值的企业能够被正式表达，而不是制造伪精确估值。

13. 作为投资者，我希望 `NO_ACTION` 是一个成功完成的投资判断，而不是被统计成系统失败。

14. 作为投资者，我希望 Decision 提供完整投资判断，但不能直接决定最终组合仓位。

15. 作为投资者，我希望 PC&R 是 PortfolioPlan 的唯一 Owner。

16. 作为投资者，我希望 PortfolioPlan 始终建立在一个精确 PortfolioState 上。

17. 作为开发者，我希望第一条 Plan 使用正式 Genesis Portfolio State，而不是测试 Fixture 冒充正式状态。

18. 作为投资者，我希望第一版 Shadow Portfolio 使用标准化测试本金，而不是我的真实资产。

19. 作为投资者，我希望系统明确知道哪些股票或市场是当前 Portfolio 允许投资的。

20. 作为投资者，我希望市场制度资格与我的 Portfolio/账户资格能够被区分。

21. 作为投资者，我希望所有影响投资行为的 Policy 都有版本并可追溯。

22. 作为投资者，我希望一次正在运行的 Workflow 不会因为 Policy 后来升级而中途改变规则。

23. 作为审批者，我希望看到精确的 Plan、Action、State 与 Policy 后再进行批准。

24. 作为审批者，我希望 Human Approval 只执行批准、拒绝、延迟或请求重评，而不能修改投资目标。

25. 作为审计者，我希望知道每次人工审批由哪个本地 Operator 完成。

26. 作为系统使用者，我希望 HUMAN 与 AUTO 两条审批路径独立存在而互不阻塞。

27. 作为研究者，我希望 HUMAN 和 AUTO Shadow 的结果可以公平比较，而不是混在同一本账里。

28. 作为执行模块，我希望只执行合法 Authorization 明确允许的 Action。

29. 作为系统使用者，我希望 Approval 过期、撤销或 stale 后不能继续执行。

30. 作为投资者，我希望批准后如果市场价格已经发生重大变化，系统不会机械执行旧计划。

31. 作为投资者，我希望 stale Action 返回正式 Reevaluation，而不是 Execution 自己重新决定仓位。

32. 作为投资者，我希望 Shadow 成交价格来自当时可以实际获得的市场价格，而不是事后最佳价。

33. 作为审计者，我希望每一笔 Shadow Fill 都能追溯到精确 Market Price Ref 和 Execution Model Version。

34. 作为投资者，我希望手续费、税费和滑点假设有版本，而不是隐藏在代码中。

35. 作为投资者，我希望无合法行情、停牌或失效 Action 不会被伪造成成交。

36. 作为投资者，我希望 A 股股票至少遵守基本 T+1 可卖约束。

37. 作为投资者，我希望 Plan 或 Order 不会提前改变我的 Portfolio，只有 Fill 才产生权威账务变化。

38. 作为投资者，我希望 V1 默认不产生负现金、负持仓或超卖。

39. 作为审计者，我希望任何重复 Fill 都不能造成重复入账。

40. 作为投资者，我希望 PortfolioState 可以完全由 Ledger 重建。

41. 作为投资者，我希望账务纠错通过 Adjustment / Correction 实现，而不是删除历史。

42. 作为投资者，我希望成本价和损益使用稳定、可重放的 Accounting Policy。

43. 作为系统维护者，我希望未来支持其他成本法时不用修改旧历史。

44. 作为系统维护者，我希望未来分红、送转或拆股能够通过正式 Corporate Action Fact 进入 Ledger。

45. 作为投资者，我希望如果系统尚不会处理已经影响真实持仓的企业行动，就停止继续产生错误 PortfolioState。

46. 作为系统运行者，我希望每次投资流程从一开始就运行在正式 Workflow Runtime，而不是临时脚本。

47. 作为系统运行者，我希望 Request 重试时保持同一个 Request identity，但产生新的 Attempt。

48. 作为系统运行者，我希望程序关机后重新启动能够恢复未完成 Workflow。

49. 作为系统运行者，我希望一个仍在运行的旧 Workflow 在软件升级后不会突然失去对应 handler。

50. 作为系统运行者，我希望历史 Workflow 始终知道自己使用的是哪个 WorkflowDefinitionVersion。

51. 作为系统运行者，我希望模型请求能够知道实际使用的是哪个 Prompt、Provider 和 Model。

52. 作为投资者，我希望模型默认配置改变后，不会反向改变已经产生的历史结论。

53. 作为成本分析者，我希望所有 LLM 调用都能归因到 module、operation、workflow、request 和 prompt。

54. 作为成本分析者，我希望缺失 Token 或价格信息表现为 UNKNOWN，而不是错误地记录成零。

55. 作为系统维护者，我希望模型调用失败后的 Provider retry 与整个 Workflow retry 能被区分。

56. 作为系统维护者，我希望正式结果发布失败后无需再次调用 LLM 就能重新完成 publication。

57. 作为投资者，我希望 Monitoring 只检测变化，而不能直接下投资决定。

58. 作为投资者，我希望 Condition 能明确区分 TRUE、FALSE 与 UNKNOWN。

59. 作为系统运行者，我希望 Monitoring Trigger 统一进入 Main，再由 Main 创建正式 Reevaluation。

60. 作为非全天开机的系统运行者，我希望未来系统启动后能够正确处理错过的调度周期，而不是假装过去一直在线。

61. 作为投资者，我希望 Replay 与 REAL/PAPER/SHADOW 数据严格隔离。

62. 作为投资者，我希望重放“当时系统知道什么”和“用后来修正数据重新计算”是两种明确不同的操作。

63. 作为学习模块，我希望能够比较实际 Action 与 NO_ACTION/HOLD 基线。

64. 作为学习模块，我希望 Reevaluation 后能够比较新 Plan 与继续执行 Original Plan 的结果。

65. 作为学习模块，我希望至少可以使用简单 Market Benchmark，而不是只看绝对涨跌。

66. 作为学习模块，我希望评价 Research、Decision、Action 和资源效率，而不是过早制造一个总评分。

67. 作为学习模块，我希望 Token 效率发现只能形成 Finding / ChangeProposal，不能自动修改生产模型。

68. 作为系统治理者，我希望业务语义变化必须通过正式 ChangeProposal 和 Governance。

69. 作为开发者，我希望纯重构和文档修改不需要经历与投资逻辑变化完全相同的治理成本。

70. 作为系统维护者，我希望备份不仅“存在”，还必须实际证明能够恢复。

71. 作为系统维护者，我希望恢复后可以重新验证 CAS、Authority Data 和 PortfolioState。

72. 作为系统维护者，我希望每个生产 Release 能明确说明当时运行的是哪一版代码、Schema、Workflow、Policy、Prompt 和模型配置。

73. 作为系统维护者，我希望 Secret 永远不会进入 Release Manifest、日志或模型 Prompt。

74. 作为系统运行者，我希望 Migration 不会在应用启动时偷偷修改 Production 数据库。

75. 作为系统运行者，我希望关键一致性或安全条件失效时，新的行动链自动 fail-closed。

76. 作为投资者，我希望系统运行健康与投资绩效被分别评价。

77. 作为系统建设者，我希望第一次 BYD E2E 能在人类可理解的四个检查点完成验证。

78. 作为开发者，我希望未来增加新的行情源、Evidence Source、模型或策略时可以通过 Adapter/Contract 扩展，而不重写核心业务模块。

---

# 4. Implementation Decisions

## 4.1 Architecture Ownership

冻结以下 Owner：

- Data & Evidence：外部事实、Evidence、Instrument/Market Reference。
- Research：Research Assessment。
- Thesis / Valuation：Thesis、Valuation Requirement、Result/Outcome。
- Decision：DecisionProposal、PortfolioCandidateHandoff。
- PC&R：唯一 PortfolioPlan / PlanVersion Owner。
- Approval：ApprovalDecision 与 AuthorizationEnvelope。
- Execution：执行尝试与 Execution Facts。
- Portfolio：Ledger 与 PortfolioState。
- Monitoring：Observation / Condition / Trigger。
- Main / Workflow：正式流程调度、Admission、Retry、Recovery。
- Governance：Policy 与 Change Promotion。
- Review & Learning：评价、Finding、ChangeProposal。
- Model Services：所有 LLM Provider 访问与模型遥测。

任何实现不得跨越上述 Owner 边界。

---

## 4.2 Technology Baseline

V1 使用：

- Python 模块化单体；
- PostgreSQL；
- 本地文件系统内容寻址存储；
- Alembic Migration；
- OS Scheduler + Main Runtime；
- Transactional Outbox；
- 结构化日志；
- CLI 作为正式 V1 操作界面。

开发工具链采用已确定的 Python、uv、SQLAlchemy、Pydantic、pytest、Ruff、mypy、pre-commit 和 GitHub Actions 路线。

V1 不引入微服务、Kafka、Redis/Celery、Kubernetes 或大型独立向量数据库。

---

## 4.3 Core Runtime Must Exist First

B0 必须建立最小正式 Workflow Runtime，包括：

- WorkflowRun；
- Request；
- Attempt；
- Dependency；
- lease；
- retry；
- publication/result reference；
- Outbox；
- startup recovery scan。

B1 以后不得依赖一次性串联脚本作为正式业务链。

完整 Scheduler / Catch-up 在 B6 实现。

---

## 4.4 Data & Evidence

首份 Evidence：

- 标的：002594.SZ；
- 报告：BYD 2026Q1；
- 公告：2026-019；
- 深交所为 Primary Source；
- 巨潮为 Verification Source。

同一 Artifact 的镜像来源不增加 Evidence 独立性。

原件采用 SHA-256 内容寻址存储。

结构化数据不能替代原始 Artifact。

---

## 4.5 Financial Evidence Extraction

首版采用 Narrow Financial Evidence Extractor。

仅处理当前已确定的关键指标：

- 营业收入；
- 归母净利润；
- 扣非净利润；
- 经营现金流；
- 报告说明；
- 未经审计状态。

流程为：

Raw Artifact → Extraction Candidate → deterministic validation → Human Verification → Structured Evidence。

V1 不使用 LLM 完成此抽取步骤。

---

## 4.6 PIT and Time

系统必须区分至少：

- event / market time；
- published_at；
- available_at；
- ingested_at；
- valid_from；
- created_at。

历史 Context 只能使用在对应 as-of 时点已经 available 的事实。

Missing、FALSE 和 zero 永远不得混用。

---

## 4.7 Instrument and Market Reference

D&E 拥有最小 Instrument Master。

Instrument 引用版本化 TradingRuleProfile。

Trading Calendar 通过确定性 Calendar Port 消费。

Daily Market Data 通过可替换 DailyMarketDataPort 接入。

首个具体行情 Provider 延迟到实际实施时，根据届时稳定性选择。

交易/账务使用未复权实际价格；分析层可以使用显式标记的复权派生数据。

---

## 4.8 Market Data Versioning

供应商后续修正行情时生成新版本，不修改已被历史 Workflow 使用的数据。

系统必须能够区别：

- 重建当时系统看到的世界；
- 使用后来的修正事实重新计算。

---

## 4.9 Model Services

所有 LLM 调用必须通过 Model Gateway。

V1 路由采用简单 Capability → configured model alias → concrete provider/model。

不实现智能动态模型路由。

正式模型调用保存：

- PromptVersion；
- 输入快照或稳定 hash/ref；
- Provider；
- Model；
- usage；
- latency；
- failure；
- attribution context。

业务 Authority 不等于 ModelResponse。

---

## 4.10 Research

Research 的正式输出是 Assessment。

Claim 必须能够引用 Evidence。

模型不得让未进入正式 Context 的事实成为业务结论依据。

需要额外信息时只能产生正式 FollowUpResearchRequest 或 ContextExpansionRequest。

---

## 4.11 Thesis and Valuation

使用 ValuationRequirement：

- REQUIRED；
- NOT_REQUIRED；
- BUSINESS_NOT_ESTIMABLE。

REQUIRED 必须有真实 ValuationResult。

BUSINESS_NOT_ESTIMABLE 是合法非数值完成结果。

FAILED / NOT_RUN 不属于完成业务结果。

---

## 4.12 Decision

Decision V1 使用有限、结构化、可解释的决策流程。

允许明确规则与受控 LLM 推理。

V1 不实现复杂多 Agent 辩论、策略自动权重学习或大规模策略竞赛。

`NO_ACTION` 为正式完成 Business Outcome。

Decision 不得生成 PortfolioPlan。

---

## 4.13 PortfolioCandidateHandoff

Handoff 必须包含足够 PC&R 消费的候选投资语义，包括：

- 标的；
- 方向；
- Thesis/Valuation refs；
- conviction/confidence；
- 有效期限；
- 关键不确定性；
- 失效条件；
- Decision rationale；
- Portfolio/Policy context refs。

不得包含最终 PortfolioPlan 经济目标。

---

## 4.14 PC&R

PC&R 是 PortfolioPlan 唯一生成与发布 Owner。

V1 使用确定性规则、简单评分/排序和 Constraint Closure。

不实现复杂 optimizer。

PortfolioPlan 必须引用精确：

- PortfolioState；
- ConstraintAssessment；
- Policy；
- Candidate；
- Base Version。

---

## 4.15 Genesis Portfolio

第一条正式 Plan 使用 Portfolio Owner 发布的 Genesis Portfolio State。

标准化 SHADOW 初始本金为人民币 100 万元。

它与真实用户资产无关。

TEST Fixture 不得冒充正式 PortfolioState。

---

## 4.16 Governance

Governance 基础能力必须在第一个消费者出现前提供。

使用：

- PolicyFamily；
- PolicyVersion；
- PolicySnapshot；
- PolicyEvaluationContext；
- PolicyCheckResult；
- Active Head。

V1 Policy 使用 Typed Python Evaluator + versioned parameters，不建设 Policy DSL。

具体能力渐进加入：

- B2：Investment Scope；
- B3：Portfolio Constraint；
- B4：Approval / Execution Permission / Execution Freshness。

---

## 4.17 Policy Snapshot

关键业务运行在 Admission 时冻结 PolicySnapshotRef。

Policy 后续激活新版本不会改变正在运行的历史 Context。

---

## 4.18 Approval

HUMAN 与 AUTO 是两个独立 ApprovalPath。

Human 仅允许：

- APPROVE；
- REJECT；
- DEFER；
- REQUEST_REEVALUATION。

V1 使用 CLI + 可读摘要进行人工审批。

采用单用户 Local Operator Identity。

Approval 不得改变 PortfolioPlan 的经济目标。

---

## 4.19 Authorization

Approval APPROVE 后产生精确 AuthorizationEnvelope。

Authorization 绑定：

- PlanVersion；
- ActionRef；
- Portfolio/Base State；
- Mode；
- Policy；
- validity boundary。

记录明确 issued_at、valid_from 和 expires_at。

Authorization 不使用模糊相对有效期作为权威表示。

---

## 4.20 Shadow Execution

第一版采用版本化 ShadowExecutionModel。

默认成交基准：

合法执行资格形成后的下一个可用交易日开盘价。

不得使用事后最佳价格。

FillFact 必须绑定精确 PriceObservation / MarketSnapshot 和 Execution Model Version。

---

## 4.21 Transaction Costs

Shadow TransactionCostModel 版本化。

V1：

- 支持简单费用/税费参数；
- 滑点明确使用 ZERO_V1；
- 无合法价格则不成交；
- 高级涨跌停/流动性成交概率 Reserved。

Execution 负责形成模拟成交事实与费用事实。

Portfolio 不重新估算费用，只负责按 Accounting Policy 入账。

---

## 4.22 Execution Freshness

真正形成 Fill 前检查：

- Plan validity；
- Authorization validity；
- Base State；
- Market data freshness；
- price movement tolerance。

Freshness 参数属于 Governance/Execution Policy。

超过允许范围产生 STALE_REQUIRES_REEVALUATION。

Execution 不得自行修改 Action。

---

## 4.23 Reevaluation

Stale 或其他正式重评触发通过：

Execution/Monitoring → Main → Reevaluation → Decision → PC&R。

只有新的 PortfolioPlan 经过 Approval 后才能产生新的 Authorization。

核心 Reevaluation 能力必须在 B4 行动链需要它时已经存在。

B6 主要增加自动 Monitoring Trigger 驱动。

---

## 4.24 Portfolio Accounting

V1 Cost Basis 使用移动加权平均成本。

Cost Basis 与 T+1 sellability 分离。

V1 默认不允许：

- 未授权负现金；
- 负持仓；
- 超卖。

Portfolio Ledger 是 Authority。

PortfolioState 是确定性 Projection。

Fill 才产生权威账务变化。

---

## 4.25 Corrections

已发布 Authority 不允许业务 UPDATE 覆盖。

错误通过：

- correction；
- adjustment；
- new version；
- obsolete/superseded semantics

进行表达。

---

## 4.26 Corporate Actions

V1 预留 CorporateActionFact、CorporateActionType 和 Ledger application seam。

BYD 第一 Slice 不实现完整企业行动处理。

当实际持仓即将跨过系统尚不支持的重要 Corporate Action 时，相关运行不得继续假装 PortfolioState 正确。

---

## 4.27 HUMAN/AUTO Shadow Isolation

两个 ApprovalPath 从 Authorization 开始保持独立 Execution 与 PortfolioRun。

允许共享上游 Research、Decision 和 Plan，但不同 ApprovalPath 的 Fill 不进入同一个 Shadow Ledger。

---

## 4.28 Workflow Versioning

每个 WorkflowRun 绑定精确 WorkflowDefinitionVersion。

旧 Run 恢复时继续依据原定义，除非明确执行 Migration、Abort 或 Replan。

新 Release 不得静默删除仍被非终态 Workflow 使用的 handler。

---

## 4.29 Retry and Recovery

同一 Request 的 Retry：

- RequestId 不变；
- AttemptId 新建。

External timeout 不等于执行失败。

未知结果必须先 reconcile，再决定是否 retry。

Side effect 必须区分纯计算、本地事务、外部幂等和外部非幂等。

---

## 4.30 Monitoring and Scheduler

Monitoring 只负责 Observation → Condition → Trigger。

Condition 必须支持 TRUE / FALSE / UNKNOWN。

B6 增加：

- ScheduleDefinition；
- scheduler tick；
- TradingCalendar scheduling；
- CatchUpPolicy；
- startup catch-up；
- MonitoringTrigger admission。

OS Scheduler 只负责唤醒 Main。

---

## 4.31 Replay

Replay 是正式 WorkflowRun，但与生产 PortfolioMode 隔离。

必须支持：

- 当时信息重放；
- 后来修正事实重新计算。

Replay 永远不能修改 REAL/PAPER/SHADOW Authority。

---

## 4.32 Review & Learning

V1 分别评价：

- Research Quality；
- Decision Quality；
- Action Quality；
- Resource Efficiency。

不产生未经验证的综合总评分。

至少使用：

- NO_ACTION/HOLD；
- Original Plan；
- Simple Market Benchmark

三类比较基线。

Evaluation Horizon 版本化。

---

## 4.33 Learning Cannot Promote

Learning 只能产生 Finding 和 ChangeProposal。

不得直接改变：

- Prompt；
- Model Routing；
- Policy；
- Decision logic；
- Research Method；
- Execution Model。

生产变化必须经 Governance。

---

## 4.34 Change Classes

ChangeProposal 区分：

- NON_SEMANTIC；
- IMPLEMENTATION_SAFE；
- BUSINESS_SEMANTIC；
- DATA_MIGRATION_HIGH_RISK。

高风险类别必须执行更严格验证、迁移和恢复要求。

---

## 4.35 Backup and Restore

Platform / Operations 负责系统级 Backup / Restore 编排。

各模块声明：

- Authority Data；
- Integrity Check；
- rebuild procedure。

备份成功不代表恢复能力成立。

首次正式 PROD+SHADOW 前必须执行真实 clean-environment Restore Drill。

---

## 4.36 Production Shadow Readiness

B0～B5 完成后设置 Production Shadow Readiness Gate。

至少要求：

- 已实现能力的 Critical Tests 通过；
- BYD Golden E2E 通过；
- PIT、immutability、idempotency、State rebuild 通过；
- mode isolation 通过；
- backup + clean restore 通过；
- secrets/config isolation 通过；
- Release Manifest 完成；
- LIVE 能力未启用；
- 已知 blocker 有明确 disposition。

通过后允许进入 PROD_SHADOW_MANUAL。

---

## 4.37 Production Shadow Maturity

正式部署成熟度分两阶段：

1. PROD_SHADOW_MANUAL：正式 Production 数据环境，但 Workflow 由 CLI 人工启动。
2. PROD_SHADOW_AUTOMATED：B6 Scheduler/Catch-up 完成后自动运行。

两者不是新的 PortfolioMode 或 ExecutionMode。

---

## 4.38 Environment Isolation

DEV、TEST、PROD 至少使用独立数据库、独立身份和独立 Storage Root。

正式 PROD 数据不得作为开发测试环境。

---

## 4.39 Release Manifest

正式 Release 必须记录实际运行组合，包括：

- source/release identity；
- Schema revision；
- Contract versions；
- Workflow definitions；
- Prompt versions；
- Model routing snapshot；
- Policy refs；
- Config profile identity；
- Migration identity；
- build/toolchain identity。

不得记录 Secret value。

---

## 4.40 Production Migration

Production Migration 通过 Maintenance Gate：

停止领取新工作 → 安全处理运行中 Attempt → 兼容性检查 → 必要时 backup → migration → integrity verification → resume。

应用启动不得自动执行 Production Schema Migration。

---

## 4.41 Production Safety

行动链在关键系统状态不可确定时 fail-closed。

至少包括：

- Ledger/State integrity failure；
- critical CAS/Evidence integrity failure；
- Policy unavailable；
- Authorization validation unavailable；
- Current State indeterminate；
- market freshness unknown；
- repeated recovery failure；
- schema/runtime mismatch。

非行动性 Research 能力可在允许范围内 DEGRADED。

---

## 4.42 Rollback

代码回滚与业务历史回滚严格区分。

部署旧代码不能成为删除已产生 Evidence、Fill、Ledger 或其他 Authority 的理由。

错误派生结果通过 correction/new version/obsolete 处理。

数据表示遭破坏时使用经过验证的 Backup/Recovery Procedure。

---

## 4.43 Implementation Batch Order

最终实施顺序：

### B0 — Development Bootstrap + Core Workflow Runtime
建立工程骨架、Kernel、数据库、Migration、CAS、配置、安全、Trace、CI、Architecture Tests 和最小 Workflow control plane。

### B1 — Evidence Walking Skeleton
完成 BYD PDF → Artifact → Extraction → Verification → Structured Evidence → frozen ResearchContext。

### B2 — Cognitive Chain
完成 Minimal Governance、Model Services、Research、Thesis、Valuation 和 Decision，输出 DecisionProposal。

### B3 — PC&R + Market/Portfolio Preconditions
完成最小行情参考能力、Genesis Portfolio State、Constraints 和 PortfolioPlan。

### B4 — Approval + SHADOW Execution + Reevaluation Core
完成 Authorization、HUMAN/AUTO Approval、Shadow Execution、Freshness 与必要 Reevaluation path。

### B5 — Ledger + PortfolioState
完成移动加权成本、Fill ingestion、Ledger、Reducer、Current State、Adjustment、Rebuild 和完整 Action Loop。

### PSR — Production Shadow Readiness
执行安全测试、Backup/Restore、Release Manifest 和 BYD Golden Verification；允许 PROD_SHADOW_MANUAL。

### B6 — Monitoring + Automated Feedback & Scheduling
完成 Trigger、Scheduler、Catch-up 和自动 Reevaluation，进入 PROD_SHADOW_AUTOMATED。

### B7 — Review & Learning
完成 ReviewCase、ActionDelta、Evaluation、Attribution、Finding 和 ChangeProposal。

### B8 — Hardening & V1 Acceptance
完成更完整 failure injection、historical replay、migration/restore、provider failure、安全隔离和 V1 Acceptance Matrix。

---

# 5. Testing Decisions

## 5.1 Primary Testing Seam

整个 V1 的最高层主测试 seam 是：

**正式 Workflow/Application boundary 上的 BYD Golden Vertical Slice。**

测试不直接验证内部函数调用，而观察外部可见业务结果：

PDF 是否形成正确 Evidence，Evidence 是否形成 Research，Decision 是否遵守 Owner，Plan 是否正确绑定 State/Policy，Authorization 是否精确，Shadow Fill 是否使用合法价格，Ledger 是否产生正确 PortfolioState。

尽可能通过这一条 seam 验证跨模块行为。

---

## 5.2 Supporting Seams

只有无法安全地依赖单一 E2E 证明的强不变量，才建立更低层测试。

重点包括：

- Contract schema compatibility；
- module ownership；
- architecture import boundaries；
- PIT；
- immutable history；
- ExpectedBaseVersion；
- publication idempotency；
- economic idempotency；
- retry/recovery；
- mode isolation；
- Ledger accounting；
- State rebuild；
- Authorization validity；
- Workflow recovery；
- migration/restore；
- secret leakage。

---

## 5.3 Deterministic Testing

以下能力必须确定性测试：

- Policy evaluator；
- Constraint evaluator；
- Ledger posting；
- Portfolio reducer；
- Accounting Policy；
- mode validation；
- ExpectedBaseVersion；
- idempotency；
- Trading Calendar；
- Shadow Execution Model；
- Execution Freshness Rule。

LLM 自然语言文本不得作为脆弱的精确字符串 Golden Test。

---

## 5.4 Model Testing

CI 默认使用 Fake Model Provider。

测试：

- Gateway mandatory；
- Prompt exact version；
- attribution；
- telemetry；
- provider failure；
- retry semantics；
- context truncation；
- missing usage semantics。

真实外部 LLM 测试不作为普通 CI 的强制依赖。

---

## 5.5 Evidence Tests

必须验证：

- Artifact hash；
- duplicate ingestion；
- Primary/Verification Source 关系；
- extraction failure semantics；
- human verification；
- correction history；
- PIT context freeze；
- no future available_at leakage。

---

## 5.6 PC&R Tests

必须验证：

- Decision 不能生成 Plan；
- PC&R 是唯一 Plan Owner；
- exact StateRef；
- Constraint closure；
- stale ExpectedBaseVersion publication failure；
- Plan atomic publication。

---

## 5.7 Approval / Execution Tests

必须验证：

- REJECT/DEFER/REQUEST_REEVALUATION 不产生 Authorization；
- Approval 不修改 Plan；
- expired/revoked/stale Authorization 不可执行；
- retry 不产生新 Action identity；
- timeout unknown 必须 reconcile；
- HUMAN/AUTO 不重复执行；
- HUMAN/AUTO Ledger 隔离；
- no-price 不伪造成 Fill。

---

## 5.8 Ledger Tests

必须验证：

- Order 不改变 Portfolio；
- Fill 改变 Portfolio；
- duplicate Fill 不重复 Posting；
- moving weighted average；
- fee accounting；
- T+1 sellability；
- no unauthorized negative cash；
- no short position；
- Adjustment append-only；
- PortfolioState 完整 rebuild；
- Current State 与 replay rebuild 一致。

---

## 5.9 Workflow Tests

必须验证：

- Request retry identity；
- Attempt identity；
- lease expiry；
- hard crash recovery；
- graceful shutdown；
- waiting approval resume；
- old WorkflowDefinition compatibility；
- scheduler catch-up；
- duplicate wake-up；
- trigger storm deduplication。

---

## 5.10 Backup and Release Tests

首次 Production Shadow 前必须实际验证：

backup → clean environment → restore → integrity check → Ledger/State rebuild。

Migration 必须测试：

- empty → latest；
- supported previous → latest；
- historical semantic preservation。

Release compatibility 必须检查非终态 Workflow。

---

## 5.11 BYD Golden Verification

首个完整 E2E 设置四个人工 Verification Gate：

### Gate A — Evidence
检查 PDF、来源、Hash、六项字段、未审计状态和 PIT。

### Gate B — Research
检查 Claim-Evidence、Unknown 和 Contradiction。

### Gate C — Decision / Plan
检查 Decision 没有越权，PC&R 使用正确 State、Constraint 和 Policy。

### Gate D — Action / Ledger
检查 Authorization、Shadow Price、Fill、Ledger 和 PortfolioState。

Verification 结果必须成为可审计记录。

---

# 6. Out of Scope

V1 当前实施范围明确排除：

- 科创板/创业板实际投资资格扩展；
- LIVE 自动交易；
- 完整 PAPER Broker settlement；
- 融资融券；
- 做空；
- Tick / Level-2；
- 大规模分钟行情仓库；
- 完整实时市场异常扫描；
- 通用 A 股 PDF 财报解析平台；
- 完整 Corporate Action Engine；
- 高级 Portfolio Optimizer；
- 大型多 Agent 决策集群；
- 动态模型自动路由；
- 自动 Prompt 自我修改；
- 独立大型向量数据库；
- 完整知识图谱；
- Kafka；
- Redis/Celery；
- Kubernetes；
- 微服务拆分；
- 复杂 Web 前端；
- 完整 RBAC / 多用户账户平台；
- 高级因子绩效归因；
- 自动从 Learning 直接修改 Production。

这些能力未来只能以新的需求、ChangeProposal 或升级 Batch 进入。

---

# 7. Further Notes

## 7.1 Original M0

Original M0 的原始 Gate 文本仍未恢复。

状态保持：

**Original M0 = OPEN**  
**Formal M0 PASS = NOT CLAIMED**

它不阻塞新的 IP-7 / IP-8 流程。

未来 IP-8 即使通过，也只能称为：

**Implementation Code-Start Gate PASS**

不得写成 M0 PASS。

---

## 7.2 Remaining Open Decisions

当前不阻塞 V1 Shadow 实施的开放项：

- PAPER Settlement Policy；
- 首个真实 Model Provider；
- 首个 Daily Market Data Adapter；
- 完整 Corporate Action capability；
- PAPER / LIVE 后续设计。

Cost Basis Policy 已关闭，不再是 B5 blocker。

---

## 7.3 Architecture Protection

任何未来 Ticket 如果要求改变以下内容：

- Module Owner；
- PortfolioPlan ownership；
- Approval authority；
- Execution Action identity；
- Ledger authority；
- PIT semantics；
- immutable history；
- REAL/PAPER/SHADOW/REPLAY isolation；
- Learning → Governance promotion boundary；

必须停止作为普通实现 Ticket 处理，并升级为：

**Architecture Change Candidate / ChangeProposal**

不得由 Codex 在实现过程中自行重构。

---

# 8. IP-6D Exit Status

**Specification completeness：PASS**

**Frozen architecture preserved：YES**

**IP-6C decisions incorporated：YES**

**Primary testing seam defined：YES**

**Known implementation blockers resolved sufficiently for ticket design：YES**

**Published to issue tracker：NO — repository/tracker 尚未创建**

**ready-for-agent label applied：NO — 同上**

**Ready for ticket decomposition：YES**

**Ready for coding：NO**

下一阶段：

**IP-6E — Ticket Dependency Graph**

该阶段应基于本 Spec，而不是基于旧 IP-6B Draft，重新生成真正可派发的 tracer-bullet tickets、blocking edges、ready frontier 和批次 Exit Gate。