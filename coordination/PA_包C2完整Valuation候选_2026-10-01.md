:::writing{variant="document" id="60431" title="包C2：Full Valuation & Scenarios Physical Contract v0.1 CANDIDATE"}
# 包C2：Full Valuation & Scenarios Physical Contract v0.1 — CANDIDATE

## 0. 边界

本轮承接：

```text id="c2-0-1"
ResearchDossierSnapshotRef
↓
ThesisVersionRef
+ ValuationNeedRecommendationVersionRef
↓
包C2：Valuation & Scenarios
```

本轮只设计：

- 权威 ValuationRequirement / Branch；
- ValuationInputSnapshot；
- 方法、参数、假设及来源；
- Scenario / Sensitivity；
- 可选 ValuationResult；
- 六种 Decision Consumer Resolution；
- Retry / Reevaluation / PIT / Usage / Recovery。

不填写：

- 实际增长率；
- 折现率；
- PE/PB倍数；
- 安全边际；
- 目标价阈值；
- 仓位；
- 风险预算。

不进入 PortfolioPlan / Approval / Execution。

---

# 1. 唯一 Result Owner

完整系统候选唯一 Owner：

> **Valuation & Scenarios Domain**

它唯一拥有：

```text id="c2-1-1"
ValuationRequirementVersionRef
ValuationBranchVersionRef
ValuationInputSnapshotRef
ValuationParameterSetVersionRef
ValuationScenarioSetVersionRef
optional ValuationResultVersionRef
```

保持此前 LP10 的责任调整：

```text id="c2-1-2"
Thesis
→ 只产生 ValuationNeedRecommendation

Valuation & Scenarios
→ 决定权威 Requirement / Branch

Decision
→ 只消费权威 Branch/Resolution
```

因此即使物理字段曾经在早期 PA-4 候选中放进 Thesis，也不再据此推导 Owner 属于 Thesis。

---

# 2. Recommendation ≠ Requirement

输入：

```text id="c2-2-1"
ThesisVersionRef
ValuationNeedRecommendationVersionRef
```

其中 Recommendation 只回答：

> Thesis 为什么认为值得/不值得/暂不能判断是否需要估值。

Valuation Domain 必须自己形成：

```text id="c2-2-2"
ValuationRequirementVersionRef
```

而不能：

```text id="c2-2-3"
copy thesis recommendation
→ declare authoritative
```

Requirement 必须绑定：

```text id="c2-2-4"
ThesisVersionRef
recommendation ref
ValuationPolicy/Contract version
relevant exact inputs
AsOfContext
```

---

# 3. Requirement 的权威语义

Requirement 至少需要表达三种概念状态：

```text id="c2-3-1"
REQUIRED
NOT_REQUIRED
UNKNOWN
```

最终枚举名称仍待 Owner 共签。

重要的是：

```text id="c2-3-2"
UNKNOWN
≠
NOT_REQUIRED
```

无法判断是否需要估值时，不得为了流程顺畅写成“不需要”。

---

# 4. ValuationBranchVersion

在 Requirement 后形成：

```text id="c2-4-1"
ValuationBranchVersionRef
```

它回答：

> **此次估值流程依据哪个权威 Requirement，进入了哪条合法分支。**

Branch 至少绑定：

```text id="c2-4-2"
ValuationRequirementVersionRef
ThesisVersionRef
ValuationPolicyRef
AsOfContext
created/commit boundary
supersedes ref if applicable
```

如果：

```text id="c2-4-3"
Requirement = NOT_REQUIRED
```

Branch 可以合法终止，而不产生：

```text id="c2-4-4"
ValuationResultVersion
```

所以：

> **没有 Result 不等于失败。**

---

# 5. ValuationInputSnapshot

只有需要实际进入估值计算/业务评价时创建：

```text id="c2-5-1"
ValuationInputSnapshotRef
```

Owner：

> Valuation & Scenarios。

