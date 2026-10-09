# AI 投资研究系统：已达成结论的架构与设计共识（吸收主线识别、目标反馈与治理结论版）

> 本文档以“AI投资研究系统_已达成结论汇总.md”为系统级主框架，继承第 2A 节已经吸收的“主线识别模块设计结论”，并进一步吸收“AI投资研究系统_目标反馈自适应与治理讨论结论汇总.md”。  
> 系统级职责、数据权威、Research / Thesis / Decision / Approval / Execution / Ledger 主链保持不变；目标、反馈、自适应、评价和治理以横向策略与跨时间事件接入，不重组为新的万能顶层 Agent。  
> 可直接兼容的结论写入相应章节；需要改写才能兼容的内容标为条件吸收；冲突、无法吸收和尚未明确的内容统一记录在第 24 节。  
> 文中 GoalSpec v0、基准、期限、阈值、权重、频率、SLA、风险数字和资源预算均不是最终事实，必须经过用户确认、PIT 回放、样本外验证、Shadow 和 Governance 晋升。  
> 三份来源文档均未覆盖，本文件是新的可追溯合并版本。

---

## 0. 系统总体定位

这套系统的目标不是做一个“AI 炒股助手”，而是构建一个：

> **证据驱动、可追溯、可复盘、可持续学习和演化的个人买方投研平台。**

核心业务主链保持为：

```text
外部数据
   ↓
Data & Evidence
   ↓
Research
   ↓
Thesis / Valuation
   ↓
Decision
   ↓
Approval
   ↓
Execution
   ↓
Storage / Ledger
   ↓
Monitoring / Learning
   ↺
```

横向支撑能力包括：

```text
Workflow Orchestrator
Model Services
Governance
```

系统设计的核心原则：

1. **高内聚、低耦合**
2. **稳定接口、内部实现可替换**
3. **业务逻辑与工具 / 数据源解耦**
4. **默认允许模块失败，并具备重试、降级和审计能力**
5. **所有关键判断可追溯、可回放、可评价**
6. **优先采用模块化单体，而不是过早微服务化**
7. **复杂度必须证明自身价值**
8. **系统应允许持续演化，而不是追求一次设计完美**
9. **所有重要模块使用版本化输出契约（Contract / Schema）通信**
10. **历史经验是先验，不是不可推翻的真理**


## 0.1 目标、硬约束和评价层级

现有“个人买方投研平台”定位继续作为系统使命。新文档提出的 GoalSpec v0 只能作为候选目标契约，不能在未获得用户明确确认前晋升为最终目标。

候选表达为：

~~~text
在用户明确的投资期限内，
先满足生存、流动性、回撤、杠杆、集中度和程序安全等硬约束，
再追求税费后、通胀调整后的长期实际财富增长，
并保持证据可追溯、判断可复盘、错误可发现、策略可验证和系统可持续演化。
~~~

这是一种分层目标，而不是把所有目标压成一个万能总分：

1. **安全和生存约束**：不可由收益抵消，也不能因牛市或模型高置信度放宽；
2. **绝对结果**：税费、费用、滑点、现金流和通胀口径下的真实财富变化；
3. **机会成本**：与事前声明、风险匹配、版本化的政策基准比较；
4. **能力归因**：分别评价研究、择时、配置、风险和执行；
5. **学习与治理**：依据可成熟的结果生成评价和变更提案，不直接改写目标或生产规则。

GoalSpec 至少需要表达投资期限、流动性需求、最大可接受风险、杠杆/集中度政策、不可接受风险、真实交易授权范围、审查周期、版本、生效时间和用户确认记录。具体数值尚未形成结论。

政策基准通过 BenchmarkSpec 预先声明，可以包括现金/短债、宽基市场、行业或风格匹配、固定时间配置、等权或固定仓位等对照。不能在结果出现后挑选最有利的指数。市场环境变化只能改变分层报告和预先批准的战术政策，不能静默改变总目标。

用户是价值选择和不可接受风险的最终权威；Data & Evidence 仍是事实权威。用户可以确认目标，但不应成为事实真实性、PIT 可见性、归因结果和模型校准的唯一裁判。

---

# 1. Data & Evidence｜数据与证据

## 1.1 核心职责

Data & Evidence 是整个系统的**事实权威层**。

负责：

- 接入外部数据
- 清洗
- 去重
- 标准化
- 数据质量判断
- 时间点一致性
- 证据结构化
- 形成 Research 可消费的 ContextRef / EvidenceRef

核心原则：

> **Research 不直接消费未经整理的原始世界，而是消费带时间、来源、质量状态和证据引用的标准化上下文。**

## 1.2 原始数据范围

长期可能包含：

- 行情
- 财务数据
- 新闻
- 公告
- 研报
- 宏观数据
- 行业 / 产业数据
- 公司经营数据
- 价格与成交异常
- 机构观点

## 1.3 信息过滤采用两层结构

### 第一层：确定性过滤

优先由规则 / 本地程序完成：

- 去重
- 发布时间检查
- 过期检测
- 来源评级
- 实体识别
- 格式完整性
- 数据冲突
- 基础质量检查

目的：

> 降低噪声，减少不必要的 LLM Token 消耗。

### 第二层：语义过滤

由 LLM 参与：

- 信息是否真正重要
- 对哪些行业 / 公司 / 主题重要
- 可能影响产业链的哪个环节
- 属于机会发现、逻辑验证还是一致预期 / 拥挤度信号

## 1.4 PIT｜Point-in-Time

PIT 是系统底层不变量之一。

核心原则：

> **站在历史 T 时点，只允许系统使用当时已经真实可获得的信息。**

一条数据应尽量区分：

- `event_time`：事件实际发生时间
- `published_at`：公开发布时间
- `ingested_at`：系统获得时间
- `as_of_time`：允许系统使用的时间
- 修订版本 / revision

PIT 的主要用途：

- 历史回测
- 历史重放
- Agent 评价
- 决策复盘
- 防止未来数据泄漏
- 判断“当时判断错误”还是“后来新信息改变了事实”

原则：

> 后补得到的历史数据不能伪装成“当时系统已经知道”。

## 1.5 数据缺失不是 0

关键字段缺失时必须区分：

- 真实存在
- 未采集
- 不可获得
- 估算
- 后补
- 缺失

禁止把：

```text
missing
```

等同于：

```text
0
```

系统应允许：

- 已知字段重新归一化
- 降低 confidence
- 标记 `data_incomplete`
- 输出 `missing_fields`

---

# 2. Research｜机会感知与领域研究

Research 是当前系统最核心的认知生产模块之一。

核心职责：

> **发现值得研究的变化，并把外部变化转化成结构化 Assessment。**

Research 内部暂按四类能力组织：

```text
Research
├─ R1 信息理解 / 机会发现
├─ R2 主线识别 / 市场结构
├─ R3 产业趋势 / 产业链研究
└─ R4 综合判断引擎
```

## 2.1 R1 信息理解 / 机会发现

回答：

> 今天发生了什么值得进一步研究？

关注：

- 新闻事件
- 政策变化
- 产业数据变化
- 价格 / 成交异常
- 机构认知变化
- 新主题 / 新产业机会

输出不直接等于“投资机会”，而是：

> Candidate Signal / Research Candidate

## 2.2 R2 主线识别 / 市场结构

主线不是简单二元判断：

```text
主线 / 非主线
```

而应作为**生命周期状态机**管理。

可能状态包括：

```text
候选主题
↓
萌芽
↓
准主线
↓
主线
↓
核心主线
↓
弱化
↓
降级
↓
退出
```

同时必须允许：

- 没有明确主线
- 多主线共存
- 主线有主次
- 新主线在旧主线背后孕育
- 主线逻辑未坏，但受整体市场压制
- 休眠 / 压制状态，而非简单剔除

因此主线模块维护的不是一个布尔值，而是类似：

```text
Market Regime
Theme State
Theme Strength
Theme Rank
Lifecycle Stage
Confidence
```

## 2.3 主线准入 / 降级 / 剔除的权责

主线准入、评级、降级、剔除不单独设一个“万能 Agent”。

更合理的职责划分：

- **Data & Evidence**：事实权
- **Research**：状态判断权
- **Monitoring**：变化发现权
- **Thesis**：投资假设权

主线状态变化由：

```text
Monitoring发现变化
↓
触发Research Reassessment
↓
Research判断：
强化 / 维持 / 降级 / 剔除
```

## 2.4 R3 产业趋势 / 产业链研究

Research 不应只做统计总结，而应回答：

> 为什么这个产业逻辑成立？利润最终流向哪里？

典型研究链：

```text
需求变化
↓
供给变化
↓
技术变化
↓
政策 / Capex / 订单
↓
产业链传导
↓
利润流向
↓
受益环节
↓
对应公司
```

目标：

> 从“信息”进入“因果链”。

## 2.5 R4 综合判断引擎

综合判断不采用“纯 LLM 自由发挥”。

结论：

> **标准化判断骨架 + 确定性指标 + 通用规则 + 行业 / 主题配置 + 受约束 LLM。**

推荐结构：

```text
标准化 Evidence
↓
确定性指标
↓
通用规则
↓
行业规则
↓
主题配置
↓
生命周期状态机
↓
冲突检测
↓
复杂问题才调用 LLM
↓
受约束推理
↓
规则再次校验
↓
Assessment
```

LLM 更适合：

- 非结构化信息理解
- 复杂因果解释
- 冲突证据比较
- 新产业关系
- 异常情况
- 无法规则化的问题

不应直接负责：

> 随意决定最终评分。

---


# 2A. 主线识别模块深化（吸收版）

> 本节吸收《主线识别模块设计结论.md》的结论，但仍服从本汇总文档的总体架构：主线识别是 Research 内部可替换、可回放的综合判断能力，不新增一个拥有全局写权限的“万能主线 Agent”。  
> 本节确定结构、职责和接口；示例中的分数、权重、观察周期、资源比例均只作为实验起点，必须通过 PIT 历史回放、误判分析和稳定性评估后再固化。

