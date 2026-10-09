# AI 投资研究系统 V3 架构合同

- 状态：Accepted Design Baseline
- 版本：3.0
- 日期：2026-09-01
- 适用范围：AI-Investment-Advisor 的研究、决策、组合、执行和反馈闭环
- 实施状态：架构约束已定义；运行代码、数据库权限、供应商适配器和实盘链路尚未实现或验证

## 1. 目的

本合同把原 A–K 能力地图修复为可实现、可测试、可追溯的模块化架构。它解决以下问题：

- 同一事实由多个模块写入；
- 发现、研究、Thesis、估值和决策相互越权；
- 研究判断可以一路越过审批到达真实执行；
- `A → … → J → A` 既像反馈又像同步循环；
- 模型调度、工作流控制和业务判断聚集在万能模块；
- 输出缺少时间、证据、失败、版本和有效期语义；
- 监控和学习可以静默改写历史或生产规则。

本合同是实现时的规范来源。可视化页面用于解释本合同，但不能覆盖本合同。

## 2. 证据边界

当前仓库尚无业务运行代码。因此，本次修复完成的是：

- 逻辑模块及其 Interface；
- 关键事实的唯一拥有者；
- 允许和禁止的依赖方向；
- 公共结果、事件和执行授权合同；
- 反馈闭环、失败和恢复语义；
- 实现阶段需要通过的架构与合同验收。

以下内容仍然不能宣称已经完成：

- 数据库表级写入权限；
- 真实数据 Provider；
- 模型、Prompt 或评估管线；
- 模拟盘或真实券商 Adapter；
- 运行时超时、重试、幂等和故障隔离；
- 实盘安全、监管、合规或投资有效性。

## 3. 架构宪法

### 3.1 一个关键事实只有一个最终写入者

读取权、建议权、质疑权和重评请求权可以分散，最终写入权必须唯一。其他模块不得绕过拥有者直接修改其内部状态或存储表。

### 3.2 主依赖保持单向

```text
External Adapters
  → Data & Evidence
  → Opportunity Sensing / Domain Research
  → Thesis Lifecycle / Valuation
  → Decision Policy
  → Portfolio Construction & Risk
  → Approval & Safety Gate
  → Execution Gateway
  → Portfolio Ledger
```

### 3.3 研究、决策、组合、审批和执行分离

- 研究说明“事实意味着什么”；
- Decision 说明“建议采取什么动作”；
- Portfolio 说明“放进当前组合后允许多大暴露”；
- Approval 说明“此计划是否被授权执行”；
- Execution 只执行合法、当前、未撤销的意图；
- Ledger 只记录已经确认的会计和持仓事实。

任何 LLM 输出、置信度、监控告警或自然语言结论都不能单独触发高风险执行。

### 3.4 反馈是跨时间事件，不是同步回写

```text
Monitoring
  → ReassessmentRequested
  → Workflow Orchestrator
  → 新 run_id + 新 snapshot_ref + 新结果版本
```

```text
Evaluation & Learning
  → ChangeProposal
  → Governance Review
  → 下一发布中的新版本
```

旧快照、旧 Thesis、旧 Decision 和旧 PortfolioSnapshot 均为不可变记录。

### 3.5 Interface 是测试表面

测试和调用方通过同一个 Interface 使用模块。内部处理器、索引、Prompt、模型路由和存储实现不暴露给消费者。

### 3.6 只在真实变化点建立 Adapter seam

当前已知的真实 seam：

- 外部数据 Provider；
- LLM、Embedding 和确定性计算；
- 持久化存储；
- 模拟盘与实盘执行。

向量索引和知识图谱首先是 Data & Evidence 内部的可重建 read model，不是独立真相来源。

## 4. 模块地图

这些是逻辑模块，不代表必须创建独立进程、Agent 或微服务。默认部署形态是模块化单体。