它记录本次估值**实际使用**的 exact refs，而不是某 Data/Research 域所有可用内容。

候选成员：

```text id="c2-5-2"
ThesisVersionRef
ResearchDossierSnapshotRef
exact Financial refs
exact Market refs
exact Expectations refs
exact Industry/Company refs
approved Macro/Regime refs if method requires
ValuationNeedRecommendationRef
Requirement/Branch refs
Parameter source refs
Scope/Profile/Contract
PITAssessmentRefs
UsageEvaluationRefs
```

不能自由查询：

```text id="c2-5-3"
latest price
latest consensus
latest financials
```

所有成员必须在 Snapshot commit 前确定。

---

# 6. D&E事实、估值参数和情景假设必须分开

完整估值最容易污染 Authority 的地方，就是把三类信息混在一起。

## 6.1 Source / Research Fact

例如：

```text id="c2-6-1"
reported earnings
share count
market price
industry data
```

Owner 仍是原 D&E / Research Domain。

Valuation 只引用。

## 6.2 Derived Valuation Parameter

例如某方法根据多个已知输入计算出的参数。

由：

```text id="c2-6-2"
ValuationParameterSetVersionRef
```

保存，并绑定 derivation method/version。

## 6.3 Scenario Assumption

例如：

> 某情景假设收入增速为某值。

它不是 source fact。

必须明确标记为：

```text id="c2-6-3"
scenario assumption
```

并记录：

```text id="c2-6-4"
parameter identity
value/unit if present
origin type
source refs if sourced
derivation method if derived
human/system actor if assumption
scenario ref
```

不得将 Scenario Assumption 写回 D&E。

---

# 7. ParameterSet Version

候选：

```text id="c2-7-1"
ValuationParameterSetVersionRef
```

应该是 immutable。

参数来源至少在语义上区分：

```text id="c2-7-2"
SOURCE_OBSERVED
RESEARCH_DERIVED
METHOD_DERIVED
SCENARIO_ASSUMPTION
HUMAN_PROVIDED_ASSUMPTION
```

最终 enum 仍 Candidate。

如果缺少关键参数：

> 不允许自动补行业平均值、模型常识值或默认值，除非明确 Method/Policy 授权并有 provenance。

---

# 8. Method Contract

每一次实际估值必须绑定：

```text id="c2-8-1"
ValuationMethodVersionRef
```

不能只写：

```text id="c2-8-2"
method = DCF
```

因为同一方法可能因：

- 输入口径；
- 异常项处理；
- 参数算法；
- 可比对象选择；
- 情景规则；

不同而产生完全不同结果。

MethodVersion 至少能够解析：

```text id="c2-8-3"
method identity
method version
required input contract
parameter contract
applicability rules
output contract
validation rules
```

---

# 9. Method Applicability

Valuation Domain 必须在计算前判断：

> 当前方法对当前对象/输入是否适用。

例如方法需要某项输入而当前 Scope 不允许获得：

```text id="c2-9-1"
method cannot be legitimately executed
```

正确结果可能是：

> BUSINESS_NOT_ESTIMABLE

而不是偷偷扩大数据 Scope。

技术代码报错则属于：

> FAILED。

两者继续严格区分。

---

# 10. ScenarioSet

完整系统建议引入：

```text id="c2-10-1"
ValuationScenarioSetVersionRef
```

包含：

```text id="c2-10-2"
ScenarioVersionRef(s)
```

每个 Scenario 保存：

```text id="c2-10-3"
scenario identity
assumption refs
parameter overrides
method refs
exact input snapshot
scope
version
```

不强制固定：

```text id="c2-10-4"
Bull / Base / Bear
```

三情景。

不同公司/方法可以有不同 Scenario Contract。

---

# 11. Scenario 不自动带概率

如果存在：

```text id="c2-11-1"
Scenario A
Scenario B
Scenario C
```

不能自动推断：

