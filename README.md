# TradingSystem｜证据驱动投资研究系统

> **2026-12-21 最新状态总览（V1 正式毕业签收）**：完整 V1 路线 **T01–T24 全部核心工程与 PR #14–#61 均已合入 `main`**；本地独立 PG18 只读核验（`0026_scheduler` 单头、12/12 防篡改/防 TRUNCATE 触发器、`ts_prod` 仅 `SELECT`+`INSERT`、零非 SHADOW 记录）、比亚迪 T19/T23 `PROD + SHADOW` 闭环取证与 9 项 V1 Acceptance Matrix 技术核验全部通过（`TECHNICAL_MATRIX_PASSED`），并已由用户本人 `tanghulu` 于 **2026-12-21** 完成 **V1 最终人工毕业签收（`SIGNED_OFF`）**。完整逐项证据、治理边界与签收实录见 [T24 V1 验收矩阵报告与签收实录](docs/implementation/T24-v1-acceptance-matrix-20261220.md)。
>
> **永久边界声明**：V1 仅覆盖 **`PROD + SHADOW`**；`broker_connected = False`、`paper_live_enabled = False`，不包含券商实盘、PAPER/LIVE 自动交易或任何投资收益承诺（`investment_value = "UNKNOWN"`）。自动化核验器代码层仍永久保持 `PENDING_USER_SIGNOFF`，绝不代签。

---

## 历史阶段交付记录（2026-10 留档）

T17-C 限定 SYNTHETIC/TEST/SHADOW 成功 Fill → Portfolio BOOK_FILL 的单次有界接续入口见[操作说明](docs/development/fill-delivery.md)，契约、原始红绿、独审及精确 SHA/CI/Premerge 状态见[交付记录](docs/implementation/T17-C-delivery.md)。仅在核实原经济 receipt/event 后持久 ack；不声明 T17 整票完成，不启动 T18。

T17-A 独立限定阶段的持久 HUMAN 等待入口见 [操作说明](docs/development/approval-human-wait.md)，契约、原始失败及实际验收状态见 [阶段交付](docs/implementation/T17-A-human-wait.md)。本入口不声明 A 或 T17 整票已通过，不启动 C/T18；最终以独审、精确候选 CI 和 Premerge 回执分别判断。

2026-10-30 独立非零 PortfolioState 再规划兼容阶段：显式新版本的 Portfolio PlanningSnapshot、含费增量 BUY、新批准与第二次 TEST Fill→V2 入口见[操作说明](docs/development/nonzero-replanning.md)及[阶段交付与原始验证](docs/implementation/nonzero-state-replanning.md)。这是独立 SYNTHETIC/TEST/SHADOW 阶段，不代表 T17 完成或启动；当前独审、PR/CI 与 Premerge 状态以交付记录及实时回执分别核实。

2026-10-30 T16 本地实施中：限定 SYNTHETIC/TEST 的 Fill→Portfolio Ledger／State、HUMAN/AUTO Run 隔离、移动加权费用成本与 T+1、追加纠错及重建入口见 [T16 接续与验证记录](docs/implementation/T16-delivery.md)及[账务操作说明](docs/development/portfolio-accounting.md)。当前质量、候选审核与远端状态分别以该记录和实际回执为准，不由本入口声明完成或授权 Merge。

本地 T01 工程入口见 [开发环境复现说明](docs/development/bootstrap.md)。可安装并运行基础设施健康检查；业务能力尚未实现。实际验收状态和未运行项见 [T01 交付记录](docs/implementation/T01-delivery.md)。

2026-10-25 本地 T02 更新：Durable Workflow 最小合成闭环已完成最终独立复审，**PASS_WITH_LIMITS（带明确限制通过）**；原日志关联 P2 已关闭。代码在独立任务分支，尚未推送、创建 PR 或合入远端 main。范围、三项低优先级限制及证据见 [T02 交付记录](docs/implementation/T02-delivery.md)。

