# IP-6E｜批准的 Ticket Dependency Graph V1

更新：2026-10-22（Australia/Perth）。**24 张 tracer-bullet tickets（每票贯穿一条可独立验证的最小链）与全部直接依赖已保存；IP-6E = COMPLETE / APPROVED；Initial Ready Frontier = T01 only。** 本轮只同步文档，没有执行任何 Ticket。

## 来源、批准效力与读取规则

- [本轮用户提供的 IP-6E 原文](sources/ip-6e-ticket-breakdown-user-20261022.md)保存 24 票标题、Blocked by 与交付全文，以及原稿的 DRAFT、建议顺序和待确认结尾。该稿是当时待确认的版本，不是本轮撤回批准。
- 批准依据：本轮最初直接用户任务明确确认 24 票已批准；[实施规划快照](../prebuild/sources/conversations/implementation_all.json)保存用户“按这个拆分”和后续消息 `33423e78-d6c7-4ea2-9e99-2ddabcb18adc` 的 `COMPLETE / APPROVED` 确认。因此无需再次请求相同批准，也不将原稿 DRAFT 当作当前状态。
- 原文通过本轮用户聊天提供；项目内副本统一为 UTF-8/LF，不声称与聊天存储逐字节一致或补回原消息 ID。实际保存指纹见[核验记录](baseline-sync-verification.md)。
- 以下 What it delivers（交付）转录原文；Blocked by（硬依赖）保留全部直接边，包括可经其他票间接到达的冗余边，不擅自做传递约简。
- Acceptance boundary（验收边界）是对本票交付中可观察结果的整理，并非另获批的一套详细验收清单。共同执行 [IP-6D §5 测试要求](sources/ip-6d-final-spec-user-20261021.md#5-testing-decisions)、[正式不变量](../../invariants.md)和本票适用的冻结契约；T01 另有[完整任务包 §20–21](../prebuild/03_实施规格与开工路线.md#20-acceptance-criteria)。普通票内细节可自主完成，冻结语义和权限不由实现者猜测。 **正式逐票详细验收清单：T01 已有原任务包；T02–T24 本轮未提供独立正式清单，状态为待后续细化，不得将下列整理边界称为已批准的详细清单。** 后续在各票范围内依据 IP-6D、交付条款和冻结约束细化；涉及新业务语义、权限或范围时遵循既有授权规则。

## 依赖核对与 Ready Frontier

完整图共 24 个节点、45 条直接阻塞边；只按每票 Blocked by 建边，节点无缺失、无自环、无环路。

| 假定已实际验收的集合 | 依赖上可启动的下一集合 |
|---|---|
| 无 | T01 |
| T01 | T02 |
| T01、T02 | T03、T05、T06、T07、T11 |

这是对静态规划图的计算，不是当前执行状态。当前没有票据因本轮文档工作被标为完成。依赖满足不等于已有费用、来源、服务、投资或当前票实施授权。有关联 GitHub Issue 时还须核对实时 Issue/原生依赖；本地规划不替代远端权威状态，本轮未创建或改写 Issues。

原稿建议实际并发保持 1 条主路径 + 最多 1–2 条真正独立辅助票；这不是本轮开启并发的授权。原文“大致 Critical Path”只是建议性叙述，**不新增边**：例如 T20 的正式依赖为 T05/T15/T16，没有 T19；T22 也不依赖 T19。图允许 T17、T20、T22 在各自依赖完成后并行，不把建议顺序变成阻塞。

## T01–T24 正式任务与验收边界


### T01 — 可运行的项目 Bootstrap

**Blocked by:** 无。

**What it delivers:** 从空仓库得到可安装项目、DEV/TEST PostgreSQL、Alembic、Typed Config/Secret、Clock、结构化日志、基础 CI/Architecture Test，以及可执行的 `system health`。完成后仓库第一次“可运行且可验证”。

**Acceptance boundary:** 按既有完整 T01 §20–21 验证真实可安装、隔离、迁移、存储、健康检查、架构测试及 CI；不提前加入 T02 Workflow 业务运行或投资业务逻辑。源稿“从空仓库”为历史背景；当前必须基于已有 TradingSystem 仓库增量 Bootstrap，不得重新初始化仓库、覆盖现有成果或绕过 Git/Issue 工作流。

**Detailed acceptance checklist status:** 已提供：既有完整 T01 §20 的 20 项标准及 §21 完成定义；当前票仍须按实际环境核验。


### T02 — Durable Workflow 最小闭环

**Blocked by:** T01。

**What it delivers:** 一个 CLI 发起的测试 Operation 能完整经过 `WorkflowRun → Request → Attempt → Result → Publication/Outbox`；具备 lease、retry、幂等和启动恢复扫描。以后所有正式业务 Slice 都通过这套 Runtime，而不是临时脚本。

**Acceptance boundary:** CLI 测试 Operation 实际走完 Run/Request/Attempt/Result/Publication/Outbox；lease、retry、幂等与启动恢复扫描有可验证结果。

**Detailed acceptance checklist status:** 待后续细化；本轮来源仅提供交付与边界，没有独立正式详细清单；不得伪称已批准。


### T03 — BYD 原始公告进入 Evidence Authority

**Blocked by:** T02。

**What it delivers:** 人工提交 BYD 2026Q1 PDF 后完成 Source、SHA-256 CAS、RawArtifact、Evidence metadata、Lineage 和 publication；重复提交不会制造第二份 Authority。

**Acceptance boundary:** 原公告形成可追溯的 RawArtifact/Evidence Authority，原件/来源/哈希/Lineage/publication 可查；重复提交不产生第二份 Authority。

**Detailed acceptance checklist status:** 待后续细化；本轮来源仅提供交付与边界，没有独立正式详细清单；不得伪称已批准。


### T04 — BYD 财务字段形成经过核验的 PIT Evidence

**Blocked by:** T03。

**What it delivers:** Narrow Financial Evidence Extractor 提取约定六类信息，确定性校验后经人工 Verification 晋升为 Structured Evidence；深交所/巨潮来源关系正确表达，并能冻结准确 `ResearchContextRef`。抽取失败、未披露和 NULL 不混淆。

**Acceptance boundary:** 约定六类信息经过确定性校验及人工核验才晋升；来源关系、冻结 Context 与 PIT 可查，抽取失败/未披露/NULL 分开。

**Detailed acceptance checklist status:** 待后续细化；本轮来源仅提供交付与边界，没有独立正式详细清单；不得伪称已批准。


### T05 — BYD 最小市场参考链

**Blocked by:** T02。

**What it delivers:** 002594.SZ 的 Instrument Master、TradingRuleProfile、TradingCalendar、DailyMarketDataPort 和 PIT MarketSnapshot 可以完整运行。首个实际 Adapter 在实施该票时选择，但业务 Contract 不绑定供应商。

**Acceptance boundary:** BYD 证券主数据、交易规则、日历、行情 Port 及 PIT 快照链可运行；具体 Adapter 可替换，供应商不进入业务 Contract。

**Detailed acceptance checklist status:** 待后续细化；本轮来源仅提供交付与边界，没有独立正式详细清单；不得伪称已批准。


### T06 — 可追踪的 Model Gateway 调用

**Blocked by:** T02。

**What it delivers:** 业务可以通过唯一 Model Gateway 发起一次版本化 Prompt 调用，获得 ModelResponse，同时记录 input snapshot/hash、Provider/Model、Token、成本、延迟和失败信息。Fake Provider 支持 CI；首个真实 Provider 作为部署选择接入。

**Acceptance boundary:** 统一 Gateway 完成版本化 Prompt 调用，保存输入引用、实际 Provider/Model、用量/成本/延迟/失败；Fake Provider 支持 CI。

**Detailed acceptance checklist status:** 待后续细化；本轮来源仅提供交付与边界，没有独立正式详细清单；不得伪称已批准。


### T07 — Minimal Governance 可执行 Policy

**Blocked by:** T02。

**What it delivers:** PolicyFamily/Version/Snapshot/Evaluation/ActiveHead 能运行，并首先证明 `InvestmentScopePolicy` 可确定性地区分允许与禁止标的；Policy Snapshot 能被 Workflow 冻结和重放。

**Acceptance boundary:** Policy 版本/快照/评估/ActiveHead 可运行，InvestmentScopePolicy 的允许/禁止与 Workflow 冻结/重放可验证。

**Detailed acceptance checklist status:** 待后续细化；本轮来源仅提供交付与边界，没有独立正式详细清单；不得伪称已批准。


### T08 — Evidence 到 Research Assessment

**Blocked by:** T04、T06、T07。

**What it delivers:** BYD Frozen ResearchContext 经正式 Research Application 形成 Assessment、Claims、EvidenceRefs、Unknowns/Contradictions；模型不能把 Context 外事实直接写成正式结论。

**Acceptance boundary:** 正式 Research 输出 Assessment、Claim-Evidence 引用和 Unknown/Contradiction；Context 外事实不能成为正式结论。

**Detailed acceptance checklist status:** 待后续细化；本轮来源仅提供交付与边界，没有独立正式详细清单；不得伪称已批准。


### T09 — Thesis 与 Valuation Variant A

**Blocked by:** T08。

**What it delivers:** Research Assessment 可形成 Thesis，并走完整 `ValuationRequirement` 分支；`REQUIRED / NOT_REQUIRED / BUSINESS_NOT_ESTIMABLE` 的业务语义及 FORMED Result 规则均得到验证。

**Acceptance boundary:** 以原文的 ValuationRequirement 分支及 FORMED Result 规则为本票边界；VAL-ALIGN-01 未澄清前暂停相关契约定型和实施，不自行替换枚举。

**Detailed acceptance checklist status:** 待后续细化；本轮来源仅提供交付与边界，没有独立正式详细清单；不得伪称已批准。


### T10 — DecisionProposal / NO_ACTION

**Blocked by:** T09、T06、T07。

**What it delivers:** Thesis/Valuation 能产生正式 `NO_ACTION` 或 `DecisionProposal + PortfolioCandidateHandoff`；Candidate 携带完整候选投资语义，但 Architecture Test 明确证明 Decision 不能创建 PortfolioPlan。

**Acceptance boundary:** 正式 NO_ACTION 或 Proposal+Candidate 可形成；候选语义完整，Architecture Test 证明 Decision 不创建 PortfolioPlan。

**Detailed acceptance checklist status:** 待后续细化；本轮来源仅提供交付与边界，没有独立正式详细清单；不得伪称已批准。


### T11 — 正式 Genesis Portfolio State

**Blocked by:** T02。

**What it delivers:** Portfolio Owner 创建 SHADOW PortfolioRun，以 **100 万元人民币** Genesis 事实形成最小 Ledger 与 `PortfolioState V0`，并可以通过 reducer 重建。正式业务不再使用 Fixture 冒充 State。

**Acceptance boundary:** Portfolio Owner 以 SHADOW 人民币 100 万元正式 Genesis 事实形成 Ledger/State V0，并可 reducer 重建；不使用 Fixture 冒充。

**Detailed acceptance checklist status:** 待后续细化；本轮来源仅提供交付与边界，没有独立正式详细清单；不得伪称已批准。


### T12 — Candidate 到 PortfolioPlan

**Blocked by:** T05、T07、T10、T11。

**What it delivers:** Governance 扩展 PortfolioConstraintPolicy；PC&R 消费 Candidate、Market、Genesis State 和 Policy，通过确定性约束闭包发布原子的 PortfolioPlan/Actions，并执行 ExpectedBaseVersion 检查。PC&R 是唯一 Plan Owner。

**Acceptance boundary:** 精确 Candidate/Market/State/Policy 的约束闭包、ExpectedBaseVersion 检查和 Plan/Actions 原子发布可验证；唯一 Plan Owner 为 PC&R。

**Detailed acceptance checklist status:** 待后续细化；本轮来源仅提供交付与边界，没有独立正式详细清单；不得伪称已批准。


### T13 — Human/Auto Approval 到 Authorization

**Blocked by:** T12。

**What it delivers:** CLI 可显示并处理 APPROVE/REJECT/DEFER/REQUEST_REEVALUATION；Auto Gate 同时存在但路径独立。APPROVE 产生精确 AuthorizationEnvelope，其他决定不产生授权；Operator、expiry、revoke、Policy 和 Action binding 均可审计。

**Acceptance boundary:** 四种人工处置及独立 Auto 路径可审计；仅 APPROVE 产生精确 Envelope，Operator/expiry/revoke/Policy/Action binding 可查。

**Detailed acceptance checklist status:** 待后续细化；本轮来源仅提供交付与边界，没有独立正式详细清单；不得伪称已批准。


### T14 — 合法 Shadow Execution Fact

**Blocked by:** T05、T13。

**What it delivers:** Authorization 可通过版本化 ShadowExecutionModel 在“下一个合法交易日开盘价”形成 Shadow Fill/Execution Fact；费用模型、ZERO_V1 滑点、无价格不成交、Action expiry、Market Price Ref 和 Freshness Rule 全部得到验证。

**Acceptance boundary:** 版本化模型使用下一个合法交易日开盘价和精确市场引用；费用、ZERO_V1、无价格不成交、expiry 与 Freshness 规则均验证。

**Detailed acceptance checklist status:** 待后续细化；本轮来源仅提供交付与边界，没有独立正式详细清单；不得伪称已批准。


### T15 — Stale Action 正式返回 Reevaluation

**Blocked by:** T10、T12、T13、T14。

**What it delivers:** 价格/BaseState 等导致 `STALE_REQUIRES_REEVALUATION` 时，Execution 只发布事实，Main 创建 Reevaluation；Decision/PC&R 可以形成新的 Plan，原交易历史不修改，也不会自动反向交易。

**Acceptance boundary:** Stale 只发布事实并经 Main 正式重评，可形成新 Plan；不修改原交易历史，不自动反向交易。

**Detailed acceptance checklist status:** 待后续细化；本轮来源仅提供交付与边界，没有独立正式详细清单；不得伪称已批准。


### T16 — Fill 到权威 PortfolioState

**Blocked by:** T11、T14。

**What it delivers:** FillFact 进入 Ledger，采用移动加权平均成本、费用入账、T+1 sellability、Adjustment 和 CurrentState CAS；duplicate Fill 不重复入账，State 可完全 rebuild。HUMAN/AUTO 从 Authorization 后进入隔离 Shadow Ledger/PortfolioRun。

**Acceptance boundary:** Fill 入账与移动加权成本、费用、T+1、Adjustment、CurrentState CAS 可验证；重复 Fill 不重复入账，重建一致，HUMAN/AUTO Ledger/Run 隔离。

**Detailed acceptance checklist status:** 待后续细化；本轮来源仅提供交付与边界，没有独立正式详细清单；不得伪称已批准。


### T17 — Crash-safe Action Loop

**Blocked by:** T15、T16。

**What it delivers:** 在 Approval wait、Execution timeout、Outbox 重复、Fill publication 和进程崩溃等关键位置进行 failure injection；重启后能恢复且不产生重复经济事实。该票是 B0–B5 从“能跑”升级为“敢保存长期数据”的关键硬化票。

**Acceptance boundary:** 在原文列明的等待/超时/重复 Outbox/Fill 发布/崩溃点注入故障，重启恢复不产生重复经济事实。

**Detailed acceptance checklist status:** 待后续细化；本轮来源仅提供交付与边界，没有独立正式详细清单；不得伪称已批准。


### T18 — Production 数据保护与 Release Gate

**Blocked by:** T17。

**What it delivers:** DB + CAS backup、clean-environment restore、完整性验证、Portfolio State rebuild、Release Manifest、DEV/TEST/PROD 隔离、Migration Maintenance Gate 和 Production Safety Conditions 全部跑通。恢复记录成为正式可审计事实。

**Acceptance boundary:** DB+CAS 备份、干净环境真实恢复、完整性和 State 重建、Release、环境隔离、迁移维护及生产安全门实际跑通，恢复事实可审计。

**Detailed acceptance checklist status:** 待后续细化；本轮来源仅提供交付与边界，没有独立正式详细清单；不得伪称已批准。


### T19 — BYD Manual Production Shadow Golden Run

**Blocked by:** T18。

**What it delivers:** 在正式 `PROD + SHADOW + SHADOW` 环境由 CLI 启动 BYD 全链，依次完成 Evidence、Research、Decision/Plan、Action/Ledger 四个人工 Verification Gate。通过后系统达到 **PROD_SHADOW_MANUAL**。

**Acceptance boundary:** 正式 PROD+SHADOW+SHADOW 的 CLI BYD 全链完成四个人工 Verification Gate，达到手动生产影子成熟度；不是自动或实盘验收。

**Detailed acceptance checklist status:** 待后续细化；本轮来源仅提供交付与边界，没有独立正式详细清单；不得伪称已批准。


### T20 — Monitoring Trigger 自动进入 Reevaluation

**Blocked by:** T05、T15、T16。

**What it delivers:** Observation → TRUE/FALSE/UNKNOWN Condition → Trigger QC/dedupe → Main Admission → Reevaluation 的整条链可运行；Monitoring 不能直接调用 Decision 或 Execution。

**Acceptance boundary:** Observation→三值 Condition→Trigger 质检/去重→Main Admission→Reevaluation 可运行；Monitoring 不直接调用 Decision/Execution。

**Detailed acceptance checklist status:** 待后续细化；本轮来源仅提供交付与边界，没有独立正式详细清单；不得伪称已批准。


### T21 — Scheduler、Trading Calendar 与 Catch-up

**Blocked by:** T02、T05、T20。

**What it delivers:** ScheduleDefinition、`scheduler-tick`、交易日历调度、startup catch-up 和 SKIP/RUN_LATEST/RUN_ALL/RECONCILE 能处理电脑长期关机后重新开机的场景；历史 as-of 不被伪造。

**Acceptance boundary:** 调度与日历、启动 catch-up、SKIP/RUN_LATEST/RUN_ALL/RECONCILE 处理停机错过周期；不伪造历史 as-of。

**Detailed acceptance checklist status:** 待后续细化；本轮来源仅提供交付与边界，没有独立正式详细清单；不得伪称已批准。


### T22 — 首个 Review & Learning 闭环

**Blocked by:** T05、T06、T15、T16。

**What it delivers:** BYD 行动形成 ReviewCase、ActionDelta、EvaluationHorizon、NO_ACTION/HOLD、Original Plan 和简单 Market Benchmark；Research/Decision/Action/Token 效率分别评价，Finding 可以形成 ChangeProposal，但 Learning 无权自行修改生产系统。

**Acceptance boundary:** ReviewCase/ActionDelta/EvaluationHorizon 与三类比较基线形成，四项质量/资源效率分开评价；Learning 只提 Finding/ChangeProposal，不自行改生产。

**Detailed acceptance checklist status:** 待后续细化；本轮来源仅提供交付与边界，没有独立正式详细清单；不得伪称已批准。


### T23 — Automated Production Shadow Cutover

**Blocked by:** T19、T21。

**What it delivers:** 在已经通过 Manual Production Shadow 的同一安全边界内启用正式 Scheduler/Catch-up 与运行健康检查，使部署成熟度由 `PROD_SHADOW_MANUAL` 升级到 **PROD_SHADOW_AUTOMATED**；仍不启用 PAPER/LIVE。

**Acceptance boundary:** 在已通过手动生产影子的安全边界内启用正式调度、catch-up 和健康检查；达到自动生产影子成熟度，仍不启用 PAPER/LIVE。

**Detailed acceptance checklist status:** 待后续细化；本轮来源仅提供交付与边界，没有独立正式详细清单；不得伪称已批准。


### T24 — V1 Hardening & Acceptance

**Blocked by:** T22、T23。

**What it delivers:** 完成历史 PIT Replay、修正数据 Replay、migration upgrade、provider failure、Secret leakage、mode isolation、Corporate Action 未支持时的 fail-closed、恢复矩阵以及完整 BYD V1 Acceptance Matrix。通过后才进入 IP-7/IP-8 的最终 Code/Release Readiness 判定。

**Acceptance boundary:** 原文列明的两类 Replay、迁移、Provider 失败、Secret、模式隔离、未支持企业行动的 fail-closed、恢复矩阵及 BYD Acceptance Matrix 均验证；实际 Code/Release 验收不得借用已通过的规划门 PASS。

**Detailed acceptance checklist status:** 待后续细化；本轮来源仅提供交付与边界，没有独立正式详细清单；不得伪称已批准。


## 必须保留的两处语义说明

### VAL-ALIGN-01｜估值契约待澄清

T09 原文继续使用 `REQUIRED / NOT_REQUIRED / BUSINESS_NOT_ESTIMABLE`，与 IP-6D §4.11 一致；该补充没有明确替代冻结材料的必要性/业务 Outcome/技术状态分轴，亦没有处理 UNKNOWN_REQUIREMENT。原文均保留，继续按[规格入口登记](final-implementation-spec-v1.md#val-align-01估值必要性与非数值结果语义待澄清)只暂停相关估值契约定型与实施。不增删依赖边，不扩大为 T01 阻断。

2026-10-28 后续：用户已明确采用冻结分轴与UNKNOWN、BNE/FORMED提交规则及IP-6D摘要解释，原VAL语义冲突已澄清；又明确采用最小SYNTHETIC数值演示、BNE依据形式和币种证据上游最小增量。前段为历史登记，实际采用范围见[决定记录](../decisions/T09_估值语义澄清_20261028.md)，实施/验收见[T09](T09-delivery.md)，不据此宣称实现完成或增删依赖。

### GATE-NAME-01｜T24 原稿与规划门的名称重叠

T24 原文结尾称“通过后才进入 IP-7/IP-8 的最终 Code/Release Readiness 判定”；而已保存的后续批准和本轮直接任务明确 IP-7 是 Implementation Readiness Review、IP-8 是 Implementation Code-Start Gate，均已在 T01 前 PASS。

保留原句，不用它撤回当前规划门，也不借当前规划 PASS 声称 T24 或实际代码/发布验收通过。当前 IP-7/IP-8 按[开工门记录](code-start-gate-v1.md)解释；T24 以实际 Hardening/Acceptance 证据为准。后续具体 Code/Release 门标签在对应任务上下文中区分，不复用模糊 PASS，也不因本轮整理发明新的通过状态。

## 派单和发布边界

下一合法首票仍是 [T01](T01-bootstrap.md)。新会话核对直接授权、允许路径、实际输入和真实依赖后只完成当前票；完成 T01 不自动开始 T02 或其他票。需要真实来源、模型/行情、费用、数据库、生产和投资行动时执行各自授权与安全门。

IP-6B Draft WBS 保留历史参考，不作直接派单依据。Original M0 = OPEN / Formal M0 PASS = NOT CLAIMED。本图保存不等于实现、运行、CI、恢复或生产影子验收，也不表示已发布 tracker。