```text id="c2-11-2"
33% / 33% / 33%
```

同样：

```text id="c2-11-3"
Base
```

也不自动等于“最可能”。

概率权重只有在未来明确的：

```text id="c2-11-4"
ScenarioWeightVersionRef
```

或等价 Contract 被批准时才存在。

当前不冻结概率体系。

---

# 12. Sensitivity

估值结果应支持：

```text id="c2-12-1"
SensitivityAnalysisVersionRef
```

但它必须绑定：

```text id="c2-12-2"
ValuationResult/Method
base ParameterSet
varied parameter refs
variation contract
output artifact
```

Sensitivity 只是：

> 参数变化如何影响估值结果。

它不自动成为：

> 概率预测。

---

# 13. ValuationResultVersion

只有形成合法业务估值结果时才创建：

```text id="c2-13-1"
ValuationResultVersionRef
```

它至少绑定：

```text id="c2-13-2"
ValuationBranchVersionRef
ValuationInputSnapshotRef
ValuationMethodVersionRef(s)
ValuationParameterSetVersionRef
ScenarioSetVersionRef if used
output contract
actual result artifact
release/config/model provenance
```

继续保持 append-only。

---

# 14. 数值结果物理原则

完整系统需要支持数值输出，但本轮不规定具体值。

所有货币/比例/价格/倍数：

> 使用明确单位、口径和 Decimal/NUMERIC 语义，不使用 float 作为 Authority。

Result Contract 可以根据方法表达：

```text id="c2-14-1"
single estimate
range
scenario estimates
enterprise value
equity value
per-share estimate
multiple-derived estimate
```

但最终 Schema 由 Method Output Contract 决定。

不建立一个万能：

```text id="c2-14-2"
fair_value
```

字段强迫所有估值方法使用同一结构。

---

# 15. Valuation Estimate ≠ Trade Target

即使估值输出某个：

```text id="c2-15-1"
per-share estimate
```

它也只是：

> Valuation Result。

不是：

```text id="c2-15-2"
buy price
limit price
target order price
stop price
```

这些属于 Decision / Portfolio / Execution 后续语义。

Valuation 没有 Action 写权。

---

# 16. BUSINESS_NOT_ESTIMABLE

这是合法业务结果，不是技术失败。

成立条件必须来自：

```text id="c2-16-1"
method applicability check
authorized input completeness
business validation
```

例如：

- 必需输入在当前 Scope 下不可获得；
- 合理方法均不适用；
- 参数不确定性使当前 Contract 禁止形成数值。

可以形成一个：

```text id="c2-16-2"
ValuationResultVersion
outcome = BUSINESS_NOT_ESTIMABLE
```

但：

> 不得填一个“很不确定的数字”冒充正常估值。

---

# 17. Technical FAILED

例如：

```text id="c2-17-1"
model timeout
code exception
DB failure
provider unavailable
```

正确记录：

```text id="c2-17-2"
Attempt = FAILED
ValuationResultVersion = none
```

技术失败不能形成：

```text id="c2-17-3"
BUSINESS_NOT_ESTIMABLE
```

也不能改变 Requirement 为：

```text id="c2-17-4"
NOT_REQUIRED
```

---

# 18. NOT_RUN

`NOT_RUN` 表示：

> Requirement / Branch 已经要求或允许进入估值，但估值执行尚未发生，或者被显式前置条件阻断。

必须有真实：

```text id="c2-18-1"
BranchRef
Workflow/Request state
```

支持。

不能因为“数据库里没有 Result”就自动推断 NOT_RUN。

---

# 19. UNKNOWN_REQUIREMENT

当 Valuation Domain 本身无法合法判断是否需要估值：

```text id="c2-19-1"
ValuationRequirement = UNKNOWN
```

Decision Consumer 看到的是：

```text id="c2-19-2"
UNKNOWN_REQUIREMENT
```

而不是：

