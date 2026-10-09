:::writing{variant="document" id="24618" title="包A v0.2：Shared Contract + Full Data & Evidence 差异精化 CANDIDATE｜完整源报告忠实重述"}
# 包A v0.2：Shared Contract + Full Data & Evidence 差异精化 — CANDIDATE
## 完整源报告忠实重述

### 0. 来源声明

这是此前本会话 **包A v0.2** 的完整语义重述，用于补足总调度当前可读视图缺口。

- 原标题：`包A v0.2：Shared Contract + Full Data & Evidence 差异精化 CANDIDATE`
- 原 messageId：**unknown**
- 类型：**忠实重述，不是字节级原消息恢复，不是新冻结版本**
- 本报告不代表 PW05 增量复核、Owner 签认或运行验证通过。

固定 BYD 首阶段、20-ID、非执行 Proposal→HumanDisposition→STOP 均不改变。

---

# 1. PA0/1/2 可定位基础

当前会话实际可定位：

### PA-0 Physical Foundation

- **PA-0.2**：Stable identity / exact version；Market/System PIT；immutable history。
- **PA-0.3**：Request ≠ Attempt ≠ Effect；idempotency；Expected Business Base；unknown commit→reconcile。
- **PA-0.4**：PostgreSQL authority、CAS、RAW/NORMALIZED/DERIVED 等作为物理设计方向；Owner 边界。
- **PA-0.5**：Main/Workflow；persistent workflow；Recovery Scan。
- **PA-0.6**：Runtime modes / Config / Secret / Model routing。
- **PA-0.9**：A/B/C；RecoverySet；历史不可伪造。
- **PA-0.10**：Logs/Metrics/Trace/Audit 分离。
- **PA-0.11**：least privilege；Adapter 隔离；API drift loud failure。

### PA-1 Shared Physical Primitives

- **PA-1.1**：typed refs、ObjectRef、AsOfContext、RuntimeContext、EventEnvelope。
- **PA-1.2**：Owner schema、禁止跨 Owner 写、Outbox/ConsumerReceipt。
- **PA-1.3–1.5**：Release/Config/Object、Workflow/Request/Attempt、Audit、RecoverySet、ModelRun、UsageEvent。

### PA-2 Data & Evidence

- **PA-2.1**：SourceItem / EvidenceVersion / CAS / PIT / supersession。
- **PA-2.2**：Issuer/Security、来源核验、时间精度、Usage候选。
- **PA-2.3**：FinancialReport / MetricObservation / SourceStatement。
- **Amendment A**：BYD固定Profile两期原值+报告披露同比。
- **Amendment B**：Raw/Derived Authority 各自可用边界；Snapshot membership独立。

这些是设计资料，不证明 PostgreSQL/CAS/运行环境已经部署。

---

# 2. 双 Snapshot

## D&E Domain Snapshot

Owner：

> Data & Evidence

含义：

> 在指定 AsOf / Contract / Profile 下，D&E 判断已经满足 PIT、基础 Validation、Quality、Usage 前提的 exact Authority refs 资格集合。

候选：

```text
MarketDomainSnapshotRef
FinancialDomainSnapshotRef
MacroDomainSnapshotRef
TextDomainSnapshotRef
```

## Consumer Input Snapshot

Owner：

> 对应 Consumer。

例如：

```text
ResearchInputSnapshotRef
```

含义：

> Consumer 实际从合格集合中按自己 Scope/Contract/Usage 明确选择了哪些 exact refs。

因此：

```text
Domain eligibility ≠ actual consumer membership
```

重建历史 DomainSnapshot 必须保存实际 rebuild time/mode，不能冒称历史系统当时实际构建过。

恢复 DomainSnapshot 也不能证明恢复了 Consumer 当年的选择。

---

# 3. PIT / 时间

分离：

```text
Market availability
actual action
trusted receipt
Raw Authority commit
Derived commit/validation
Consumer Snapshot commit
```

规则：

- `EvidenceVersion.ingested_at` 只证明 Raw Evidence Authority system availability。
- Derived Authority 有自己的 commit/validation boundary。
- actual action 未知保持 UNKNOWN/null。
- receipt 只有已签 Policy 允许时才能用于指定 cutoff 判断。
- action / receipt / commit 不互相替代。

低精度时间用区间比较，不补造 timestamp。

日期级：

```text
[D 00:00, D+1 00:00)
```

只是可能区间，不代表真实动作发生在午夜。

后取得、后验证不得回填旧 System PIT。

---

# 4. Source / Subject / Cross-source

D&E 管理：

```text
IssuerRef
SecurityRef
SourceRef
SourceItemRef
SourceArtifactVersionRef
CrossSourceMatchVersionRef
IdentifierMappingVersionRef
```

ticker/provider symbol 不是内部身份。

Identity resolution：

> deterministic + fail closed；LLM 不猜。

同一公告多个官方刊载件可以是独立校验副本，但：

```text
multiple copies ≠ multiple independent fact origins
```

不可因此重复加权事实支持度。

---

# 5. 四类 Data Authority

