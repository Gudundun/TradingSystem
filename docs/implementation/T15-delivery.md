# T15 Stale Action 正式返回 Reevaluation

2026-10-30 当前接续：R03 Standards PASS、Spec PASS_WITH_LIMITS，绑定8953f9b69979d4d5e5632e6920234847a44776f6；原NO_ACTION P2已由R02在c32b5df独立关闭，R01需整改及2e12ed6 CI实际FAIL（13failed/1207passed）历史保留。T15测试时钟平台前提已最小修正，运行源码/迁移/规则不改，UTC/Asia-Shanghai独立新库×两种结论4项通过；新最终HEAD CI及Premerge仍待完成。PR37既有链接/监控保留，未Merge/T16/清理归档。

## 开工声明与限定方案（2026-10-29）

来源为本轮用户直接任务，无关联 Issue；Commit/Push/PR、完整 Standards/Spec 独审和 Premerge 已授权，Merge 未授权。唯一主执行为 Sol。base/live main=`c93d8d1cb86515263b73e8486269027ac51f6344`，本 clone `D:/TradingSystem_Development/T15-20261029-222000`，branch `codex/t15-stale-reevaluation`，首次 clean、独立 .git、无 alternates、worktree 仅本 clone。平台当前会话 projectId=`mcp:9b9985b4-13d2-4f61-b743-55a843bc8f3f`，项目 workspaceRoot 和 repository rootPath 均与本 clone 一致；不以 thread 空字段推断绑定。

已读现行 AGENTS/README/invariants、实施入口/开工门、IP6D §4.22–4.23、IP6E T15/T16、ADR005/006/007、GitWorkflow、协调约定/模型能力策略、prebuild02 Owner/PIT/事务/DAG、T10/T12/T13/T14 原交付及实际源码。`src/trading_system/main` 当前不存在；Main 的 WorkflowDefinition/Run/Request/Attempt Owner 已由 `workflow` 包和 CLI composition root 实现，缺少的是正式重评路由，不是整个 Main 能力。T14 merge CI40888931939 开工查询仍 IN_PROGRESS，候选 1115pass 与独审不冒充合并 SHA 最终 CI。

必要性：T14 已发布 stale 拒绝事实，但没有正式回到 Decision/PC&R 的因果链。复用 evaluate_fill 的年龄/价格偏离计算、T02 受理/重试/lease/publication/completion 恢复及既有 Owner ports；不另造决策或权限系统。

最小闭环：Execution 只发布事实并阻断同 Action 的后续旧执行；Main 校验精确 stale 事实，建立唯一、不可变 Reevaluation，保存显式新 Decision/Construction 输入，以稳定 intake key 有界驱动两个原 Owner 工作流。新 Decision 与 Plan 必须新身份、同 subject/State/mode；PC&R 仍核当前 ExpectedBaseVersion。Main 不自动生成金融判断或权限。新 Plan 后续必须重新 Approval，不复用旧 Envelope，不延有效期或改原时间戳。不自动反向交易。

拒绝边界：只有纯 stale 拒绝事实可进入本入口。expiry/revoke/消费/缺价/不可得/来源损坏/技术失败不泛化为 stale；错误须保留。Policy 新 head 不使合法冻结旧版本自动 stale；撤销仍阻断。Plan 新 head 按已确认 ExpectedBaseVersion/current Plan 规则识别；State 仅既有 Genesis v0，不自建 State 变更或 T16。新证据须经原 Owner 发布并由新 Decision/PC&R 精确消费，不能篡改旧证据。

技术选择：沿用 PostgreSQL/SQLAlchemy/Alembic、现有 workflow schema 保存 Main 重评记录，Execution 保存 stale Action 阻断事实；必要迁移同步 revision/health/表数并比较旧结构及行。只在本 clone 和平台隔离 worktree 写入。受控 TEST 时钟不是历史 Replay。

验收：真实 Owner SYNTHETIC TEST SHADOW 链 stale → Main Reevaluation → 新 Decision → 新 PC&R Plan；重复/并发仅一个重评、旧执行阻断、撤销/到期不触发、原子回滚、提交后丢 completion 恢复、exact 输入/PIT/版本和原历史不变；新 Plan 无 Approval 时无新 Authorization。迁移/相关回归/新 SHA CI/完整两轴独审分别留证。T16 只核对交接口，不启动；真实规则/资金/账户/收费/Strict PIT/投资价值未获本票验收。

