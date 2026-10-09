:::writing{variant="document" id="41763" title="包C3：Full Decision Physical Contract v0.1 CANDIDATE"}
# 包C3：Full Decision Physical Contract v0.1 — CANDIDATE

## 0. 边界

本轮承接：

```text
包B Research Domains
↓
ResearchDossierSnapshotRef
↓
包C1 ThesisVersionRef
↓
包C2 authoritative ValuationRequirement / Branch / optional Result
↓
包C3 Full Decision
```

本轮只设计：

- Decision 输入闭包；
- 多域综合；
- Decision Authority；
- Candidate Pool；
- `NO_ACTION`；
- expiry / withdrawal / stale；
- reevaluation；
- Decision Proposal；
- future Portfolio Construction handoff。

明确不设计：

```text
PortfolioPlan
Approval
Intent
Order
Fill
Ledger
Position
```

原 M0 未通过，M0-A 未批准，F01 仍未裁决。

---

# 1. Decision 的唯一职责

Decision 回答：

> **在当前精确 Research / Thesis / Valuation / Market Context 下，系统当前形成什么投资层面的业务判断与候选行动建议。**

它不是：

- Research；
- Thesis；
- Valuation；
- Portfolio Construction；
- Approval；
- Execution。

因此：

```text
Research / Thesis / Valuation
        ↓
Decision
        ↓
Proposal / Candidate recommendation
```

但：

```text
Decision ≠ PortfolioPlan
Decision ≠ executable Action
```

---

# 2. Unique Result Owner

候选唯一 Owner：

> **Decision Domain**

它拥有：

```text
DecisionInputSnapshotRef
DecisionResultVersionRef
DecisionCandidateSetVersionRef
DecisionProposalVersionRef
DecisionBusinessOutcome
DecisionRationaleArtifactRef
```

但不拥有：

```text
ThesisVersion
ValuationRequirement
PortfolioPlan
Approval
ExecutionIntent
```

---

# 3. DecisionInputSnapshot

完整 Decision 必须消费：

```text
DecisionInputSnapshotRef
```

而不是动态查询：

```text
latest thesis
latest valuation
latest theme
latest portfolio
```

候选成员：

```text
ResearchDossierSnapshotRef
ThesisVersionRef
MarketRegimeAssessmentVersionRef
ThemeAssessmentVersionRef(s)
Expectation/PriceBehaviorVersionRef(s)
authoritative ValuationRequirementVersionRef
ValuationBranchVersionRef
ValuationConsumerResolution
optional ValuationResultVersionRef
relevant exact D&E refs if Decision policy explicitly requires
DecisionPolicyVersionRef
AsOfContext
Scope/Profile/Contract
UsageEvaluationRefs
```

如果未来 Decision 需要 Portfolio Context：

> 只能通过显式 `PortfolioSnapshotRef` 输入，不能自由查询 mutable current portfolio。

这一点留给包D handoff。

---

# 4. Decision 不能重新研究

Decision 可以比较已有：

- Research；
- Thesis；
- Theme；
- Expectations；
- Valuation；

但不能：

```text
临时查新闻
补抓行情
重新跑行业研究
```

如果发现输入不足：

```text
Decision
→ Reevaluation / Evidence Request
→ Main
```

而不是自己扩大 Scope。

---

# 5. 多域冲突不能被静默平均

例如：

```text
Company Research = positive
Theme = weakening
Valuation = not estimable
Expectations = already priced in
```

Decision 不应通过一个简单平均分：

```text
(+1 + -1 + 0 + -1)/4
```

自动得出结论。

必须使用版本化：

```text
DecisionPolicyVersionRef
```

明确：

- 哪些输入是 required；
- 哪些可以缺失；
- 冲突如何处理；
- 哪些情况需要 defer；
- 哪些情况允许 no_action；
- 哪些情况必须 request reevaluation。

具体权重/阈值不在本轮填写。

---

# 6. Decision Candidate Set

完整 Decision 建议引入：

```text
DecisionCandidateSetVersionRef
```

它保存：

> 本次 Decision 实际进入比较范围的证券/对象候选集合。

候选成员至少绑定：

```text
SecurityRef
related IssuerRef
supporting ThesisVersionRef
relevant Theme/Research refs
candidate inclusion reason
candidate status
```

它是 Decision 内部 Authority。

不是 Portfolio target set。

---

# 7. Candidate Pool 来源

Candidate 可以来自：