| 域 | Authority候选 | 核心语义 |
|---|---|---|
| Market | MarketObservationVersion、Quality、MarketDomainSnapshot | 原始/调整口径、session、PIT、revision |
| Financial/Disclosure | Report、MetricEvidence、ReportedComparison、Assurance、FinancialDomainSnapshot | 原值、期间、单位、Locator、来源披露属性 |
| Macro | MacroRelease、Observation、Vintage、MacroDomainSnapshot | release/vintage/period/unit/adjustment/PIT |
| Text | DocumentArtifact、Evidence、Extraction、SourceStatement、TextDomainSnapshot | Raw来源与Derived抽取分离 |

来源事实不写入 Research 解释。

---

# 6. Revision / Late-arrival / Withdrawal

修订：

```text
V1 → V2 append/supersede
```

不覆盖 V1。

晚到：

> 新版本只从真实 System availability 开始可见，不回填历史。

撤回：

> 保存 withdrawal/retraction 事实；能否继续保存原内容由 Usage/Retention Policy 决定，不自动删除也不自动继续使用。

---

# 7. Validation / Quality

D&E 可生成：

```text
ValidationResultRef
QualityAssessmentRef
```

候选维度：

```text
content integrity
identity resolution
temporal validity
schema/contract validity
unit/period validity
cross-source consistency
required-field completeness
```

但 Consumer 自己决定某状态能否继续。

每条消费边需要：

```text
required refs
optional refs
accepted quality states
accepted PIT
accepted usage
stop conditions
```

严格：

```text
no_data ≠ technical failure ≠ invalid ≠ unknown
```

Parser/API失败不能伪造成业务 no_data。

---

# 8. Usage / Security

逐操作 Gate：

```text
persist raw
persist derived
derive
external model send
human display
export
backup
restore
```

评价上下文至少包括：

```text
subject
purpose
content class
region
recipient
route/provider
PolicyVersion
```

`UNKNOWN`：

> 既不是法律 DENY，也不是 ALLOW。

当前必需操作 UNKNOWN：

> 暂停该路线。

人工 Display 同样属于 Usage action。

---

# 9. Adapter

Adapter 负责协议/API/文件格式转换，不拥有 Authority。

必须记录：

```text
adapter version
source/API/schema version
requested provider
actual provider
fallback
response/content identity
cost if applicable
compatibility result
```

不能 silent fallback 的变化包括：

- schema语义变化；
- identifier semantics；
- unit/time semantics；
- Terms/Usage；
- 无法验证响应。

未知不兼容：

> stop affected route。

---

# 10. Request / Attempt / Effect

```text
Business Request
→ 1..N Attempts
→ one intended Authority Effect
```

技术 retry：

- 无 commit 时首次成功可形成 Effect；
- 已 commit 后只能 reconcile；
- 不生成业务 V2。

Provider fallback 是 Attempt/ModelRun provenance，不自动构成新业务版本。

---

# 11. Unknown commit

响应丢失：

```text
RequestId / IdempotencyKey
→ query Authority effect
```

已有：

> reconcile。

没有：

> 才按批准规则重试。

不得盲目制造重复 AuthorityVersion。

---

# 12. Protection / Recovery

A 类：

- 原字节；
- Authority versions；
- exact Snapshots；
- Policy/Contract/Profile；
- actual ModelRun/output（若用于解释）；
-关键 lineage。

B 类：

- in-flight；
- pending validation；
- unknown commit。

C 类：

- current/latest/index/dashboard等可重建投影。

Secret/Restricted 单独处理。

原件损坏时：

```text
integrity failure
→ quarantine
→ approved RecoverySet
```

新下载同内容不能冒充历史原件。

---

# 13. 删除传播

如果已签 Policy 要求删除，需要分析：

```text
source Authority
stored derivatives
indexes/caches
backups/recovery manifests
```

逐对象决定：

```text
must delete
may retain
retain provenance only
stop future use
restore forbidden
```

UNKNOWN 不得默认全删或全留。

---

# 14. 包A → 包B入口

包B Consumer 必须经：

```text
D&E DomainSnapshotRef(s)
+ exact AuthorityVersionRefs
+ PITAssessmentRefs
+ Validation/QualityRefs
+ UsageEvaluationRefs
+ Consumer Contract/Profile/Scope
→ Consumer-owned InputSnapshotRef
```

不得自由读取 Raw Storage / `latest`。

---

# 15. 包A状态

设计已覆盖：

- shared Ref/version；
- Raw/Derived commit；
- PIT/time precision；
-双Snapshot；
-四Data域；
-身份/跨源；
- revision/late/withdrawal；
- Quality；
- Usage；
- Adapter；
- unknown commit；
- protection/recovery。

仍开放：

- Consumer具体接受矩阵；
- 实际 Provider/route；
-真实 Usage事实；
- Owner/Consumer具名签认；
- RPO/RTO/Retention等真实参数；
-运行证据。

**状态：CANDIDATE / NOT IMPLEMENTED。**

## END — 包A v0.2 来源补回
:::

