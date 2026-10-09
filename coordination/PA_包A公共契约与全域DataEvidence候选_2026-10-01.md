:::writing{variant="document" id="67214" title="包A：Shared Contract Completion + Full Data & Evidence Physical Design v0.1 CANDIDATE"}
# 包A：Shared Contract Completion + Full Data & Evidence Physical Design v0.1 — CANDIDATE

## 0. 先修正上一报告 §5 的限定

上一报告“一个真实 Vertical Slice 完成”的准确含义应替换为：

> **一个真实 Vertical Slice 的设计材料已经交付，并完成了本会话范围内的结构一致性审查；它尚未取得具名 Owner/Consumer 签认、最终物理冻结、数据库实现、运行测试或端到端运行闭环证明。**

因此不得由旧措辞推出：

```text
BYD slice 已运行
首阶段已最终冻结
M0 已满足
Implementation 已验证
```

总调度保存的旧原文作为历史保留；本条作为解释性更正。

---

# A1. 基础来源核验与公共 Data 边界

## 1. 可核的既有 PA 来源

以下只列本会话实际形成、当前可作为包A输入的设计资料；不编造 messageId。

| 设计来源 | 本会话可证章节 | 包A可复用内容 | 当前性质 |
|---|---|---|---|
| **PA-0 Physical Foundation** | PA-0.1～0.11 | 模块化单体候选、Ref/PIT、事务/幂等、PostgreSQL/CAS候选、Workflow、环境/配置、Release、测试要求、Recovery、Observability、安全 | Foundation Core 已在本会话局部冻结；**不是实施事实** |
| **PA-1 Shared Physical Primitives** | PA-1.1～1.5 | UUID/Typed Ref、AsOfContext、RuntimeContext、EventEnvelope、ObjectRef、schema ownership、Outbox/ConsumerReceipt、Workflow/Request/Attempt、Release/Config/Object/Recovery/ModelRun/Usage | Shared Contract Core 已设计；版本标签未另行记录，记 **unknown** |
| **PA-2 Data & Evidence** | PA-2.1；PA-2.2A/B/C；PA-2.3；M1 Freeze Review | Evidence ingest、Issuer/Security、Source/SourceItem/EvidenceVersion、PIT、Source Verification/Usage候选、FinancialReport/Metric/Statement | 首阶段 D&E 切片 Core；**不能代表完整 Data 域** |
| **First-stage Amendments** | Amendment A / B | 两期原值+来源同比；Raw/Derived各自System可用边界、Snapshot membership分离 | 已纳入 Baseline Candidate |
| **首阶段规则与映射补充 v0.1** | LP02/LP06/LP08/LP13相关 | PIT低精度比较候选、Usage UNKNOWN语义、Retry/Effect、Submission/Intake | CANDIDATE，Owner尚未签 |

其中 PostgreSQL、CAS、本地文件系统、Python 模块化单体等均仍是**物理设计候选/已选架构方向**，不是“机器上已经部署”的事实。

---

## 2. 包A公共 Contract 最小集合

### 2.1 身份与版本

所有 Data Authority 必须区分：

```text
Stable Logical Identity
≠
Exact Authority Version
```

例如：

```text
SecurityRef
≠
MarketObservationVersionRef
```

```text
SourceItemRef
≠
EvidenceVersionRef
```

Consumer 历史输入只能绑定 exact version/ref；`current/latest` 只允许作为可重建查询投影。

---

### 2.2 Raw 与 Derived Authority Commit

统一顺序：

```text
实际取得/接收
→ durable raw artifact
→ integrity validation
→ Raw Authority Commit
→ normalization/derivation
→ Derived validation
→ Derived Authority Commit
```

规则：

- 无正式 Commit，不产生领域 ResultStatus；
- technical failure 留在 Request/Attempt；
- Derived 失败不否定已合法提交的 Raw；
- Later validation 不得回填旧 System PIT。

---

### 2.3 PIT 与时间证据

D&E 唯一拥有：

