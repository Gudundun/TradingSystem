# T06 — 可追踪 Model Gateway 交付记录

## 开工与授权（2026-10-27）

直接用户任务，无关联 Issue。允许本票编码、TEST 数据库/迁移、测试、Commit、push、PR、可见开发与独审窗口及范围内修复，推进至独审完成的 PR 等用户 Merge 决定。禁止 merge、清理/归档、其他 Ticket、冻结架构变更、真实模型/Key/额外费用/外送/部署。不访问旧 E: dirty 内容。

- base / 启动 HEAD / 实时 main：`c40bb01af5567b72b52bf8c2d63fbe6528dcf7e5`；branch `codex/t06-model-gateway`；启动 clean。实时开放 PR 空，T06 窗口仅主线。
- 主窗口：[T06｜Model Gateway 最小闭环｜Sol](t3-thread://v1/mcp:86bbe7ea-f6c0-4131-8440-a450f7775869)；cwd `C:\Users\tanghulu\.t3\worktrees\TradingSystem\codex-t06-model-gateway`；实际 codex/gpt-6.1-sol，reasoningEffort=medium，serviceTier=default。
- 总调度：[TradingSystem 长期总调度](t3-thread://v1/a4b4bd32-c462-4592-87e0-ff1b34adda3d)。本任务为普通顶层；原生 Codex 侧栏同步 UNKNOWN。
- 范围：`src/trading_system/model/**`、0006 迁移、`tests/test_model*`/`test_gateway*`、`tests/fixtures/t06*`、本文件及 `evidence/t06*`；必要 CLI 装配、revision/表数和精确架构适配。不改旧迁移/证据/规格/治理。
- 正式输入：base 内 README/AGENTS/invariants，implementation README、IP-6D §4.3/4.9/4.29/§5、IP-6E T06、prebuild 01/02、ADR005/006/007、Git/自主执行流程、2026-10-19 模型能力策略。T06 只直接依赖已满足的 T02；T04/T05 真实输入 UNKNOWN 不阻塞本票。

## 最小设计与验收

复用 stdlib、已有 PostgreSQL、CAS、Clock、StructuredLogger 和 T02 LocalCapability；不新增 SDK/通用编排/计费平台。Capability→alias→provider/model 的显式冻结配置；Prompt 版本/模板、规范化精确输入与 rendered prompt 在 admission 前冻结；CAS 校验与秘密拒绝分别处理。

主线定公开接口和关键持久化/归因/恢复；S01 仅 Fake adapter 与局部测试。仅注册确定性本地 Fake，不能将未知外部调用装进 T02 可安全重跑的本地 capability。Provider 调用 journal 与发布事务分离，调用先登记，结果/失败独立持久化；Workflow 丢响应先对账，Fake 中断可确定性重算，真实外部效果保持阻断。ModelResponse 只归 Model Services，无 research/decision 写权限。Outbox 仅持久发布，无 consumer。

验收：真实 PG18 TEST 空库/0005 增量/重复迁移与既有身份保留；CLI→T02→冻结 prompt/input→Fake→ModelResponse/usage/failure/Result/Publication；重复/冲突/版本阻断、缺实际身份/usage、UNKNOWN cost、错误/超时/格式/截断、Provider 与 Workflow retry、事务故障/丢响应/租约/恢复/秘密/环境隔离。固定受测 SHA、命令/退出和失败原始证据另存。

## 当前状态与 UNKNOWN

本票 Fake 工程闭环已完成限定工程验收与独立复核：**Standards=PASS；Spec=PASS_WITH_LIMITS；原P2 F1关闭，无新P1/P2/P3**。PR #24 OPEN，等待用户Merge决定；没有合并。最新复核与CI见文末。真实 Provider、业务调用、底层型号、账单/额度、Token、成本、总耗时、实际业务使用价值均 UNKNOWN 或未授权。Fake 字符计数只标 DETERMINISTIC_FAKE，不冒充真实 tokenizer/账单；未知不填零。

## 窗口与开发包索引

| 包 | 写入者/窗口 | 输入与输出 | 验收 |
|---|---|---|---|
| 主线接口与持久化/Workflow/CLI（含F1修复） | 上述 Sol 主窗口，gpt-6.1-sol Medium/default | base → 接口309d147/核心22dde5d/迁移测试c12ac09/F1修复0849459 | 固定0849459的236 pure+16 PG/静态/precommit通过；R02通过限定范围 |
| S01 Fake Provider与局部测试 | [可见窗口](t3-thread://v1/mcp:4a7e4d5a-e638-42af-be41-703db04940b4)，magpie/auto/deepseek-v4.1-flash[1m] effort=high/thinking=true（平台配置） | base `309d147` → `0b274ab`，主线原样 cherry-pick `8c019c8`；仅 fake.py/test_model_fake.py | 主线读完整 diff 后复跑与契约/架构合计75 pass；未接管重写 |
| R01 独审（不计开发包比例） | [可见窗口](t3-thread://v1/mcp:db0f4e45-ea9d-4f64-af4e-3cdb01ab336a)，codex/gpt-6.1-sol Medium/default | base→0251d4c，worktree/branch codex-t06-r01-independent-review / codex/t06-r01-independent-review | Standards PASS/Spec FAIL；1项P2 F1，主线接回修复；停止保留 |
| R02 独立复核（不计开发包比例） | [可见窗口](t3-thread://v1/mcp:4657736b-5384-49cc-9a30-b2b9b2e28039)，codex/gpt-6.1-sol Medium/default | base→12dc8e4，worktree/branch codex-t06-r02-routing-review / codex/t06-r02-routing-review | Standards PASS/Spec PASS_WITH_LIMITS；F1 CLOSED；无新发现；停止保留 |

已完成且主线验收的自然开发包共2个：Sol主线1/2（50%）、DeepSeek S01 1/2（50%）；F1修复计原Sol包，不拆微包。R01/R02为审核，单列不入分母。比例为事后包数量，不是配额或token/时间/贡献/质量占比；实际token/费用/总耗时UNKNOWN。所有窗口为普通顶层关联，不虚称原生父子；原生Codex侧栏同步无UI证据，UNKNOWN。S01实际独立worktree为`C:\Users\tanghulu\.t3\worktrees\TradingSystem\codex-t06-s01-fake-provider`，branch `codex/t06-s01-fake-provider`；平台configure核实effort=high/thinking=true，底层参数仍UNKNOWN。

## 实现入口与限制

- `system model-submit --command-file <json> --key <identity> --max-attempts 3 --elapsed-seconds 60 --lease-seconds 20 --backoff-seconds 0 --limit 1`，以及 `model-status/model-resume --run-id <id>`（resume 须显式 `--limit`）。使用既有外部 TEST/DEV 秘密注入入口，先 `alembic upgrade head`。
- JSON 契约见 `model.application.Command`：显式 capability/alias 对应固定 provider/model 配置，prompt_name/prompt_version/template（恰好一个 `${input}`）、input 对象、module/operation/trace_id、provider_max_attempts 和 synthetic=true。真实 provider/model 值在类型准入时拒绝。公开只读 `ModelGateway.response(RequestId)` 返回带精确快照引用的 `ModelResponse`，未发布时为 None；CLI 只打印引用和安全遥测。
- 0006 新增七张 Model Services 表：Prompt 版本、ModelRun、调用开始、调用 outcome（含 Usage 事件）、Result、Publication、Outbox。均禁止 UPDATE/DELETE；调用 journal 独立提交，发布沿用 T02 事务/租约 fence。ModelRun 经 Request FK 关联 Workflow；run_id 另保留并校验，避免 journal 的独立事务与 T02 已持有的 Run 行锁形成 FK 等待。
- 每次 Provider 调用有新 call_id；同一 Workflow Request 重试保留逻辑身份，新的 Workflow Attempt 再获得显式 Provider 次数上限。已成功 outcome 可复用；非重试型错误不再调用。仅 PROVIDER_ERROR/TIMEOUT 允许局部 Provider 重试，Fake 中断保留 UNKNOWN outcome 后新 call_id。真实外部 adapter 不注册，恢复标阻断，不推导外部 exactly-once 或账单对账。
- 延迟由实际 perf_counter 单调计时（不随 FixedClock 改变）；created/recorded/published 时间由 Clock 提供，测试的固定可得时间不是实际墙钟。真实执行的租约由 T02 服务器时间前后 fence 核验。
- 精确输入/Prompt 以 CAS 字节保存；先拒绝已知秘密与秘密字段，再冻结，绝不把 redaction 后文本当作原输入。日志只存白名单 call/trace/Workflow 身份、阶段、失败类别和延迟，不输出输入/响应/异常正文。不是任意个人数据的自动发现器；仅 synthetic 输入准入，无真实材料外送授权。
- S01 本地完成回执：49 Fake tests，连架构68 pass，全量 strict mypy；主线独立复跑75 pass。S01自修3轮（PEP695枚举获取/截断前缀断言/Literal测试参数类型），未接管，未改公共契约；配置不证明下游推理参数/真实用量。
- 主线初轮红灯：诊断 SELECT 错把 Result.id 写成 result_id；随后测试对 T02 retry promotion 需下一轮 recover 及 CLI 入口假设不符；增补双输入测试后日志断言索引错误。原始回执 `evidence/t06-r0-*` 保留，均为候选提交前 dirty 执行，不冒称固定 SHA 验收。

## 固定版本工程检查（独审前）

代码 HEAD `c12ac09dc927fcf92aca8306a11a6a8099fa0e35`。在该 SHA 上，[原始检查回执](evidence/t06-fixed-sha-checks.txt)记录 ruff check/format、strict mypy（86 files）、231 non-integration tests、15 Gateway 真 PG integration tests、pre-commit 全部 exit 0。15项覆盖 0005 上真实 T02/T05 历史行逐表 SHA 摘要与结构身份相等、重复迁移、正常响应/精确快照、冲突、全部Fake反例、两种retry、发布回滚、丢响应恢复、中断调用UNKNOWN/新身份、未知adapter阻断、异常正文保密、实际执行超过租约后的fence、损坏快照/缺Prompt版本阻断与CLI。

`22dde5d7061ff62ed04564e83ab23931d861f9a6` 的[组合回执](evidence/t06-candidate-integration.txt)：T06+既有T05 integration 共44 pass；T05夹具包含实际 T02/T03/T04 结果跨升级保留和空库/重复迁移。其原测试打印“0004→0005”的历史标签未改，实际命令 upgrade head 指向0006。后续 c12ac09 只加强T06测试的迁移前真实行保留，src/migrations 不变。未把旧票重验成真实来源/PIT/研究价值。

所有代码检查通过；base→HEAD 的 diff whitespace 检查仅原始红灯回执一行 pytest 输出尾随空白，保留原始文本；src/tests/migrations 无尾随空白。固定版本测试没有修改代码或安装任何新依赖；复用锁文件。原始证据不含秘密、真实研究数据或异常输入正文。

工程实现与限定工程检查完成；独审、PR、CI 状态待后文更新，未宣称已验收或合并。

## R01 独审与 F1 修复

PR [#24](https://github.com/Gudundun/TradingSystem/pull/24) 已创建并关联主窗口；候选 `0251d4caa0a989f05a6691f4fcf6f4e33a09d09f` 的 [PR CI](https://github.com/Gudundun/TradingSystem/actions/runs/40478377580) 与 [push CI](https://github.com/Gudundun/TradingSystem/actions/runs/40478325585) 均 SUCCESS；PR CI 全部步骤原始API回执见 [JSON](evidence/t06-ci-0251d4c.json)。这不覆盖后续新SHA。

[T06-R01｜独立审核｜Sol](t3-thread://v1/mcp:db0f4e45-ea9d-4f64-af4e-3cdb01ab336a) 对完整base→0251d4c只读审核，实际codex/gpt-6.1-sol Medium/default，独立worktree `codex-t06-r01-independent-review`、同名分支，起止clean、普通顶层。未安装/重跑/写入/再委派。**Standards=PASS；Spec=FAIL；1项P2 F1，无P1/P3**。[原始最终回执](evidence/t06-r1-report.md)保留，不用绿CI覆盖失败。

F1是主线规格遗漏：capability/alias原来只记录标签，未查配置映射。主线接受并修复：不可变小型RoutingConfig（tuple/frozen对象），默认仅`summarize → local-ci → deterministic-local-fake/fake-text@1`。CLI装配注入配置；stage在CAS/Prompt/Workflow写入前解析并拒绝未知能力、未知别名、错误配对及目标冲突；完整配置、配置hash与解析目标一起冻结。执行/恢复重建该固定配置并核对解析结果，从冻结目标构造ProviderRequest，不使用今天的映射替代旧Run。重复能力/别名、悬空alias在配置构造时拒绝；不新增表、SDK、动态选择或真实调用。

新增局部/真PG反例覆盖配置成功、未知/冲突路径调用前拒绝、固定alternate alias在默认配置的新实例恢复、被篡改解析目标阻断。开发中 targeted 77 pass见 [F1局部回执](evidence/t06-r1-f1-targeted.txt)，属于dirty预检；测试不可变断言初写触发strict mypy只读属性报错，调整为显式调用对象的`__setattr__`检验运行时拒绝，未增加ignore或放松配置。本次主线修复没有改S01白名单文件。

当前质量：F1代码修复后待固定SHA检查和新的R02独立复核；尚不声明T06完整验收通过。最终仅文档封存仍须核对与受审src/tests/migrations相等，用户保留Merge决定。

F1修复代码固定SHA=`0849459352aa400c79ab90ee9dcc406e72a7293a`；[原始复验回执](evidence/t06-r2-fixed-checks.txt)记录ruff/format/strict mypy、236 non-integration、16 Gateway真PG、pre-commit全部exit0。相对R01，0006迁移/T02实现/S01 fake.py及test_model_fake.py完全未变。后续封存候选只新增本文、回执和R02简报；R02待完成。

## R02最终限定验收与PR收尾

R02已完成，主线读取完整平台协调回执、复核实际绑定/配置与固定树后接收：[完整原始回执](evidence/t06-r2-report.md)。**Standards=PASS；Spec=PASS_WITH_LIMITS（已授权Fake工程范围）；F1=CLOSED；新增P1/P2/P3均0。** 受审HEAD=`12dc8e47aca2b1c7b9a2f42592445116004b807c`，base=`c40bb01af5567b72b52bf8c2d63fbe6528dcf7e5`；实际Sol6.1 Medium/default，普通顶层独立worktree，起止clean，无安装/重跑/写入/再委派。不是以CI或模型自评替代独审。

主线随后核实12dc8e4的 [PR CI](https://github.com/Gudundun/TradingSystem/actions/runs/40479500867) 与 [push CI](https://github.com/Gudundun/TradingSystem/actions/runs/40479495100) 均SUCCESS；[原始API回执](evidence/t06-ci-12dc8e4.json)保存步骤与SHA。该PR CI日志实际记录**336 passed**，含真实PG迁移、完整测试、DEV health、静态与precommit。最终仅文档封存提交触发的CI需按其自身SHA另核，不把这次绿灯转移过去。

三棵受测/受审树：src=`6231029b5464880df137eaa791a410a9865101ff`、tests=`e2ae846bf9f8dc67c46398968f53861d9d714d25`、migrations=`6e8474179bf63c7e66dae44d84d839db401d09f8`；0849459与12dc8e4完全相同。最终封存只改本交付与T06回执；提交后继续核对这三棵树不变，不另开无代码变化的审核或重跑同一套测试。

相比原先预留model目录，本票新增可实际运行的Fake-only统一入口、配置路由、精确版本/输入追溯、调用journal/遥测/失败、只读ModelResponse及T02发布恢复闭环。入口与约束见上文；工程实现/测试/独审已完成，不等于真实Provider部署、真实研究链或业务价值完成。当前没有需修复的范围内工程问题；三项主要限制：真实Provider/实际Token账单未准入，外部效果恢复未实施，Outbox无consumer且用户研究价值未验证。

远端PR #24保持OPEN；实时main仍为原base，未Merge、未启其他票、未清理/归档任何窗口/分支/worktree/证据。总调度在启动、接口/S01、候选/PR、R01返工、R02启动及最终交付节点收到主动消息。下一可见成果是用户对PR的Merge决定；本票完成后停止，不自动开始其他工作。

## 模型表现与下一任务分配建议（5行）

1. T04/T05的局部fixture包通过后，T06将DeepSeek扩到冻结接口后的Fake实现+局部测试；主线原样验收，无接管重写，支持继续分配同类自然包。
2. S01自修3轮均属枚举/断言/类型测试问题，不等于复杂恢复、秘密或计费能力已证明；下游实际参数、token/费用继续UNKNOWN。
3. Sol主线T06漏了配置映射，由独审P2揭示后修复；这是规格覆盖遗漏，不是真实Provider授权或外部依赖问题。
4. 结合T04/T05时间边界返工与本票F1，关键时间/归因/恢复/配置契约仍由Sol主导且独审重点查反例，不能因模型名或旧绿灯放松。
5. 后续建议保持Sol关键主线+DeepSeek清晰实现/测试包，按实际质量逐步扩大；不按包比例评价质量，不自动启动下一票。