## 当前状态

规格核对完成，限定方案实施中。测试、独审、PR、Premerge 尚未完成，不声明验收通过。

## 实现与自然分工

B 为严格请求契约/身份绑定/纯函数测试内聚包，实际平台回执 magpie / auto/deepseek-v4.1-flash[1m] / high / thinking=true；[原简报](evidence/t15-b-brief.md)、[原报告](evidence/t15-b-report.md)。平台隔离 worktree `C:/Users/tanghulu/.t3/worktrees/T15-20261029-222000/t3-bc5fe4f2`，branch `t3/reevaluation-contract-tests`，原提交 `74bfdae8620a129117de6d6cc16e2664f8d20611` 两文件原字节 cherry-pick 为 `1101798`；主执行复跑77契约+30架构107passed。B失败驱动自修0轮、提交前1次整理，底层/Token/费用/可靠总耗时UNKNOWN；不能据此称整票零返工。实际Envelope无execution_mode键，保留既有TEST/portfolio SHADOW语义；原Decision身份由主执行从PC&R Plan取得，不猜测。

Sol负责金融/契约/事务/PIT/主链集成。复用原fill-result@1，默认路径不增加字段或修改历史输出；仅有新stale_base/stale_action事实时显式保存两个分类标记。PC&R当前head冲突通过PlanSuperseded（兼容原WorkflowConflict父类）明确标识；Approval保持policy→Plan→decision锁序，先排除撤销/到期，再向Execution返回Plan替代信号。其他来源完整性/撤销/技术错误不提升为纯stale。

主线简化：旧Action阻断直接读取既有不可变纯stale Execution事实，沿用Mode+Plan/Action/State效果锁；不另增Execution表或权限系统，也覆盖T15以前的历史纯stale记录。同效果后续拒绝保存stale_action标记，不改变首个触发身份；HUMAN/AUTO路径或更宽新TEST ExecutionPolicy不能绕过。原Envelope保留历史，不自动续期/撤销/消费。

Main实现位于workflow/reevaluation，命令为main.reevaluation@1。四张append-only表分别保存受理输入、正式重评、outbox、两个下游路由，首个stale事实唯一受理。新Decision/Construction是操作者显式输入；Main核同subject/BUY/exact State和新身份，先发布请求再以稳定intake key调用原Decision/PC&R。PC&R新请求cutoff在Decision完成后从实际DB时间取得并保存路由，重试原样复用；没有更新任何旧对象或延长Candidate/Plan/Envelope期限。两域仍执行原当前Policy/证据/expiry/ExpectedBaseVersion及原子DAG检查；只有同completion已发布效果才由T02恢复对账。Main不调用Approval，不产生新Authorization。

0019只新增四张workflow表，97→101，bootstrap/health及两处表数同步。T06/T07旧schema/row指纹仅精确排除四张Main新增表，保留旧表列/每行hash比较；另有0018实际Owner历史→head完整结构/行保留、新表集合、总数、health与重入验证，不默认照搬T14豁免。

入口与恢复说明见[使用文档](../development/reevaluation.md)。T16只读核对：其依赖为T11/T14，消费FillFact/费用后承担Ledger/Posting/CurrentState CAS/rebuild和HUMAN/AUTO Ledger隔离；本票无这些写入。未来State v1须由Portfolio正式Owner/当前State契约提供并在Execution事务重验，不能把Genesis测试推广为该能力完成。

## 实际失败、修复与验证（阶段记录）