| 模块 | 唯一职责 | 权威输出 | 主要 Interface | 明确禁止 |
|---|---|---|---|---|
| Data & Evidence | 提供 point-in-time、带来源和质量状态的不可变事实与证据引用 | `ResearchContextRef`、`SnapshotRef`、`EvidenceRef` | `buildResearchContext(request)` | 形成投资结论；保存其他模块可改写的业务历史 |
| Opportunity Sensing | 从信息、价格、预期和产业数据中发现待调查线索 | `OpportunitySignal` | `scan(contextRef)` | 把线索当证据；直接决定交易 |
| Market Regime | 形成宏观、利率、流动性、信用和跨资产状态判断 | `MarketRegimeAssessment` | `assessMarket(contextRef)` | 给出仓位或订单 |
| Industry Research | 形成产业链、供需、瓶颈、利润传导和持续性判断 | `IndustryAssessment` | `assessIndustry(candidate, contextRef)` | 修改公司、Decision 或 Portfolio 状态 |
| Company Research | 形成公司质量、产业暴露、壁垒、财务质量和盈利传导判断 | `CompanyAssessment` | `assessCompany(candidate, industryRef, contextRef)` | 决定候选池或仓位 |
| Expectations & Price Behavior | 形成一致预期、叙事阶段、隐含预期、价格反应和技术确认判断 | `ExpectationPricingAssessment` | `assessExpectations(subject, contextRef)` | 创建最终 Thesis 或交易指令 |
| Thesis Lifecycle | 管理因果链、假设、证据、反证、失效条件和不可变历史版本 | `ThesisVersion`、内部 `ChallengeReport` | `evolveThesis(inputs, priorRef?)` | 直接输出订单；覆盖旧版本 |
| Valuation & Scenarios | 根据显式假设计算估值、隐含增长、情景和赔率 | `ValuationAssessment` | `value(subject, thesisRef, companyRef, expectationsRef)` | 决定仓位；静默改写 Thesis 假设 |
| Decision Policy | 综合当前有效 dossier 形成有条件、有限期的投资提案 | `DecisionProposal`、候选池状态 | `evaluateDossier(dossierRef)` | 伪造研究证据；创建订单 |
| Portfolio Construction & Risk | 基于当前组合快照形成目标仓位和风险约束 | `PortfolioPlan`、`PortfolioRiskAssessment` | `construct(decisionRef, portfolioSnapshotRef)` | 访问券商；修改研究结论 |
| Approval & Safety Gate | 以确定性规则和必要的人工授权决定计划能否执行 | `ApprovedExecutionIntent`、`Rejected`、`NeedsReview` | `authorize(planRef, policyVersion, authorization)` | 依赖 LLM 自述自我批准 |
| Execution Gateway | 把合法意图映射为模拟盘或实盘订单并管理订单生命周期 | `ExecutionResult`、`OrderFact`、`FillFact` | `execute(intentRef, idempotencyKey)` | 执行过期或未批准意图；自行决定仓位 |
| Portfolio Ledger | 用追加式会计流水维护现金、实际持仓和时点组合快照 | `CashFact`、`PositionFact`、`PortfolioSnapshot` | `applyExecutionFacts(facts)`、`snapshot(asOf)` | 访问券商；产生投资决定或执行授权 |
| Monitoring & Reassessment | 监控事实、Thesis 失效条件和持仓风险并请求重评 | `Alert`、`ThesisInvalidationWarning`、`ReassessmentRequested` | `evaluateChanges(changeSetRef)` | 修改 Thesis、Decision、仓位或下单 |
| Evaluation & Learning | 做 PIT 回测、前向验证、归因和置信度校准并提出改进 | `EvaluationReport`、`ChangeProposal` | `evaluate(runSetRef, specVersion)` | 未经治理审批改写生产规则 |
| Workflow Orchestrator | 管理命令、工作流状态、超时、有限重试、取消和人工任务 | `WorkflowState`、`CommandResult` | `startWorkflow(spec)`、`dispatch(command)` | 拥有投资结论；充当公共数据仓库 |
| Model & Compute Runtime | 隔离模型和计算供应商，提供受约束的计算能力 | `ValidatedModelResult`、`ComputeResult` | `compute(request, policy)` | 定义业务结论；批准交易 |
| Observability & Audit | 记录运行追踪、版本、成本、降级、重试和人工干预 | `Trace`、`Metric`、`AuditRecord` | `record(runEvent)` | 成为业务事实的唯一来源 |
| Governance & Contract Catalog | 管理合同、事件、ADR、依赖规则和版本晋升 | `Contract`、`Rule`、`PromotedVersion` | `validate(contract)`、`promote(change)` | 自动接受 ChangeProposal；成为万能共享业务层 |