## 2A.1 定位、输入与输出边界

主线识别回答的不是“今天哪只股票会上涨”，而是：

> 在当前市场环境下，哪些主题已经形成可验证的主线，哪些是候选或萌芽，哪些旧主线正在分化，哪些逻辑仍成立但被市场压制，哪些逻辑已经被证伪。

它在 Research 内部承担“跨模块综合判断”职责：

- **输入**：只消费 Data & Evidence 交付的标准化 EvidenceRef / ContextRef（宏观与市场环境也以 Evidence 形式进入）、主题上一状态和版本化规则/配置；不直接读取新闻库、行情 API、资金数据库、产业链内部缓存或任意 LLM 自由文本。
- **输出**：版本化的 MarketAssessment、ThemeAssessment、状态迁移解释、下一步验证条件和研究关注资源建议。
- **不负责**：采集原始数据、重做资金/价格/新闻/产业分析、修改上游事实、生成 Thesis、提出 PortfolioPlan、审批或执行订单。
- **权责关系**：Data & Evidence 拥有事实权；Research（R2/R4）拥有主线状态判断权；Monitoring 拥有变化发现和复评触发权；Thesis 拥有具体标的投资假设权。

因此，主线识别模块是“Research 的综合判断内核”，不是跨越 Research、Thesis、Decision、Approval 和 Execution 的上帝模块。

## 2A.2 内部能力分层与依赖方向

本汇总文档原有的 R1～R4 结构保留，并按以下方式细化：

~~~
R1 信息理解 / 机会发现
  → 产出 Candidate Signal / Research Candidate，不能直接宣布投资机会或确认主线

R3 产业趋势 / 产业链研究
  → 产出需求、供给、技术、政策、CapEx、订单、产业传导和利润流向等行业/主题证据

R2 主线识别 / 市场结构
  → 接收标准化 Evidence，维护 MarketState、ThemeState、角色和生命周期

R4 综合判断引擎
  → 完成证据融合、冲突检测、确定性计算编排、状态机迁移和解释输出
~~~

实现上，R2 与 R4 可以共享同一综合判断层，但接口上仍要区分“主题状态”与“市场状态”；不以拆成更多 Agent 作为低耦合的前提。建议的依赖方向是：

~~~
资金 / 价格 / 新闻 / 基本面 / 产业 / 广度情绪 / 宏观环境
  → 标准化 Evidence
  → 确定性指标与质量检查
  → 主题证据融合
  → 状态机与综合判断
  → MarketAssessment + ThemeAssessment
  → Thesis / Decision / Monitoring 消费
~~~

上游算法可以替换，主线识别不需要知道其内部实现；主线识别也不能反向修改上游 Evidence。

## 2A.3 市场状态与主题生命周期分离

必须同时建模两个层次：

### 市场级 MarketState

MarketState 回答“整体环境是什么”，可包括：

- single_leader：单主线；
- multi_leader：多主线；
- rotation：轮动；
- chaos：混沌，尚无稳定确认主线；
- risk_suppressed：风险压制；
- recovery：修复期。

市场状态是观察时点的全市场变量，不能直接覆盖所有主题的状态。

### 主题级 ThemeState

ThemeState 回答“这个逻辑发展到哪里”，至少拆开：

- role：核心主线、确认主线、次主线、候选、萌芽、观察、衰退/历史；
- lifecycleStage：未识别、观察、萌芽、候选、确认/主升、扩散、分化、走弱、退出、历史；
- logicStrength：产业/基本面/假设链是否仍成立；
- marketRecognition：资金、价格、扩散和交易参与是否正在交易该逻辑；
- logicBrokenStatus：none / suspected / confirmed；
- confidence、风险标记、状态进入时间、最近迁移时间和待验证条件。

同一市场状态下，不同主题可以处于不同生命周期。例如市场处于 risk_suppressed 时，某主题可能“逻辑高、市场认可低、仍是确认主线但进入分化”，另一个主题可能“逻辑中、市场认可快速上升、处于萌芽”。因此“今天没有上涨主线”不能直接等同于“主线消失”。

角色、生命周期和状态质量不能混成一个 Boolean；必须允许：

- 没有主线；
- 多主线共存并有主次；
- 新主线在旧主线背后孕育；
- 逻辑完整但暂未被交易；
- 资金/情绪强但逻辑不足；
- 退出高关注池后进入历史逻辑库，并保留再激活入口。

## 2A.4 标准化 Evidence 是唯一外部接缝

Evidence 是综合判断层的稳定输入接口。最小语义字段建议如下：

| 字段 | 语义 |
|---|---|
| evidenceId / themeId | 证据和主题身份 |
| evidenceType | capital / price / news / fundamental / industry / breadth / macro |
| direction | positive / negative / mixed / unknown |
| strength / confidence | 强度与置信度，不能替代原始指标 |
| observedAt / effectiveFrom / effectiveUntil | 观察时间、有效起止时间 |
| sourceRef / sourceTier | 原始来源引用和来源等级 |
| methodVersion | 产生证据的算法/模板版本 |
| snapshotRef | PIT 快照引用 |
| metricRefs | 可复核的派生指标引用 |
| uncertainty / status | 不确定性，以及 confirmed / provisional / stale / conflicted |

这些字段是语义契约，不要求立即采用同一物理表。它们必须满足本汇总文档已有的不变量：PIT、来源可追溯、事实/派生指标/LLM 推论分层、过期与冲突不能冒充正常确认证据、历史同一时点可以重放。

综合层不得静默改写上游结论。若资金证据为 73、新闻为 88、价格为 52、基本面为 67，综合层可以得出“候选主线、价格确认不足”，但必须保留四条原始 Evidence 与聚合规则，不能把某项 73 擅自改成 50。

## 2A.5 确定性计算、状态机和 LLM 的混合架构

三层职责固定为：

1. **确定性计算**：净流入/流出、超额收益、相对强度、成交额、市场广度、新闻增量、扩散度、数据新鲜度、综合分、排名、Top1/Top2 差距、Level/Momentum/Acceleration 和证据覆盖率。
2. **标准化流程与状态机**：把当前 Evidence 与上一状态连接起来，处理进入、维持、升级、降级、退出、冷却期、最短停留时间、快速迁移和逻辑破坏紧急覆盖。
3. **受约束 LLM**：只处理非结构化材料结构化、关键证据冲突、未配置的新产业关系、重大事件解释、主线切换解释、下一步验证假设和自然语言迁移原因。

LLM 不能直接决定任意底层指标、最终排名、最终分的小数值、是否绕过准入门槛、是否覆盖原始 Evidence 或是否无证据宣布主线。LLM 输出必须携带证据引用、反证、置信度、未知项和校验结果，最终由确定性规则和状态机接受或拒绝。

LLM 调用应由门槛触发，而不是每次全量调用。典型触发器包括：关键指标冲突、证据陈旧/缺失、分数接近状态边界、Top1/Top2 差距快速收窄、变化加速度异常、疑似逻辑破坏、出现未知产业关系或重大政策/产品/订单事件。

## 2A.6 通用框架、行业模板与主题配置

统一的是判断骨架，不是所有行业同权：

~~~
L0 市场通用规则
  ↓
L1 行业规则模板
  ↓
L2 主题特定配置
~~~

- **L0**：资金认可、价格确认、市场扩散、信息/催化、基本面或产业验证、持续性、新颖性、市场环境、证据质量和置信度。
- **L1**：行业特有证据含义、有效期、重点维度和快速迁移条件。例如半导体/AI 算力可关注订单、库存、ASP、产能利用率、CapEx、GPU、HBM、先进封装、光模块和数据中心；创新药更关注临床/监管/BD/商业化；周期行业更关注价格、库存、供需和开工率。
- **L2**：某主题的验证清单、指标映射、权重范围、证据 TTL、最低独立证据类别、逻辑破坏事件和主线切换所需周期。

配置不能改变 Evidence 可追溯、事实/规则/推论分层、PIT 回放、LLM 受约束和状态迁移留痕这些核心不变量。

## 2A.7 结构化综合输出

综合层至少交付两个版本化对象：

~~~text
MarketAssessment
  marketState
  stateConfidence
  leadingThemeIds
  secondaryThemeIds
  emergingThemeIds
  weakeningThemeIds
  top1Top2Gap
  marketRiskFlags
  asOf
  ruleVersion
  evidenceSnapshotRef

ThemeAssessment
  themeId
  role
  lifecycleStage
  logicStrength
  marketRecognition
  compositeScore
  absoluteRank
  relativeGap
  level
  momentum
  acceleration
  confidence
  logicBrokenStatus
  upgradeReasons
  downgradeReasons
  nextValidationConditions
  attentionPriority
  traceRef
~~~

它们属于本汇总文档第 12 节“版本化输出契约”的领域扩展，不取代 Core Contract / Quality / Provenance / Extensions 四层结构。字段是否进入正式 Schema 仍须证明存在下游消费者、审计用途、安全用途或 Evaluation 用途。

## 2A.8 评分、排名与趋势的联合表达

主线不能只由一个总分决定。至少保留：

- **逻辑强度 L**：基本面、产业验证、需求/订单、盈利预期、政策、催化持续性和关键假设；
- **市场认可 M**：资金持续性、超额收益、成交额、市场广度、龙头、扩散和机构参与；
- **综合分 S**：只作为排序和状态迁移辅助，保留明细，避免同一指标重复计权；
- **绝对分、全市场相对排名、Top1/Top2 差距**：排名不能替代绝对准入门槛；
- **Level、Momentum、Acceleration**：既看到当前水平，也看到新主题的变化速度和加速度。

L/M 四象限的处理语义为：

