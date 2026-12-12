# 当前 V1 Implementation Baseline（实施基线）

> **2026-12-12 最新执行状态（`main` `4b93715`）**：**T01–T24 全部核心工程代码、迁移链（`0001 → 0026_scheduler`）与 3,714 项实库/离线自动化测试已通过 PR #14 ～ PR #50 全部合入 `main`**（详见 [T18–T24 基础工程合流与当前状态总览（2026-12-12）](T18-T24-foundation-closeout-20261212.md)）。当前全部通过项均属于 **SYNTHETIC TEST 与标准 CI 工程闭环**；**T19（正式人工四关 PROD+SHADOW）、T23（自动生产影子切换）、T24（最终 V1 Acceptance Matrix）及真实数据/模型 Provider 接入**仍为未启动/待用户决策状态。下方 2026-10 段落保留为历史基线同步留档。

2026-10-28 T09 接续：VAL-ALIGN-01原语义差异已获用户明确澄清采用；本页下方旧OPEN为历史规划快照。最小SYNTHETIC数值演示、受控BNE依据及上游币种证据增量也分别获采用，准确范围见[T09决定记录](../decisions/T09_估值语义澄清_20261028.md)，实际实现/验收另见[T09交付](T09-delivery.md)。不启用真实估值或外部服务，不从采用决定倒推工程完成。

历史基线同步日期：2026-10-21（Australia/Perth）。采用来源：当轮直接用户任务《TradingSystem 实施基线同步》给出的批准结果。当前批准路线为完整 V1；Initial Ready Frontier（初始依赖上可启动的任务集合）= T01 only。该次同步仅涉及文档，未执行 T01；这不是当前执行状态。