## 5. 关键事实所有权

| 关键事实或结论 | 唯一权威拥有者 | 其他模块允许的行为 |
|---|---|---|
| 标准化行情、财务、宏观、文本快照 | Data & Evidence | 只读、请求刷新、报告质量问题 |
| 待调查机会 | Opportunity Sensing | Orchestrator 可排队、去重或关闭 |
| 市场状态 | Market Regime | Decision 和 Monitoring 可引用或请求重评 |
| 产业判断 | Industry Research | Company、Thesis、Decision 可消费；Monitoring 可质疑 |
| 公司判断 | Company Research | Thesis、Valuation、Decision 可消费 |
| 预期和价格行为判断 | Expectations & Price Behavior | Valuation、Decision 可消费 |
| Thesis 当前版本和历史 | Thesis Lifecycle | 可引用、挑战或请求新版本；不得覆盖 |
| 估值和赔率判断 | Valuation & Scenarios | Decision 可采纳、拒绝或请求新情景 |
| 投资提案和候选池状态 | Decision Policy | Portfolio 可约束；Approval 可批准或拒绝 |
| 目标仓位和组合风险计划 | Portfolio Construction & Risk | Approval 可校验；Execution 只能消费批准结果 |
| 执行授权 | Approval & Safety Gate | Execution 只校验和消费，不能自批 |
| 订单提交、撤销、拒绝和外部成交回报 | Execution Gateway | Ledger 消费确认事实；其他模块只读 |
| 会计流水、现金、实际持仓和组合快照 | Portfolio Ledger | Portfolio、Monitoring、Evaluation 只读 |
| 失效预警和重评请求 | Monitoring & Reassessment | Orchestrator 启动新工作流 |
| 评估和改进建议 | Evaluation & Learning | Governance 决定是否晋升 |

## 6. 公共结果合同

所有研究、Thesis、估值、决策和组合结果必须使用统一外壳。字段可以扩展，但不得删除或重新解释现有语义。

```yaml
contract_version: "1.0"
result_id: "uuid"
run_id: "uuid"
workflow_id: "uuid"
correlation_id: "uuid"
causation_id: "uuid-or-null"

producer: "research.industry"
producer_version: "3.0.0"
subject:
  type: "industry"
  id: "ai-server"

as_of: "2026-09-01T10:00:00+08:00"
data_cutoff: "2026-09-01T09:55:00+08:00"
valid_until: "2026-09-08T10:00:00+08:00"
snapshot_refs: []

status: "success"
conclusion_code: "growth"
summary: "人类可读说明"

evidence_refs: []
counter_evidence_refs: []
assumptions: []
missing_inputs: []
conflicts: []
degraded_reasons: []

confidence:
  value: 0.68
  calibration_version: "industry-6m-v2"
  meaning: "六个月时间尺度的分档置信度，不是精确概率"

model_version: "..."
prompt_version: "..."
rule_version: "..."
workflow_version: "..."
created_at: "2026-09-01T10:01:30+08:00"
```

### 6.1 结果状态

| 状态 | 含义 | 是否允许进入高风险执行 |
|---|---|---|
| `success` | 结果完整且满足合同 | 仍需 Decision、Portfolio 和 Approval |
| `partial` | 只有部分数据或结论 | 默认不允许；除非政策明确允许且人工确认 |
| `no_data` | 无足够数据形成结论 | 不允许 |
| `invalid` | 输入或输出不满足合同 | 不允许 |
| `degraded` | 使用了降级 Provider、模型或规则 | 默认不允许；必须显式审批 |
| `failed` | 运行失败，结果不可用 | 不允许 |
| `needs_review` | 需要人工补证或判断 | 不允许，直至完成审核 |

## 7. 领域事件合同

