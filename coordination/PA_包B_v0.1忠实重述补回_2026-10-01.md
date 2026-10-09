:::writing{variant="document" id="73105" title="包B v0.1：Opportunity Sensing + Research Domains Physical Design CANDIDATE｜完整源报告忠实重述"}
# 包B v0.1：Opportunity Sensing + Research Domains Physical Design — CANDIDATE
## 完整源报告忠实重述

### 0. 来源声明

这是此前本会话包B v0.1的完整语义重述。

- 原标题：`包B v0.1：Opportunity Sensing + Research Domains Physical Design CANDIDATE`
- 原 messageId：**unknown**
- 类型：忠实重述，不是新冻结版本。
- 输入边界：包A v0.2 Candidate。

覆盖：

```text
Opportunity Sensing
Market Regime
Industry Research
Full Company Research
Expectations & Price Behavior
Theme/Mainline Lifecycle
```

---

# 1. 公共 Domain Contract

统一模式：

```text
Contract/Profile/Scope
+ qualified exact upstream refs
→ Domain-owned InputSnapshotRef
→ Request / Attempts
→ immutable DomainResultVersionRef
→ Evidence/Claim/Model lineage
```

五责任轴：

1. Workflow / Attempt；
2. committed ResultStatus；
3. Domain BusinessOutcome；
4. 域特定 lifecycle/branch；
5. HumanDisposition（若适用，独立）。

无 Authority commit：

> 无领域 ResultStatus / BusinessOutcome。

Retry：

```text
same Request
→ multiple Attempts
→ one intended Effect
```

Material reevaluation 才可能形成 V2。

---

# 2. Opportunity Sensing

**Unique Result Owner：Opportunity Sensing**

输入：

```text
OpportunityInputSnapshotRef
+ Scope/Profile/Contract
```

输出：

```text
OpportunityClueVersionRef
ClueEvidenceUsage
ExplorationQueueEntryRef
```

边界：

```text
Clue ≠ Evidence
Clue ≠ Theme
Clue ≠ Thesis
Clue ≠ Trade Action
```

生命周期候选：

```text
new
under_exploration
merged
closed
reactivated
```

不同来源描述同一线索允许 merge/link，但保留来源历史。

`attentionPriority`：

> 只表示研究资源优先级，不是投资优先级。

---

# 3. Market Regime

**Unique Result Owner：Market Regime Domain**

输入：

```text
MarketRegimeInputSnapshotRef
```

来源可包括：

```text
MacroDomainSnapshot members
MarketDomainSnapshot members
approved cross-asset refs
```

输出：

```text
MarketRegimeAssessmentVersionRef
RegimeDimensionAssessmentRef(s)
RegimeEvidenceUsage
```

负责：

- growth/inflation environment；
- rates；
- liquidity；
- credit；
- risk appetite；
- cross-asset stress。

严格正交：

```text
Market Regime ≠ Theme/Mainline ≠ Industry Research
```

Regime 变化不能直接 UPDATE Theme。

---

# 4. Industry Research

**Unique Result Owner：Industry Research**

输入：

```text
IndustryResearchInputSnapshotRef
```

输出：

```text
IndustryResearchVersionRef
IndustryClaimSetRef
IndustryEvidenceUsage
IndustryCounterEvidenceRefs
```

必须区分：

```text
source fact
industry interpretation
hypothesis
support
counterevidence
unknown/gap
```

覆盖：

-产业链；
-供需；
-瓶颈；
-传导；
-持续性；
-竞争格局。

公司暴露于某产业节点也必须版本化、有 Evidence，不靠永久概念股标签。

Industry persistence：

> 不等于 Theme lifecycle。

---

# 5. Full Company Research

**Unique Result Owner：Company Research**

PA-3 Limited Company Research：

> 是 Full Company Research 的受限 Profile，而不是平行系统。

输入：

```text
CompanyResearchInputSnapshotRef
```

输出：

```text
CompanyResearchVersionRef
CompanyClaimSetRef
CompanyEvidenceUsage
CompanyGapRef
```

完整职责：

- multi-report；
- industry dependency；
- business quality；
- competitive exposure；
- financial/earnings transmission；
- company-specific counterevidence。

公司公告解释：

```text
SOURCE_STATEMENT
```

不能自动成为：

```text
INDEPENDENTLY_VERIFIED_ROOT_CAUSE
```

必须保留独立支持/反证/未知。

---

# 6. Expectations & Price Behavior

**Unique Result Owner候选：Expectations & Price Behavior Domain**

输入：

```text
ExpectationsInputSnapshotRef
```

输出：

```text
ExpectationAssessmentVersionRef
PriceBehaviorAssessmentVersionRef
ExpectationEvidenceUsage
```

严格：

```text
MarketObservation = D&E Fact
PriceBehaviorAssessment = Research Interpretation
```

技术确认绑定：

```text
exact MarketObservation refs
feature/method version
AsOfContext
```

“市场已经Price-in”等判断必须有具体来源或方法，不允许模型感觉成为 Authority。

---

# 7. Theme / Mainline Lifecycle

**Unique Result Owner：Theme/Mainline Domain**

输入：

```text
ThemeInputSnapshotRef
```

输出：

```text
ThemeVersionRef
ThemeAssessmentVersionRef
ThemeLifecycleEventRef
ThemeEvidenceFamilyRef
ThemeExposureRef
```

生命周期需支持类似：

```text
emerging
active
weakening
logic_broken
inactive
reactivated
```