**当前执行状态（2026-10-23）：T01 已完成限定工程验收，20/20 PASS；[PR #14](https://github.com/Gudundun/TradingSystem/pull/14) 已合并至 main，提交 `5a28044408ad16f0ba30b28961accb1897d11d2d`。** [最终 PR CI](https://github.com/Gudundun/TradingSystem/actions/runs/39878199097) 与 [push CI](https://github.com/Gudundun/TradingSystem/actions/runs/39878193113) 均为 SUCCESS；[T01 交付记录](T01-delivery.md)保留早期交付和失败现场，最终结果以 PR #14 为接续证据。T01 已满足 T02 的工程前置依赖，T02 已获 2026-10-23 用户直接实施授权；本地进度与实际验收见 [T02 交付记录](T02-delivery.md)，远端发布另核授权。

**2026-10-25 本地 T02 状态：最终独立复审完成，最小合成链 Gate=PASS_WITH_LIMITS，原日志关联 P2 关闭。** [交付记录](T02-delivery.md)与[R5独立回执](evidence/t02-final-independent-review-20261025.md)保留验收范围及三项P3限制；代码在独立任务分支，未推送/PR/合入远端main。此处的本地质量状态不表示远端版本已包含T02，也不授权任何下游票。

T01–T24 是独立实施任务编号，不等于 GitHub Issue #1–#24，不按编号自动对应。T01 是无关联 Issue 的直接授权任务，由 PR #14 留证；既有研究工作台／有限 TEST Issues 不因 T01 完成而被标为完成或可启动。

## 先读什么

1. [协作规则](../../AGENTS.md)、[正式不变量](../../invariants.md)。
2. [最终规格入口](final-implementation-spec-v1.md)：IP-6D 完整原文、IP-6C 修正及估值语义差异登记。
3. [批准任务依赖图](ticket-dependency-graph-v1.md)：24 张票、完整直接依赖、交付与验收边界，初始 frontier 仅 T01。
4. [开工门](code-start-gate-v1.md)：IP-7 / IP-8 PASS 与 Original M0 OPEN 分开。
5. [T01 受控入口](T01-bootstrap.md)：保留原任务包与范围，并链接已完成的交付及最终验收。

**IP-6D 完整正文与 IP-6E 的 24 票交付/完整直接依赖已保存；验收边界已据逐票交付整理。 T01 有完整原任务包标准；T02–T24 的独立正式详细验收清单尚未提供，逐票标记待后续细化，整理边界不等于已批准清单。DAG（有向无环依赖图）共 24 节点、45 条直接边，无环，初始 frontier 仅 T01。** IP-6D §4.11 与冻结材料存在估值必要性/非数值结果的表达差异，见[VAL-ALIGN-01](final-implementation-spec-v1.md#val-align-01估值必要性与非数值结果语义待澄清)。该差异只暂停相关估值契约的定型与实施，不扩大为重开整个架构或执行 T01。定位和检查见[同步核验记录](baseline-sync-verification.md)。

## 权威关系与适用范围

| 层次 | 保存位置 | 当前效力 |
|---|---|---|
| 长期完整系统与模块 Owner（唯一写入责任） | [prebuild 01](../prebuild/01_项目定位与总架构.md)及其来源 | 保留冻结架构，不能因票据拆分改 Owner |
| 契约、物理架构、模式与存储 | [prebuild 02](../prebuild/02_契约与物理架构.md)及其来源 | 完整 V1 的物理基线；旧候选/缺口按本轮明确批准条款逐项对齐 |
| 2026-10-07 后阶段性研究工作台 | [8 周路线](../../roadmap_8weeks.md)、[ADR-001](../decisions/ADR-001_近期研究工作台与渐进实施.md) | 保留历史阶段范围及已有独立成果；其 SQLite/简化运行方案不替代完整 V1 的 PostgreSQL/Workflow 方案 |
| 当前完整 V1 实施 | 本目录、IP-6D + 冻结架构 + 当前正式不变量 | 当前批准实施依据；按已批准 ticket 的受控资料执行 |
| 旧 IP-6B Draft WBS（横向工作分解草案） | 历史规划材料，现有资料未保存其完整正文 | 只作历史参考，不作直接派单依据；不伪造恢复路径 |
| 实际任务状态和已部署依赖 | 直接用户任务；有关联 Issue 时按 [ADR-003](../decisions/ADR-003_GitHub统一任务管理与依赖进度.md) 查询实时 Issue/原生依赖 | 本地规划目录不是执行状态台账，也不表示 GitHub tickets 已发布 |

历史 [prebuild README](../prebuild/README.md)、01–04 和 manifest 保留当时记录。其“原文未取得”“近期不采用 T01–T24”等描述属于当时快照；当前路线选择以本轮用户任务和[ADR-007](../decisions/ADR-007_完整V1实施基线与历史路线权威关系.md)为准。此次 IP-6D/IP-6E 正文补回已关闭对应保存缺口；Original M0 原文等其他未取得来源不因此宣布恢复。

## 实施与授权边界

IP-6C COMPLETE；IP-6D COMPLETE；IP-6E COMPLETE / APPROVED；IP-7 PASS，已知 Code-Start blocker = 0；IP-8 Implementation Code-Start Gate = PASS。以上是规划状态，不是实现、测试、生产或投资效果验收。

Original M0 = OPEN；Formal M0 PASS = NOT CLAIMED。新门不追溯改写旧门。Main／Workflow 正式冻结原文仍为 NOT RECOVERED，见[原来源完整性说明](../prebuild/04_证据索引与会话归档交接.md#8-来源完整性与归档前核对)；VAL-ALIGN-01 仍为 OPEN，沿用[既有登记](final-implementation-spec-v1.md#val-align-01估值必要性与非数值结果语义待澄清)，本轮不重新搜索或裁决。

T01 已完成并通过验收，T02 的 T01 工程前置依赖已满足；这不构成 T02 实施授权。T02 本轮直接授权、清单和证据见 [T02 交付记录](T02-delivery.md)；T02 完成后才出现更多并行空间。T05/T06 的供应方选择最迟各自在对应票前确定，不允许跳过 T01/T02。派单按已保存的精确依赖和交付边界进行，不能只看标题；T09 的估值语义澄清条件另行保留。新实施会话还须核对当前直接授权、资料版本和本票边界；规划门 PASS 不授权本轮编码、安装依赖、数据库、服务、费用或外部写入。