- [r0](evidence/t15-integration-r0.txt)1failed：Main provenance逐字比较调用者ISO时间与模型规范化时间，修为解析原admission command后比较规范模型；仍精确核原输入、哈希和时间点。
- [r1](evidence/t15-integration-r1.txt)1failed：受控TEST未来时钟用UTC文本，而既有Decision的DB读取为Asia/Shanghai偏移，旧Owner重建文本不等；仅修测试seam返回原DB时间表示，不扩大修补旧上游跨时区。Main自有时间仍规范UTC。Decision/PC&R新增_now测试seam的生产实现仍原SELECT clock_timestamp，不启用Replay。
- [r2](evidence/t15-integration-r2.txt)7passed/130.42s，含真实Owner新Plan、并发/重复、两处Main发布回滚、丢completion后撤销旧授权的历史恢复、新输入撤销阻断和旧Action重试拒绝。
- [r3](evidence/t15-integration-r3.txt)11passed/1failed：已通过Decision/PC&R两种提交后丢completion恢复、Plan替代/撤销分类和更宽TEST Policy仍不能恢复旧Action。失败是新增Market测试两次取时导致cutoff>asof，被原契约正确拒绝；测试共用一次时钟后定向复验，未放宽PIT。
- [迁移保留](evidence/t15-migration-r0.txt)1passed/18.37s：0018真实Owner链/拒绝事实，旧97表全部结构/每表行hash不变，恰新增四表、101总数、重入/health通过。[旧指纹相关](evidence/t15-migration-legacy-r0.txt)39passed/76.33s，包含T06/T07及Portfolio Governance。
- [纯值/契约/架构](evidence/t15-values-green.txt)125passed；此前122/107集合重叠，不相加。全库strict mypy Linux/Windows各205文件通过，Ruff/format通过；开发静态原失败保留[t15-static-r0](evidence/t15-static-r0.txt)，由Sol格式自修，不归因B。新候选CI、完整独审、Premerge另核。

