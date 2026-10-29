# T14 合法 Shadow Execution Fact

## 已采用的限定阶段（2026-10-29 本轮直接决定）

以下两项是用户本轮明确采用，优先于下文旧 pending 历史；旧记录保留，不倒改为早已采用。

1. 用户原文决定：『T14 是否采用最小阶段方案：保留现有5分钟授权与真实“下一可用交易日开盘”语义，验收该冲突场景必须零成交，并继续独立契约、计算及拒绝／恢复工程；正向Fill保持BLOCKED，不宣称完整T14闭环通过。权限生命周期变更另行提出，不在本次自行实施。采用限定阶段方案，正向Fill暂停』。
2. 用户原文决定：『费用／税费、允许数据年龄及价格偏离限额均由每个SYNTHETIC TEST场景显式提供，绑定版本化模型／Policy和准确单位，不设生产默认值；允许显式零费用／零税费测试声明，缺失或非法参数阻断。滑点固定ZERO_V1。采用显式版本化TEST参数方式』。

接续实际cwd/root仍为本clone，branch仍codex/t14-shadow-execution-fact，HEAD=bf2280a7049bd44cc46ecff517ed12d80f4e2c5e、clean；live main仍d1dd0fecb0bbc0b8e2a93008030b5977a54309b9。原PR35接续，不建重复任务。已有该SHA双CI成功；只复用其适用证据，新SHA独立绑定checks。

实施选择：复用PostgreSQL/T02/Governance/CAS和各Owner公共端口，新增版本化TEST Execution Policy、显式计算以及持久拒绝评估与恢复，不建立Fill写入口，不消费为成功成交。测试向量由执行者按授权显式给定，非用户逐一认可的真实数值或生产默认。正向Fill与权限生命周期修改持续BLOCKED；本阶段可验收不表示T14整体完整。

## 开工与当前边界（2026-10-29）

直接用户授权开发、TEST、Commit/Push/PR、独立 Standards/Spec 审查和 Premerge，终点等待 Merge；无关联 Issue。不授权 Merge、T15/T16、真实账户资金、收费服务、清理或归档。

实际 cwd/root `D:\TradingSystem_Development\T14-20261029-153300`，branch `codex/t14-shadow-execution-fact`，首次 clean，base/HEAD/live main=`d1dd0fecb0bbc0b8e2a93008030b5977a54309b9`；独立 `.git`，无 alternates，仅本 clone。平台项目 `mcp:704be11b-fec9-4fb8-8a3d-d8fffdea3222` 的 root 相同、autoPull=false；主线程 branch/worktreePath=null，实际 Git 绑定另核。

已读现行 AGENTS、README、invariants、Git Workflow、ADR-006、coordination、模型能力策略、实施基线/开工门、IP-6D §4.20–4.22、IP-6E T14、冻结 Owner/PIT/事务/DAG 条款及 T05/T13 原交付和当前端口。必要性：T13 只检查授权，没有 Execution Owner 的模拟成交事实；复用 T02、Governance 与各 Owner 端口，新增最小 Execution 闭环，不引入新工作流框架，不更新 Portfolio。

T13 PR34 已核实 MERGED，merge=`d1dd0fecb0bbc0b8e2a93008030b5977a54309b9`，head=`fc76cfb20fc1234a5b90bd6cefee4c7012d9c0a9`。本轮读取合并 SHA CI40836125844 仍 IN_PROGRESS，不声称通过。

## 必须裁决的契约与参数

IP-6D 原文 §4.20 明确“合法执行资格形成后的下一个可用交易日开盘价”；§4.22 明确 Fill 前重验 Authorization validity。T13 已采用 `expires_at=min(issued_at+5分钟,Plan expiry)`，源码 `approval/application.py:envelope` 与交付一致。正常逐日交易日历中，同一授权到下一交易日开盘已过期。不得替换成当日下一开盘，不自延 TTL、回填签发时间或用历史恢复资格创建新成交。