```text
Source/PIT evidence
PITAssessmentRef
```

区分：

```text
Market availability
Trusted actual action
Trusted receipt
Raw commit
Derived commit/validation
Consumer Snapshot commit
```

`EvidenceVersion.ingested_at` 仅证明 Raw Evidence System availability。

低精度时间：

- 秒/分钟/日期均按**已证明精度区间**比较；
- timezone 未知不猜；
- 日期不补午夜作为真实发生时间；
- 区间跨 cutoff → UNKNOWN；
- UNKNOWN 不进入要求确定 PIT 的 strict Snapshot；
- 后续取得/验证不能回填旧 PIT。

Historical as-of 重建的新 Snapshot：

> 保留“此次重建实际发生的时间和模式”，不能伪称当时系统已经实际构建过这个 Snapshot。

---

### 2.4 Data-domain Snapshot 与 Consumer Snapshot

正式区分：

#### D&E-owned Domain Snapshot

回答：

> 在某一 AsOfContext 下，某 Data 域有哪些 exact Authority refs 已经满足该 Data 域的 PIT、完整性、质量与基础用途资格？

Owner：

> **Data & Evidence**

#### Consumer-owned Snapshot

回答：

> 某 Consumer 在自身 Scope、Contract、Usage 条件下，实际选中了哪些合格 exact refs？

例如：

```text
ResearchInputSnapshotRef
Owner = Company Research
```

其他 Consumer 同理拥有自己的 Snapshot。

因此：

```text
D&E DomainSnapshot
≠
ResearchInputSnapshot
≠
DecisionInputSnapshot
```

`Context` 只能组合/引用这些 Authority，不允许成为万能隐藏写入者或第二 Authority Owner。

---

### 2.5 Request / Attempt / Effect

统一采用：

```text
Business Request
→ 1..N Attempt
→ at most intended Authority Effect
```

同 Request 技术重试：

- 未成功 Commit 时，首次成功仍可形成该业务 Effect；
- 已 Commit 后只能 reconcile 既有 Effect；
- 不因 Retry 创建新业务版本；
- Provider fallback 属 Attempt/ModelRun provenance。

---

### 2.6 Source Usage / Capability

每个操作独立评价：

```text
保存 Raw
保存 Derived
派生
外送模型
人工显示
导出
备份
恢复
```

Evaluation Context 至少能表达：

```text
主体
用途
内容类别
地域
接收方
路线/Provider
适用 PolicyVersion
```

语义：

```text
UNKNOWN ≠ 法律 DENY
```

但某必需操作若当前许可 UNKNOWN：

> **暂停该受影响路线，不宣称获准。**

不自动推断本地、云端、外部模型、备份或人工显示已被许可。

---

### 2.7 Protection / Recovery

统一使用：

- **A**：历史解释必需 Authority；
- **B**：在途/待核/未知提交；
- **C**：可重建 Projection/Index；
- **Secret/Restricted**：单独特殊处理。

A 类闭包必须能够包含实际：

```text
原字节
manifest/hash
Authority versions
Policy/Contract/Profile
actual model output（若模型参与抽取）
ModelRun
实际 Review/人工记录（若相关）
```

如果新下载一份相同文件：

> 不能冒充旧历史原件。

若 Policy 明示不得保留：

> 备份恢复也不能把它重新引入。

---

# A2. Full Data & Evidence Physical Candidate

## 3. Source / Subject / Cross-source Identity

### Authority

D&E 负责维护：

```text
Issuer / Security identity
Source identity/version
SourceItem identity
SourceArtifactVersionRef
SourceRecordVersionRef
CrossSourceMatchVersionRef
Identifier mapping/version
```

其中：

- ticker/provider symbol 不是内部 identity；
- 历史 identifier 不从当前 mapping 倒推；
- Resolution fail closed；
- LLM 不得自行猜 Entity mapping。

### 同公告多刊载件

同一个发行人、同一公告号/期间/内容，经多个官方刊载位置出现：

