# T14 合法 Shadow Execution Fact

## 正向 Fill 新范围正式采用（2026-10-29）

用户本轮明确授权正向Fill，原阶段生命周期阻塞解除，采用：『1) 新增版本化TEST目标开盘授权，通过显式TEST ApprovalPolicy启用跨日新版本；旧@1五分钟授权/历史记录原样，不隐式升级。新授权绑定签发时已知的exact交易日历、目标交易日/开盘时刻，绝对UTC有效期。2) 合成目标09:30 Asia/Shanghai，09:35排他截止。新Candidate/Plan/Action从正式生成起具有覆盖开盘和实际发布时刻的合法期限；历史已过期对象不得续期/修改。』

授权开发、必要TEST/CI、独立审核、Commit/Push/新PR及Premerge，禁止自动Merge/T15/T16/清理/真实服务收费；仅SYNTHETIC/TEST SHADOW。旧pending与限定阶段结论保留为历史，不用于否定本轮采用，也不倒写成先前已授权。

开工实核原clone/root一致，旧branch codex/t14-shadow-execution-fact@5f79278clean，所有旧worktree保留。PR35已MERGED至a72ca72de3e726abc2bfb4a96e5b924efd922e13；其合并后CI40871982967本轮读取仍IN_PROGRESS，不声称通过。未发现正向开发分支，已在同一clone从最新origin/main新建codex/t14-target-opening-fill，base/HEAD=a72ca72de3e726abc2bfb4a96e5b924efd922e13。不再push合并的PR35，不重复clone或主窗口，不动旧E/备份/历史.git。

接口核对：现有T05只有DailyBar，TRADED要求完整OHLC等日线字段；没有开盘独立观测及实际可得时点契约。不能将事后日线open当09:30可得。本轮最小增量拟为D&E新增独立版本化SYNTHETIC开盘观测及Owner读口（保留旧DailyBar/@1原行为）、公开已发布日历精确读口；Approval新增显式opt-in目标开盘@2，不给旧@1升级；Execution新增Fill事实与权限消费唯一约束。费用/freshness复用已采用参数，Portfolio不写入。实际实现/验收尚待，不将本声明当完成。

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

## 正向范围实现与验证（新base a72ca72）

本节是用户本轮明确采用后的新范围；上面的PARTIAL/BLOCKED、pending与阶段结论保留为历史。正向代码已实现，不从旧阶段PASS推定新范围验收。原PR35合并后CI40871982967现已核实SUCCESS，绑定a72ca72；开工时IN_PROGRESS陈述保留为当时状态。

### 实际分工与实现

[正向B原报告](evidence/t14-positive-b-report.md)已读取平台完整结果并核验：平台隔离worktree t3-054d180c，branch t3/opening-observation-contract、HEAD=46942f73f69ac88401d3196c2f666b5af79b6d6d、clean；两文件原字节整合为a1e2b4b，主执行独立81passed。原报告“独立clone”表述不作独立.git事实，实际归属按平台worktree及Git清单。平台回执magpie/auto/deepseek-v4.1-flash[1m]、high/thinking=true；1轮测试格式自修，无逻辑/环境失败。实际后端/Token/费用/可靠总耗时UNKNOWN。

Sol新增D&E开盘观测Owner发布/读取，核验原始CAS、使用/可得证据、时序、exact Instrument/Rule/Calendar及tick和T02发布/outbox，保存实际system_available_at。同一instrument/calendar开盘事件唯一，不能提交多价事后挑选；旧DailyBar/MarketRecord/Provenance契约未改。

Approval通过显式TargetApprovalPolicy启用authorization@2；旧@1类和五分钟字典无新增默认字段、不隐式升级。新签发只读取已发布且已知的exact日历，计算签发日后首个OPEN日09:30→09:35绝对UTC窗口，冻结Plan已有历史市场基底引用，不绑定未来价格。新Candidate期限在正式Decision生成前声明，PC&R生成新Plan/Action；不足覆盖截止的Plan不能签发，不修改或续期历史对象。

Execution新增独立Fill接口，消费真实Owner开盘观测，发布事务内锁定Policy/Plan/授权撤销及Action消费；真正发布前核expiry/revoke/Policy/PlanAction/State/实际来源可得/freshness/偏离。末端写完再取时检查，等待跨截止整体回滚。FillFact绑定exact PriceObservation/授权/Plan/Action/State/Mode/日历/规则/模型和费用税费事实。授权唯一消费及Mode+Plan/Action/State身份唯一，身份不含HUMAN/AUTO路径。历史仅恢复已发布匹配事实，不授予新成交。Portfolio没有写入。