| L | M | 研究含义 |
|---|---|---|
| 高 | 高 | 逻辑成立且市场交易，倾向确认/核心主线 |
| 高 | 低 | 逻辑仍强但未被交易或受 Beta 压制，不得自动判定失效 |
| 低 | 高 | 资金/情绪驱动，需更强证伪监控 |
| 低 | 低 | 降级、退出或进入历史逻辑库 |

任何权重、归一化方式和分数范围都保留为待回测参数。本版不把示例权重（如市场认可 25%、产业/基本面 20% 等）或示例阈值写成已达成事实。

## 2A.9 准入、升级、降级、退出与再激活

状态迁移同时使用三类条件：

- **硬门槛**：独立证据类别、来源质量、最短持续性和关键逻辑条件；
- **软评分**：L/M、综合分、趋势、相对排名、置信度；
- **紧急覆盖**：逻辑破坏或重大风险事件。

候选主线通常需要“达到候选分数 + 至少若干相互独立的证据类别 + 不是完全没有市场确认 + 存在可解释的产业/基本面/持续催化逻辑”。确认主线还需要资金、价格/相对强度、持续性、产业/基本面或高可信催化至少一项强确认、相对排名要求，以及没有未处理的核心逻辑破坏标志。

普通迁移遵循：

~~~
未识别 → 观察 → 萌芽 → 候选 → 次主线/确认主线
  → 强势/扩散 → 分化 → 走弱 → 退出 → 历史逻辑库
~~~

允许多主线、主次并列、无主线和旧主线被 Beta 压制。降级时必须说明是市场认可下降、资金流出、价格弱化、扩散收缩、催化减少、产业/基本面减弱，还是核心逻辑被证伪。再激活必须依赖新的、时间有效的 Evidence，并创建新的评估事件或逻辑版本，不能凭旧分数自动恢复。

重大政策、临床、技术或订单事件可走快速迁移路径，但至少要有高可信来源、资金/价格异常响应、产业链或市场参与响应，且不能跳过确认主线所需的后续验证。

## 2A.10 滞回与逻辑破坏的优先级

正常边际走弱使用滞回机制，避免在阈值附近反复抖动：

- 升级门槛高于维持门槛；
- 降级需低于维持门槛并持续；
- 退出需更低且通常伴随关键证据恶化；
- 记录状态进入时间、连续满足/不满足周期、最近迁移时间和冷却期。

逻辑破坏是普通滞回之外的紧急路径：

~~~
Logic_Broken = none
  ↓ 可疑反证
Logic_Broken = suspected
  ↓ 多源/高可信确认
Logic_Broken = confirmed
~~~

suspected 立即提高风险标记、触发复核并降低扩张性关注资源；confirmed 允许快速降级/退出，即使价格和资金暂时仍强。未解决的冲突只能输出“逻辑破坏待验证”，不能机械维持原等级；解除逻辑破坏必须有新的可追溯修复证据，不能仅凭价格反弹恢复。

所有阈值、周期、冷却时间和事件目录仍是回测事项；逻辑破坏覆盖普通滞回的优先级属于结构结论。

## 2A.11 研究关注资源不是资金仓位

主线识别可以输出 attentionPriority，但这里的资源只包括研究时间、刷新频率、深度分析次数、人工复核额度和 LLM 调用额度，不包括投资组合仓位。

资源建议由以下因素共同决定：

~~~
市场状态
+ 主题角色/等级
+ 当前分数
+ Momentum / Acceleration
+ L 与 M 的差异
+ 置信度
+ 风险标记
+ 最近迁移事件
~~~

高等级主线获得高频监控；快速上升但绝对分不高的萌芽主题获得额外验证；高 L 低 M 主题降低市场噪音处理但保留产业验证；低 L 高 M 主题保留证伪任务；退出主题低频监控并等待再激活。attentionPriority 只能进入 Workflow / Research 调度，不能直接改变 Decision 仓位或触发 Execution。

## 2A.12 状态卡、解释、审计和回测

每个主题应生成可读状态卡，至少能回答：

- 当前角色和生命周期；
- L、M、S、排名、Top1/Top2 差距和趋势；
- 资金、价格、产业、基本面、新闻增量和扩散的分项状态；
- 正向证据、反向证据、未知项；
- 升级、降级、退出和再激活条件；
- 逻辑破坏状态、风险标记和下一步验证；
- PIT 快照、规则/配置版本、Trace ID。

保存时必须分离三层：

1. **事实**：当时可见的行情、资金、新闻、订单、产业和宏观数据；
2. **规则结论**：指标、评分、排名、状态机迁移和门槛命中；
3. **推论/解释**：对冲突、新关系、切换原因和待验证假设的 LLM 或人工解释。

回测必须使用当时可见的 PIT 数据、规则、行业模板和主题配置，并至少评估候选→确认成功率、领先时间、误报/漏报、错误降级/退出、边界抖动、主线切换、L/M 象限、快速迁移、逻辑破坏确认率以及关注资源与后续信息增量的关系。

## 2A.13 实施顺序

为保证框架优先、低耦合和可回测，落地顺序固定为：

1. 固定术语和状态语义；
2. 固定 Evidence、ThemeAssessment、MarketAssessment 的接口；
3. 实现确定性指标、窗口、排名、趋势、新鲜度和质量检查；
4. 实现不依赖 LLM 的基础状态机、准入、维持、降级和退出；
5. 用 PIT 历史回放检查误报、漏报、抖动和阈值敏感性；
6. 再加入 LLM 的冲突解释、新关系发现和重大事件处理；
7. 加入状态卡、迁移原因、审计记录和关注资源建议；
8. 用样本外数据验证后再调整行业模板和主题配置。

即使暂时移除 LLM，系统也应能完成确定性计算、排名和基础状态管理；LLM 是复杂推理适配器，不是系统运行的唯一前提。

# 3. Thesis / Valuation｜投资论点与估值

Research 回答：

> 产业 / 主题为什么值得关注？

Thesis 回答：

> 为什么现在值得投资某个具体对象？

核心结构：

```text
ThesisVersion
├─ 核心投资假设
├─ Why Now
├─ 产业逻辑
├─ 公司受益路径
├─ 盈利传导
├─ 市场预期
├─ 估值
├─ 催化剂
├─ 支持证据
├─ 反方证据
├─ 关键监控指标
├─ 证伪条件
└─ 情景分析
   ├─ Bull
   ├─ Base
   └─ Bear
```

## 3.1 Thesis 必须版本化

禁止“新观点覆盖旧观点”。

应保留：

```text
Thesis v1
↓
新证据
↓
Thesis v2
↓
财报 / 产业验证
↓
Thesis v3
```

目的：

- 判断哪一步开始出错
- 做历史回放
- 对比认知变化
- 评价 Research / Thesis 的真实质量

## 3.2 估值不必独立成顶层 Agent

已经形成的结论：

> 估值是公司价值 / 投资论点的一部分，不一定值得独立成单独 Agent。

估值应服务于：

- 当前预期
- Price-in 程度
- 风险收益比
- 情景分析

而不是脱离产业逻辑做孤立估值。

---

# 4. Decision｜决策与组合

Decision 的职责不是做研究，而是：

> **在当前 Thesis 与风险条件下，提出 PortfolioPlan。**

关注：

- 是否值得进入组合
- 标的优先级
- 风险收益比
- 仓位建议
- 组合暴露
- 风险约束

核心边界：

> **Decision 提出计划，不直接发订单。**

---

# 5. Approval / Execution｜审批与执行

高风险执行必须和研究 / LLM 判断隔离。

## 5.1 Approval

负责：

- 权限
- 合法性
- 过期检查
- 撤销状态
- 幂等性
- 人工授权
- 安全边界

原则：

> fail-closed

关键字段缺失时：

> 拒绝高风险执行，而不是猜测。

## 5.2 Execution Gateway

Execution 只接受已经通过审批的合法意图。

LLM：

- 置信度
- 自由文本判断
- 告警

都不能单独触发高风险交易执行。

执行模块本身评价的是：

- 滑点
- 成交率
- 执行延迟
- 计划 vs 实际成交

而不是：

> 买完后股票涨没涨。

---

# 6. Storage / Ledger｜持久化与台账

Storage 是事实账本。

核心原则：

> **追加式、可重放、不可随意覆盖历史。**

重点保存：

- OrderFact
- FillFact
- Cash
- Position
- Portfolio Ledger
- 关键状态历史

Storage 的职责是记录“真正发生过什么”，而不是解释为什么。

---

# 7. Monitoring / Learning｜监控、评价与学习进化

Learning 是独立模块，但不是给每个模块再复制一个“自我调优 Agent”。

最终结构原则：

> **中央 Evaluation / Learning + 每个业务模块提供可评价接口。**

业务模块负责：

- 可追踪
- 可回放
- 可评价

Learning 负责：

- 统一结果评价
- 跨模块归因
- Drift Detection
- LLM Diagnosis
- Experiment Design
- ChangeProposal

## 7.1 Learning 内部建议结构

```text
Monitoring / Learning
├─ Monitoring
│  ├─ 市场状态监控
│  ├─ 产业假设监控
│  ├─ Thesis 证伪监控
│  └─ Portfolio 结果监控
│
└─ Evaluation & Learning
   ├─ Metrics Engine
   ├─ Outcome Evaluation
   ├─ Module Attribution
   ├─ Drift Detection
   ├─ LLM Diagnosis
   ├─ Experiment Design
   └─ ChangeProposal Generator
```

## 7.2 各模块不能用“赚没赚钱”统一评价

### Data & Evidence

评价：

- 完整率
- 准确率
- 延迟
- PIT 正确率
- 实体映射错误率
- 后续修订比例

### Research

评价：

- 主线准入准确率
- False Positive
- False Negative
- 提前量
- 生命周期判断误差
- 降级 / 退出延迟

### Thesis

评价：

> 投资假设链条是否逐层兑现。

例如：

```text
产业逻辑 ✓
公司受益路径 ✓
订单兑现 ✗
利润兑现 ✗
```