> 可以形成多个 Publication/Source occurrence，但**不能机械计为多份独立证据**。

`CrossSourceMatchVersionRef` 应能够表达：

```text
same_underlying_disclosure
independent_source_copy
conflicting_copy
unresolved
```

具体 enum 仍 Candidate。

---

# 4. 行情 Data Domain

## 4.1 Authority

候选：

```text
MarketSourceRecordVersionRef
MarketObservationVersionRef
MarketDataQualityAssessmentRef
MarketDomainSnapshotRef
```

Observation 至少可覆盖：

- 日线 OHLCV；
- 交易状态；
- corporate-action adjusted/原始口径的明确版本；
- 后续分钟级扩展接口。

Tick 仍不要求 V1 实现。

## 4.2 输入/输出/Owner

**输入：**

```text
SourceRecord/Artifact
SecurityRef
Venue/SessionRef
SourceContract/ProfileRef
PITAssessmentRef
```

**唯一输出 Owner：**

> Data & Evidence / Market Data 子域。

**Consumers：**

Opportunity、Market Regime、Expectations & Price Behavior、Monitoring、Valuation 等只能消费 exact refs/Snapshot，不修改行情 Authority。

## 4.3 修订/晚到

Provider 后补或修正：

```text
V1 → V2
```

append/supersede，不覆盖 V1。

Late arrival 改变新的 current projection，但不能让历史 System as-of 看见尚未 ingested 的 V2。

---

# 5. Structured Financial & Company Disclosure Domain

## 5.1 Authority

复用并扩展：

```text
FinancialReportMetadata
FinancialMetricObservation
SourceReportedComparisonObservation
AssuranceAttribute
DisclosureAttributeVersion
FinancialStatement/SourceStatement
FinancialDomainSnapshotRef
```

当前 BYD 四指标只是 Profile，不是 Schema 上限。

完整域未来可支持：

- 多报告期；
- 财报修订；
- 公司公告中的结构化属性；
- 来源披露比较指标；
- 原始/标准单位分离。

## 5.2 边界

这里保存：

> 来源正式披露了什么。

不保存：

> 这意味着公司竞争壁垒、主线逻辑或未来盈利一定怎样。

后者属于 Research。

---

# 6. Macro Data Domain

## 6.1 Authority

候选：

```text
MacroSeriesRef
MacroReleaseVersionRef
MacroObservationVersionRef
MacroRevisionVersionRef
MacroDomainSnapshotRef
```

需支持：

```text
release date/time
observation period
vintage/revision
source identity
unit/seasonal adjustment
PIT
```

宏观数据常有后续修订，因此：

> 当前公布值和后来修订值必须保留不同 Vintage。

历史 as-of 只能看当时已经进入系统的 Vintage。

## 6.2 Consumer

Market Regime、Industry Research、Thesis、Monitoring 等消费 exact ref。

Macro Data 本身不判断：

```text
risk_on
risk_off
主线
买入
```

这些属于下游分析。

---

# 7. Text / Announcement / Document Domain

## 7.1 Authority

候选：

```text
TextSourceItemRef
DocumentArtifactVersionRef
DocumentEvidenceVersionRef
TextExtractionVersionRef
SourceStatementRef
TextDomainSnapshotRef
```

覆盖：

- 公告；
- 报告；
- 官方政策文本；
- 经批准的新闻/研报等后续来源类型。

Raw 文本和模型/规则抽取必须分开。

如果模型参与：

```text
actual ModelRun
PromptVersion
ModelRoutingVersion
actual output artifact
```

进入 provenance。

## 7.2 来源事实与研究解释

D&E 可以保存：

> “文档第X页明确说了 Y。”

不能把：

> “所以行业将进入主升周期”

写回 SourceStatement。

---

# 8. Quality / Validation Contract

不建立一个万能“质量分数”作为唯一真相。

候选 validation dimensions：

```text
content integrity
identity resolution
temporal validity
schema/contract validity
unit/period validity
source consistency
cross-source match
required-field completeness
```