0018只新增D&E两表、Execution四表，全部append-only；表数91→97，bootstrap/health与两个硬编码断言同步。旧阶段零Fill测试只适配新增表集合并断言其授权没有消费，不修改旧权威记录。入口为approval-target-policy、既有approval-human/auto显式引用新Policy、execution-opening-submit、execution-fill/status/resume，见[新版本使用说明](../development/target-opening-fill.md)。旧阶段文档保留为版本历史。

### 原始失败与适用验证

- [正向冒烟r0](evidence/t14-positive-smoke-r0.txt)1failed：Sol事件去重hash新增json调用时漏导入，未形成Fill；补导入。[PG r1](evidence/t14-positive-pg-r1.txt)10passed/114.02s，证明新签发→独立实际可得开盘观测→合法Fill、截止/迟到/撤销/缺价、并发一次消费与3处原子回滚/历史恢复。
- [增量边界r2](evidence/t14-positive-boundaries-r2.txt)2failed/3passed：两项来源恢复断言把模型规范UTC `Z` 与原始`+00:00`逐字比较；修正测试分别验证规范模型输出与原CAS字节完全不变，未改原记录或放宽时间顺序。
- [最终受影响PG组合](evidence/t14-positive-final-pg.txt)16passed/161.53s，-W error：14项正向/来源/末端截止/已知日历检查，加旧五分钟到下一交易日零Fill1项、空库/重入迁移1项。包括正式CLI新进程精确读取Fill、来源2处与Fill3处回滚、原@1授权序列化不变、Portfolio State不变。控制的是签发之后的TEST观测/执行时钟，没有回填issued_at/TTL，没有真等跨日或声称真实市场成交。
- [额外冲突](evidence/t14-positive-conflicts.txt)3passed/26.47s：实际Plan新版本、Execution Policy撤销、来源完整性错误均阻断新Fill。[HUMAN/AUTO并发](evidence/t14-positive-human-auto.txt)1passed/23.04s：同PlanAction两条独立审批路径只产生一次Fill，重入稳定。
- [值/边界/架构最终集](evidence/t14-positive-values-final.txt)128passed；[既有Approval边界/时间表示](evidence/t14-positive-legacy-unit.txt)34passed；B原契约测试81passed单独复跑。集合有重叠，不相加宣称独立用例总量。
- [precommit](evidence/t14-positive-precommit-final.txt)四项通过；全库strict mypy、Ruff/format通过。开发静态原失败保留于t14-positive-static-r0/r1/r2/r3，属于Sol普通导入/类型/格式自修，不归因B，不记零返工。

当前等待新固定候选CI及从新base a72ca72开始的完整Standards/Spec独审；本地通过不代替新范围独审/Premerge。限定SYNTHETIC/TEST工程之外，真实来源许可/日历开盘规则/身份AUTO/Strict PIT/跨全链DB时区恢复/业务价值仍UNKNOWN。无T15/T16、真实账户资金/收费或清理归档。

提交前精确暂存核对：新增原失败日志中pytest保留7处行尾空格，未改写原件；排除t14-positive-smoke-r0与t14-positive-boundaries-r2后其余本次差异无空白错误。最终precommit四项通过。正向原始代码/测试与证据全部在本新分支，不覆盖旧阶段分支。

## 正向 R01 独立两轴审核完成

固定新base `a72ca72de3e726abc2bfb4a96e5b924efd922e13` →实现候选 `37f67a31cfe56e821a29af46f4a0eb6d85380091`，完整2提交/48文件；没有借用PR35阶段结论。

- [Standards原报告](evidence/t14-positive-r01-standards-report.md)与[原简报](evidence/t14-positive-r01-standards-brief.md)：PASS，硬规范0/heuristic0。隔离worktree t3-99361cc6，branch t3/t14-positive-review，首尾clean。
- [Spec原报告](evidence/t14-positive-r01-spec-report.md)与[原简报](evidence/t14-positive-r01-spec-brief.md)：PASS_WITH_LIMITS，missing/partial0、scope creep0、实现错误0。隔离审查分支t3/t14-opening-authorization-review，首尾clean。

两位实际模型均codex/gpt-6.1-sol Medium/default，独立于开发，只读核规范、完整diff、真实源码/迁移/测试与红绿灯；没有重跑测试、写入或再委派。主执行已读取完整平台原结果并核版本/范围，当前无待整改发现。Spec确认本轮新@2、已知日历/独立开盘、末端截止、撤销/消费串行化、Plan/State与恢复边界符合授权；保留State仅Genesis v0及所有真实业务UNKNOWN限制。

本次收尾只增加原简报/报告及交付/PR状态文本，代码/测试/迁移/依赖/CI配置相对37f67a31不变。主执行按Git Workflow§6.1核对文本不扩大规格、授权或验收，原两轴结论对当前实现继续适用；文档新HEAD与受审SHA不同，不冒称审核者审过后续文档。最终完整HEAD和CI/Premerge核对记入PR及调度回执；新HEAD CI须独立成功，当前不先宣称Premerge或Merge。