这样可以判断：

> 产业判断正确，公司映射错误。

### Decision

评价：

- 仓位
- 风险收益比
- 标的选择
- 组合暴露
- 是否正确使用 Thesis 置信度

### Execution

评价：

- 滑点
- 执行延迟
- 成交质量
- 订单成功率

## 7.3 Trace ID

建议每个研究 / 投资机会拥有贯穿全链路的 Trace ID。

例如：

```text
INV-2026-00941
```

贯穿：

```text
Evidence
↓
ResearchAssessment
↓
ThesisVersion
↓
PortfolioPlan
↓
ApprovedExecutionIntent
↓
OrderFact
↓
FillFact
↓
Outcome
↓
Evaluation
```

这是未来模块级归因的基础。

## 7.4 中长期投资不等于学习速度慢

结论：

> **投资周期可以慢，评估周期必须快。**

长期 Thesis 应拆成多个可验证的中间假设，例如：

```text
H1 需求增长        30天
H2 产品价格变化    60天
H3 公司订单增长    90天
H4 收入兑现       180天
H5 利润兑现       360天
```

因此系统可采用：

### 快速学习
- 数据质量
- 信息过滤
- 模型路由
- 检索

### 中速学习
- 主线识别
- 产业判断
- Thesis 子假设

### 慢速学习
- 完整策略
- 组合
- 长期收益
- 架构原则

## 7.5 不建议为了学习而缩短核心交易周期

原因：

> 短周期交易会改变问题本身。

系统原本学习的是：

- 产业逻辑
- 盈利兑现
- 估值
- 预期差

过度缩短周期后会转成：

- 情绪
- 资金流
- 短期技术
- 催化 timing

因此更好的加速方法是：

- 未交易机会也纳入跟踪
- 横截面样本
- PIT 历史重放
- Shadow / Paper Portfolio
- 一条 Thesis 拆成多个验证节点



## 7.6 反馈体系不是一个万能 Feedback 模块

继续采用：

> **中央 Evaluation / Learning + 每个业务模块暴露可追踪、可回放、可评价的接口。**

Feedback 只是一组跨时间、版本化的事件和协调视图，不拥有所有模块的写权限。每条反馈至少需要说明：

- 触发条件；
- 观察窗口与结果成熟时间；
- 发送方和接收方；
- 所使用的 PIT 快照、规则、模型和契约版本；
- 允许自动执行的低风险动作；
- 必须生成提案或获得人工确认的动作；
- 停止、去重、过期、回滚和审计条件。

业务状态仍由原责任模块写入：

- Monitoring 只产生 ReassessmentRequested、安全或健康事件；
- Evaluation / Learning 只产生 EvaluationReport、DriftAlert 和 ChangeProposal；
- Governance 只产生批准、拒绝、暂缓、回滚或版本晋升结果；
- Research、Thesis、Decision、Approval、Execution 和 Ledger 分别维护自己的状态。

## 7.7 增强回路与调节回路分开

允许增强的是知识和验证能力：

~~~text
证据质量提高
  → Research 更准确
  → Thesis 更容易验证
  → Outcome 更可归因
  → 历史样本与过滤规则改善
  → 证据质量继续提高
~~~

~~~text
明确的 Thesis 子假设
  → 可观察的验证/证伪信号
  → 更快校正
  → 更好的假设模板
~~~

~~~text
未知主题或异常
  → ThemeExplorationPool（原主题 Challenger Pool）
  → 临时产业结构与验证任务
  → 持续 Evidence
  → 满足条件后进入正式主题体系
~~~

~~~text
可解释 Evaluation
  → 更有针对性的人工复核
  → 更清楚的规则与目标表达
  → 更高质量的回放样本
~~~

必须存在的调节回路包括：

- 数据过期、缺失、冲突和实体映射失败时降低置信度、隔离或请求补采；
- Thesis 反证与失效条件触发重估、降级或退出复核；
- 回撤、杠杆、集中度、流动性、相关性和尾部损失形成独立负反馈；
- Approval 在批准前和发送前重验权限、时效、撤销、幂等和人工授权；
- 滑点、延迟、部分成交和执行偏差触发执行质量复评；
- 新增模块、字段、模型和流程必须证明增量价值，否则停止或回滚；
- 代理指标改善但真实目标、风险或长期结果恶化时触发目标完整性检查。

仓位、杠杆、交易权限、LLM 置信度、模型自我评价、短期收益以及 attentionPriority → 资金暴露的直接映射，不允许形成无上限的增强回路。

## 7.8 受控自适应与版本实验

系统不进行模块、参数、模型、提示词和工作流的全排列搜索。每次实验尽量只改变一个可解释因素，例如阈值范围、证据家族权重、数据 Adapter、模型路由、研究调度、状态观察周期、执行参数或契约字段。

为避免与“新主题 Challenger Pool”混淆，本版暂将版本实验命名为：

- ProductionChampion：当前生产版本；
- VersionChallenger：候选版本。

两者必须使用相同 PIT 快照和评价口径。VersionChallenger 依次经过离线回放、样本外测试、Shadow，再申请 Governance 晋升；晋升后保留旧版本用于回滚和复盘。

变化速度按风险和结果成熟时间分层：

| 变化层级 | 候选速度 | 权限约束 |
|---|---|---|
| Adapter 健康、临时缓存、重试和降级 | 事件级至日级 | 只能处理运行健康，不改变投资逻辑 |
| 参数范围和研究资源调度 | 日级至周级 | 仅在预批准安全包络内 |
| 信息过滤、主线识别、行业模板 | 周级至月级 | 需要足够样本和跨市场状态验证 |
| Thesis 结构、Decision 工作流 | 月级至季度级 | 需要中间假设和结果成熟 |
| 组合政策、长期目标 | 季度至年度级 | 需要用户确认和独立治理 |
| 顶层架构 | 季度或重大变化 | 防止 Architecture Thrashing |

自适应可以提出数据源、模型路由、研究顺序、参数范围、证据筛选、候选迁移规则和研究资源变化；不能自动改变投资期限、流动性需求、最大回撤、资本安全边界、杠杆许可、总目标或真实交易权限。

## 7.9 四层时间模型：自检不等于自调

新文档标题使用“双时钟”，但实际定义了四种不同时间尺度。本版吸收四层模型，不吸收“双时钟”这一易误导命名：

| 时钟 | 作用 | 典型尺度 |
|---|---|---|
| 事件时钟 | 权限、执行、数据时效和异常响应 | 秒至分钟或事件触发 |
| 状态时钟 | 模块健康、市场/主题状态和复评 | 事件至日/周 |
| 结果时钟 | 等待假设、组合和执行结果成熟 | 周至月/季度 |
| 目标时钟 | 审查投资期限、风险政策和总目标 | 季度至年度或重大生活事件 |

核心规则是：

> 控制检查不能慢于风险恶化速度；结果评价不能快于结果成熟速度。

模块自检输出应使用独立的 ModuleHealthStatus，例如 OK、Degraded、NeedsReview、Blocked。它不能与 ApprovalResult、ThemeState 或 Thesis 状态共用同一枚举。

在预批准范围内，模块可以自动重试、切换 Adapter、降级、延迟、减少调用或请求补采；涉及生产规则、仓位、权限、目标和架构的动作必须走提案和治理。

## 7.10 评价分层、政策基准和增量归因

第 7.2 节的模块级指标继续有效，但不能代替系统层目标。评价同时保留：

- 绝对结果：税费、费用、滑点、现金流和通胀调整后的真实结果；
- 政策基准：事前声明且风险匹配的机会成本；
- 研究质量：校准、验证/证伪、误报/漏报、提前量和假设链兑现；
- 择时质量：与固定入场、分批买入或固定持有对照；
- 配置质量：与等权、固定仓位或波动率目标配置对照；
- 执行质量：与决策价格、到达价格或可成交基准对照；
- 安全质量：回撤、杠杆、集中度、流动性、审批和数据安全。

研究、主线、择时、仓位和执行的对照必须使用相同 PIT 可见信息、现金流、费用和评价期限。样本不足或结果尚未成熟时输出“证据不足”，不能为了形成结论提前截断观察期。

## 7.11 最小充分信息、时间防火墙和广泛读/狭窄写

每个模块只接收完成职责所需的最小充分信息、必要安全信息和追踪字段，不暴露上游 Implementation。

必须维持时间防火墙：

- 后验 Outcome 只进入 Evaluation，不能回写为当时 Evidence；
- 后续数据修订作为新事件保存；
- 回放使用当时有效的数据、规则、Prompt、模型、行业模板和目标/基准版本；
- MarketRegime 标签必须由当时可见数据生成并随决策冻结。

Monitoring 和 Evaluation 为跨模块归因可以广泛读取版本化历史；写入必须狭窄。任何反馈回到业务模块时都必须经过事件分类、权限检查、版本确认和幂等处理，不能通过同步调用互相改写内部状态。

---

# 8. LLM 在 Learning 中的定位

Learning 应接入 LLM，而且是最值得持续使用新一代强模型的模块之一。

但边界必须清楚：

> **LLM 负责理解、归因、发现、批判、提出假设。**

> **确定性系统负责计算、验证、回测、实验、权限和生产晋升。**

## 8.1 不需要 LLM 的工作

- 收益计算
- 统计指标
- PIT 校验
- 数据完整度
- A/B Test 结果
- 回测
- 参数显著性
- Schema 验证
- 安全边界
- 自动晋升生产规则

## 8.2 适合 LLM 的工作

- 失败案例解释
- 跨模块责任归因
- 新参数候选发现
- 参数删减建议
- 规则失效原因分析
- Concept Drift 解释
- 新产业模式识别
- ChangeProposal 起草
- 实验设计建议
- 架构复杂度审计

核心原则：

> **能用数学证明的，不让 LLM 决定；需要理解和提出假设的，让 LLM 参与。**

---