- Theme/Mainline；
- Opportunity；
- Company Research；
- existing monitored holdings；
- reevaluation request；
- Governance-approved universe。

但：

```text
Opportunity attention
≠ Decision candidate automatically
```

Candidate 进入 Decision Pool 必须有明确 inclusion rule。

---

# 8. Candidate identity 与版本

稳定候选身份：

```text
DecisionCandidateRef
```

本次状态：

```text
DecisionCandidateVersionRef
```

不得只依赖：

```text
ticker = "002594.SZ"
```

因为：

- Security identity；
- issuer mapping；
- historical identifier；

已经由 D&E 管理。

---

# 9. Candidate 生命周期

至少需要支持语义：

```text
ACTIVE
EXPIRED
WITHDRAWN
SUPERSEDED
INVALIDATED
```

最终 enum 待 Owner 签认。

关键区别：

### EXPIRED

因时间/输入有效期结束。

### WITHDRAWN

系统或人工合法流程明确撤回候选。

### INVALIDATED

关键 Thesis / eligibility 条件已被证伪。

### SUPERSEDED

被新的 Candidate Version 替代。

都不能物理删除历史。

---

# 10. Expiry 不是 TTL 默认值

Decision Candidate / Proposal 可以支持：

```text
valid_until
```

或基于 Policy 的有效性判断。

但：

> 本轮不设默认 TTL。

如果有效期规则未知：

```text
expiry policy = unresolved
```

不能推导：

```text
永久有效
```

也不能擅自设 1 天/7 天。

---

# 11. Stale Input

Decision 必须检测：

> 输入在生成 Proposal 前是否已经 stale。

候选 stale 原因：

```text
new Thesis supersedes old
Valuation Branch changed
PortfolioSnapshot base changed
Theme invalidated
required Evidence withdrawn
policy version invalidates input
```

stale 不等于技术失败。

正确处理：

```text
Decision Request
→ OBSOLETE / STALE INPUT diagnostic
→ no new Proposal Authority
```

或者按签认 Policy 发起 reevaluation。

---

# 12. Expected Business Base

继承 PA-0：

```text
Expected Business Base
≠ row_version
```

Decision 需要记录：

> 自己基于哪一组业务版本生成。

例如未来：

```text
Expected ThesisVersionRef
Expected ValuationBranchRef
Expected PortfolioSnapshotRef
```

如果提交前 Base 已变化：

> 应拒绝或标 obsolete，而不是覆盖新状态。

---

# 13. DecisionResultVersion

候选：

```text
DecisionResultVersionRef
```

只在 Decision Domain 成功形成业务结果后 Commit。

至少绑定：

```text
DecisionInputSnapshotRef
DecisionCandidateSetVersionRef
DecisionPolicyVersionRef
ResultStatus
BusinessOutcome
RationaleArtifactRef
AsOfContext
release/config/model provenance
```

技术失败：

> 不产生 DecisionResultVersion。

---

# 14. ResultStatus 与 BusinessOutcome 分离

继续沿用五责任原则。

## Workflow/Attempt

描述技术运行。

## Decision ResultStatus

只描述已提交 Decision Result 的质量/完整性。

候选：

```text
success
partial
degraded
invalid
```

最终词典待签。

## Decision BusinessOutcome

回答：

> 当前投资业务判断是什么。

例如候选：

```text
ACTION_PROPOSAL
NO_ACTION
INSUFFICIENT_BASIS
REEVALUATION_REQUIRED
```

最终枚举待 Owner 签认。

---

# 15. `NO_ACTION` 的严格语义

只有在：

```text
DecisionResultVersion
```

已经合法 Commit，并明确形成业务判断：

> 当前不提出投资行动。

才能有：

```text
BusinessOutcome = NO_ACTION
```

不能由以下情况反推：

```text
Workflow failed
Valuation failed
Valuation not run
Proposal missing
Research missing
timeout
no code path executed
```

因此：

```text
NO_ACTION ≠ absence of action object
```

---

# 16. ACTION_PROPOSAL 仍然非执行

即使 Decision 形成：

```text
ACTION_PROPOSAL
```

输出也只能进入：

```text
DecisionProposalVersionRef
```

而不是：

```text
PortfolioPlanVersionRef
```

保持：

```text
DecisionProposalVersion
≠ PortfolioPlan
```

---

# 17. DecisionProposalVersion

完整 Decision Proposal 可以表达：

- direction candidate；
- rationale；
- timing considerations；
- valuation context；
- invalidation conditions；
- uncertainty；
- advisory candidate parameters。