```text id="c2-19-3"
NOT_REQUIRED
```

当前不允许工程层自行解决这一业务未知。

---

# 20. 六种 Decision Consumer Resolution

正式建议将六种情况作为**派生 Consumer Resolution Contract**，而不是把技术状态全部塞进一个 Valuation Result 表。

## 20.1 `NOT_REQUIRED`

来源：

```text id="c2-20-1"
authoritative Requirement = NOT_REQUIRED
+ valid Branch
```

无需 ValuationResult。

## 20.2 `FORMED`

来源：

```text id="c2-20-2"
Requirement = REQUIRED
+ valid Branch
+ committed numerical/business ValuationResult
```

## 20.3 `BUSINESS_NOT_ESTIMABLE`

来源：

```text id="c2-20-3"
Requirement = REQUIRED
+ valid Branch
+ committed business Result declaring not estimable
```

## 20.4 `FAILED`

来源：

```text id="c2-20-4"
Requirement = REQUIRED
+ valid Branch
+ actual Attempt failure evidence
+ no committed ValuationResult
```

## 20.5 `NOT_RUN`

来源：

```text id="c2-20-5"
Requirement/Branch requires valuation
+ no execution/commit yet
+ actual workflow evidence
```

## 20.6 `UNKNOWN_REQUIREMENT`

来源：

```text id="c2-20-6"
authoritative Requirement = UNKNOWN
```

---

# 21. Consumer Resolution 不新增第二 Authority

不要创建一个不断 UPDATE 的：

```text id="c2-21-1"
valuation_resolution_status
```

作为另一份真相。

优先由：

```text id="c2-21-2"
RequirementVersion
+
BranchVersion
+
Workflow/Attempt
+
optional ResultVersion
```

确定性派生。

可建立 C 类 projection 方便查询。

---

# 22. Decision continuation matrix

Decision 对六个 Resolution 怎么处理：

> **本轮不替 Decision Owner 决定。**

必须由版本化 Policy 明确，例如概念：

```text id="c2-22-1"
Resolution
→ ALLOW / DEFER / BLOCK / REQUEST_REEVALUATION
```

具体矩阵待 C3 / Owner 共签。

在尚无签认规则时：

> 不允许 silent continuation。

特别是：

```text id="c2-22-2"
FAILED
NOT_RUN
UNKNOWN_REQUIREMENT
```

不能悄悄等价于 `NOT_REQUIRED`。

---

# 23. Quality / ResultStatus

继续分轴：

### Workflow/Attempt

技术执行。

### Valuation Requirement / Branch

权威业务分支。

### Valuation ResultStatus

仅针对真实 Commit 的 Result。

候选：

```text id="c2-23-1"
success
partial
degraded
invalid
```

### Valuation BusinessOutcome

例如：

```text id="c2-23-2"
VALUATION_FORMED
BUSINESS_NOT_ESTIMABLE
```

最终词典仍待签。

---

# 24. Partial / Degraded Result

不能因为部分 Scenario 成功就自动算完整估值。

Method Output Contract 必须定义：

```text id="c2-24-1"
required scenario/method outputs
optional outputs
minimum valid completeness
```

如果不足：

- 可以是合法 `partial`，前提 Consumer Policy允许；
- 或 `BUSINESS_NOT_ESTIMABLE`；
- 或 invalid。

不能由工程代码随意选择。

---

# 25. PIT

ValuationInputSnapshot 必须有精确：

```text id="c2-25-1"
AsOfContext
```

所有数据、Research Result、参数来源必须满足该 AsOf。

后到行情/财务：

> 不能回填旧 Valuation V1。

如果以历史 as-of 重新运行：

```text id="c2-25-2"
new replay/revaluation run
```

保留实际重建时间/模式。

不能冒充当时系统真的计算过。

---

# 26. Parameter revision

若上游参数来源 V2 出现：

```text id="c2-26-1"
Parameter source V1
→ later corrected source V2
```