最终词典/阈值/滞回未签。

`Logic_Broken` 要有业务证据，不以一天价格回撤自动触发。

Evidence Family：

> 同一底层事实的多转载不会被计成N份独立支持。

可输出：

```text
ResearchAttentionRequestRef
```

但无 Portfolio/Action 写权。

---

# 8. Claim公共语义

研究域至少应能表达：

```text
FACT_REFERENCE
SOURCE_STATEMENT
INTERPRETATION
HYPOTHESIS
SUPPORT
COUNTEREVIDENCE
UNKNOWN/GAP
```

不要求共用一张 generic Claim 表。

可以是 typed subobject refs / immutable structured artifacts。

必须可解析：

```text
stable identity
exact version/content
owner
scope
Evidence linkage
```

---

# 9. Producer → Consumer

| Producer | Output | Consumer |
|---|---|---|
| D&E | DomainSnapshot + exact Data refs | 六Research域 |
| Opportunity | ClueVersion | Industry/Company/Theme/Workflow |
| Regime | RegimeAssessment | Industry/Theme/Thesis/Monitoring |
| Industry | IndustryResearchVersion | Company/Theme/Thesis |
| Company | CompanyResearchVersion | Theme/Thesis |
| Expectations | Expectation/PriceBehavior | Company/Theme/Thesis/后续Decision |
| Theme | ThemeAssessment | Thesis/Decision/Monitoring |
| Workflow/Application | ResearchDossierSnapshot候选 | Thesis |

每个 Consumer 自己拥有 InputSnapshot。

---

# 10. 双 Snapshot延续

绝不合并：

```text
D&E DomainSnapshot
```

与：

```text
OpportunityInputSnapshot
RegimeInputSnapshot
IndustryInputSnapshot
CompanyInputSnapshot
ExpectationsInputSnapshot
ThemeInputSnapshot
```

后者才证明实际消费成员。

---

# 11. 状态续行

候选：

| 上游情况 | 默认语义 |
|---|---|
| success | 可按Scope/Policy消费 |
| partial | 仅Consumer明确接受才继续 |
| degraded | 显式降级Policy才继续 |
| no_data | 合法业务无数据 |
| invalid | 停止消费 |
| 无 Authority commit | 无业务结果 |
| technical failed | Attempt诊断，不制造领域negative result |
| review-needed | 若以后正式定义，不改历史质量 |

最终词典和逐边 continuation matrix 尚待 Owner/Consumer签认。

---

# 12. Reevaluation / Closure

新 qualified input / Scope / Rule / explicit reevaluation：

```text
→ new Business Request
→ possible new ResultVersion
```

technical retry：

> 同 Request，不制造 V2。

Close：

> 不删除历史。

Reactivation：

> 新 Version/Event。

---

# 13. Model

任何研究模型调用：

```text
Domain Request
→ Model Gateway
→ ModelRun
→ validation
→ Authority Commit
```

保存：

```text
PromptVersion
requested/actual model/provider
actual ModelRun
actual output artifact
fallback
usage/cost
```

模型已有知识不能作为无 EvidenceRef 的新外部事实。

---

# 14. Usage / Protection / Recovery

正式被下游消费的：

```text
InputSnapshot
ResultVersion
Claim/Evidence lineage
Scope/Profile/Contract
actual explanatory ModelRun/output
```

属于 A 类候选。

B：

- in-flight；
- unknown commit；
- pending validation。

C：

- latest/current/top/ranking/dashboard。

Recovery Result：

> 不证明恢复某 Consumer 当时的实际 InputSnapshot selection。

实际 Raw/Derived/Display/ExternalModel 继续各自 Usage Gate。

---

# 15. ResearchDossierSnapshot 候选

向 C1 提供：

```text
ResearchDossierSnapshotRef
```

候选成员：

```text
MarketRegimeAssessmentVersionRef
IndustryResearchVersionRef(s)
CompanyResearchVersionRef(s)
Expectation/PriceBehaviorVersionRef(s)
ThemeAssessmentVersionRef(s)
optional authorized ClueRefs
supporting D&E refs
Scope/AsOf/Contract
```

早期候选：

> Workflow/Application只负责 exact-ref bundle assembly，不拥有 Research business result。

其是否属于共享非权威 assembly、领域 qualification snapshot 或 Consumer实际输入，在 C1 局部审阅中继续精化，不能把旧候选当签认。

---

# 16. 包B → Thesis边界

Thesis：

- 不自由查询 Research DB；
- 不修改上游 Research Result；
- 必须绑定 exact Dossier/InputBundle；
-发现问题只能 request reevaluation。

---

# 17. 反例验收

未来至少需要：

- Clue不变Evidence；
- Regime不自动修改Theme；
-同一底层事实不重复加权；
- source statement不自动成为根因；
- price fact与interpretation分开；
- AttentionPriority无交易权；
- late data不回填旧Research；
- technical failure不制造negative result；
- retry不产生V2；
- unsupported model fact拒绝；
- InputSnapshot exact members可重建；
- Replay无Action effect。

全部：

> NOT YET VERIFIED。

---

# 18. 包B状态

六域已有候选：

- Unique Result Owner；
- exact InputSnapshot；
- ResultVersion；
- lineage；
- reevaluation/closure；
- model provenance；
- protection/recovery；
- no Action authority。

**状态：CANDIDATE / NOT IMPLEMENTED。**

## END — 包B v0.1 来源补回
:::