```yaml
event_id: "uuid"
event_type: "ThesisVersionPublished"
event_version: "1.0"
occurred_at: "2026-09-01T10:02:00+08:00"
producer: "reasoning.thesis-lifecycle"
aggregate_id: "subject-or-thesis-id"
correlation_id: "workflow-id"
causation_id: "parent-event-id-or-null"
data_classification: "internal"
payload: {}
```

### 7.1 允许的关键事件

- `OpportunitySignalDetected`
- `DataSnapshotPublished`
- `MarketRegimeAssessmentPublished`
- `IndustryAssessmentPublished`
- `CompanyAssessmentPublished`
- `ExpectationPricingAssessmentPublished`
- `ThesisVersionPublished`
- `ValuationAssessmentPublished`
- `DecisionProposed`
- `PortfolioPlanCreated`
- `ExecutionIntentApproved`
- `OrderSubmitted`
- `OrderRejected`
- `OrderPartiallyFilled`
- `OrderFilled`
- `PositionChanged`
- `ThesisInvalidationWarningRaised`
- `ReassessmentRequested`
- `EvaluationCompleted`
- `ChangeProposalSubmitted`
- `VersionPromoted`

事件表示已经发生的事实。命令使用动作语义并只有一个明确接收者，例如 `AssessIndustry`、`EvaluateDossier`、`AuthorizePlan`、`ExecuteIntent`。不得把命令伪装成广播事件。

### 7.2 消费规则

- 消费者必须幂等；
- 不假设全局严格有序；
- 重复和乱序必须可见并可安全处理；
- 每种事件只有一个权威生产者；
- 失败进入有界重试或人工处置；
- 事件不得泄漏密钥、账户凭据或不必要的敏感原文。

## 8. 执行授权合同

`ApprovedExecutionIntent` 是 Execution Gateway 唯一接受的高风险输入。

```yaml
contract_version: "1.0"
intent_id: "uuid"
decision_ref: "immutable-decision-ref"
portfolio_plan_ref: "immutable-plan-ref"
portfolio_snapshot_ref: "snapshot-used-for-risk-check"
approval_id: "uuid"
approved_by: "human-or-policy-identity"
approval_policy_version: "risk-policy-v1"
approved_at: "2026-09-01T10:10:00+08:00"
valid_until: "2026-09-01T10:15:00+08:00"
revocation_ref: null
idempotency_key: "unique-key"
execution_mode: "paper"
risk_checks:
  status: "passed"
  checks: []
```

Execution Gateway 必须拒绝：

- 未批准、已过期或已撤销的意图；
- `portfolio_snapshot_ref` 与风险校验时不一致的意图；
- 重复 `idempotency_key` 的再次执行；
- 超出账户、策略、流动性或集中度限制的计划；
- 依赖 `partial`、`no_data`、`invalid`、`failed` 或未经人工确认的 `degraded` 研究结果；
- 无法验证批准身份、规则版本或不可变引用的输入。

## 9. 依赖规则

这些规则必须在实现后转成静态架构检查或测试。

```text
R1. data 不得依赖 sensing、research、decision、portfolio、approval 或 execution。
R2. sensing 和 research 不得依赖 decision、portfolio、approval 或 execution。
R3. Thesis 只能消费版本化研究结果和 EvidenceRef，不得改写研究模块内部状态。
R4. Decision 不得创建或改写研究证据，只能引用当前有效 dossier。
R5. Portfolio 不得访问券商；Execution 不得决定目标仓位。
R6. Approval 不得由同一次 LLM 输出自我批准。
R7. Execution 只接受 approved、未过期、未撤销且通过幂等校验的意图。
R8. Monitoring 和 Learning 不得调用 Execution Gateway。
R9. Monitoring 和 Learning 不得改写 Thesis、Decision 或 Portfolio Ledger。
R10. 外部 SDK、密钥、限流和供应商字段只能存在于 adapters/infrastructure。
R11. 模块只能导入其他模块的 public contracts，禁止访问内部目录。
R12. 禁止模块级代码导入、同步调用和数据所有权循环。
R13. Observability 不得成为业务记录的权威来源。
R14. Governance 之外的模块不得把 ChangeProposal 晋升为生产版本。
R15. 任何 `partial`、`no_data`、`invalid`、`failed` 或未批准的 `degraded` 结果不得触发高风险执行。
```