旧 ValuationResult 仍绑定 V1。

如果需要重新估值：

```text id="c2-26-2"
new Valuation Request
→ ParameterSet V2
→ Result V2
```

不得 UPDATE V1。

---

# 27. Method change

同一 Thesis 下：

```text id="c2-27-1"
Method M1
→ Result V1
```

后来主动使用新 Method：

```text id="c2-27-2"
Method M2
→ Result V2
```

属于新的业务评价。

而：

```text id="c2-27-3"
M1 provider timeout → retry M1
```

只是技术 Retry，不制造 V2。

---

# 28. Scenario reevaluation

Scenario assumption 实质变化：

```text id="c2-28-1"
ScenarioSet V1
→ ScenarioSet V2
```

若重新计算并正式提交：

```text id="c2-28-2"
ValuationResult V2
```

旧 Scenario/Result 全保留。

新版本不默认更优。

---

# 29. Thesis 更新

Thesis V2 出现：

> 不修改旧 Valuation V1。

Main/Workflow 根据 Policy 决定是否创建：

```text id="c2-29-1"
new Valuation Request
```

并绑定新 ThesisVersion。

如果 `NO_MATERIAL_CHANGE`：

> 可不产生新估值版本。

具体 continuation 由 Workflow/Valuation Policy签认。

---

# 30. ModelRun

若模型用于：

- 方法选择辅助；
- 参数推导；
- Scenario生成；
- narrative解释；

所有调用经过 Model Gateway。

保存：

```text id="c2-30-1"
PromptVersion
requested/actual model/provider
actual ModelRun
actual output artifact
fallback
usage/cost
```

模型不能自行：

- 引入未授权市场数据；
- 猜缺失参数；
- 把已有知识当 Source Fact。

---

# 31. Human-provided assumptions

未来允许人工输入假设时：

> 人工是 assumption actor，不自动成为 Source Authority。

必须保存：

```text id="c2-31-1"
actor ref
actual submission evidence
assumption value/unit
scenario/method scope
time
authorization if required
```

人工假设不能偷偷改写历史 ParameterSet。

新的假设 → 新 ParameterSet/ScenarioSet。

---

# 32. Usage / Access

Valuation 可能需要价格、财报、研报/预期等来源。

每个实际用途仍受：

```text id="c2-32-1"
persist
derive
external model send
human display
export
backup
restore
```

独立 Usage Gate。

外部 Provider/模型尚未选择。

Usage UNKNOWN 时：

> 暂停该依赖路线，不自动寻找未授权替代来源。

---

# 33. Protection / Recovery

A 类候选：

```text id="c2-33-1"
RequirementVersion
BranchVersion
ValuationInputSnapshot
MethodVersion
ParameterSetVersion
ScenarioSetVersion
ResultVersion
SensitivityVersion if used
actual model outputs needed for explanation
all exact upstream refs
Policy/Contract/Profile/AsOf
```

B：

```text id="c2-33-2"
in-flight attempts
pending validation
unknown commit
partially built artifact
```

C：

```text id="c2-33-3"
latest valuation view
current fair-value display
scenario dashboard
consumer resolution projection
```

恢复一个 Result：

> 必须恢复其 Method/Parameters/Scenario/Input closure。

重新运行模型不能冒充旧 Valuation Result。

---

# 34. Unknown Commit

对于 Requirement、Branch、ParameterSet、ScenarioSet、Result 等 Authority：

```text id="c2-34-1"
commit succeeded
response lost
```

先：

```text id="c2-34-2"
lookup by Request / Idempotency / intended Effect
```

存在则 reconcile。

不能重写第二份业务版本。

---

# 35. Valuation → Decision 精确 handoff

建议输出：

```text id="c2-35-1"
ThesisVersionRef
ValuationRequirementVersionRef
ValuationBranchVersionRef
ValuationConsumerResolution
optional ValuationResultVersionRef
ValuationInputSnapshotRef if created
Method/Scenario summary refs
AsOfContext
Scope/Contract/Policy refs
```