# 9. Governance｜治理

Governance 是系统变化的正式控制点。

原则：

> **Learning 可以提出变化，但不能直接修改生产规则。**

正确流程：

```text
Learning
↓
ChangeProposal
↓
Replay / Backtest
↓
Shadow Test
↓
Governance Review
↓
VersionPromoted
```

禁止：

```text
单次失败
↓
自动改参数
↓
直接上线
```

## 9.1 Governance 职责逐步扩展为

```text
Governance
├─ Data Governance
├─ Model Governance
├─ Rule Governance
└─ Architecture Governance
```



## 9.2 目标完整性与 Goodhart 防护

GoalIntegrityMonitor 暂作为 Monitoring / Evaluation 的内部能力，不新增顶层模块，也不拥有 GoalSpec 写权限。它只检测并发出：

- GoalDriftDetected：声明目标与实际行为逐步偏离；
- MetricDecoupled：代理指标改善但真实结果或校准恶化；
- ConstraintErosionDetected：流动性、回撤、杠杆、集中度或审批边界被逐步侵蚀；
- GoalChangeProposal：存在可能需要修改目标的情形，等待影响模拟和用户确认。

典型风险信号包括：超额来自更高杠杆或更大回撤、研究命中率提高但回避难题、报告数量增加但信息增量下降、置信度上升但校准变差、失败样本被删改、投资期限持续缩短，以及复杂度增加但收益/风险没有改善。

不以单一指标作为全局目标，不把 attentionPriority 当仓位，不把置信度当事实，不把短期收益当长期能力，也不允许任何模块同时拥有“定义目标、评价自己、修改规则、批准上线”四种权力。

## 9.3 目标变更与策略变更分离

- **策略变更**：GoalSpec 不变，调整研究、择时、配置、执行、模型或规则；走 ChangeProposal。
- **目标变更**：改变投资期限、流动性需求、风险承受、杠杆许可、自动化范围或财富目标；走 GoalChangeProposal。

GoalChangeProposal 至少需要新旧目标对比、变更原因、对现有持仓和策略的影响模拟、观察期、用户明确确认、Governance 记录和可回滚的生效版本。短期盈亏、单个模型结果或单次人工直觉都不能自动改变目标。

## 9.4 Governance 是晋升接口，不是万能实现

Governance 的外部 Interface 应保持小而明确：

~~~text
输入：
  ChangeProposal / GoalChangeProposal
  + Replay / OOS / Shadow 证据
  + 风险、复杂度和兼容性影响
  + 用户确认（目标或重大风险政策变化时）

输出：
  Approved / Rejected / Deferred / Rollback / VersionPromoted
  + 决策原因、版本和审计引用
~~~

提案生成、效果计算、事实保管和业务状态更新仍属于各自 Module。Governance 负责是否晋升，不应重新实现 Evaluation、Research、Risk 或 Storage。

自动安全动作只能在预先批准的 SafetyPolicy 包络内收紧风险、阻断或降级；自动放宽回撤、杠杆、权限、流动性和审批要求不被允许。恢复和放宽需要满足明确恢复条件，并按风险等级经过重新授权。

---

# 10. Architecture Learning｜架构学习与顶层优化

当前不需要单独新增一个顶层 Architecture Learning 模块。

暂时作为：

```text
Monitoring / Learning
↓
Architecture Evaluation
↓
ArchitectureChangeProposal
↓
Governance
```

的一部分。

只有未来其输入、输出、运行周期和维护复杂度足够独立时，再考虑拆分。

## 10.1 LLM 可以参与架构审计

LLM 很适合持续审查：

- 模块职责是否重叠
- Agent 是否过多
- 模块是否该拆 / 合
- 输入输出是否冗余
- 调用链是否过长
- 是否存在重复计算
- 数据是否重复保存
- 某模块位置是否不合理
- 某项 LLM 调用是否已可由规则 / 小模型替代
- 新模型能力是否允许简化系统

## 10.2 但 LLM 只有建议权

LLM 可以生成：

```text
ArchitectureChangeProposal
```

不能直接修改生产架构。

必须经过：

```text
Architecture Metrics
↓
Architecture Review
↓
Simulation / Benchmark
↓
Governance
↓
VersionPromoted
```

## 10.3 架构优化频率应更慢

避免 Architecture Thrashing。

建议时间尺度：

- 参数：日 / 周
- 模块：月
- 工作流：月 / 季度
- 顶层架构：季度 / 重大变化

---

# 11. Model Services｜模型与计算运行时

本地系统不应把“模型能力”作为核心资产。

模型升级速度远快于个人自行训练。

因此推荐：

```text
本地系统：
数据
事实
历史
规则
Evaluation
治理

外部模型：
理解
推理
归因
新事物研究
复杂分析
```

Model Services 应隔离：

- LLM
- Embedding
- 确定性计算
- 模型 Provider
- Tool Routing

这样未来换模型时：

> 业务系统不用重构。

## 11.1 值得长期积累的不是“模型智力”

真正长期资产：

```text
PIT 数据
+
Evidence
+
Research 历史
+
ThesisVersion
+
Decision / Outcome
+
Evaluation
+
失败案例
+
行业规则
+
模型路由经验
```

外部 LLM 越强：

> 这些私有历史资产的价值越大。

---

# 12. 输出契约 / Schema

系统模块之间不使用自由文本随意通信，而应使用：

> **版本化数据契约（Contract / Schema）**

主链示例：

```text
ResearchContextRef / EvidenceRef
↓
Assessment
↓
ThesisVersion
↓
ValuationAssessment
↓
PortfolioPlan
↓
ApprovedExecutionIntent
↓
OrderFact / FillFact
```

## 12.1 统一的是接口，不是所有字段

推荐四层结构：

```text
① Core Contract
② Domain Fields
③ Quality / Provenance
④ Extensions
```

例如：

```json
{
  "schema_version": 3,
  "core": {},
  "assessment": {},
  "quality": {},
  "extensions": {}
}
```

## 12.2 字段必须证明必要性

字段进入正式 Schema 至少应具有一种明确用途：

- 决策需要
- 下游消费者需要
- 审计需要
- 安全需要
- Evaluation 需要
- 检索需要
- 状态机需要

没有消费者、没有评价用途、没有安全用途的字段：

> 不应轻易进入核心 Schema。

## 12.3 参数不是一旦定义就不能改

允许：

- 新增
- 删除
- 合并
- 拆分
- 修改定义
- 更换数据源
- 改更新频率
- 改缺失策略

Schema 应版本化：

```text
v1
↓
v2
↓
v3
```

旧数据保持旧 Schema，不强行伪造新字段。

## 12.4 字段生命周期

新参数建议经历：

```text
Experimental
↓
Shadow
↓
Promoted
↓
Deprecated
↓
Retired
```

新参数先证明：

- 数据可得
- 缺失率可接受
- 有稳定增量价值
- 与已有字段不高度重复
- 维护成本合理

再正式晋升。



## 12.5 目标、基准、评价和健康状态契约

在不扩大所有模块 Interface 的前提下，新增以下候选领域契约：

| 契约 | 主要内容 | 唯一写入/批准责任 |
|---|---|---|
| GoalSpec | 投资期限、流动性、硬风险约束、自动化范围、审查周期、版本与生效时间 | 用户确认价值选择；Governance 记录并晋升版本 |
| BenchmarkSpec | 现金/短债、宽基、行业/风格、固定择时或配置对照及适用条件 | Evaluation Policy 提出；Governance 在结果前冻结版本 |
| EvaluationPolicy | 指标定义、结果成熟时间、对照组、缺样处理和归因规则 | Evaluation 维护候选；Governance 晋升 |
| SafetyPolicy | 可自动收紧的动作、硬边界、恢复条件和人工接管规则 | 风险/安全责任方提出；Approval/Governance 执行授权 |
| ModuleHealthAssessment | ModuleHealthStatus、观察窗口、错误/退化原因、可自动动作和追踪引用 | 各模块只写自己的健康状态 |
| GoalIntegrityAssessment | 目标漂移、指标脱钩、约束侵蚀及证据 | Monitoring/Evaluation 只写检测结果 |

这些契约与 Evidence、Assessment、ThesisVersion、PortfolioPlan、ApprovedExecutionIntent 和 Ledger Fact 分离。GoalSpec 是控制政策，不是 Evidence；BenchmarkSpec 是评价政策，不是事后 Outcome；ModuleHealthStatus 不是业务结论或审批结果。

## 12.6 反馈事件的共同不变量

ReassessmentRequested、EvaluationReport、ChangeProposal、GoalDriftDetected、MetricDecoupled、ConstraintErosionDetected 和 GoalChangeProposal 等事件至少应携带：

- contract_version、event_id、run_id、workflow_id、correlation_id、causation_id；
- producer、producer_version、event_type；
- observed_at、as_of、data_cutoff、valid_until 或结果成熟时间；
- snapshot/evidence/counter-evidence 引用；
- status、missing/conflict/degraded 原因；
- rule/model/Prompt/workflow/calibration/GoalSpec/BenchmarkSpec 版本；
- 允许的接收方和允许自动动作；
- 幂等键、重试/过期状态和审计引用。

字段仍需通过“消费者证明”进入核心 Schema；没有调用者、评价、安全或审计用途的说明字段应留在 Extensions 或可重建投影中。

---

# 13. 历史经验与新事物的平衡

系统不能让历史经验压制真正的新变化。

原则：

> **历史经验是 Prior / Baseline，不是裁判。**

新事物出现时：

```text
Historical Coverage Low
Novelty High
```

应该：

- 降低历史规则权重
- 提高探索权重
- 调用强 LLM
- 建立临时产业图
- 寻找现实验证指标
- 进入 Challenger Pool

## 13.1 Challenger Pool

保留独立探索通道：

```text
异常 / 新主题
↓
Challenger Pool
↓
LLM研究
↓
临时产业结构
↓
持续 Evidence
↓
满足条件后进入正式主题体系
```