## 10. 数据流、控制流和观测流

### 10.1 数据流

数据流只传递不可变引用和版本化结果：

```text
ResearchContextRef
→ Domain Assessment
→ ThesisVersion / ValuationAssessment
→ DecisionProposal
→ PortfolioPlan
→ ApprovedExecutionIntent
→ OrderFact / FillFact
→ PortfolioSnapshot
```

### 10.2 控制流

Workflow Orchestrator 发送命令并维护工作流状态。它不得保存领域结果的可变副本，也不得通过内部导入调用模块实现。

### 10.3 观测流

Observability & Audit 接收运行元数据。它可以解释运行，但不能替代 Data、Thesis、Decision、Execution 或 Ledger 的业务权威记录。

## 11. 失败与恢复

| 失败位置 | 必须行为 | 禁止行为 |
|---|---|---|
| 外部数据 Provider | 超时、有限重试、退避、质量状态、可选降级源 | 无限重试；把旧数据伪装成新数据 |
| Model & Compute Runtime | Schema 校验、超时、成本限制、记录模型和 Prompt 版本 | 把格式错误的自然语言当结构化成功 |
| Research Module | 返回显式 `partial/no_data/degraded/needs_review` | 猜测缺失事实并标记 success |
| Workflow Orchestrator | 有界重试、取消、可见人工任务、关联与因果 ID | 隐藏失败或重复启动无幂等步骤 |
| Decision / Portfolio | 检查结果有效期、快照和必需输入 | 使用过期或不可验证的 dossier |
| Approval Gate | fail-closed、记录拒绝原因和授权身份 | 用置信度或模型自述绕过规则 |
| Execution Gateway | 处理拒单、撤单、部分成交、重试边界和幂等 | 把部分成交伪装成原子成功 |
| Portfolio Ledger | 追加式写入、去重、可重放、会计不变量 | 覆盖旧流水或由其他模块直接改持仓 |
| Monitoring / Learning | 独立降级、只发事件或提案 | 失败时直接改变仓位或生产规则 |

## 12. 观测与审计字段

每次重要运行至少记录：

- `run_id`、`workflow_id`、`correlation_id`、`causation_id`；
- 输入快照、证据引用、发布时间、可获得时间和数据版本；
- 模型、Prompt、规则、合同、工作流和置信度校准版本；
- 每一步状态、耗时、成本、配额和缓存命中；
- 超时、有限重试、降级、缺失、冲突和最终处置；
- 人工审核者、批准策略、授权范围和有效期；
- Decision、Approval、Order、Fill、Position 之间的不可变引用链；
- 过期输入拒绝率、人工接管率、执行拒绝原因和不可解释决策比例。

日志、追踪和事件不得记录密钥、账户凭据或无必要的敏感原文。

## 13. 实现验收

架构设计问题只有在下列证据出现后，才能从“设计修复”升级为“实现已验证”。

### 13.1 架构测试

- 真实导入图满足 R1–R15；
- 没有代码导入、同步调用或数据写入循环；
- 外部 SDK 仅存在于 Adapter；
- 其他模块无法导入模块内部实现或直接写其表；
- Monitoring 和 Learning 无法调用 Execution Gateway。

### 13.2 合同测试

- 每个生产者与消费者共享同一版本化 Schema；
- 旧合同版本在兼容窗口内仍可读取；
- `partial/no_data/invalid/degraded/failed/needs_review` 均有消费测试；
- 重复、乱序、过期和撤销事件有确定行为；
- 所有重要输出能追溯到 `snapshot_ref` 和 `evidence_ref`。

### 13.3 Point-in-time 测试

- T 日运行无法读取 T 日以后发布或修订的数据；
- 修订数据保留 `available_at` 和 revision；
- Thesis V1、V2 的输入和变化原因可分别重建；
- 回测和前向验证引用不可变评估规格和数据版本。

### 13.4 执行不变量测试