已向总调度报告，等待用户裁决。建议（尚未采用）：保留原授权与下一交易日语义，先验证该场景必定零成交；正向 Fill 若须实现，需明确采用权限生命周期变更。费用税费、freshness、price movement tolerance 尚无本票采用数值；仅建议 TEST 显式版本化参数、无生产默认，不视为已采用。ZERO_V1 已明确。相依合法成交路径暂停，其余独立工程继续。

## 分工与接续

Sol 负责契约、安全/金融关键规则、跨模块/PIT/事务与集成。capabilities 已核实 magpie 的 `auto/deepseek-v4.1-flash[1m]` 提供 effort=high、thinking=true；配置不证明后端能力、用量或费用。当前没有新增成交、迁移、测试验收、独审或 CI 通过声明。旧目录、历史 clone/worktree/证据保持原样。

## B 包接收与 Sol 接口适配

[B 原报告](evidence/t14-b-report.md)与平台完整结果已读取。实际子会话：<t3-thread://v2/37ccf30f-321a-441e-b13c-5cb64d355e13/thread:delegated-task:command%3Amcp%3A37c28a7c-e698-4c62-9b53-4f24cec6d8f5%3Adelegate-task%3At14-b-calendar-20261029-01>；平台 worktree `C:\Users\tanghulu\.t3\worktrees\T14-20261029-153300\t3-1d9d79a9`，最终 branch `t3/opening-candidate-parser`、HEAD=`77aa91d4f37f621a99ae7deea1b4a8e8e4f519db`、clean。仅 `execution/opening.py` 与 `test_execution_opening.py` 两白名单文件，原提交整合为 `f439db14874635a48bbef376d225599a7a0a1a7f`；两文件 Git 对象完全相同，主执行独立复跑105passed。首次 cherry-pick 因本clone缺提交者身份停止；只配置本仓库使用既有提交者身份后 continue，没有更改全局配置或重写历史。

B 自修3次：fixture引用别名、导入排序、格式；没有环境失败。它发现公共门面不导出 `MarketRecord/ExactRef`，选择手写外层校验，并将缺口交主线处理；其交付不能直接视为完整契约满足。Sol 增加 `de.application` 两项正式模型重导出，删除重复手写校验，复用完整来源契约；tick检查改精确整数比，避免Decimal全局精度影响。此为Sol接口/集成修改，不能写成B整合后始终原字节不变或零返工。

[主线适配红灯](evidence/t14-public-contract-red.txt)：72passed/1failed，拒绝已生效但错误文案预期仍匹配旧手写校验。改为匹配正式契约错误，另补Provenance组合非法与Decimal低精度用例；[相关复验](evidence/t14-opening-integrated.txt)107passed。四个源码/测试文件目标 Ruff、format、strict mypy 通过；不代替新SHA完整CI。

## Owner 端口接入与限制

新增 `test_execution_opening_integration.py`，经既有T02正式受理/发布和D&E实际 `read_snapshot` 验证精确Snapshot/Bar引用进入候选解析。使用普通周五→周一日期、显式周末休市；没有构造缩短交易日以兼容五分钟授权。仅候选解析，不形成Fill、不声称已验证授权消费。

[首轮PG原失败](evidence/t14-opening-owner-integration.txt)：1failed/2passed；新测试把Bar日期移至周一，却沿用T05 helper周六的来源可得时间，Owner正确阻断“行情早于市场事件可得”，工作流PENDING而非成功。Sol将本测试周一行情的发布/可得/观察时间一并显式移至市场事件之后；未修改Owner检查。两项既有Snapshot读取用例已通过，不因本测试fixture修正无故重跑。

[定向PG复验](evidence/t14-opening-owner-green.txt)：1passed/9.46s，`-W error`；新建本票TEST集群、迁移至head并重入、验证已有T02/T03/T04结果保存与health，正式Owner快照进入解析并精确绑定成功。只停止测试进程，外部集群/凭据/失败证据保留；没有打印秘密。当前没有新增迁移，不更改bootstrap/health/table-count。