Decision 不需要复制所有数值 Authority。

它通过 Ref 解析。

---

# 36. Decision 禁止从 NULL 猜状态

禁止：

```text id="c2-36-1"
valuation_result_ref == NULL
→ assume NOT_REQUIRED
```

必须解析：

```text id="c2-36-2"
Requirement
Branch
Workflow
optional Result
```

才能形成六种 Resolution。

这是 C2→C3 的硬 Contract。

---

# 37. 反例验收

未来至少验证：

1. Thesis Recommendation 不会自动成为 Requirement；
2. `UNKNOWN` 不会变 `NOT_REQUIRED`；
3. `FAILED` 不会生成 business Result；
4. `BUSINESS_NOT_ESTIMABLE` 必须有已提交业务评价依据；
5. `NOT_RUN` 必须有实际 Branch/Workflow evidence；
6. 缺参数不自动填默认值；
7. Scenario Assumption 不写回 D&E；
8. Bull/Base/Bear 不自动产生概率；
9. sensitivity 不变成概率预测；
10. technical Retry 不制造 Result V2；
11. Method变更产生新业务评价版本；
12. 后到参数不改旧结果；
13. NULL Result不能被Decision直接解释；
14. Valuation estimate无法被 Execution消费为订单价格；
15. Recovery 可恢复完整 Method/Input/Parameter/Scenario closure；
16. external-model Usage UNKNOWN 时受影响路线停止。

全部：

> NOT YET VERIFIED。

---

# 38. 包C2完成判据

| 项目 | 当前候选 |
|---|---|
| Valuation唯一 Owner | 已定义 |
| Thesis recommendation边界 | 已定义 |
| 权威 Requirement | 已定义 |
| Branch Authority | 已定义 |
| Exact InputSnapshot | 已定义 |
| Method Version | 已定义 |
| Parameter provenance | 已定义 |
| ScenarioSet | 已定义 |
| Sensitivity | 已定义 |
| Optional Result | 已定义 |
| Business not estimable | 已定义 |
| Failed / Not run | 已分离 |
| 六种 Consumer Resolution | 已定义 |
| Retry/Reevaluation | 已定义 |
| Usage/Recovery | 已定义 |
| Decision handoff | 已定义 |

因此：

> **包C2 Full Valuation & Scenarios Physical Contract v0.1 = CANDIDATE / READY FOR LOCAL REVIEW**

不表示 Owner 已签或实现已验证。

---

# 39. 需要互审的主要边

需 PW01/PW04/PW05/PW07/PW08 及对应 Owner 核对：

- ValuationRequirement唯一 Owner；
- Recommendation→Requirement边界；
- 六种 Resolution 语义；
- Decision continuation matrix；
- Parameter source/assumption分类；
- Scenario identity/版本；
- `partial/degraded`消费；
- Replay/as-of；
- actual Model output/展示保护；
- Usage与外部数据/模型路线。

---

# 40. 下一步

下一步进入：

# 包C3 — Full Decision Physical Contract

重点设计：

```text id="c2-40-1"
ResearchDossier
+ ThesisVersion
+ Market/Theme/Expectations context
+ authoritative Valuation Branch/Result
+ Decision Policy
↓
DecisionInputSnapshot
↓
Decision Result / Candidate Pool
↓
non-executable Decision Proposal
↓
future Portfolio handoff boundary
```

并完成：

- 多研究结果综合；
- candidate pool；
- expiry / withdrawal；
- reevaluation；
- `NO_ACTION`；
- ResultStatus / BusinessOutcome；
- stale input；
- Portfolio Construction 的输入 Contract。

仍然不会创建 PortfolioPlan，也不会裁决 F01。
:::

下一步可以直接继续 **包C3：Full Decision Physical Contract**。