T14合并后[CI40888931939](https://github.com/Gudundun/TradingSystem/actions/runs/40888931939)已实际查得COMPLETED/SUCCESS，head=c93d8d1cb86515263b73e8486269027ac51f6344；开工IN_PROGRESS陈述保留为当时状态。

## 固定候选前补验

[r4定向](evidence/t15-integration-r4-targeted.txt)6passed/73.70s（11deselected），关闭r3 Market时点取值失败并覆盖剩余future-source/冲突声明和新增四类拒绝；与r3先前通过的11项共同覆盖当前17项T15集成用例，不冒称同轮完整17passed。[旧Fill回归](evidence/t15-existing-fill-regression.txt)17passed/166.23s，保持原Fill/锁/撤销/恢复/末端截止语义。

主执行自检补齐Plan替代证据：PlanSuperseded携带真正当前head的exact PlanRef，Approval在撤销/到期排除后原样传出，Execution保存stale_base_ref；Main另核该Plan的Owner历史及生成时间不晚于stale观察。不是把新head当成新权限。[分类补验](evidence/t15-plan-cause-green.txt)6passed/83.74s，覆盖Plan替代/撤销及其他拒绝，不重复全量PG。上面旧17项组合和Fill证据复用；新SHA完整CI仍须独立完成。

实时GitHub直接依赖已核：T10 PR30 MERGED (`59414b0`)、T12 PR33 MERGED (`1204aa4`)、T13 PR34 MERGED (`d1dd0fe`)、T14 PR36 MERGED (`c93d8d1`)，均为本基线祖先。PR32实际是模型能力策略，未误当T10。无关联Issue，不新建或改tracker。

当前入口限定为显式PROPOSAL→新Plan的最小单BUY闭环；不是自动选择重评结论、全品种/多State重评或Monitoring触发。旧T10的NO_ACTION入口原样保留，本新编排不冒称覆盖全部未来重评形态。真实政策/来源许可/真实身份与AUTO/Strict PIT/上游全链跨DB时区/投资价值仍UNKNOWN。模型分工B契约包与Sol金融事务集成明确，Sol的上述失败/普通静态自修保留，不称零返工。

下一步为固定base→候选完整两轴独审、PR/新SHA CI及Premerge；尚未Merge，也未启动T16/Offline Replay/清理归档。

## R01 独立两轴及 Spec P2 修复

固定base c93d8d1cb86515263b73e8486269027ac51f6344 → 候选67bf30b9468599e19ce4bd690decd15151855c13，完整4提交/42文件，两位实现外Sol均核真实隔离绑定并首尾clean，复用原测试证据、没有重跑测试。

- [Standards原简报](evidence/t15-r01-standards-brief.md)/[原报告](evidence/t15-r01-standards-report.md)：PASS，硬规范0/heuristic0；认为单BUY/PROPOSAL最小链足够，明确不覆盖NO_ACTION结束。
- [Spec原简报](evidence/t15-r01-spec-brief.md)/[原报告](evidence/t15-r01-spec-report.md)：需整改，missing/partial1(P2)、scope creep0、实现错误0。IP6D§4.12规定NO_ACTION为正式完成业务结论，§4.23重评须回Decision；旧独立Decision没有本次因果绑定，执行者自行缩减声明不足以取代该条款。

主执行接受Spec发现，不寻求缩减验收。旧Standards PASS不能覆盖Spec P2；原报告及早期范围声明作为历史保留。平台两审核各显示原run cancelled、后续run completed；这里只采用已读取完整最终报告，不从取消run或窗口状态推断验收、原因或费用。

修复复用原T10 NO_ACTION业务语义：Main命令允许decision.outcome=NO_ACTION、candidate=null、construction必须显式null；PROPOSAL仍必须精确Construction。NO_ACTION实际Thesis标的由新增Decision只读Owner端口核对，不能借无Candidate绕过原instrument；当前Decision受理/发布仍使用原Policy/expiry/证据检查。历史端口只验证不可变源和已发布Decision，不签发权限。

Main统一核对Decision Owner结果、路由内容hash、实际admission命令、run身份和生成时间的本次因果绑定。NO_ACTION成功后不创建PCR route、Plan/Action/Authorization；状态输出business_completed=true/business_outcome=NO_ACTION、精确DecisionRef，CLI成功退出。PROPOSAL只有新Plan发布后才PLAN_FORMED；PENDING/当前撤销阻断不能伪造NO_ACTION。无需新表、迁移、投资参数或规则。

[契约red](evidence/t15-r01-no-action-red.txt)1failed证明旧契约拒绝合法NO_ACTION；[修复后纯值/架构](evidence/t15-r01-no-action-unit-green.txt)112passed（79契约、3值、30架构，集合与旧125重叠）。[PG首轮](evidence/t15-r01-no-action-pg-r0.txt)4passed/1failed：正常NO_ACTION、丢completion恢复、完成后撤销与原PROPOSAL通过；并发断言错误地要求两个有界调用都立即完成，可能观察另一worker活动claim时正确返回PENDING。只改测试为最终唯一NO_ACTION，禁止无限等待或伪造成功；并补未发布NO_ACTION遇撤销的历史资格隔离。后续定向回执另记。

该P2归于Sol冻结B接口/最小范围判断遗漏，B此前准确完成所给PROPOSAL-only合同。修复由Sol修改B两文件及集成，不再声称修复后文件与B原提交对象完全相同；原67bf30b范围内原字节整合证据仍成立。没有新增DeepSeek调用或收费/Provider切换。P2当前待独立关闭，不自评Spec PASS。

[PG定向复验](evidence/t15-r01-no-action-pg-r1-targeted.txt)2passed/50.76s（20deselected）：同key并发仅一个正式NO_ACTION/零PCR，以及未发布Decision在当前Policy撤销后INPUT_INTEGRITY/PENDING、未冒充业务完成。与首轮已通过的4项共同覆盖此次受影响分支，未重跑不受影响的全库/迁移。修复后[precommit](evidence/t15-r01-no-action-precommit.txt)四项通过，全库strict mypy205文件与Ruff/format通过。旧源码/迁移保护证据按影响复用，新SHA CI及R02独立两轴另核。

## R02 完整覆盖与 P2 独立关闭

base c93d8d1cb86515263b73e8486269027ac51f6344 → 修复候选c32b5df0b79d37a236badcee4aa05c8b6c249a20，完整5提交/52文件。两位新独立只读Sol均先读R01两轴原简报报告，复用未受影响的完整4提交/42文件覆盖，亲查67bf30b..c32b5df全部18文件增量与受影响原路径；没有把增量复查写成重跑全量测试。

- [Standards简报](evidence/t15-r02-standards-brief.md)/[原报告](evidence/t15-r02-standards-report.md)：PASS，硬规范0/heuristic0。平台worktree t3-70d61212、branch t3/review-t15-r02、首尾clean。确认Owner端口、可选Construction兼容性、共享因果核验、当前与历史资格界线及最小性符合规范，不代签Spec关闭。
- [Spec简报](evidence/t15-r02-spec-brief.md)/[原报告](evidence/t15-r02-spec-report.md)：PASS_WITH_LIMITS，missing/partial0、scope creep0、实现错误0；明确R01 P2已关闭。平台worktree t3-89c9da37、实际branch t3/complete-no-action-reevaluation-review（报告正文写t3/89c9da37，主执行以平台回读为准）、首尾clean。关闭依据是同标的/精确源→Main正式重评→本次新Decision因果→NO_ACTION业务完成/CLI成功，且零PCR/Plan/Authorization；新发布仍核当前资格，历史不晋升权限。

两位平台实际回执均codex/gpt-6.1-sol/medium/default。主执行已读取完整最终报告、实际会话绑定与固定版本，无待处置发现；审核未运行测试、安装依赖、改文件或远端。工程合格不等于真实业务验收或Merge授权。

本次收尾仅保存四份R02简报/报告及本交付状态，代码/测试/迁移/依赖/CI配置与受审c32b5df完全相同。按GitWorkflow§6.1核文档未扩大规格、授权或验收，原两轴结论适用于当前实现；文档新HEAD不是受审SHA，不冒称审核者审过后续文字。最终HEAD、适用CI、live main、无冲突和Premerge结果在PR/调度实际回执中记录。c32b5df的CI40976947097/40976943302本轮查得仍IN_PROGRESS，后续文档HEAD也须独立完成CI；不能用本地结果或旧SHA绿灯替代。

模型表现与接续建议（仅建议，不启动下票）：
- DeepSeek High交付局部严格DTO/测试，原77项首轮通过、提交前整理1次；只证明给定合同内能力，底层/Token/费用/可靠耗时UNKNOWN。
- Sol负责金融/PIT/并发/事务/集成；时间表示、测试取时/并发断言自修及NO_ACTION规格漏项均保留，后者由Spec检出后Sol补齐，不称零返工。
- 两轴独审分别保留Standards PASS与R01 Spec P2，R02独立关闭；不能以某一轴或测试替代另一轴。
- T16仍需由Portfolio Owner落实Fill入账、CurrentState CAS/rebuild及HUMAN/AUTO Ledger隔离；本票仅Genesis v0，尚无State v1当前状态变更验收。复用现有精确Fill/费用/Mode与恢复边界，不能借重评改写账务或冒充Replay。

## 最终候选 CI 的平台时钟失败与测试修正

文档HEAD `2e12ed64fd1e8315b817164d88644ded83100289` 的[PR CI40977554209](https://github.com/Gudundun/TradingSystem/actions/runs/40977554209) FAIL：**13failed/1207passed，972.01s**；静态/类型/DEV迁移成功，后续DEV health/precommit SKIPPED。[Push CI40977546874](https://github.com/Gudundun/TradingSystem/actions/runs/40977546874)亦实际FAIL，不称已验收或Premerge。

[原失败摘录](evidence/t15-ci-2e12ed6-failure-excerpt.txt)保存首个完整失败与最终13项摘要，完整原失败日志保留本clone `.git/t15-ci-2e12ed6-failed.log` 及上述远端原件。11项直接报Decision/Proposal replay mismatch，另两项为同源重建失败后的恢复/完成断言；未把技术失败转换成NO_ACTION或stale成功。

复现使用全新TEST PostgreSQL、固定UTC会话、串行真实Owner链，不改旧记录：[UTC单例red](evidence/t15-ci-timezone-red.txt)1failed/21.54s，精确重现同一Decision/Proposal错误，非只靠静态推测。根因是Sol先前把未来TEST clock返回文本硬编码为Asia/Shanghai以匹配本机DB，而Linux CI实际会话为UTC；实际同一时刻入库后由UTC读回，与+08:00重建文本不等。R02两轴复用本机证据未检出这一平台前提；原PASS和CI失败分别保留，不宣称零返工。

最小修正仅 `tests/test_reevaluation_integration.py`：TEST clock在真实事务连接读取clock_timestamp的tzinfo，把**同一**未来观察时刻表示为该会话时区；不返回实际当前时刻、不改期限、不重置历史、不放宽比较。Decision/PC&R/Main/Execution运行代码、Owner、迁移、依赖和CI配置对受审c32b5df完全不变。先前NO_ACTION P2业务修复保留，CI/test覆盖适用性仍须独立核验。

新增回归UTC/Asia-Shanghai × PROPOSAL/NO_ACTION，各用独立新库，在构造所有Owner事实前设定会话时区；finally移除checkout listener，沿用原fixture只停止本测试进程并保留外部证据。[green](evidence/t15-ci-timezone-green.txt)**4passed/114.29s**（22deselected），同时验证新Decision业务完成、Plan/NO_ACTION分支及旧事实零Fill；[precommit](evidence/t15-ci-timezone-precommit.txt)四项通过。没有skip/xfail、没有改掉原失败断言，也没有全库重复本地回归。

这证明两个初始会话设置的测试兼容性，**不是**对已存在上游历史原地切换时区的恢复验收；全链跨DB时区/Strict PIT/真实业务仍UNKNOWN。采用diagnosing-bugs的真实红绿闭环，单例已定位测试时区前提，未扩大成生产时间序列化或架构改造。该修正归Sol，B未新增调用/自修，运行源码无接管重写。

## R03 测试平台修正独立复核完成

固定base c93d8d1cb86515263b73e8486269027ac51f6344 → 候选8953f9b69979d4d5e5632e6920234847a44776f6，共7提交/60文件。两位新Sol均读取R01/R02两轴原简报报告和真实源文件，复用R02未受影响完整5提交/52文件覆盖，亲查c32b5df..2e12ed6全部5文件、2e12ed6..8953f9b全部6文件增量及受影响原路径；不虚称重新运行全量审核或测试。

- [Standards简报](evidence/t15-r03-standards-brief.md)/[原报告](evidence/t15-r03-standards-report.md)：PASS，硬规范0/heuristic0。实际worktree t3-fa2bd723，最终Git/平台branch均t3/t15-r03-independent-review-1，HEAD始终匹配、首尾clean；初始Git分支短名与平台字段不同后由平台一致化，审核者未切分支或写入。确认会话timezone只作用于每例自有engine，finally移除listener，源代码和严格比较未改变，无skip/xfail/吞失败。
- [Spec简报](evidence/t15-r03-spec-brief.md)/[原报告](evidence/t15-r03-spec-report.md)：PASS_WITH_LIMITS，missing/partial0、scope creep0、实现错误0。实际worktree t3-6876f1e0、branch t3/t15-r03-independent-review，merge-base正确、首尾clean。确认clock保留同一未来instant、旧expiry/Plan/Authorization不改，两个初始session设置/两种正式结论均真实Owner链，不冒充既有历史原地切区；原NO_ACTION闭环/恢复资格仍成立。

两轴实际平台均codex/gpt-6.1-sol/medium/default，主执行已读取完整结果并核验实际绑定，无待处置发现。运行证据均为复用并结合源码复核，本审未重跑；本地4项不等于把原CI13个失败逐个重跑通过，后者必须由新SHA全量CI提供。原Standards/Spec结论、NO_ACTION P2和CI失败/修正各按版本保留，不能相互覆盖。

本次收尾仅保存四份R03原简报报告和本交付段；代码/测试/迁移/依赖/CI配置对受审8953f9b完全一致。主执行按§6.1核文档不扩大规格、授权或验收，原两轴结论继续适用当前实现；文档HEAD与受审SHA不同，最终HEAD/CI/live main/无冲突/Premerge以PR和总调度的实际回执为准。8953f9b的CI40980286177/40980279019本轮仍IN_PROGRESS，新最终文档SHA也须独立完成检查，不提前写Premerge通过。

模型表现最终补充：Sol的原范围/接口漏NO_ACTION由Spec发现并修复；Sol测试时区假设导致Linux CI失败，本机证据与R02独审均未检出，UTC红绿及R03已核修正。B按原合同的局部交付有效，修后两文件由Sol改动，不能称原对象全程未变或零返工。底层路由/Token/费用/可靠总耗时UNKNOWN。类似DTO局部包仍可评估DeepSeek High，真实金融/PIT/状态事务由Sol负责；这不是启动T16或其他票的授权。