避免：

- 历史太重 → 永远只研究旧主线
- 新事物太重 → 每天追新概念

## 13.2 Concept Drift

系统应监测：

> 旧规则是否正在逐渐失效。

关注：

- 滚动准确率
- False Positive / Negative 变化
- 提前量变化
- 某类规则近期表现恶化

出现明显漂移后：

```text
Drift Alert
↓
ChangeProposal
```

而不是直接自动改生产规则。

---

# 14. 系统性能与数据增长

数据量增长本身不应让系统越来越慢。

核心原则：

> **存储可以持续增长，但单次决策工作集必须受控。**

推荐：

```text
历史数据
↓
索引 / 聚合
↓
Current State / Materialized State
↓
ContextRef
↓
少量高质量 Evidence
↓
LLM
```

而不是：

```text
每次重新扫描所有历史
```

## 14.1 三层记忆

### 短期工作记忆
- 几天～几周
- 当前新闻 / 催化 / 市场状态

### 中期状态记忆
- 几个月～一年
- 主线生命周期
- 当前 Thesis
- 产业趋势

### 长期档案
- 旧 Thesis
- 历史 PIT
- 历史交易
- 复盘
- 原始资料

长期档案按需检索，不默认加载。

## 14.2 Materialized State

建议定期生成：

```text
MarketState
IndustryState
ThemeState
CompanyState
PortfolioState
```

作为“存档点”。

第二天系统从当前状态继续，而不是每天从历史起点重新计算。

---

# 15. 本地硬件与数据规模

如果不在本地运行大型 LLM：

> CPU / GPU 并不是主要瓶颈。

推荐个人配置：

```text
32GB RAM
+
2TB SSD 起步
```

长期舒服：

```text
64GB RAM
+
4TB SSD
```

真正值得关注的是：

- 数据生命周期
- 冷热分层
- 备份
- 数据库设计

## 15.1 核心数据年增量

最核心、不可丢的结构化数据粗略估计：

> **约 2–10 GB / 年**

宽裕规划：

> **20 GB / 年通常已经非常充足。**

真正占空间的通常是：

- 原始 PDF
- 网页快照
- 新闻全文
- 图片
- 大规模历史资料

可能：

> **50–300 GB / 年或更高**

---

# 16. 灾难恢复与最核心数据

系统最核心的数据不是缓存或 Embedding。

最不可丢的六类：

```text
1. Evidence / PIT 历史
2. Assessment / ThesisVersion
3. Decision / PortfolioPlan
4. Order / Fill / Cash / Position Ledger
5. Evaluation / Learning / ChangeProposal
6. Schema + Rule + Prompt + Architecture 版本
```

其中最重要的是完整时间链：

```text
当时看到了什么
↓
系统如何理解
↓
形成什么判断
↓
采取什么行动
↓
后来发生什么
↓
系统学到了什么
```

## 16.1 可重建数据

通常可以重建：

- Embedding
- 向量索引
- 搜索索引
- 缓存
- 临时 Agent 输出
- 技术指标
- 可重新下载的公开行情

这些不需要和核心数据采用同等级备份策略。

## 16.2 建议备份原则

至少采用：

> **本机 + 第二物理介质 + 异地 / 云端**

核心数据库：

- 高频增量备份

完整系统：

- 定期 Snapshot

恢复顺序：

```text
代码 / 配置
↓
Schema / Contract
↓
核心数据库
↓
Current State
↓
Workflow
↓
重建 Index / Embedding / Cache
↓
补抓可恢复数据
```

---

# 17. 当前架构最重要的“不变量”

后续即使模块、模型、参数持续变化，也尽量保持这些核心原则稳定：

1. Data & Evidence 是事实权威
2. PIT 不能被破坏
3. Evidence 必须可追溯
4. Thesis 必须版本化
5. Decision 与 Execution 隔离
6. Approval 默认 fail-closed
7. Ledger 追加式、可重放
8. Learning 不能直接修改生产规则
9. Governance 控制版本晋升
10. 模块输出必须可追踪、可评价、可版本化
11. LLM 有分析 / 建议权，没有生产系统直接修改权
12. 架构复杂度必须证明其增量价值
13. 研究关注资源不能直接变成资金仓位
14. GoalSpec、BenchmarkSpec、硬约束和评价口径不能被短期指标静默改写
15. 自动动作只能在预批准安全包络内收紧、阻断或降级，不能自动放宽核心风险
16. Monitoring / Evaluation 可以广泛读历史，但只能狭窄写事件、评价和提案
17. 提案者、评价者、批准者和业务状态写入者必须分离
18. 后验 Outcome 不能回写成当时 Evidence

---

# 18. 当前推荐的系统演化哲学

最终形成的共识可以压缩成：

```text
稳定核心
+
可版本化 Contract
+
持续积累的私有历史
+
确定性 Evaluation
+
LLM 认知与归因
+
实验 / 回放 / Shadow
+
Governance
+
不断升级的外部模型
```

目标不是：

> 让本地系统自己变成一个越来越大的 LLM。

而是：

> **让本地系统越来越擅长保存事实、积累经验、评价判断、发现错误、验证改进；同时持续利用外部 LLM 能力升级带来的认知红利。**

---

## 一句话总结

这套系统真正长期积累的核心，不是 Agent 数量，也不是代码量，而是：

> **PIT 历史事实 + 结构化 Evidence + 版本化 Thesis + Decision / Outcome + Evaluation / Learning + Governance。**

这些构成系统的长期复利资产。



---

# 19. 本次合并后的跨模块职责与接口影响

主线识别结论吸收后，系统主链仍保持：

~~~
外部数据
  → Data & Evidence
  → Research（R1/R2/R3/R4，其中 R2/R4 承载主线综合判断）
  → Thesis / Valuation
  → Decision
  → Approval
  → Execution
  → Storage / Ledger
  → Monitoring / Learning
  ↺
~~~

新增或明确的接口影响如下：

| 模块 | 合并后的责任 | 不得越权 |
|---|---|---|
| Data & Evidence | 交付带 PIT、来源、质量、状态和快照引用的标准化 Evidence；维护事实权 | 不直接给主线角色，不替 Research 做状态迁移 |
| Research R1 | 识别信息、催化和异常，输出 Candidate Signal / Research Candidate | 不把线索直接当作投资机会或确认主线 |
| Research R3 | 形成产业链因果证据、利润传导、产业/基本面验证和证伪材料 | 不直接决定全市场主线排名 |
| Research R2/R4 | 融合 Evidence，计算 L/M/S、排名、趋势，维护 MarketState/ThemeState，输出 ThemeAssessment/MarketAssessment | 不采集原始数据，不修改上游事实，不生成订单 |
| Monitoring | 发现状态、假设、市场和持仓变化，触发 Research Reassessment 和 Thesis 证伪检查 | 不直接改写主题状态或生产规则 |
| Thesis / Valuation | 消费 ThemeAssessment，形成具体对象的 ThesisVersion、估值、情景和证伪条件 | 不反向决定主线状态，不绕过 Research 证据 |
| Decision | 在 Thesis 与风险约束上形成 PortfolioPlan | 不直接发订单，不把 attentionPriority 当仓位 |
| Approval | 做权限、合法性、过期、撤销、幂等和人工授权检查，fail-closed | 不接受自由文本或 LLM 置信度作为授权 |
| Execution | 只执行 ApprovedExecutionIntent，并记录执行质量 | 不读取主线评分自行下单，不对投资收益负责 |
| Storage / Ledger | 追加式保存 Evidence、Assessment、Thesis、Decision、Order、Fill、Outcome 和版本 | 不解释原因，不覆盖历史事实 |
| Evaluation / Learning | 评价主线准入、迁移、证据质量、Thesis 和执行；生成 ChangeProposal | 不直接修改生产规则或状态机 |
| Governance | 通过回放、回测、Shadow、评审和版本晋升控制变更 | 不把一次失败自动转成生产参数 |
| Model Services | 提供可替换的 LLM、Embedding、确定性计算和路由适配器 | 不拥有业务事实、审批权或生产写权限 |

## 20. 冲突与待讨论事项（不在本版静默裁决）

以下事项是两份文档之间真正需要统一口径、或会影响后续接口/回测的地方。当前只给出临时处理，不把它们误写成最终事实。