但当前投资/风险/仓位/价格等数值未确认，因此：

> 不冻结这些字段，更不能赋执行能力。

Proposal 仍属于 A 类历史 Authority。

---

# 18. ProposalOutcome

Proposal 需要结构化结果，而不是从 Markdown 解析。

候选：

```text
ProposalOutcome
```

可与：

```text
DecisionBusinessOutcome
```

存在映射，但不要求完全同一 enum。

例如：

```text
DecisionOutcome = ACTION_PROPOSAL
→ ProposalVersion exists
```

```text
DecisionOutcome = NO_ACTION
→ 可以存在一份说明性的 Proposal/Decision artifact
```

具体是否所有 `NO_ACTION` 都形成 ProposalVersion，由 Decision Contract 签认。

但无论如何：

> 技术失败不能生成伪 Proposal。

---

# 19. Valuation 六分支消费

Decision 必须消费包C2派生的：

```text
ValuationConsumerResolution
```

候选 continuation 只定义结构，不设最终策略：

| Resolution | Decision必须显式处理 |
|---|---|
| NOT_REQUIRED | 可以按 Policy继续 |
| FORMED | 使用 exact ValuationResult |
| BUSINESS_NOT_ESTIMABLE | Policy决定继续/降级/请求重评 |
| FAILED | 不得伪装NOT_REQUIRED |
| NOT_RUN | 不得伪装已完成 |
| UNKNOWN_REQUIREMENT | 不得自行猜测 requirement |

最终 ALLOW/BLOCK/DEFER/REEVALUATE 矩阵留 Owner 签认。

---

# 20. Thesis / Theme / Regime 冲突处理

Decision Policy 必须允许显式表达：

```text
supporting inputs
conflicting inputs
blocking inputs
informational inputs
```

而不是：

> 全部“投票”。

例如：

```text
Theme strong
but Thesis invalidated
```

不得只因 Theme 强就忽略 Thesis invalidation。

具体 precedence 由策略/治理后续签认。

---

# 21. 多策略 Decision

完整系统允许：

```text
StrategyRef
StrategyVersionRef
```

多个策略消费相同 DecisionInputSnapshot。

例如：

- 估值优先；
- 趋势确认；
- 复合策略；
- 外部学习策略。

但它们不直接各自产生可执行 PortfolioPlan。

建议结构：

```text
DecisionInputSnapshot
↓
StrategyEvaluationVersion(s)
↓
Decision Aggregation / Policy
↓
DecisionResultVersion
```

避免：

```text
每个策略各自产生自己的执行计划
```

---

# 22. StrategyEvaluation

候选：

```text
StrategyEvaluationVersionRef
```

必须绑定：

```text
StrategyVersionRef
DecisionInputSnapshotRef
actual inputs used
result artifact
model/method provenance
```

它只是 Decision 内部证据。

最终 Decision Authority 仍归 Decision Domain。

---

# 23. 外部学习策略的定位

例如未来从某投资者/样本库学到的策略：

> 可以作为独立 `StrategyVersionRef`。

它与：

- 系统基础策略；
- 技术策略；
- 估值策略；

并列。

其优先级不能因为来源“历史看起来准”就自动最高。

需要 Learning / Outcome 后续评估。

---

# 24. Decision Aggregation

多个 Strategy Evaluation 冲突时，需要：

```text
DecisionAggregationPolicyVersionRef
```

它明确：

- required evaluations；
- conflict handling；
- veto conditions；
- missing evaluation handling；
- degradation rules。

不使用未版本化 Prompt 临时决定优先级。

LLM 可以参与解释/综合，但不能成为无 Contract 的唯一规则源。

---

# 25. Candidate selection ≠ Portfolio construction

Decision 可以输出：

> 哪些候选值得进入 Portfolio Construction。

例如：

```text
PortfolioCandidateHandoffRef
```

但不能输出最终：

```text
target weight
portfolio risk allocation
cash allocation
sector cap application
```

这些属于包D。

---

# 26. Future Portfolio Handoff Contract

建议包C3输出：

```text
PortfolioCandidateHandoffVersionRef
```

至少能够解析：

```text
DecisionResultVersionRef
DecisionProposalVersionRef
CandidateSetVersionRef
selected candidate refs
ThesisVersionRefs
ValuationBranch/Result refs
DecisionPolicyVersionRef
AsOfContext
validity/expiry context
invalidation refs
```