当前代码入口为 `trading_system.execution.opening.next_opening_day` 和 `opening_candidate`，模型 `execution.next-trading-day-open@1`。调用者须先通过 D&E Owner `read_snapshot` 取得完整回执；纯函数不认证caller传入字典，不代替Owner真实性校验。候选保留Bar自己的market_at，不将日线时间冒充正式开盘时刻；返回引用不构成Authorization、Fill或Ledger写入。

当前没有Execution持久化、Fill、费用税费、freshness/tolerance、权限消费幂等/恢复的验收。完整固定base→候选独审延至裁决与主链完成后；局部测试不能替代T14完整交付，Draft PR也不申请Merge。相依路径继续等待用户裁决。

[本阶段pre-commit](evidence/t14-partial-precommit.txt)四项全部通过。`git diff --check`发现PG原失败日志两处pytest原始行尾空格，保留原件；排除该日志后其余差异无空白错误。发布前只读刷新T13合并SHA CI40836125844已COMPLETED/SUCCESS，绑定d1dd0fe；此前IN_PROGRESS陈述保留为当时状态，不倒填早期核验。

## 采用后的限定阶段实现

新增最小可用能力：`execution.assess-rejection@1` 消费精确Decision/Authorization、Plan/Action/State/Approval Policy/Mode、D&E Snapshot及Governance Execution Policy，形成append-only拒绝评估；复用T02的受理冻结、相同key重入、事务publication/outbox与恢复核验。Execution是此评估的唯一写入Owner。所有结果固定REJECTED、execution_success=false、fill_count=0、authorization_consumed=false，正向Fill继续BLOCKED；没有Order/Fill/消费/Portfolio写入口。

`ExecutionPolicy`复用现有Governance生命周期/CAS/撤销锁，逐场景明确版本、模型、费率/税率、秒单位允许年龄、相对Plan参考价的绝对偏离比例和ZERO_V1。所有字段必填，零值只接受显式声明；非法/缺失参数拒绝。费用试算用精确十进制比例、不隐藏币种舍入；age/movement精确比较，超限记录STALE_REQUIRES_REEVALUATION但不执行T15。场景数字是执行者按本轮授权提供的合成向量，不是用户逐一认可的真实规则。

正式发布前在同一事务复核T13 `authorize` 当前资格；过期/撤销/Plan冲突仅能得到拒绝，Owner完整性错误与DB错误继续阻断发布，不能伪装健康的业务成功。历史恢复只重建已发布的相同拒绝，不取历史授权创建新成交。CLI与API使用说明见[阶段入口](../development/execution-rejection.md)；CLI退出码3明确表示拒绝已保存，技术工作流SUCCEEDED不表示成交。

迁移0017新增execution.inputs/assessments/publications/outbox共4表，保留旧迁移及历史；Governance只扩既有family约束，bootstrap/health版本与两处硬编码表数同步到91。复用独立TEST provisioner，运行物/凭据在外部独立目录；只停止自建测试进程，保留集群与原失败。当前没有真实交易、收费服务、T15/T16、清理或归档。

## 本阶段验证及失败