| 编号 | 严重级别 | 涉及模块 | 冲突/矛盾 | 本版临时处理 | 后续需要讨论/验证 |
|---|---|---|---|---|---|
| C1 | 中 | Research R2/R4、Evaluation | 汇总文档明确不固化主线权重/阈值；主线文档给出 60/65/75 等示例 | 全部标为 V1 候选参数，正文只固化“有门槛、滞回、紧急覆盖”的结构 | 用 PIT 回放确定权重、阈值、观察周期、冷却期 |
| C2 | 中 | Research 组织、架构图 | 主线文档称“独立综合判断层”，容易被理解成新增顶层模块；汇总文档已有 R2 主线 + R4 综合判断 | 解释为 Research 内部可替换的逻辑层，保留 R1～R4，不新增顶层 Agent/写权限 | 决定部署边界：R2/R4 同模块实现，还是独立进程但共享契约 |
| C3 | 中 | Data & Evidence、Research、Contract | 主线文档要求 Evidence 是综合层唯一外部输入；汇总文档同时存在 ContextRef、EvidenceRef、Assessment 等名称 | 统一为“主线层只消费版本化 EvidenceRef/ContextRef；底层可有多个物理表”，不允许直读上游数据库 | 选定正式 Schema 名称、兼容别名和版本迁移方案 |
| C4 | 中 | Research、Schema、Learning | 主线文档新增 L/M/S、Level/Momentum/Acceleration、Top1/Top2；汇总文档原有 ThemeStrength/ThemeRank/Confidence | 本版将其作为 Research Assessment 的领域扩展，不删除原字段；同义字段不同时计算两份 | 建立字段映射、去重规则、哪些字段是核心/扩展及其消费者 |
| C5 | 中 | Research、Monitoring、Workflow | 主线文档新增 attentionPriority 和动态研究资源分配；汇总文档此前未给出单独资源接口 | 仅输出研究关注建议，交由 Workflow/Research 调度；不进入 Decision、仓位或 Execution | 定义资源预算、刷新频率、LLM额度和“信息增量”评价方法 |
| C6 | 中 | Market Regime、MarketAssessment、ThemeState | 汇总文档使用 Market Regime/Theme State；主线文档使用 MarketState/MarketAssessment/ThemeState/ThemeAssessment，层次容易混淆 | 规定 MarketState 是状态值，MarketAssessment 是带证据/置信度/版本的契约对象；ThemeState 同理 | 统一中英文术语、枚举值和“状态 vs 评估对象”的命名 |
| C7 | 中 | Evidence、行业配置、准入规则 | “至少三类独立证据”与汇总文档的开放式行业差异化参数存在张力；不同来源不一定独立 | 将“独立性”定义为证据家族/生成机制的独立性，而非来源条数；数值仍不固化 | 明确定义证据家族、相关性去重、行业最低类别和质量门槛 |
| C8 | 中 | State Machine、Monitoring、Governance | 主线文档允许重大事件快速迁移；普通生命周期又要求持续周期和滞回 | 保留快速候选路径，但不自动跳过确认主线的后续验证；事件规则必须版本化 | 建立事件目录、证据质量标准、可跳过/不可跳过的状态边界 |
| C9 | 高 | Research、Monitoring、Thesis | 逻辑破坏可快速降级/退出；普通市场走弱应使用滞回；若优先级不清会出现“价格反弹恢复”或“阈值覆盖逻辑失效” | 明确逻辑破坏是紧急覆盖；suspected 先复核，confirmed 才允许快速退出；恢复必须有新证据 | 确认破坏条件、复核 SLA、人工介入和恢复状态机 |
| C10 | 中 | MarketState、ThemeAssessment、Decision | L/M 四象限把市场认可与逻辑强度分开，但 MarketState 还包含风险压制/轮动；若相加可能重复计权或把 Beta 当主题失效 | MarketState 作为环境上下文，不直接覆盖 ThemeState；L/M 只在主题层计算 | 设计环境校正方式，避免 MarketState、M 和价格指标重复计权 |
| C11 | 中 | LLM Adapter、Research、Governance | 汇总文档允许 LLM 参与语义过滤、R4 和 Learning；主线文档限制其只在冲突/未知关系/重大事件时调用 | 分层：确定性过滤后，LLM 可做语义结构化；综合主线层仅按触发器调用，且不得绕过状态机 | 统一调用触发器、模型层级、缓存、提示版本和人工复核比例 |
| C12 | 低 | Research、Learning、Challenger Pool | 主线退出后进入历史逻辑库并可再激活；汇总文档另有 Challenger Pool，可能形成两套“新主题入口” | 统一为：历史逻辑库保存旧主题；新颖/未知主题进入 Challenger Pool；再激活必须产生新评估事件/逻辑版本 | 确定主题身份复用、逻辑版本和 Challenger → 正式主题的晋升接口 |
| C13 | 低 | Research、Valuation、Thesis | 汇总文档把估值放在 Thesis/Valuation 内；主线文档强调产业/市场状态，不应把“主线分数”误当估值或买入结论 | 保持估值属于 Thesis/Valuation；主线输出只描述主题状态和研究关注，不输出价格目标/仓位 | 明确 ThemeAssessment → ThesisVersion 的最小消费字段和估值独立性 |
| C14 | 低 | Storage、Audit、Evaluation | 主线状态卡包含大量解释字段，若直接进入核心 Schema，可能与“字段必须有消费者”原则冲突 | 状态卡作为可读投影；核心只保留决策、审计、安全、Evaluation 必需字段，其余放 Extensions/Materialized State | 用字段消费者清单决定核心/扩展/派生投影边界 |

### 20.1 目前可以视为“已解决”的表面矛盾

以下不是需要再次争论的冲突，而是本版做出的兼容解释：

- “独立综合判断层”不等于新增万能顶层 Agent，而是 Research 内部的可替换深模块；
- “标准化 Evidence 唯一输入”不等于系统只能有一张表，而是综合层不直读上游内部存储；
- “主线状态由 Research 维护、Monitoring 触发复评”与“主线文档的状态机”一致，前者是权责，后者是机制；
- “主线识别”与“投资建议”不是同义词；Research 输出 ThemeAssessment，Thesis 才形成具体对象的投资假设；
- “关注资源”与“资金仓位”分离；前者属于 Workflow/Research 调度，后者属于 Decision 并受 Approval/Execution 约束；
- “逻辑破坏快速处置”与“普通走弱滞回”可以并存，前者是紧急覆盖，后者是常规迁移。

## 21. 当前推荐的后续讨论顺序

为了不让尚未回测的参数反过来污染架构，建议依次讨论：

1. 先冻结术语、责任边界和 EvidenceRef / MarketAssessment / ThemeAssessment 的契约；
2. 再明确证据家族独立性、PIT 可见性、有效期和冲突状态；
3. 再用历史回放校准 L/M/S、排名、Top1/Top2、滞回和快速迁移；
4. 单独确认 Logic_Broken 的证伪、人工复核和恢复流程；
5. 再设计 attentionPriority 的调度与信息增量评价；
6. 最后决定 R2/R4 的部署边界、LLM 路由和 Schema 晋升。

## 22. 上一轮合并版的权威口径（历史基线）

> 本节保留上一轮“主线识别”合并时的口径，用于追溯；本版最新优先级见第 25 节。

在没有新的讨论结论之前，本文件采用以下优先级：

1. **系统级边界与不变量**：以本汇总文档第 0～18 节为主；
2. **主线识别专项机制**：以第 2A 节吸收后的结构为主，但所有数值参数保持待回测；
3. **领域间接口**：以第 19 节的责任矩阵为准；
4. **冲突事项**：以第 20 节记录的临时处理为准，不视为最终裁决；
5. **最终参数与部署形态**：必须经过 PIT 回放、Evaluation 和 Governance 晋升。

因此，当前可执行的最小闭环是：

~~~
Data & Evidence（PIT Evidence）
  → Research（R1/R3 产证据，R2/R4 产 MarketAssessment/ThemeAssessment）
  → ThesisVersion
  → PortfolioPlan
  → Approval
  → ApprovedExecutionIntent
  → Order/Fill Ledger
  → Monitoring/Evaluation
  → Reassessment / ChangeProposal
~~~

这保持了上传汇总文档的系统级主框架，同时把主线识别文档中的状态分离、双评分、证据接口、状态机、滞回、逻辑破坏、研究资源分配和回测要求纳入一个可演进的内部设计。



---

# 23. 本次吸收结果登记

| 来源结论 | 处理状态 | 落点 | 说明 |
|---|---|---|---|
| 总目标不能退化为短期盈亏 | 条件吸收 | 0.1 | 固化目标分层原则；GoalSpec v0 内容仍待用户确认 |
| 政策基准必须事前声明、风险匹配、版本化 | 直接吸收 | 0.1、7.10、12.5 | 不允许事后挑选指数 |
| 每个模块可评价，中央 Evaluation / Learning 统一归因 | 直接吸收 | 7.6 | 不新增万能 Feedback Agent |
| 证据、假设、探索、评价形成增强回路 | 直接吸收 | 7.7 | 仅增强知识和验证能力 |
| 数据、证伪、风险、审批、执行、复杂度、目标漂移形成调节回路 | 直接吸收 | 7.7 | 收益不能覆盖硬约束 |
| 小范围候选变化 + PIT/OOS/Shadow + Governance | 直接吸收 | 7.8 | VersionChallenger 为工作命名 |
| 不同层级使用不同进化速度 | 条件吸收 | 7.8 | 速度范围仅为候选，不能当 SLA |
| 事件/状态/结果/目标四种时间尺度 | 改写后吸收 | 7.9 | 不采用原文“双时钟”名称 |
| 自检不等于自调 | 直接吸收 | 7.9、12.5 | ModuleHealthStatus 与业务状态分离 |
| 研究、择时、仓位和执行需要固定对照 | 条件吸收 | 7.10 | 统计方法和最小样本仍未定 |
| 最小充分信息、时间防火墙、广泛读狭窄写 | 直接吸收 | 7.11 | 强化数据流与控制流分离 |
| Goodhart、目标侵蚀和个人偏差监控 | 直接吸收 | 9.2 | 监控只产生事件，不写 GoalSpec |
| 策略变更与目标变更分离 | 直接吸收 | 9.3 | 目标变化必须用户确认 |
| Governance 负责晋升与回滚 | 改写后吸收 | 9.4 | 收窄为 Interface，不重新实现 Evaluation 或业务逻辑 |
| GoalSpec、BenchmarkSpec、EvaluationPolicy 和 GoalIntegrity 事件 | 条件吸收 | 12.5、12.6 | 先固定语义，最终字段仍需消费者和治理证明 |
| 设计证据不等于生产能力 | 直接吸收 | 24、25 | 不声称已连接真实数据、模型或经纪商 |

# 24. 新增冲突、无法吸收与尚未明确事项

第 20 节的 C1～C14 继续有效。本节只登记本轮“目标、反馈、自适应和治理”带来的新增事项。