它是：

> Portfolio Construction 的精确输入包。

不是 PortfolioPlan。

---

# 27. F01 边界

包C3 到这里停止。

未来包D 必须先解决：

> **谁是 PortfolioPlan 唯一 Owner。**

当前不允许 Decision 通过：

```text
PortfolioCandidateHandoff
```

偷偷拥有 PortfolioPlan。

因此：

```text
Decision owns handoff
Portfolio Construction owns future Plan
```

只是推荐边界候选。

F01 仍由上层正式裁决。

---

# 28. PortfolioSnapshot 未来输入

包D 预计还需要：

```text
PortfolioSnapshotRef
```

Decision 可以知道某些持仓 context，但：

> Portfolio State Authority 仍属于 Portfolio。

如果 Decision 使用 Portfolio context：

必须精确绑定 SnapshotVersion。

不能读 mutable current position。

---

# 29. Reevaluation

Decision Reevaluation 可由：

- Thesis Challenge；
- Valuation branch变化；
- Theme变化；
- Market regime变化；
- Portfolio state变化；
- Monitoring；
- Human request；

触发。

统一：

```text
trigger
→ Main
→ new qualified DecisionInputSnapshot
→ new Decision Request
```

不是：

```text
UPDATE DecisionResult V1
```

---

# 30. NO_MATERIAL_CHANGE

Decision Reevaluation 后可能得到：

```text
NO_MATERIAL_CHANGE
```

这应该是：

> Reevaluation Outcome。

不必强制生成新的 Proposal Version。

如果 Business Result 实质不变，可记录 reevaluation fact。

具体是否产生新的 DecisionResultVersion，由 Contract 签认。

避免版本爆炸。

---

# 31. Withdrawal

系统需要支持：

```text
DecisionProposalWithdrawalRef
```

或等价不可变事件。

Withdrawal 表示：

> 旧 Proposal 不再允许继续成为未来 Portfolio Construction 的有效输入。

但：

```text
withdrawal ≠ delete
```

历史 Proposal 和理由仍保留。

---

# 32. Expired vs Withdrawn vs Invalidated

严格区分：

```text
EXPIRED
= 时间/validity window自然失效

WITHDRAWN
= 显式流程撤回

INVALIDATED
= 关键业务基础已被推翻

OBSOLETE
= 新版本/新Base使旧Request不再适用
```

最终命名可变，但语义必须分开。

---

# 33. Human Review

首阶段已经存在：

```text
DecisionProposalVersion
→ HumanDisposition
→ STOP
```

完整系统中仍然：

> Human Review ≠ Approval。

如果 full Decision 的 Proposal 也经过 Human Review：

它只能：

- comment；
- defer；
- request reevaluation；
- recorded disposition；

不能：

```text
HumanDisposition → execution authorization
```

正式 Approval 仍是包E。

---

# 34. ModelRun / LLM

Decision 若使用模型：

```text
Decision Request
→ Strategy/Decision ModelRun(s)
→ Validator
→ Authority Commit
```

必须保存：

```text
PromptVersion
StrategyVersion
DecisionPolicyVersion
requested/actual model
actual output
fallback
usage/cost
```

模型不能自行：

- 增加 candidate；
- 查询额外数据；
- 修改 Portfolio；
- 绕过 Valuation Branch；
- 生成 Execution Authority。

---

# 35. Usage / Access

Decision 通常使用 Derived Research，不代表可以任意展开 Raw source。

如 Decision 模型或人类界面需要 Raw：

> 仍执行对应 Usage Gate。

Decision Proposal 的保存/显示/导出也属于新的 Usage action。

UNKNOWN：

> 暂停受影响路线，不自动 ALLOW。

---

# 36. Protection / Recovery

A 类候选：

```text
DecisionInputSnapshot
CandidateSetVersion
StrategyEvaluationVersion(s)
DecisionResultVersion
DecisionProposalVersion
Rationale artifact
Valuation/Thesis exact refs
Decision/Aggregation Policy versions
actual ModelRun/output
Withdrawal/Invalidation events
PortfolioCandidateHandoff
```

B：

```text
in-flight Decision attempts
pending validation
unknown commit
pending reevaluation
```

C：

```text
current candidate list
latest recommendation view
ranking dashboard
```

恢复 current candidate projection：

> 不证明恢复了某次历史 Decision InputSnapshot。

---

# 37. Unknown Commit

对于 Result / Proposal / Handoff：