- [单元/架构r0](evidence/t14-stage-unit-r0.txt)110passed；增加非法十进制文本、独立age/movement精确边界后[r1](evidence/t14-stage-unit-r1.txt)115passed。覆盖所有参数逐项缺失、非法单位/模型/NaN/浮点/bool/负值、显式零、精确费用、原TTL上限、下一交易日到期及零Fill。纯输入不等同Owner认证。
- [正式PG主链r0](evidence/t14-stage-pg-r0.txt)6passed/105.59s（-W error）：实际T13签发五分钟Envelope，随后仅注入下一普通交易日的观察时钟，T13当前消费端口明确拒绝过期；原issued_at/expires_at/Authorization完全不改。没有实际等待跨日、回填签发或将伪造价格发布为新成交。另覆盖有效授权仍阶段阻断、相同key并发与身份冲突、三个发布边界回滚、授权撤销后拒绝重试、Execution Policy撤销后的已发布历史恢复、未发布撤销/Owner完整性错误阻断。Portfolio Genesis保持原状，execution schema没有Fill/Order/消费表。
- [CLI/空库迁移r0](evidence/t14-stage-cli-migration-r0.txt)1failed/1passed：空库→head和重入通过；CLI测试误用仓库不支持的python -m trading_system。改用现有cli.main进程入口，不新增框架；[CLI复验r1](evidence/t14-stage-cli-r1.txt)1passed/24.09s，正式CLI保存拒绝和新进程status精确读回，退出码均3。
- 开发首轮静态问题见[原输出](evidence/t14-stage-static-initial.txt)。Sol修复普通导入/格式、logger参数名及一次测试插入位置；全库Ruff/format和strict mypy182文件已通过，最终precommit另绑候选。B原包未重新委派，B3次自修与Sol全部适配/本阶段自修分别保留，不记零返工。

完整本阶段原base→固定候选独立Standards/Spec和新SHA CI仍待执行；本段不是Premerge声明。整体T14仍PARTIAL/BLOCKED：正向Fill/权限生命周期变更未授权；真实市场与开盘时刻、真实身份/AUTO/Strict PIT/上游全链跨DB时区恢复和投资价值UNKNOWN。

最终增量[边界复验](evidence/t14-stage-boundaries-final.txt)43passed/23.24s：42项计算契约（含到期独占边界）及1项实际PG并发幂等/append-only验证。既有6项PG主链与CLI/迁移有效证据复用，未重复无关全套；[阶段precommit](evidence/t14-stage-precommit.txt)四项通过。下一步固定候选并从原base完整差异独审，CI按新SHA另核。

## R01 两轴独审完成（限定阶段）

审核固定原base `d1dd0fecb0bbc0b8e2a93008030b5977a54309b9` →候选 `c4cb3520f31031948a03e171310d42e1025c90cd`，完整39文件/3提交；不是只审阶段最后提交。

- [Standards原报告](evidence/t14-r01-standards-report.md)：PASS，硬规则0/heuristic0；[原简报](evidence/t14-r01-standards-brief.md)。平台隔离worktree t3-a32e7549，branch t3/t14-standards-review、首尾clean；实际codex/gpt-6.1-sol、Medium/default。
- [Spec原报告](evidence/t14-r01-spec-report.md)：PASS_WITH_LIMITS，0发现；[原简报](evidence/t14-r01-spec-brief.md)。平台隔离worktree t3-35c4fd06，branch t3/t14-spec-review、clean；实际模型/选项同上。

两个实现外的独立审核均亲读规范、完整diff、真实源码/测试/迁移/原始红绿灯；只读、未重跑测试。主执行已读取平台完整报告，复核所述范围及SHA一致，无待修发现。结论只支持采用后的计算/拒绝恢复阶段，不支持正向Fill或完整T14闭环。模型底层构建/Token/费用/可靠总耗时UNKNOWN。

本次收尾只保存原审核简报/报告与本段状态，代码/测试/迁移/依赖/CI配置相对受审c4cb352无变化；主执行按Git Workflow§6.1核对文本不扩大规格、授权、完成或验收声明，原两轴结论继续适用于本阶段代码。文档提交与c4cb352不是相同SHA；发布后的完整HEAD与适用性最终核对记入PR/调度回复，不冒称两位审核者已审后续文档。新HEAD CI必须独立成功后才作限定阶段Premerge结论。

模型表现与下一任务分配建议：B有候选解析实质实现贡献，3次自修；Sol承担公共接口/精度适配及本阶段金融契约/拒绝恢复，原失败均保留。
两轴Sol独审0发现，复用有效测试；配置不等于后端能力，时间/Token/费用UNKNOWN。
后续相近冻结纯局部包可继续优先评估DeepSeek High；金融关键规则/PIT/恢复继续由Sol主导。
当前不自动启动下一票；正向Fill仍需另行明确采用权限生命周期方案。