Validation Result 必须绑定：

```text
exact AuthorityVersionRef
validator/version
Contract/ProfileRef
actual validation time
```

下游 Consumer 自己决定：

> 其 Scope 是否允许消费某种 Quality 状态。

D&E 不替 Research 决定研究价值。

---

# 9. Domain Snapshot 输出

D&E 至少需要候选：

```text
MarketDomainSnapshotRef
FinancialDomainSnapshotRef
MacroDomainSnapshotRef
TextDomainSnapshotRef
```

每个 Snapshot：

- immutable；
- exact members；
- exact AsOfContext；
- build time；
- Profile/Contract；
- PIT/Validation basis；
- hash。

但它们只表示：

> D&E 域内资格集合。

Consumer 仍必须创建自己的 exact input Snapshot。

---

# 10. Adapter Contract

每个 Adapter 只负责：

```text
协议/API/文件格式
→ canonical ingestion candidate
```

不拥有 Authority。

Adapter 必须显式记录：

```text
adapter version
source/API/schema version
requested provider/version
actual provider/version
fallback if any
response/content identity
cost if applicable
```

以下变化不能 silent fallback：

- API schema incompatible；
- source identifier semantics changed；
- Terms/Usage policy changed；
- unit/time semantics changed；
- response无法验证。

候选处理：

```text
compatible → continue
known degradation under signed policy → explicit degraded path
unknown/incompatible → stop affected route
```

Provider 尚未选择，保持 `unknown`。

---

# 11. 典型失败/反例验收定义

以下是**包A临时候选验收语义**，不是新增 PW05 正式 ID。

| 情况 | 正确物理结果 | 禁止结果 |
|---|---|---|
| 正常完整数据 | Commit exact AuthorityVersion + lineage | 只存 current 值 |
| 部分数据 | 若 Contract允许，提交显式 PARTIAL/缺失状态 | 把缺失当0 |
| 降级来源 | 仅在已签 Policy允许时显式降级，并留 actual source | silent fallback |
| 合法无数据 | 可形成来源/查询“无数据”事实或 Consumer no-data结果，取决于 Contract | 伪造 observation |
| 无正式 Commit | 只留 Attempt/diagnostic | 伪造 ResultStatus/Authority |
| 技术失败 | Attempt FAILED；依赖阻断/重试 | 写业务 `NO_DATA` |
| Unknown commit | reconcile business effect | 盲目重写 |
| 晚到数据 | 新版本从实际 System availability 起可见 | 回填旧 as-of |
| 来源修订 | append/supersede | overwrite history |
| 来源撤销 | 记录 withdrawal/retraction事实；保留与否依Usage Policy | 擅自删除或继续当有效 |
| Artifact损坏 | 标损坏/隔离→按获准RecoverySet恢复 | 新下载冒充旧原件 |
| Cross-source同公告 | 标 same-underlying-item | 按多份独立证据加权 |
| timezone未知 | PIT UNKNOWN | 猜时区 |
| Usage未知 | 暂停受影响必需操作 | 自动ALLOW或法律DENY |

---

# 12. PA → Logical 反向依据

包A的 Physical Authority 必须能够反向回答：

```text
这个事实来自哪里？
哪个版本？
何时市场可得？
何时系统实际取得/提交？
当时哪个Source/Contract/Profile？
是否修订/晚到？
如何验证？
是否属于同一底层公告？
哪个Consumer实际选入？
当时允许何种用途？
```

如果某 Physical 字段/对象不能服务以上 Logical Contract 或恢复/审计要求，又没有明确工程必要性：

> 不应因为“以后可能有用”就自动升级为 Core Authority。

---

# 13. 与首阶段既有 ID 的关系

以下既有首阶段映射继续生效，不新增 PW05 正式编号：

```text
M1-A01～M1-A05
M1-U01
M1-U02
M1-O02
M1-S01
M1-R01
M1-R02
M0-P01
```

包A只是把它们的通用 Data 能力扩展到：

