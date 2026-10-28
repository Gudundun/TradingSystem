# T09｜Thesis / Valuation 合成工程交付

当前接续（2026-10-28）：用户已分别明确采用VAL分轴、最小数值演示/BNE依据、最小上游币种证据增量，准确内容见[决定记录](../decisions/T09_估值语义澄清_20261028.md)。原PARTIAL输入诊断已扩展为可运行TEST Thesis/Requirement及Valuation Result→独立Branch闭环；本地修正候选通过44项定向复验，当前新范围仍待完整固定SHA独审及最终CI/Pre-merge，不能沿用原R01通过。以下保留原PARTIAL、OPEN、待决、失败及旧审核历史，不追溯改写。真实研究/估值/Strict PIT/投资价值仍UNKNOWN。

## 授权与隔离身份

2026-10-28 直接用户任务授权本票基线核对、规格澄清、不受阻工程，以及范围内 Commit/Push/PR/独审/Pre-merge Check。无关联 Issue，不自建 Issue。禁止自动 Merge、清理、启动 T10、真实模型/行情/收费服务。总调度后续明确允许本文只读切片，不批准 VAL 方案。

主执行 [T09｜Thesis与估值 主执行｜Sol](t3-thread://v1/mcp:60659259-ba03-4102-96f2-09644d093d51)；总调度 [TradingSystem总调度窗口](t3-thread://v1/000ff54b-eb7b-483d-82ec-22d819dcd53a)。平台 project `mcp:e6754aac-1a28-4051-838d-34b81975d10a` 的实际 workspaceRoot 为 `D:\TradingSystem_Development\T09-20261028-102616`，repositoryIdentity=`github.com/gudundun/tradingsystem`，autoPull=false，scripts=[]；thread 实际 branch/worktreePath 均 null，按显式 root 入口启动。实际 cwd/Git root 与 project root 一致，实际分支 `codex/t09-thesis-valuation`，初始 HEAD/base/live main 均 `edc101f171eb66063ca9b2564146c9f85b7826fd`，初始 clean。独立 `.git` 目录、git-common-dir=`.git`、无 alternates，worktree list 只有新 clone。origin=`https://github.com/Gudundun/TradingSystem.git`。

三个保护对象：`E:\ChatGPT\_Projects\TradingSystem`、`E:\ChatGPT_Projects\TradingSystem`、`D:\TradingSystem_Backups\TradingSystem-safety-20261028-101021`。本任务未在其中写入、运行测试或执行 Git 变更，也不复制旧配置、材料、环境，不重做备份。依赖由新 clone 的锁文件安装到新 `.venv`；测试新建独立外部 runtime，使用已安装 PostgreSQL 二进制，不复用旧数据库或配置。旧目录 dirty 数量/备份核验为用户提供的保护背景，本窗口不重新审计。

实际模型配置：provider=codex，model=gpt-6.1-sol，reasoningEffort=medium，serviceTier=default。平台 capabilities 已读取；DeepSeek 当前可用目录含 magpie/workbuddy/deepseek-v4.1-flash[1m]，不证明实际下游用量或免费资格。本切片涉及跨 Owner、精确证据和 PIT，由 Sol 实施，无可独立的 Fake 开发包，不为比例委派。独审单列。Token、费用和可靠总耗时 UNKNOWN。

## 读取基线与最小差异

所有原始资料从上述 base 新 clone 读取：AGENTS、README、invariants、ADR-005/006/007、project-coordination-v1、git-issue-development-v1、issue-autonomous-execution-v1、implementation README/final-implementation-spec-v1、code-start-gate、依赖图 T09、IP-6D §4.11、prebuild 02 §3.3/3.4 及所引会话规范摘录、T08 原交付/R01/R02、有效模型能力策略。T09 正式直接依赖仅 T08；T08 merge 是本票 base。实时 main 已以 ls-remote 核实；T08 合并后 CI40613305847 success 是总调度提供的已核实证据，本窗口未重跑该历史 CI。Original M0 OPEN / Formal M0 PASS NOT CLAIMED 保留。

| 原文 | 差异/边界 |
|---|---|
| [IP-6D §4.11](sources/ip-6d-final-spec-user-20261021.md#411-thesis-and-valuation) | Requirement 三项列 REQUIRED / NOT_REQUIRED / BUSINESS_NOT_ESTIMABLE，同时称 BNE 为非数值完成结果 |
| [冻结 prebuild 02 §3.3/3.4](../prebuild/02_契约与物理架构.md#34-估值六分支与无环提交) | 必要性、业务完成、技术状态分轴，UNKNOWN 不等于不需要；FAILED/NOT_RUN 不算业务完成 |
| [原来源](../prebuild/sources/会话规范摘录.md)约14827行 §4.2 Variant A | actual Snapshot/Method/Parameter/Scenario → actual run；FORMED Result 先 COMMIT 后 Branch；BNE 仅非数值 Branch；禁止 fake Result、UNKNOWN降格、技术失败充业务结果 |

**VAL-ALIGN-01 OPEN，估值相依部分 BLOCKED。** 推荐保持冻结分轴与 UNKNOWN_REQUIREMENT，把 IP-6D 三项解释为摘要；BNE 必须实际有据完成、不造数值 Result；FORMED 必须实际数值 Result 先提交再引用 Branch。此为建议，用户尚未采用，没有编码候选估值枚举、公式、模型或分支。正式数值 Method/Parameter/Scenario/假设也未取得采用依据；建议只在另行确认后使用显式合成 TEST 方法和参数，不自行选择增长率、折现率、倍数或真实投资政策。历史 source 不改。

## 独立切片与实际新增能力

原来源约3517–3555行明确 `Assessment → Input Qualification`，逐项检查 Scope、Validity、Applicability、Subject Mapping、Instrument Mapping、PIT、Missing、Stale、Conflict。该切片不依赖估值三项如何建模，已由总调度转达用户原授权范围内可实施。

新增 Research Owner 的同事务 `thesis_assessment(transaction, exact_ref)` 只读端口：只读已发布确切版本，沿现有路径重放 Snapshot/CAS/模型/Policy 历史完整性，并核对发布身份、时间与原始来源关系。Thesis Application `inspect_assessment` 通过注入端口消费，不直接读 Research 表或其他内部模块。

输出是本次实际消费内容的独立拷贝及九维诊断，`authority=false`。只检查原冻结合成 scope/time 是否精确匹配；保留缺口、冲突、exact EvidenceRefs/version、Policy、Gateway、Context/PIT 关系，零/false 不变 UNKNOWN。Subject/Instrument 映射、过期阈值、真实适用资格和下游接受均无证据时 UNKNOWN 并附原因。这里不是新的权威 InputSnapshot、ThesisVersion 或 ConsumerAcceptance，也不绕过 Workflow 发布路径。

没有新数据库表、迁移、Workflow、模型调用、业务假设、Thesis 发布或估值算法。整体 T09 尚未形成 Research→正式Thesis→Valuation 的闭环，不能报告完整 T09 或业务验收。

## 当前验证与接续

新环境 uv sync --locked 成功；跨盘 hardlink 不可用时 uv 自动复制依赖，未复制旧项目环境。初轮纯诊断+架构 38 passed，strict mypy 首次通过。新增集成测试首轮使用不存在的 GovernanceStore.revoke API，mypy 报错；这是测试适配错误，原始失败见本线程 activity，修正后证据后续追加。不把初轮失败写成一次通过。

下一项：完成真 PostgreSQL TEST 与 T08 发布/丢completion/撤销组合回归、静态检查、固定候选、独立只读审核和 PARTIAL PR。无 Merge/清理/归档/T10 授权。

最多三项限制：①VAL 语义与数值方法/参数待用户采用；②只读输入诊断，正式 Thesis/Valuation 未实现；③真实 BYD/Provider/Policy签认/Strict PIT/投资价值及用户省时均 UNKNOWN。

## 固定候选验证

候选 `dc75e44bc50cb714d784d0b7e3d20afdc383453b` 的 [原始检查回执](evidence/t09-fixed-checks.txt)：Ruff/format/strict mypy 通过，T09 纯诊断与真 PG、T08 纯核验与全部18项真 PG、架构共 **88 passed / 50.88s / exit0**。其中保留 T08 发布已提交、completion 丢失、Policy 撤销的原组合测试，未修改 T02 恢复或撤销资格。新只读测试实际验证撤销后原 Assessment 完整性及六组表数量不增加、错误版本/不存在 Ref 拒绝、实际 CAS 损坏拒绝；新诊断覆盖九维与缺口/冲突/零/false/独立拷贝。测试仅SYNTHETIC/Fake，没有实际业务模型调用。

[pre-commit原始回执](evidence/t09-precommit.txt)四项通过/exit0。入口与可运行调用示例见 [操作说明](../development/thesis-input-inspection.md)。本轮未运行本地全仓库回归；受改动范围相关测试已通过，远端全套 CI 另绑定实际 SHA，不沿用旧 SHA 绿灯。初轮新增测试错误已修，首轮1失败/19通过/54.79s与修正后结果分别保留。

封存候选仅增加操作说明、验证回执和本段，不改变受测代码/测试；独审将固定完整 base→封存 HEAD。Git author 配置缺失，已核对本仓库历史 Hou nanpeng/Gudundun noreply 身份，仅设置新 clone local user.name/user.email，没有改全局或旧 clone。

## R01 接收与 PR

已按授权 Push、创建并立即关联 [PR #28](https://github.com/Gudundun/TradingSystem/pull/28)。[T09-R01｜PARTIAL固定范围独审｜Sol](t3-thread://v1/thread:delegated-task:command%3Amcp%3A2a0cc11b-9ac1-4717-9f5f-32b629f4516c%3Adelegate-task%3At09-r01-feef4ab-20261028) 的 [完整原报告](evidence/t09-r01-report.md)已由主线通过平台全文读取，没有截断。实际原生 subagent，codex/gpt-6.1-sol、medium/default，平台隔离 worktree `C:\Users\tanghulu\.t3\worktrees\T09-20261028-102616\t3-c7307f42`、branch `t3/t09-partial-slice-review`，起止 clean，固定 HEAD `feef4abed5f931442f216610a0531312adaf6830`，base `edc101f171eb66063ca9b2564146c9f85b7826fd`。独审完整范围2提交/9文件；只读、未重跑测试、未再委派，按用户单Sol要求分别审核两轴。

**Standards PASS；Spec PASS_WITH_LIMITS；新增P0/P1/P2/P3均0。** 仅限PARTIAL只读切片，完整T09/正式Thesis/Valuation不通过本报告被宣称完成。主线已核对完整实际差异、端口/原重放路径、九维诊断与UNKNOWN、原88项命令和回执，以及未变T08组合测试，接收R01，无返工或待修复发现。

主线实时API核实feef4ab的 [PR CI40621813060](https://github.com/Gudundun/TradingSystem/actions/runs/40621813060) 与 [push CI40621780856](https://github.com/Gudundun/TradingSystem/actions/runs/40621780856) 均SUCCESS，精确head_sha/event见 [PR回执](evidence/t09-ci-feef4ab-pr.json)、[push回执](evidence/t09-ci-feef4ab-push.json)。[完整CI原日志](evidence/t09-ci-feef4ab-log.txt)证明 **488 passed / 105.56s**，同时DEV迁移/health、静态及precommit成功；这是远端全套证据，独审自身没有重跑。

主线独立比较受测dc75e44与受审feef4ab：src均`69bfec5a6518ced3a4472d9248c9c01b3890b39c`，tests均`613f582ce7b063b2558e2913788335f36fc8d784`。本次封存仅本段、原审核报告和CI原回执，不改变代码/测试/规格/授权/UNKNOWN。按Git Workflow§6.1对新增文档核对后，R01结论适用于封存的相同实现范围，不把树相等写成SHA相等，不为未变实现重开审核或本地全量回归。

## Pre-merge 核对与停止点

feef4ab的Pre-merge只读核对通过：PR OPEN，HEAD与受审SHA一致；live main仍edc101f、与审核基线相同；PR/push CI均SUCCESS；MERGEABLE/CLEAN；GitHub正式reviews=[]，独立审核为上述平台R01，二者分别记录。该版本PARTIAL切片可申请合并，未获Merge授权。封存后仍须核对其新完整HEAD及自身CI，不借用feef4ab绿灯；最终结果记录在PR和主线/总调度回复。

开发自然包实际1个：Sol只读输入切片1/1（100%），DeepSeek0/1（0%）；R01审核1轮单列，不计开发分母。测试API适配修正属原Sol包，无实现接管或独审返工。数量比例不代表Token/费用/贡献，实际Token/费用/可靠总耗时UNKNOWN。

模型表现与下次分配建议：Sol完成跨Owner/证据/PIT只读接线，首轮测试API适配错误已自修；R01未发现需修复项。没有自然独立Fake包，未为比例派DeepSeek。若本票后续语义获用户采用，仍由Sol主导契约/证据/恢复，只有冻结后可独立核验的局部包才考虑DeepSeek；此建议不启动新范围。

授权范围内无争议工程已完成，最终等待当前封存CI/Pre-merge收尾及用户估值决定。VAL-ALIGN-01和数值Method/Parameter/Scenario尚未获用户采用，正式Thesis/Valuation仍未实施；不自动Merge、不清理/归档、不启动T10，保留全部环境和失败证据。

封存格式修正：5b63172保存的原报告Markdown换行与CI日志含来源行尾空格，diff --check失败后命令仍继续提交。后续仅去除副本行尾空格、统一UTF-8/LF，没有更改报告文字、CI数据、规格或结论；平台原报告/GitHub原日志保留原格式。主线纠正命令门控，检查失败不再继续提交。

## 同日继续｜三次明确采用后的扩展范围

先前PARTIAL/OPEN/待方法及币种授权是当时历史事实，保留。本主会话随后收到用户依次明确采用：①VAL五项分轴澄清；②指定净利润×10、TEST_BASE的最小SYNTHETIC数值演示，以及指定Method/Scenario的版本化合成操作人BNE声明；③显式CNY币种证据沿T04→T08→T09的最小上游契约增量。[准确决定与边界](../decisions/T09_估值语义澄清_20261028.md)已追加，[原VAL登记](final-implementation-spec-v1.md#val-align-01估值必要性与非数值结果语义待澄清)标为CLARIFIED/ADOPTED。历史source原字节不变，没有追溯宣称此前采用。真实假设/模型/行情/收费服务、Merge/清理/T10仍未授权。

接续实际cwd/root/branch仍为本新clone和codex/t09-thesis-valuation，起点clean dcb915f，live main仍edc101f。复用已读取且未变的项目规则/T08回执/模型策略；实际Sol配置仍codex/gpt-6.1-sol、medium/default。先完成无争议Thesis/Requirement路径，固定418418a中保存采用决定、T02实际输入/记录/发布/Outbox和测试；首轮真PG11passed/51.45s，纯诊断/记录/架构55passed。其后再扩展数值/币种/BNE，前轮R01及Pre-merge不覆盖新代码。

必要性：旧切片仅内存诊断，不能证明输入落库、正式Owner记录或跨提交恢复。新增Thesis实际InputSnapshot/版本及ValuationRequirement，均经T02发布；假设与必要性为带actor/理由/exact依据的显式TEST声明，truth=UNVERIFIED，Thesis Validity/Readiness/Conclusion/ConsumerAcceptance分别UNKNOWN，不把缺Result或未运行推成NOT_REQUIRED。

新extractor_version显式opt-in `byd-text-pdf@2`解析文档级金额币种及page/start/end/quote，默认@1保持原输出；新币种来源每次读取在D&E Owner按原CAS字节/解析版本重放，与获批准Candidate及StructuredEvidence相等核验。FrozenContext沿原容器保存实际版本化成员，无新默认元数据。Research新增model-input@2 / Method `exact-financial-currency-projection@2` / Assessment@2，经本地Fake候选到精确currency/value Claim；旧@1算法、Envelope和历史Snapshot按旧Method重放不补currency。币种属于同一exact StructuredEvidence文档的金额单位元数据，仅该文档金额适用；不从unit推币种、不换算。

Valuation固定本次采用Method/ParameterVersion/Scenario，不建方法注册器。T02执行操作保存实际输入与执行记录，正数net_profit/current VALUE及同exact EvidenceRef的显式CNY Claim、已知金额单位才保存数值Result；独立finalize操作另存实际输入，读取已提交Result后才保存FORMED Branch。BNE只接受固定声明文字/kind/版本化Ref/actor/理由/指定Method/Scenario/actual Assessment与EvidenceRefs，保存绑定实际输入的声明，经应用核验再非数值Branch，不造Result。失败只留下T02真实Attempt/诊断；未运行/UNKNOWN必要性记录不造业务完成或模型运行。

新迁移0009_thesis（5表）、0010_valuation（7表）只写Thesis/Valuation Owner schema，append-only；旧迁移不修改。两个旧总表数断言按实际48→60适配，保留精确断言。新增入口thesis-submit/status/resume、valuation-submit/status/resume、valuation-finalize/status/resume复用原CLI与T02，不发起模型或来源请求；Research所用Gateway仅已有本地Fake。

开发中失败保留于主窗口activity：新增valuation_infrastructure.py文件名不符合既有architecture guard的infrastructure路径规则，已移到thesis/valuation_store/infrastructure.py而未放宽守卫；Fake旧测试原将@2当非法，新增合法@2后该反例改为@999，不删断言；旧模式纯测试复验367passed/149deselected。首轮类型/行宽及Windows脚本读取默认GBK错误均由主线最小修正。真实投资价值/StrictPIT/Policy人类签认仍UNKNOWN，新闭环尚待以下固定验证与独审，不以代码/状态对象宣称完成。

新币种链首轮[完整失败回执](evidence/t09-phase3-initial-pg.txt)15failed/29passed/1error/227.83s：14项新估值测试误用已存RAW文档身份，T03正确拒绝不同PDF覆盖；另有旧T08短租约到期/一次连接错误，未放宽T02或删除旧测试。新的合成PDF改在独立TEST库走正式T03 intake，同一PDF可在同库按真实RAW去重及StructuredEvidence新版本继续，内容变化的反例使用不同TEST库。一次外部目录父路径未创建导致测试FileNotFoundError，[回执](evidence/t09-source-isolation-recheck.txt)保留；补parents后[首次FORMED真链](evidence/t09-formed-first-recheck.txt)1passed/22.14s，实际result=100.00 CNY/元，另连接先读到Result再独立finalize，精确对象/Workflow IDs在回执。测试数据安排错误不是放宽来源边界的理由。

初轮私有子进程[调试回执](evidence/t09-phase3-debug-pg.txt)1error/32.26s；原始日志外存于本票独立runtime/raw-receipts，提交副本统一UTF-8/LF并去行尾空格，私有测试凭据值已脱敏（初轮完整失败副本4处），保留异常类型、语义和失败数。没有提交数据库凭据或改原source。新增纯测试后383passed/170deselected/13.66s、静态通过；最终固定SHA证据随后单列。操作入口见[Thesis与Valuation](../development/thesis-valuation.md)。

固定d32930c的[范围组合原回执](evidence/t09-full-slice-fixed-checks.txt)为**5failed/205passed/444.03s/exit1**，不报成通过；[同期precommit](evidence/t09-full-slice-precommit.txt)四项通过。205项包含实际FORMED、执行/finalize已发布+completion丢失+Policy撤销、UNKNOWN/NOT_REQUIRED不造Branch、历史@1保持原样、BNE错绑定拒绝、Thesis持久/恢复、旧T04锁时间及T08组合等。五项失败分别为：新currency元数据误沿旧必填字段规则导致缺币种/BNE反例在T04拒绝（两项）；新CLI inspect错误读取Attempt的run_id；新增源损坏测试错误读取Evidence.storage_key；旧T04失败注入stub不接受新增version关键字。

集中修正：currency只在新@2作为可缺元数据，缺失/歧义保留定位matches及UNKNOWN，非法代码UNKNOWN/value=null，不发currency Claim、不影响原金融必填校验；计算仍必须同EvidenceRef显式CNY。CLI改沿Attempt→Request取得run_id；测试沿RAW artifact取得storage_key。旧@1仍调用原extract_pdf(content)形状，新@2才传version；新增默认字段序列化排除@1，保持升级前旧key的输入形状，并补实际旧形状intake复用测试。没有放宽旧T04或T02规则。新增反例/旧模式相关纯测试122passed/3.45s，Ruff/mypy通过；范围内失败将在新固定SHA复验，不重复无变化的205项本地测试，最终CI另核全套。

## 完整范围修正候选与新独审准备

固定 `f445bb271de2ff947806ceb1115cb9b6c6e065af` 的[定向原始复验](evidence/t09-corrected-fixed-checks.txt)：**44passed/85.01s/exit0**，包含全部5处失败修正、三种金额币种纯反例、实际BNE/无币种拒绝、CLI重启读取/append-only、源字节损坏拒绝、T04失败stub兼容、旧intake原key复用及架构检查。此前d32930c的205项未失败且未受修改影响的证据分别复用，不把本次44项说成本地全套重跑。原FORMED与执行/finalize撤销恢复测试在205项范围，代码实现未变；最终远端完整CI另核精确SHA。同期Ruff/strict mypy通过，[修正候选precommit](evidence/t09-corrected-precommit.txt)另保存。

已Push f445bb2并立即关联原[PR28](https://github.com/Gudundun/TradingSystem/pull/28)，标题/说明改为本次合成闭环，明确三次采用范围、旧@1兼容、新@2币种、非数值/失败边界、原始失败和新审核/CI待完成。旧R01/Pre-merge仅原PARTIAL；新审核固定base仍edc101f，覆盖新增全部实现与原始证据。旧main/两个保护路径/备份始终无写入，外部TEST日志/数据库保留。

自然开发包计数仍为连续Sol主包1个（含用户随后解锁的同票实现、测试修正）；无真正可独立验收且收益足够的Fake/currency局部包，不为比例委派DeepSeek。审核每轮单列。代码实现不等于工程独立验收或真实业务完成，当前只等待新审与CI收尾，不启动新票。

## CI d6e00d2失败与最小迁移验收修正

[远端CI40633447555](https://github.com/Gudundun/TradingSystem/actions/runs/40633447555)在固定d6e00d21失败：526passed/3failed/28errors/151.51s，静态检查通过；[失败摘要](evidence/t09-ci-d6-failure-summary.txt)保留。根因是新增0009/0010迁移后，platform健康检查仍要求0008_research；两处空库迁移测试的表数也仍为48。此前文字声称两处已适配与实际文件不符，以本轮实际差异纠正。健康检查现精确要求0010_valuation，两处精确表数为60，未放宽健康检查、市场功能或隔离规则。

初轮本地复验在修正健康基线和postgres表数后为[1failed/32passed/64.12s](evidence/t09-ci-migration-initial-recheck.txt)，余下一项正是市场空库48表断言；随后修正该断言。外部独立TEST runtime，未触及保护目录；停止仅测试自有服务，环境/证据保留。[precommit四项通过](evidence/t09-ci-fix-precommit.txt)。最终复验结果随后追加。

T09-R02全文独审固定d6e00d21，但平台运行因账户usage limit终止，未产生Standards/Spec结论。该失败与代码finding分开记录；旧R01仍只覆盖PARTIAL。原Provider/model/options不变，不购买额度、不切换路由。代码修正后的新固定版本须新delegate独审及Pre-merge；当前不宣称完整工程验收通过。

最终三处修正同树本地复验：[Postgres迁移/健康与整个市场集成文件33passed/62.17s/exit0](evidence/t09-ci-migration-final-recheck.txt)。两次升级head、空库、健康正反例及原先28个夹具错误涉及的市场测试全部通过；Ruff/format/strict mypy与precommit通过。live main仍edc101f。此回执只证明对应范围，新远端全套CI与新固定SHA独审分别待核。