- 未批准、过期、撤销、重复和超风险意图全部拒绝；
- 模拟盘与实盘 Adapter 共享同一合同套件；
- 部分成交、拒单、撤单和恢复不会破坏会计不变量；
- Portfolio Ledger 是现金和实际持仓的唯一写入者；
- Learning 提案未经 Governance 晋升不会改变生产结果。

## 14. 原 A–K 能力迁移

| 原能力 | 新归属 |
|---|---|
| A1–A9 原始数据、时间、来源、清洗 | Data & Evidence 内部实现 |
| A10 向量检索、A11 知识图谱 | Data & Evidence 的可重建索引；因果假设归 Thesis Lifecycle |
| A12 历史状态 | 各权威模块的不可变历史；跨模块查询使用只读投影 |
| A13 决策历史 | Decision Policy |
| A14 原始证据历史 | Data & Evidence；“支持/反驳某 Claim”的关系归 Thesis Lifecycle |
| A15 投资逻辑历史 | Thesis Lifecycle |
| B 市场环境 | Market Regime |
| C/D 发现能力 | Opportunity Sensing |
| C 产业验证 | Industry Research |
| E 公司研究 | Company Research；候选池状态移到 Decision Policy |
| F/G 预期、叙事和价格反应 | Expectations & Price Behavior |
| F/G 因果链、反证和逻辑版本 | Thesis Lifecycle |
| H 估值 | Valuation & Scenarios |
| H 决策、仓位、审批和执行 | Decision、Portfolio、Approval、Execution |
| I 组合 | Portfolio Construction & Risk + Portfolio Ledger |
| J 监控、复盘和学习 | Monitoring + Evaluation + Observability；模拟/实盘归 Execution |
| K 模型和智能体调度 | Workflow Orchestrator + Model & Compute Runtime |

## 15. 问题修复状态

| 原问题组 | 设计修复 | 实现验证 |
|---|---|---|
| P0-1 唯一事实拥有者 | 已由第 5 节固定 | 待数据库权限和测试 |
| P0-2 研究到执行越权 | 已由 Decision → Portfolio → Approval → Execution 固定 | 待运行代码和安全测试 |
| P0-3 `A → … → J → A` 循环 | 已改为事件和新 run | 待事件实现和架构测试 |
| P0-4 接口合同缺失 | 已定义结果、事件和执行合同 | 待 Schema 与消费者测试 |
| P0-5 Learning 直接回写 | 已改为 ChangeProposal → Governance | 待版本晋升实现 |
| P0-6 J 万能模块 | 已拆分 Monitoring、Learning、Execution、Observability | 待代码模块化 |
| P1 重复职责和万能模块 | 已重新分配模块职责和权威输出 | 待真实依赖检查 |
| P1 容错与观测缺失 | 已定义失败矩阵和审计字段 | 待故障注入和运行证据 |
| P2 技术细节、校准和治理 | 已收回深模块内部并定义治理合同 | 待实现与评估 |

## 16. 推荐实施顺序

1. 建立 contracts 包和公共 Schema；
2. 实现 Data & Evidence 的 PIT 快照 Interface 和本地测试 Adapter；
3. 实现只读的 Opportunity Sensing 与领域研究模块；
4. 实现 Thesis Lifecycle 和 Valuation，保持纯计算优先；
5. 实现 Decision 与 Portfolio，但只产出提案和计划；
6. 实现 Approval Gate 和模拟盘 Execution Adapter；
7. 实现 Portfolio Ledger 及会计不变量；
8. 实现 Monitoring 的重评事件；
9. 实现 Evaluation & Learning 的离线提案，不自动晋升；
10. 在所有架构、合同、PIT 和执行不变量测试通过前，不连接真实券商 Adapter。

## 17. 复审触发条件

出现以下情况时新增 ADR 并复审：

- 某个逻辑模块需要独立部署或扩缩容；
- 数据、Thesis、Decision、Portfolio 或 Execution 的所有权发生变化；
- 引入真实券商、账户或自动执行；
- 公共合同发生不兼容变化；
- 引入新的模型供应商、数据库或事件基础设施；
- 某个小需求持续牵动三个以上无关模块；
- 同一个事实出现第二个写入者；
- 任何模块要求绕过 Approval Gate 或 Governance。