模型表现与后续建议：正向B冻结值契约源码/测试原字节整合，1次格式自修；Sol金融安全/PIT/事务和集成，json漏导入、时间格式断言及静态自修原失败保留。
两轴Sol独审0发现，复用适用证据；Token/费用/可靠总耗时UNKNOWN，不按平台配置推定后端能力。
类似冻结纯局部包可继续优先评估DeepSeek High，Authority/金融关键规则/跨模块恢复由Sol主导。
本票验收之后停止，不自动启动T15/T16或清理归档。

## 正向候选 CI 迁移指纹失败与修正

b1cd760fbf96e332aed7e0982acfe16619a29aa7的[PR CI40878147157](https://github.com/Gudundun/TradingSystem/actions/runs/40878147157)及[push CI40878139198](https://github.com/Gudundun/TradingSystem/actions/runs/40878139198)均FAIL。PR CI实际1076passed/39errors，DEV health与precommit后续SKIPPED，不能报告完整通过。R01两轴原报告仍保留；本轮迁移测试适配遗漏由Sol承担，独审未检出，不写零返工或整体工程已验收。

[失败摘录](evidence/t14-positive-ci-b1cd760-excerpt.txt)限长保存首个失败及结果；完整原CI日志同时保留本clone `.git/t14-ci-b1cd760-original.log` 和上述CI远端原件，未将约2MB重复schema diff全量入Git。[本地原代码单例复现](evidence/t14-positive-migration-red.txt)1error/11.08s。

根因：T06/T07迁移保留测试把workflow/de/platform等整个schema在旧revision与head做完全指纹相等比较；0018新增的de.opening_observations/opening_outbox进入after指纹，预期新表被误当旧结构变化。governance/model_gateway两处fixture失败，portfolio_governance复用前者，共39setup errors。不是实际旧数据被重写，也不据此忽略失败。

最小修正只改tests/test_governance.py、test_model_gateway.py：表/列指纹仅精确排除上述两张本轮新增D&E表，其余旧表结构、每一行哈希和断言仍原样；新表在既有空库/重入测试单独核对存在，97表总数断言保留。没有skip/xfail、没有删除旧数据比较，没有修改运行代码、迁移、授权/价格/期限或生产参数。

[受影响复验](evidence/t14-positive-migration-green.txt)40passed/73.44s（原39项+空库重入/新表1项），-W error；[precommit](evidence/t14-positive-migration-precommit.txt)四项通过。旧正向运行代码与R01覆盖仍适用；新测试保护范围改变须补独立核验，新SHA完整CI另绑，不用这40项代替全量checks。

## CI 修正后的独立复核完成

R02两轴因Provider usage limit执行失败，未形成结论；[失败回执](evidence/t14-positive-r02-usage-failure.md)及原会话保留，不记PASS或0发现。用户Continue后，仅在原codex/gpt-6.1-sol Medium/default上各重试一次新任务，没有切Provider/模型或购买额度。

R03固定base a72ca72de3e726abc2bfb4a96e5b924efd922e13→候选d36939f0327da32b47b16179e13a5c51c857011b：

- [Standards原报告](evidence/t14-positive-r03-standards-report.md)／[原简报](evidence/t14-positive-r03-standards-brief.md)：PASS，硬规范0/heuristic0。
- [Spec原报告](evidence/t14-positive-r03-spec-report.md)／[原简报](evidence/t14-positive-r03-spec-brief.md)：PASS_WITH_LIMITS，missing/partial0、scope creep0、实现错误0。

两位实现外的独立审核均亲读R01简报报告，核src/迁移/scripts/依赖/CI未变，复用R01完整代码覆盖，并独立审完b1cd760..d36939f全部9文件增量，共同覆盖修正后版本。确认两个新de表精确过滤，旧结构/每表行哈希/断言仍保留，新表另验存在及发布/回滚/恢复；未见白名单掩盖旧记录变化或需运行代码修复的依据。只读未重跑测试，Standards无完整原日志时采用Git摘录并披露限制。主执行已读取完整平台报告及实际绑定，无待修发现；原失败不抹去，不记零返工。

本次后续仅保存失败/审核简报报告和状态，代码/测试/迁移/依赖/CI对受审d36939f不变；主执行按Git Workflow§6.1核文档未扩大规格/授权/验收，原结论继续适用于当前实现。新文档HEAD不是d36939f，最终SHA适用性与checks在PR/调度回执单独记录，不冒称审核者审过后续文档。最终CI未独立成功前不作Premerge。范围仍为单标的SYNTHETIC/TEST SHADOW、Genesis v0，真实业务UNKNOWN限制不变。