| 编号 | 类型 / 严重度 | 涉及 Module | 问题与矛盾 | 当前处理 | 后续决定 |
|---|---|---|---|---|---|
| G1 | 冲突 / 高 | GoalSpec、Decision、Evaluation | 现有系统定位是投研平台使命；新文档提出“最大化长期真实财富”的优化目标。使命、目标函数和评价指标不是同一层 | 仅把 GoalSpec v0 作为候选，不自动成为系统最终目标 | 用户确认投资目的、期限以及财富增长/保值/现金流等优先关系 |
| G2 | 尚未明确 / 高 | GoalSpec、Risk、Approval | 生存、流动性、回撤、杠杆、集中度等被定义为硬约束，但没有数值、优先级、恢复条件和紧急规则 | 固化“硬约束优先”结构，不填数字 | 明确风险预算、应急流动性、最大回撤、杠杆和集中度政策 |
| G3 | 冲突 / 中 | GoalSpec、Decision、Evaluation | “硬约束 + 分层报告”与可能使用单一效用/综合优化分数的 Decision 实现存在张力 | 禁止全局万能分数；局部任务可有受限评分 | 决定 Decision 使用词典序约束、约束优化还是多目标 Pareto 方案 |
| G4 | 尚未明确 / 中 | BenchmarkSpec、Evaluation | 现金、宽基、行业/风格和固定策略等只是候选基准，尚未选定组合、权重和适用条件 | 只吸收事前冻结和版本化原则 | 确认政策基准、再平衡、现金流、币种、费用和风险匹配规则 |
| G5 | 冲突 / 高 | Research R2/R4、Evaluation | 主线文档中的 MarketState 主要描述单主线/多主线/轮动/混沌/风险压制；新文档中的 MarketRegime 又描述上行/下行/震荡/波动/流动性 | 暂视为两个正交维度，不静默合并 | 决定正式名称，例如 MarketStructureState 与 MarketRiskRegime，并定义相互作用 |
| G6 | 冲突 / 中 | Research、Experiment、Learning | Challenger Pool 既指新主题探索池，又指 Champion/Challenger 候选版本，身份和生命周期不同 | 暂用 ThemeExplorationPool 与 VersionChallenger 区分 | 确认正式领域术语及历史数据迁移别名 |
| G7 | 无法原样吸收 / 低 | Monitoring、Evaluation | 新文档称“双时钟”，实际列出事件、状态、结果、目标四个时钟 | 吸收四层时间模型，不吸收“双时钟”名称 | 决定是否称 MultiClock / FourClock，避免实现误解 |
| G8 | 边界待定 / 中 | Decision、Portfolio、Risk | 新文档多处使用 Decision / Risk；现有汇总把决策与组合放在同一节，但未来 V3 可能将 Decision Policy 与 Portfolio/Risk 分开 | 本版不改变顶层 Module，仅保持 PortfolioPlan Interface | 结合真实实现决定 Risk 是 Decision 内部能力还是独立深 Module |
| G9 | 边界冲突 / 高 | GoalSpec、Governance、User | 若 Governance 同时定义目标、评价提案、批准版本并写 GoalSpec，会成为万能模块并破坏权力分离 | 用户决定价值；Evaluation 提供证据；Governance 只记录/晋升已确认版本 | 明确 GoalSpec 的唯一写入者、用户确认凭据和紧急收紧授权 |
| G10 | 边界待定 / 中 | Monitoring、Evaluation、Governance | GoalIntegrityMonitor 的实现位置和写权限未定，独立顶层化会增加耦合 | 暂作为 Monitoring / Evaluation 内部检测能力，只写事件 | 根据数据量、权限和运行周期决定是否形成独立投影，而非先拆模块 |
| G11 | 边界冲突 / 高 | SafetyPolicy、Decision、Approval | “紧急时自动收紧风险”可能意味着改 PortfolioPlan、拒绝执行、减仓或改目标，权限完全不同 | 只允许预批准包络内阻断/降级；不自动放宽或改目标 | 枚举可自动动作、责任 Module、Approval 复验、恢复条件和人工接管 |
| G12 | 契约冲突 / 中 | ModuleHealth、Approval、Research | OK/Degraded/NeedsReview/Blocked 容易与 ApprovalResult、Research 状态和执行状态混用 | 建立独立 ModuleHealthStatus，不复用业务枚举 | 确定聚合规则：哪些健康状态阻断哪些下游动作 |
| G13 | 尚未明确 / 中 | Monitoring、各业务 Module | 自检频率、TTL、SLA 和结果成熟时间都是候选范围，不能直接实施 | 不吸收具体周期为规范 | 按风险恶化速度、Evidence TTL、决策窗口、成熟时间和成本校准 |
| G14 | 尚未明确 / 中 | Evaluation、Research、Decision | 研究、择时、仓位和执行的反事实/消融归因缺少统计方法、最小样本和置信区间 | 吸收“必须有固定对照”的原则 | 选择因果归因方法、对照构造、序列相关处理和样本不足策略 |
| G15 | 无法吸收 / 高 | Runtime、Execution、Governance | 文档是设计基线，没有证明真实数据、模型、调度、权限、恢复或经纪商链路已经存在 | 明确标记为设计结论，不宣称生产能力 | 未来用代码、配置、测试、模拟和真实运行证据逐层验证 |
| G16 | 尚未明确 / 中 | Eventing、Monitoring、Learning | 反馈事件的投递、顺序、去重、重试、过期、死信、回放和故障降级尚无实现契约 | 在 12.6 固化语义字段，暂不假设消息总线 | 结合模块化单体决定本地事件日志、任务队列和重放策略 |
| G17 | 尚未明确 / 中 | Evaluation、GoalSpec、Storage | 税费后、通胀调整、现金流、币种和实际财富口径需要可靠数据与会计方法 | 保留为 GoalSpec/EvaluationPolicy 候选语义 | 确定时间加权/资金加权、税费、汇率、通胀源和修订处理 |
| G18 | 尚未明确 / 中 | User、GoalIntegrity、Audit | 使用人工覆盖、取现需求和实际行为检测“声明目标 vs 实际目标”涉及隐私、授权、误判和解释权 | 只吸收显式记录与可审计原则，不默认采集额外个人数据 | 决定采集范围、保留期、访问权限、人工纠错与删除政策 |
| G19 | 尚未明确 / 中 | GoalChangeProposal、ChangeProposal | 目标变更与策略变更在混合情形下可能难以分类，例如风险预算调整既影响政策又影响策略 | 分成两条提案路径，疑难情形默认更高治理等级 | 定义分类规则、联合提案和迁移中的在途版本处理 |
| G20 | 尚未明确 / 低 | Schema、Projection、UI | Goal、健康、反馈和状态卡字段若全部进入核心 Contract，会扩大 Interface 并产生浅模块 | 只固定小型语义契约，说明性字段进入 Extensions/投影 | 建立字段消费者清单和删除测试，决定核心/扩展边界 |

## 24.1 本轮明确不作为已定事实吸收的内容

以下内容只保留在待验证登记中：

- GoalSpec v0 的具体目标表达尚未获得用户作为个人价值选择的最终确认；
- 投资期限、最大回撤、恢复时间、流动性、杠杆、集中度和自动化权限没有确定数值；
- 政策基准的组成、权重、切换条件和再平衡方式没有确定；
- 各 Module 的日/周/月/季度自检周期只是候选起点；
- 任何阈值、SLA、证据数量、资源预算、模型层级和自动动作目录都没有晋升为生产规范；
- GoalIntegrityMonitor、Risk 和事件基础设施的最终部署位置没有确定；
- 没有证据证明真实数据、真实模型、真实经纪商、生产恢复和自动执行已经实现或验证。

## 24.2 与既有 C1～C14 的关联

- G5 与 C6/C10 相连：需要先统一市场结构、市场风险环境、ThemeState 和 M 的语义，才能做基准与归因；
- G6 与 C12 相连：主题探索与版本实验必须分开命名和建模；
- G11 与 C9 相连：Logic_Broken、风险收紧、Thesis 失效和 Approval 阻断需要明确优先级；
- G13/G14 与 C1/C5/C7/C8 相连：评分、证据、迁移、研究资源和评价窗口必须在同一 PIT 实验协议下校准；
- G20 与 C3/C4/C14 相连：所有新字段仍须通过 Interface 消费者、审计、安全和 Evaluation 用途证明。

# 25. 本版当前权威口径

在产生新的用户确认、回放结果或 Governance 决定之前，优先级为：

1. **系统级主框架**：原“已达成结论汇总”的 Data → Research → Thesis → Decision → Approval → Execution → Ledger → Monitoring/Learning 主链；
2. **主线识别专项机制**：第 2A 节的 Evidence 单一外部接缝、Market/Theme 分离、L/M/S、状态机、滞回、Logic_Broken 和 attentionPriority；
3. **目标与反馈专项机制**：第 0.1、7.6～7.11、9.2～9.4、12.5～12.6 节；
4. **跨模块权责**：第 19 节以及本版新增的“广泛读、狭窄写”和提案/评价/批准/状态写入分离；
5. **未决事项**：第 20 节 C1～C14 与第 24 节 G1～G20，均不得静默变为实现事实；
6. **数值和生产晋升**：只有在用户价值确认、PIT 回放、样本外、Shadow 和 Governance 后才生效。

合并后的控制关系为：

~~~text
用户确认 GoalSpec / 重大风险政策
  ↓
版本化 GoalSpec + BenchmarkSpec + EvaluationPolicy + SafetyPolicy
  ↓ 约束与评价口径
Data & Evidence → Research → Thesis → Decision / PortfolioPlan
                                      ↓
                         Approval → Execution → Ledger
                                      ↓
Monitoring → ReassessmentRequested → 原业务 Module 产生新版本
Ledger / Outcome → Evaluation → ChangeProposal → Replay/OOS/Shadow → Governance
实际行为 / 代理指标 → GoalIntegrityMonitor → GoalChangeProposal → 用户确认 + Governance
~~~

Feedback、Learning、GoalIntegrityMonitor 和 Governance 都不直接拥有 Research、Thesis、Portfolio、Approval、Execution 或 Ledger 的业务状态。它们通过小型、版本化的 Interface 观察、提出、验证和批准变化，从而保持模块可替换、可测试、可回放并避免职责泄漏。