- 行情；
- 全财务/公司披露；
- 宏观；
- 文本；
- 跨来源身份/核验。

固定 BYD 试点本身**不扩大**。

---

# 14. 包A完成清单

本轮已经形成候选设计的部分：

- 公共 Data Authority/Version/Ref 责任；
- Raw/Derived Commit；
- PIT/Event precision；
- Domain Snapshot vs Consumer Snapshot；
- Market/Financial/Macro/Text 四类域；
- Source/Subject/Cross-source identity；
- late/revision/withdrawal；
- validation/quality；
- Usage/Capability；
- Adapter compatibility；
- A/B/C/Secret recovery；
- failure/unknown/corruption acceptance semantics。

这表示：

> **包A已经有一份可进入局部互审的 Physical Design Candidate。**

不表示 Owner 已签或已实现。

---

# 15. 包A仍开放

仍需 PW01/PW04/PW05/PW07/PW08 互审的边：

1. D&E各 Data-domain Snapshot 与各 Consumer Snapshot 的 Producer/Consumer 共签；
2. Macro/Text/Market Authority 的 Logical naming 与现有 Semantic/Logical Contract 是否完全对应；
3. Validation/Quality 哪些状态可由各 Consumer消费；
4. CrossSourceMatch 的“同底层事项/独立证据”规则；
5. actual action vs receipt 在不同 Adapter 下能取得哪种可信 Evidence；
6. UsageGate 的真实 Policy；
7. Adapter degraded/fallback 哪些情况允许；
8. Recovery/删除与 SourceUsage 的联合规则。

实际 Provider、费用、模型路线、主体、地域、接收方目前均保持 unknown。

---

# 16. 供包B消费的精确 Contract 提案

包B的 Opportunity / Regime / Industry / Company / Expectations / Theme **不得直接自由读取 Raw Storage**。

建议统一消费：

```text
D&E DomainSnapshotRef(s)
+
exact member refs
+
PITAssessmentRef(s)
+
Validation/Quality refs
+
SourceUsage/Capability evaluation refs
+
Consumer-owned InputSnapshotRef
```

各 Consumer：

- 自己拥有其 InputSnapshot；
- 自己决定业务 Scope；
- 自己生成业务 ResultVersion；
- 不修改 D&E Authority；
- 不把 clue/theme/research inference 写回 Evidence。

这应作为包B的入口 Contract。

---

# 17. 包A后续实现证据

本轮不运行。未来至少需要：

- revision/late-arrival PIT tests；
- timezone/precision negative tests；
- exact-domain-snapshot reconstruction；
- cross-source same-item dedup/corroboration tests；
- corrupt object restore tests；
- unknown-commit crash injection；
- Adapter schema drift loud-failure；
- UsageGate per-operation integration；
- delete/backup/recovery compliance；
- Provider fallback provenance；
- Consumer不能越过 Snapshot/Capability直接读 Authority 的 contract tests。

全部状态：

> **NOT YET VERIFIED**

---

# 18. 最多三项真正需要人类事实/决定

当前不需要用户批准普通字段或工程细节。真正依赖人类事实的只有：

1. **实际数据源/Provider与授权账户清单**：决定哪些 Adapter 路线最终可启用；在此之前接口设计可继续。
2. **SourceUsage真实事实**：主体、用途、地域、接收方、外部模型/备份/导出路线。UNKNOWN路线继续暂停，不默认允许或禁止其他路线。
3. **恢复/保留方面未来的真实要求**：RPO/RTO、Retention/删除义务等到对应 Governance/Recovery Gate 再签；当前不填默认值。

这三项都不阻止下一步开始 **包B：Opportunity Sensing + Market Regime + Industry/Company Research + Expectations/Theme 的完整 Physical Contract 设计**。
:::

包A现在可以交总调度做 PW01/04/05/07/08 的局部互审；其结论仍应标为 **CANDIDATE / NOT IMPLEMENTED**，不能从这份设计材料推导出运行闭环或原 M0 已满足。
