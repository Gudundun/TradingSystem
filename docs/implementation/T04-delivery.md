# T04｜经过核验的财务 Evidence 与 Context freeze

## 当前质量与交接结论

R3固定 `284163fa33f2ef92f1304735f71cc31ee7aaa288` 独立只读审核：**Standards=PASS；Spec=PASS_WITH_LIMITS；F1=CLOSED，无新的范围内P0/P1/P2。** 通过范围仅为本轮批准的合成PDF工程闭环；真实PDF、当前解析用途、真人业务Verification、Gate A、真实Strict PIT与实际价值继续UNKNOWN。完整[R3报告](evidence/t04-r3-report.md)及实际复核见文末。

规划/代码实现/合成工程验收已完成，真实业务功能完成与使用价值未获证明。[PR #22](https://github.com/Gudundun/TradingSystem/pull/22)已关联本T3主窗口，等待用户merge决定；不merge、不T05、不清理或归档历史。最后收尾只更新本文件和R3报告，代码/迁移/测试/依赖与受审版本一致，实际最终HEAD以PR及Git为准。未监控CI；最终远端检查状态由本轮收尾核对单独报告，不把独立审核等同GitHub人工Approve或CI。

## 开工声明（2026-10-26）

来源：本轮直接用户任务，无关联 Issue，不创建 Issue。唯一主执行窗口为 `mcp:ab8d9937-c9c8-4c65-91ea-132625594403`；实际绑定 `C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t04-verified-pit-evidence`，分支 `codex/t04-verified-pit-evidence`。开工 HEAD/base/live main 均为 `1df1eebfe0ab27dfd3c784a0dea0bf23067a7ac3`，初始 dirty 为空；T03 已合并，树预期 `2c2cb433f45fb92b0123254efe6281cf1f14824d`，另用 Git 核验。不读取旧主目录 dirty 资料。

授权：本票 worktree、编码、TEST 数据库迁移与测试、Commit、push、PR、独立审核及范围内修复，直到通过独立审核的 PR 等待 merge 决定。不 merge main、不 force/reset/clean、不删历史分支/worktree、不启动 T05、不做生产/交易/新架构/未经批准付费调用。

输入：本 base 的 AGENTS、README、invariants、implementation README/final spec、IP-6D §4.3–4.6/§4.10/§5.1–5.5/§5.9–5.11、IP-6E T03/T04、ADR005/006/007、两个 Git/执行 Workflow、prebuild01/02 及本票 Context 条款、T03-delivery、真实 D&E/CAS/Workflow 代码。Main/Workflow 原文缺失债务不推定恢复。

允许路径：`src/trading_system/de/**`、承接0003的本票 migration、`tests/test_extraction*`/`test_verification*`/`test_research_context*`及合成 fixtures、`docs/development` 本票说明、本文件、`evidence/t04*`；CLI、health revision、迁移测试预期及依赖锁仅作必要最小适配并说明。源规范/旧证据只读。

最小方案：复用 T02 本地 capability/fenced publication，D&E 独占写入；使用成熟 PDF 文本解析库，仅处理窄财务字段，不用 LLM/OCR。RAW 精确 ref 与原件 hash → immutable candidate（原文、两期值、报告同比、单位/期间/页位、失败与缺失状态）→ deterministic validation → 显式人工决议（candidate/hash/actor/时间/决议绑定）→ Structured Evidence → 精确 Context。单独保存解析用途依据，不扩大 T03 的四项用途。真实人工决议必须由用户执行；合成测试 actor 明显标记，不作真实签认。更正追加版本、旧记录保留；未知时间拒绝严格 PIT。

最小验收：真实 PostgreSQL TEST 空库/0003增量/重复迁移与T02/T03身份保留；合成PDF经正式Workflow/CLI闭环；缺失/未披露/NULL/失败/0/false；损坏/替换原件、单位/期间/来源；未核验/校验失败/过期/绑定冲突拒绝；拒绝追溯、更正历史；精确Context与未来/未知可得时间反例；原子发布/响应丢失恢复；静态检查与固定SHA独立只读 Standards+Spec审核。

UNKNOWN/停止点：本worktree未定位到已提交真实 BYD PDF；真实解析用途、Gate A、Strict PIT实证、真实人工确认、下游consumer、价值均 UNKNOWN。合成工程PASS不能消除这些未知。冻结Owner/Contract/PIT冲突暂停相依部分。开工时因费用证据不足暂停DeepSeek；随后用户直接指定既有Magpie入口并授权本票调用，替代原official路由选择；不购买/充值/升级/改配置，明确新增费用要求才暂停。无可靠Token/费用/总耗时证据则UNKNOWN。

## 子任务与模型分工表

| 可验收开发工作包 | 实际 model/provider/options/taskId | 状态及解决问题 | Commit/测试/PR | 失败/重写/限制 |
|---|---|---|---|---|
| 窄抽取、校验、人工核验、Structured Evidence、Context与集成 | codex/gpt-6.1-sol; reasoningEffort=medium, serviceTier=default; 主窗口见上 | 实现及合成工程验收完成，R3限域通过 | cc51817主链；1a5ac4d/712f70c修正F1；见下方各SHA测试 | 修正主线adapter/列序和F1两部分；真实材料与业务核验UNKNOWN |
| 独立合成PDF fixtures与局部边界测试 | magpie/auto/deepseek-v4.1-flash[1m]; effort=high, thinking=true; taskId见下 | 完成，Sol已读全部diff并复跑验收；真实中文PDF字节与81局部用例 | 原284a42c；精确cherry-pick 0eb4ccb；81 passed | 未重写副线交付；提出主线adapter问题由Sol修正。路由设置不证明底层/免费/Usage |
| R1独立Standards+Spec审核（不计开发分母） | codex/gpt-6.1-sol medium/default；完整taskId见R1段 | 已查完整25文件，Standards=FAIL / Spec=FAIL，发现F1/P2 | 受审bbb608c；[报告](evidence/t04-r1-report.md) | 无P0/P1；不写入/安装/重跑；F1由Sol修正 |
| R2独立复审（不计开发分母） | codex/gpt-6.1-sol medium/default；完整taskId见R2段 | 已查完整30文件，Standards/Spec均FAIL；TTL部分修复，F1系统时间残留OPEN | 受审ae432d8；[报告](evidence/t04-r2-report.md) | 无新增P0/P1；不写入/安装/重跑 |
| R3独立复审（不计开发分母） | codex/gpt-6.1-sol medium/default；完整taskId见最终验收段 | 完整34文件及错误路径/证据；Standards=PASS / Spec=PASS_WITH_LIMITS，F1关闭 | 固定受审284163f，代码712f70c | 无新P0/P1/P2；不写入/安装/重跑，不代表真实业务通过 |

已完成且主执行验收的自然开发工作包：Sol 1/2（50%），DeepSeek 1/2（50%）；主链工程自检完成，独立质量审核另记。审核不入分母，比例不表示Token/耗时/贡献。没有按文件、Commit或工具调用拆任务。可靠Token/费用/总耗时 UNKNOWN。

DeepSeek taskId：`node:delegated-task:command%3Amcp%3A155392a2-539b-4e52-b744-b1a8bfb29602%3Adelegate-task%3At04-synthetic-fixtures-magpie-r1-20261026`。实际独立 worktree `C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-2286d0f1`，branch `t3/t04-synthetic-pdf-tests`，base `6bbc774e1e7ce9674b745f30c1c4a57eb868ed7e`，交付 `284a42c2af0442ba0827178bfabdf9730bc635f9`。返回 provider/model/options 与指派一致；只新增四个白名单文件，无源代码/依赖/文档修改。原提交的 Claude Code co-author trailer 是调用 harness 的提交元数据，不作实际下游模型证据。主线于0eb4ccb整合，副线无PR/push，无新增模型调用或子委派。

## 实际新增能力与边界

相比 T03 只验 envelope/hash 并发布 RAW metadata，本票会从 CAS 中的真实 PDF 字节读取文字层，产生六类可核候选；不是用户手填财务JSON，也不调用LLM。确定性校验可失败并保留候选；只有显式人工动作才能晋升。TEST仅接受 `TEST:`/SYNTHETIC_TEST，真实HUMAN动作必须由用户亲自执行，当前没有真实签认。拒绝保留决定，更正追加新候选/Structured版本，过期/被替换/绑定冲突/FAIL不能晋升。实际PDF未知，当前窄格式适配与合成工程证明分开。

正式入口 `system financial-submit / financial-status / financial-resume`；用法、action JSON、来源用途、时间与更正限制见 [verified-evidence.md](../development/verified-evidence.md)。精确成员进入不可变 `ResearchContextRef`，保留RAW/来源/候选/人工决议/版本/可得时间与coverage；SYSTEM_AVAILABLE与MARKET_AVAILABLE分别取实际记录，无证据时拒绝，历史重建标backfilled，不称真实StrictPIT。event_time/valid_from未知保留NULL，报告期间、published精度、ingested/created/两种available时间分别保存。

所有业务写入仍在T02租约围栏事务中，Result/Publication/T04 Outbox原子提交；不引入第二个调度器。T04 Outbox目前只持久发布，无投递器/下游消费证明。当前更正范围是同一RAW的抽取/核验新版本；T03仍拒绝同公告更换原始字节，未擅增真实公告更正接收机制。

## 最小跨路径调整

- `cli.py` / `financial_cli.py` 是必要装配与本地操作入口，注册既有T02 capability；业务Owner仍是D&E，Workflow代码未改。
- `pdf_adapter.py` 隔离唯一pypdf调用，架构守卫只允许这个准确adapter路径；没有放宽其余业务模块依赖。生产依赖新增pypdf，DEV新增reportlab生成合成字节，uv.lock精确锁定；没有OCR/模型/外部服务。
- health revision更新0004、迁移表数预期16→23；保留原空库测试。新增migration仅expand，七张表及拒绝覆盖/删除的历史触发器，不修改0003或旧证据。
- T04集成复用现有provisioner创建单独TEST实例，因T03 envelope与T04文字PDF不同，不能清除原库或伪造同一文档身份复用；本测试实例结束后只停止自己创建的进程，保留全部数据库/历史文件。未删除branch/worktree。

## 工程验证与回执

受测代码固定于 `cc51817`，后续 `bfa1e10` / `6fb0cba`只改测试实例停止/命令回执；`6e4714d`补充精确时间轴字段，针对完整CLI重验。不是把旧回执冒充新SHA全量测试。

| 实际检查 | 结果与范围 | 原始回执 |
|---|---|---|
| Sol复跑DeepSeek局部交付 | 81 passed / 2.24s，0eb4ccb；实际PDF字段随字节变化，页位/单位/期间/空值/0/false/错误PDF等 | 本窗口工具原始回执；后续组合回执亦覆盖 |
| 合成抽取/集成/架构 | cc51817，117 passed / 24.73s，exit0 | [t04-engineering-tests.txt](evidence/t04-engineering-tests.txt) |
| 真实TEST空库→head→重复迁移，health/隔离、T02链、T03接收/并发重复/事务恢复 | cc51817，8 passed / 13.86s，exit0；专用runtime-v1，57401 | [t04-pg-empty-regression.txt](evidence/t04-pg-empty-regression.txt) |
| 增量0003→旧T02/RAW实际发布→0004→重复，精确回执保留；完整CLI/关键反例 | 6fb0cba，17 passed / 23.68s，exit0，含实际命令/退出与精确Ref | [t04-final-integration.txt](evidence/t04-final-integration.txt) |
| Ruff check/format、mypy、TEST health | 6fb0cba，exit0；revision=0004_verified_evidence | [t04-static-checks.txt](evidence/t04-static-checks.txt) |
| 补充时间轴后的合成CLI闭环 | 6e4714d，1 passed / 17.66s，exit0；原始命令及Ref见回执 | [t04-time-axis-cli.txt](evidence/t04-time-axis-cli.txt) |

反例覆盖：缺失/失败/未披露/NULL/UNKNOWN/0/false；损坏或替换原件；错单位/列顺序/报告身份/期间；未核验/FAIL/过期/替换/actor或hash绑定冲突；拒绝追溯、更正保留旧Context；未来或未知market/system available_at；exact member不存在/版本错误/父Context请求不匹配；候选、核验晋升、Context三种发布的Outbox前回滚、响应丢失恢复。过期低层反例在真实PG事务中注入明确测试时钟；FAIL晋升反例明确注入解析器故障，malformed真实PDF字节的解析失败由局部测试覆盖，不冒充真实业务故障。

早期检查曾失败：静态行宽/导入和mypy提示已修；最初集成读T02多行输出时JSON Extra data，改读首条业务JSON；缺member由T02恢复标INPUT_INTEGRITY而非抛出，修正测试为核对明确阻断且无发布。完整早期失败现场在本窗口T3工具历史，以上摘要不冒充原始失败文件。没有改T02来迎合测试。未无故重跑T02/T03全量验收、未运行生产/真实来源/真实人工GateA/备份全演练/下游consumer；相关UNKNOWN保留。

## 当前交接与远端

开工和发布前实际root/branch均一致，Git核验base tree确为 `2c2cb433f45fb92b0123254efe6281cf1f14824d`。首次发布前live main为1df1eeb，无本分支既有开放PR。已push并立即关联 [PR #22](https://github.com/Gudundun/TradingSystem/pull/22)，首个发布HEAD为bbb608c；首次CI读取两项quality为IN_PROGRESS，未watch/轮询。R1审核FAIL后继续范围内修正；下一动作是修正/证据push、新固定SHA独立复审。当前未宣称独立审核PASS，不merge、不启动T05。

最多三个主要限制：①真实PDF/用途/人工GateA/StrictPIT/实际价值UNKNOWN；②窄文字表格式，扫描和未知真实版式不适配，原公告更正接收未扩展；③D&E Outbox尚无下游消费。使用反馈、投资效果、可靠费用/Token/总耗时UNKNOWN。缺真实业务输入不阻断本轮合成工程PR，但不能放行业务。

## R1发现、修正与R2输入

独立R1 taskId `node:delegated-task:command%3Amcp%3A155392a2-539b-4e52-b744-b1a8bfb29602%3Adelegate-task%3At04-independent-review-r1-bbb608c-20261026`；实际codex/gpt-6.1-sol medium/default，独立worktree `t3-1f99be45`，branch `t3/review-t04-pit-evidence`，HEAD bbb608c，开始/结束dirty为空。已读取完整返回、核对绑定与发现；[原始报告](evidence/t04-r1-report.md)和[原始审核简报](evidence/t04-review-original-brief.md)原样保存，不把聊天完成当通过。Standards/Spec均FAIL，唯一F1/P2：等待D&E锁后继续使用dispatch旧now，可在候选过期但T02租约仍有效时晋升，并把系统时间记早。主执行认可此控制流反例；没有把真实业务UNKNOWN当失败理由。

Sol于 `1a5ac4d023d9ede4802fbcd4041c027ff34a9d23` 最小修正：取得D&E锁后重新核对候选和CAS输入，完成查询/校验后取PG `clock_timestamp()`检查有效期并记录晋升时间；Outbox写入后再次校验候选TTL，覆盖后续写入等待并整体回滚。候选创建和Publication记录亦采用对应工作后的服务器时间。T02、公共Contract、migration、解析算法、模型与依赖均未改。已确认的历史发布恢复只对账，不因后来过期改历史。

新增真实PG反例通过正式T02 store.publish入口：独立事务持RAW advisory lock或Outbox表锁，发布方到达锁时未过期，释放锁时已经过TTL但尚未越过租约；确认HumanVerification、StructuredEvidence、Result/Publication均无部分发布。另一个未过期等待成功案例确认系统时间不早于锁释放。替换旧的仅注入未来时间的过期测试，不再把该旧证据当作等待覆盖。

- 修正前：在bbb608c生产代码上新增真实RAW锁反例，`DID NOT RAISE ValueError`，1 failed / 21.34s、exit1，实证旧代码可晋升；[完整红灯回执](evidence/t04-r1-red-lock-wait.txt)。测试文件为新反例，非声称bbb608c本来包含该测试。
- 修正后预检：3个锁等待目标用例通过（T3工具原始回执），随后固定1a5ac4d正式运行受影响集成+Architecture：38 passed / 36.27s、exit0；含19项集成、19项架构，以及旧T02/T03真实增量发布保留。无须重跑未变的抽取/空库/全T02/T03；原证据按旧SHA复用。[原始命令/退出/等待时间/精确CLI引用](evidence/t04-r2-checks.txt)。
- 1a5ac4d Ruff check/format/mypy全部exit0，[回执](evidence/t04-r2-static.txt)。没有安装、真实材料处理、业务HUMAN签认、生产或额外模型调用。

开发包计数仍Sol1、DeepSeek1各50%；R1发现修正在原Sol主链包内，不拆新包提高数量。DeepSeek交付没有重写，R1独立审核单列。R2须新delegate/new clientRequestId、固定新HEAD完整base范围并重点核查F1；不send旧审核child续审。F1独立关闭、PR最终质量与最新远端状态尚待R2，不预先声称PASS。费用/Token/总耗时继续UNKNOWN。

## R2残留发现、修正与R3输入

R2 taskId `node:delegated-task:command%3Amcp%3A155392a2-539b-4e52-b744-b1a8bfb29602%3Adelegate-task%3At04-independent-review-r2-ae432d8-20261026`，实际codex/gpt-6.1-sol medium/default，worktree `t3-bff9f473`、branch `t3/t04-r2-independent-review`、固定ae432d8，开始/结束clean；完整返回及平台绑定已读取。[R2原报告](evidence/t04-r2-report.md)原样保留。Standards/Spec仍FAIL，仅同一F1残留P2：RAW锁及Outbox跨TTL拒绝已有闭合证据，但Outbox等待成功、未跨TTL时仍保存等待前系统时间，等待期间cutoff可误收。主执行认可，上一轮只处理了RAW后的时间及晚期TTL，没有覆盖后续正常写锁等待的可得时间；不是因真实业务UNKNOWN失败。

Sol在 `712f70c03cdf71d0047bee15b63c1e304293f0d3` 修正：新发布先用固定排序取得本动作实际写入业务表及Result/Publication/Outbox的 `ROW EXCLUSIVE` 表锁，维护锁等待在确定任何业务系统时间之前完成；随后仍按RAW advisory lock/输入核验后刷新时间，并保留最终TTL检查。普通发布的ROW EXCLUSIVE互相兼容，不引入全局发布串行器或新调度。只改原D&E实现/受影响测试/说明；无T02、contract、migration、解析算法或依赖修改。

真实PG正式T02入口复验覆盖：RAW/Outbox跨TTL但未跨lease均拒绝且无部分发布；RAW/Outbox未跨TTL成功等待均保存不早于锁释放的数据库列和JSON时间；等待期间cutoff的SYSTEM_AVAILABLE Context均拒绝，无Context发布。与R2提出的残留反例直接对应，不仅检查metadata字符串。

- 修正前 ae432d8生产代码＋新增Outbox成功等待/Context反例：实际 saved `23:35:42.859106` < waiting cutoff `23:35:42.866336` < release `23:35:42.967973`（+08），Context误收，1 failed / 12.36s、exit1。[完整红灯回执](evidence/t04-r2-red-outbox-time.txt)。
- 修正后固定712f70c，受影响集成+Architecture：39 passed / 36.41s、exit0（20集成+19架构）。Outbox成功等待 saved `23:38:08.034902` > release `23:38:08.026992` > waiting cutoff `23:38:07.914700`，并且历史cutoff拒绝；RAW成功等待亦同。[原始命令/退出/精确引用/四种等待回执](evidence/t04-r3-checks.txt)。
- 712f70c Ruff check/format/mypy全部exit0，[回执](evidence/t04-r3-static.txt)。未变的空库迁移/解析算法/全T02/T03采用原SHA范围证据，不无故重跑。

修复仍属原Sol开发包，不增开发包计数：Sol1/2、DeepSeek1/2各50%，审核另列。R1/R2失败、两次红灯与对应修正全部保留，不把旧PASS回执覆盖失败。F1尚需新delegate/new clientRequestId的R3独立判断；不send旧child续审，不宣称已关闭。真实业务、费用/Token/总耗时UNKNOWN、窄格式和无consumer限制不变；不merge/T05/cleanup。

## 最终独立工程验收与停止点

R3 taskId `node:delegated-task:command%3Amcp%3A155392a2-539b-4e52-b744-b1a8bfb29602%3Adelegate-task%3At04-independent-review-r3-284163f-20261026`。已读取完整返回及平台会话信息，实际codex/gpt-6.1-sol、reasoningEffort=medium、serviceTier=default，独立worktree `C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-a3efc137`，结束branch `t3/t04-r3-independent-review`，固定HEAD 284163f，开始/结束clean。报告记载开始临时branch `t3/a3efc137`、结束与T3 branch一致，审核者未执行Git写入、期间目录和HEAD未变；主执行已只读复核结束branch/HEAD/clean。分支名称变化原因未另行推断，不替代固定SHA证据。

[R3完整报告](evidence/t04-r3-report.md)已原样保存。Standards=PASS，Spec=PASS_WITH_LIMITS；后者明确指批准的合成工程范围通过，不抹去真实业务UNKNOWN。F1两部分均关闭：RAW/后续写锁等待跨TTL拒绝，以及正常Outbox成功等待后系统时间和历史Context边界；无新增范围内P0/P1/P2或其他待修工程发现。主执行对照实际固定代码、39 passed原始回执和列/JSON/Context断言独立核对后接收，不因聊天completed直接验收。

受审完整base→284163f共34文件；R3确认 `ae432d8..712f70c` 只有D&E实现/受影响测试/说明3文件，`712f70c..284163f`只有文档证据5文件。最后收尾仅本交付文件和R3报告，无代码/测试/迁移/依赖修改；不为保存报告重复测试或再次委派。最终提交后执行精确diff确认这一边界，并将实际HEAD/PR/远端状态主动通知总调度。

实际工程入口仍为 `system financial-submit / financial-status / financial-resume`；新能力从真实合成PDF字节形成可核候选、显式模拟人工决定、版本化Structured Evidence及准确Context，不是手填财务值。保留T02/T03身份、发布与恢复边界；Outbox持久发布无consumer。真实HUMAN动作从未执行，用户仍须亲自完成实际业务核验；本轮不补真实材料或实际投资效果。

最终开发包统计：Sol 1/2=50%，DeepSeek 1/2=50%，原副线交付无重写；两轮F1修复计入原Sol包，R1/R2/R3审核单列不入分母。比例不表示Token/时间/贡献率，实际下游路由/费用/用量/可靠总耗时UNKNOWN。R1/R2失败记录和红灯原始现场保留，不改写历史为一次通过。

本票已到批准终点：**通过独立审核的PR等待用户merge决定**。按用户明确禁止merge/main和后续票授权边界停止；不merge、不自动监控CI、不清理branch/worktree/证据、不归档等待合并决定的主会话、不启动T05。真实业务未知、窄格式/原件更正接收限制及无consumer三项继续保留。若后续决定合并或处理最终CI，由对应直接授权另行推进。