当前执行状态更新：2026-10-23（Australia/Perth）。**[T01 工程启动骨架](docs/implementation/T01-bootstrap.md)已完成限定工程验收，20/20 PASS；[PR #14](https://github.com/Gudundun/TradingSystem/pull/14) 已合并至 main，提交为 `5a28044408ad16f0ba30b28961accb1897d11d2d`。** [最终 PR CI](https://github.com/Gudundun/TradingSystem/actions/runs/39878199097) 与 [push CI](https://github.com/Gudundun/TradingSystem/actions/runs/39878193113) 均为 SUCCESS；[T01 交付记录](docs/implementation/T01-delivery.md)保留早期本地交付及失败现场，最终验收与合并结果见 PR #14。完整 V1 的当前入口是 [Implementation Baseline（实施基线）](docs/implementation/README.md)。2026-10-21 的文档同步及 Initial Ready Frontier（初始依赖上可启动的任务集合）= T01 only 是历史规划事实。T01 已满足 T02 的工程前置依赖；T02 已获 2026-10-23 用户直接实施授权；本地进度与实际验收见 [T02 交付记录](docs/implementation/T02-delivery.md)，远端发布另核授权。IP-7/IP-8 规划门 PASS 不等于实现验收；Original M0 = OPEN / Formal M0 PASS = NOT CLAIMED。

后续实现以 **IP-6D + 冻结架构 + 当前正式不变量**为依据，旧 IP-6B Draft WBS 不作直接派单依据。IP-6D 全文现已[原样保存](docs/implementation/final-implementation-spec-v1.md)，IP-6E 的 [24 票交付、45 条直接依赖和验收边界](docs/implementation/ticket-dependency-graph-v1.md)已补齐；不得跳过依赖从 T02/T05/T06 等任意位置开始。估值语义差异及 T24/规划门命名说明均已登记，保留历史原文并限定适用范围。

长期完整系统见 [总架构](docs/prebuild/01_项目定位与总架构.md)与[契约/物理架构](docs/prebuild/02_契约与物理架构.md)。2026-10-07 后的 [8 周研究工作台路线](roadmap_8weeks.md)作为阶段性历史路线保留，已有成果与验收按实际证据判断，整体研究工作台、真实日常运行和投资效果尚未验收。新旧路线适用关系见 [ADR-007](docs/decisions/ADR-007_完整V1实施基线与历史路线权威关系.md)。

## 阶段性 8 周研究工作台的目标（历史路线）

围绕 A 股中长期研究，把有限来源的信息整理为：**市场环境周报 → 主线跟踪卡 → 核心标的研究候选池 → 拥挤与风险观察清单 → 人工决策日记**。日常数据更新服务周报，日报按实际需要增加。候选池表示值得研究，提醒表示需要复核；两者均不构成买卖或仓位指令。

先用确定性计算、来源证据和人工解释跑通。云端 LLM 是后续可选能力，缺少授权、来源许可或费用上限时，仍可使用不调用模型的版本。

项目采用**自动推进 + 异步人工学习与评审**：执行方在已授权范围内完成制作、检查和独立核验，满足实际质量依赖后继续；用户按自己的时间学习和提出疑点。未试读、未作答或未填完整人工基线不阻断已授权工作，用户价值和省时效果仍如实记为未验证。当前规则与必须等待的授权见 [ADR-005](docs/decisions/ADR-005_自动推进与异步人工评审.md)。

## 从哪里继续

| 阅读时机 | 文档 | 用途 |
|---|---|---|
| 每次接续 | [协作约定](AGENTS.md) | 本次任务范围、当前阶段和交付方式 |
| 新会话、派单与收尾 | 当前工作区可用的接续记录 | 带日期的成果、验收、问题与同步缺口索引；记录规则见 [ADR-006](docs/decisions/ADR-006_共享项目记忆与接续.md)，缺失时核对实时来源 |
| 保存尚未采用的想法 | [想法日志](docs/ideas.md) | 记录来源、疑点和下一核验点；记录不代表采用或开工 |
| 每次实现任务 | [不变量](invariants.md) | 12 条必须保留的边界 |
| 工程解耦重构、模块契约与参数校准演进 | [ADR-008：工程解耦治理与白盒分层自演化架构](docs/decisions/ADR-008_工程解耦治理与白盒分层自演化架构.md) | 胖桥接/巨无霸文件渐进治理红线、模块五元组标准数学契约、M1–M4 成熟度门槛、三张独立计分卡与五道晋升铁门 |
| Git/仓库任务实施 | [Issue Git 开发流程 V1](docs/workflows/git-issue-development-v1.md) | 范围、隔离、Commit、验证、独立审查和远端操作的默认工作方式 |
| 完整 V1 实施任务 | [当前实施基线](docs/implementation/README.md) → [T01](docs/implementation/T01-bootstrap.md) | 正式规格、依赖、开工门和单票边界；先核对资料完整性 |
| 阶段性研究工作台回查 | [8 周路线](roadmap_8weeks.md) | 保留原范围、物理方案与验收，不作为当前完整 V1 派单路线 |
| 任务管理和依赖进度 | [ADR-003：GitHub 统一任务管理](docs/decisions/ADR-003_GitHub统一任务管理与依赖进度.md) | Issues、Milestones、原生依赖与 Projects 的权威关系 |
| 开工前和第 1 周 | [第一周开工导读](docs/第一周开工导读_2026-10-08.md) | 项目目标、技术用途、补习顺序、人工报告与第一周验收 |
| 按项目节点学习与评审 | [项目学习入口](docs/learning/README.md) | 每周三、周六 21:00（Australia/Perth）在固定本地学习会话读取实际进度；每次约 20–30 分钟，只展开一个可验收小任务并附短讲解和例子，用户可自愿作答，不影响项目推进 |
| 想知道为何这样改 | [审阅意见吸收与修改报告](docs/reviews/2026-10-07_项目审阅意见吸收与修改报告.md) | 47 项建议的处理、理由、旧计划处置和剩余事项 |
| 涉及投资目的或限额 | [投资政策声明](docs/投资政策声明.md) | 由用户填写的价值选择；空值不能当作已授权 |

[01–04 及来源资料](docs/prebuild/README.md)、prework、coordination、总调度台账和前期工作清单保留原记录。长期冻结架构仍由对应来源约束；当前完整 V1 的批准结论与正文缺口在实施入口分别登记，不按旧路线描述推翻本轮直接采用决定。

## 阶段性 8 周路线的成果与判断标准（历史）

- **第 1 周**：得到一份带来源和缺口的人工模板，明确哪些数据值得接入。
- **第 2 周**：用少量合格数据或清楚标记的测试材料生成第一份机器输出的报告，并证明中断重跑、独立测试数据和一次恢复可行。
- **第 4 周**：得到可重复生成的市场周报；电脑未运行、缺数据或执行失败会在下一次运行和报告入口提示。
- **第 8 周**：依据至少三次实际使用记录，比较查资料、核对和阅读的耗时与帮助，决定继续、缩小、替换或暂停。

每周记录“新增可用能力、入口、证据、最多三个主要问题、实际时间与费用、下周可见成果”，并分列质量验收、人工反馈和授权状态。测试绿灯证明对应功能；日常有用需单独检验，反馈待补期间继续已授权且满足质量依赖的工作。8 周是试用路线，数据许可、可得性和排错时间可能改变进度。

## 当前尚未启动的事项

现有交付按各自可核验的范围声明和验收记录判断。新的业务实施、业务模型 API、费用和外部写入仍需对应授权。自动推进仅指已授权工作的执行方式，不表示已启动无人值守服务。历史里程碑或验收标签不自动授权新范围；后续范围、云端服务、费用及投资政策按适用的当前记录核对。

研究记录可以在不填写投资限额的情况下展示事实与未知；涉及适配性、仓位或行动的判断须等待对应政策。历史 8 周研究工作台不包含投资审批、交易执行、模拟成交或正式账本；当前完整 V1 按批准的独立票据和 Owner 边界逐项实施，均未因本次文档同步启动。