```text
commit succeeded
response lost
```

必须：

```text
same Request/Idempotency
→ lookup effect
→ reconcile
```

不创建 V2。

---

# 38. Concurrency

Decision 可能基于：

```text
Thesis T1
Valuation V1
PortfolioSnapshot P1
```

运行期间出现：

```text
T2 / V2 / P2
```

提交前必须执行 Expected Business Base validation。

如果旧 Base 已失效：

> 当前 Request 变 obsolete/stale。

不能把结果提交成“基于最新状态”。

---

# 39. Mode 隔离

Decision 可能运行于：

```text
research
replay
paper
live context
```

但 Decision 本身仍只产生 Decision Authority。

ExecutionMode 不应改变：

> Decision Result 的业务语义。

不同 Mode 的 Context 必须保存在 RuntimeContext。

Replay 不得触发 live Portfolio/Execution effect。

---

# 40. 反例验收

未来至少验证：

1. technical failure 不产生 `NO_ACTION`；
2. missing Result 不被解释成 `NO_ACTION`；
3. Valuation FAILED 不被解释成 NOT_REQUIRED；
4. latest Thesis变化不修改旧 Decision；
5. stale Base 阻断旧 Decision commit；
6. retry 不制造 Proposal V2；
7. candidate expiry 不删除历史；
8. withdrawal 不删除 Proposal；
9. Theme attention 无法直接进入 Portfolio；
10. StrategyEvaluation 无法自行产生 PortfolioPlan；
11. DecisionProposal 无法被 Approval/Execution直接消费；
12. Human Review 无法扩权；
13. Model无法自由检索额外 Evidence；
14. Replay 无真实交易副作用；
15. Handoff可精确重建所有上游 refs；
16. Recovery 恢复 actual rationale/model output；
17. C类ranking删除后可重建；
18. Usage UNKNOWN 时对应显示/模型路线停止。

全部：

> NOT YET VERIFIED。

---

# 41. 包C3完成判据

| 项目 | 当前状态 |
|---|---|
| Unique Decision Owner | 已定义候选 |
| Exact InputSnapshot | 已定义 |
| Multi-domain synthesis | 已定义结构 |
| Candidate Set | 已定义 |
| Candidate lifecycle | 已定义 |
| ResultStatus / BusinessOutcome | 已分离 |
| NO_ACTION | 已定义严格语义 |
| Strategy evaluations | 已定义候选 |
| Aggregation Policy | 已定义候选 |
| Stale / expected base | 已定义 |
| Reevaluation | 已定义 |
| Withdrawal / invalidation | 已定义 |
| Non-executable Proposal | 保持 |
| Portfolio handoff boundary | 已定义 |
| F01边界 | 未裁决 |
| Protection / Recovery | 已定义 |

因此：

> **包C3 Full Decision Physical Contract v0.1 = CANDIDATE / READY FOR LOCAL REVIEW**

---

# 42. 包C整体当前状态

```text
C1 Full Thesis         CANDIDATE
C2 Valuation/Scenarios CANDIDATE
C3 Full Decision       CANDIDATE
```

包C已经在设计层形成：

```text
ResearchDossier
→ Thesis
→ authoritative Valuation Branch
→ Full Decision
→ PortfolioCandidateHandoff
```

但：

> **还没有 PortfolioPlan。**

---

# 43. 下一步不是直接开始包D

按此前路线，包D是：

> M4 Portfolio Construction & Risk。

但它有明确硬依赖：

> **F01：PortfolioPlan 唯一 Owner。**

因此下一步建议先做一个很短的：

# C Cross-domain Review + F01 Decision Preparation

只做两件事：

1. 检查 C1/C2/C3 的 Owner、Ref、PIT、状态和 handoff 是否存在内部冲突；
2. 把 F01 的可选 Owner 方案、代价和与现有 Logical Contract 的关系整理成一个**供用户/Owner裁决的最小决策包**。

只有 F01 裁决后，再正式进入：

```text
包D — Portfolio Construction & Risk Physical Design
```

---

# 44. 真正需要人类决定的事项

当前只有一个真正阻断下一阶段的问题：

> **F01：PortfolioPlan 的唯一 Owner 到底归谁。**

其他如 Candidate TTL、策略权重、仓位、风险预算、PAPER 参数都可以继续保持 Open，不需要现在填写。
:::

下一步应先做 **C Cross-domain Review + F01 最小裁决准备**，而不是直接跨过 F01 进入 Portfolio Construction。
