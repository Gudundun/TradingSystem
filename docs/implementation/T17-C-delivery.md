# T17-C：成功 Fill → Portfolio BOOK_FILL

## 授权与初始基线

直接用户授权（2026-11-01）：采用显式 SYNTHETIC/TEST/SHADOW、单次有界的业务接续；Platform/Workflow 保存技术 delivery/ack；Execution 保持 Fill 发布权威，Portfolio 保持唯一经济账务写入权威。人工先合法入账时，完全核实原 Fill/Run/经济事件/全局 receipt 后允许补 ack，不重复 Posting。

允许契约冻结、限定实现、真实 PG/跨进程测试、独立 Standards/Spec、Commit/Push/PR/Premerge。不授权 Merge、T18、依赖调整、真实交易、收费服务、Replay、SELL 或资源清理。Accounting Outbox 无必要消费者时不增加空消费者。

协调核验：新 clone `D:\TradingSystem_Development\T17-C-fill-delivery-20261101`，origin 为 Gudundun/TradingSystem，独立 `.git`、无 alternates；初始 main/HEAD/live main 均为 `a98ea66e237d898174c5f2a00e0fb4ee713a4208`，clean。现任务分支 `codex/t17-c-fill-book-delivery`。新平台 project 为 `mcp:101c6d60-d38e-43ee-ae07-667c50a65a5c`；注册接口返回 repositoryIdentity=null，实际 origin 已另由 Git 核实，不推断平台身份已填充。

PR41 已合并；其 main CI `41280491038` 启动核验仍 IN_PROGRESS，不将候选1516绿色替代合并CI。运行前须继续核验其终态。任务专用 runtime 拟为 `D:\TradingSystem_Development\T17-C-runtime-20261101`，创建前已核不存在；尚未创建。所有新 PG 应固定 RUNNER_TEMP 和 --test-only，不用旧 helper 默认，不在源码树内放 DB/CAS/凭据。

## 已亲读源码的契约结论

1. `execution.fill_outbox` 的 id 为 completion，关联 `fill_results`，包含拒绝结果的可能性。必须由 Execution Owner 公开的精确事件读口核验 event/result/completion/Workflow 引用，并复用 `read_fill` 的 FILLED、one Fill、费用事实和历史完整性核验；消费者不能自行 SQL 跨 Owner 取事实。
2. `AccountingCommand@1` 已有固定 command_id、Run、approval_path、accounting_policy、settlement_policy、expected_version 和 FillRef。Run/path 来自合法 Fill 与 Portfolio 正式登记；政策来自该 Run 的不可变绑定。expected State 来自 Fill 的精确 StateRef/Plan 因果链，不能读取当前 head 代填。缺正式登记或旧共享 Genesis 歧义拒绝，不迁入旧 Fill。
3. Portfolio `_resolve` 已核 Run/path/政策，@3 还要求 Fill base State 等于 expected_version；`publish` 持 Run/head/Fill 锁，先查全局 receipt，没有既有经济事实时才执行 CAS 和新增事件。消费者复用该机制，不另建经济去重。
4. `result_in`/历史状态读取核账本及正式 publication。需要最小 Portfolio Owner 公开对账端口核实 Fill receipt、Run、原经济事件、费用/账本及 State/发布来源；不能假定普通 command 成功等于经济成功。
5. T02 `deliver` 当前硬编码 platform.t02_outbox/test_operation，并非现成业务消费者。复用 durable intake/claim/retry/publication 恢复，新增受限业务适配，不扩通用消息平台。

## 待主实施者冻结的最小接口

- Platform delivery 首次受理冻结源 event、consumer 版本、固定 BOOK_FILL 命令与 intake 身份及哈希；完全重复返回原 delivery，异绑定冲突。重启不刷新 State、命令或政策。
- Execution 事件读口负责精确来源，Portfolio 入账/对账端口负责经济事实；Platform 不写 Ledger/State，不取得交易授权。
- ack 与入账独立提交：必须核 Portfolio 已提交的 receipt/event，才能持久 ack；丢 ack 重投只恢复原事实。人工先入账允许引用原命令产生的经济事件，不要求与消费者命令 ID 相同。
- 未入账 State 冲突阻断；已合法入账历史可对账。授权后来过期/撤销不抹除合法 Fill、不允许再次执行。来源损坏、错 Run/path/政策、拒绝结果不经济 ack。
- 采用追加、精确唯一绑定的最小技术记录，迁移/锁序/公开接口须由 Sol 核定后才实施。此文不宣称具体 DDL/API 已完成。

## 验收和派单边界

真实 PG/独立进程覆盖：受理前后退出；入账提交前全回滚；提交后 completion/ack 丢失；重复 delivery/ack；人工入账竞争；错 Run/path/Policy/expected State、未知源和拒绝 Fill；历史恢复与未入账冲突；最终 Ledger rebuild 等于在线 State，HUMAN/AUTO 和旧历史不退化。

冻结接口/CLI/拒绝判据后，把环境、PG、CLI、跨进程测试、运行和常规自修作为完整包交 Claude Code + Magpie + DeepSeek V4.1 Flash。平台目录已确认 magpie 的 driverKind=claudeAgent，auto/deepseek-v4.1-flash[1m] 可请求 effort=high/thinking=true；实际派单仍须核原生 Agent/模型回执，配置不证明底层权重或费用。不切主 Agent，不重复开发 T17-A，不按不可比 Token/耗时排名。

## 初始进展与当时平台约束（历史，保留原件）

仅建立隔离 clone/分支、亲读接口和本开工记录；未编写业务源码/DDL、未建 runtime、未测试、未委派成功、未 PR。

将主实施子任务定向新 project 时，平台两次返回同一创建前错误：`A local task runs in this thread's project. Omit target.projectId, or pass target.environmentId to run it in that environment's project.` 原请求未创建子会话。当前总调度 project 是受保护旧 E 仓库，不能去掉 projectId 后在那里创建 worktree。已向用户请求允许新建绑定新 clone 的可见主执行会话；这是平台入口授权问题，不是金融契约裁决。其余非依赖只读契约工作继续。

T17 整票状态不因本开工而改变；C 未验收，T18 不启动。

## 主实施亲核与冻结 v1（2026-11-01）

本可见主执行会话已获用户授权；实际 cwd/root、branch、HEAD/gitdir/origin 与上文预期一致，仅本文件未跟踪，无 alternates。平台 worktree_status 明确 projectWorkspaceRoot 为本 D clone、attached=false（未附加额外 worktree），不能从空 branch/path 推断其他绑定。project_read 现已返回 github.com/gudundun/tradingsystem 的 repositoryIdentity，与初始 null 分别保留。live main 仍为 a98ea66e237d898174c5f2a00e0fb4ee713a4208；41280491038 查询仍 in_progress，不代用候选绿。

采用最小结构（直接授权任务、Issue 不适用）：

- Execution `FillStore.read_event(transaction, event_id)` 精确读取 `execution.fill_outbox` 并通过 `read_fill` 全链核验，返回 `{event_id, execution_ref, fill_result}`，拒绝未知/拒绝结果。
- Portfolio `AccountingStore.delivery_command(transaction, fill_ref, command_id)` 从正式 Fill StateRef 和不可变 Run/path/Policy 生成 AccountingCommand@1，验证历史 State，不读取最新 head 代填。`reconcile_fill(transaction, command)` 返回 null（尚无 receipt）或完整核实的 `{command_ref,state_ref,event_id,state,workflow_run_id,completion_id}` 原经济回执。核原经济 command 的 expected_version/Run/path/政策、Fill/费用/calendar/event、全局 receipt 和 State publication；人工 command_id 可不同。均为 Owner 正式端口，Platform 不跨 Owner SQL。
- Workflow `FillDeliveryStore(engine, environment, fills, accounting, runtime)`：`intake(event_id, policy, now)->delivery_id`；`status(delivery_id)->dict`；`advance(delivery_id, now)->dict`。仅 TEST/SHADOW/SYNTHETIC，consumer=`portfolio.book-fill@1`，delivery_id/command_id/intake key 由 event+consumer 确定生成。首次记录冻结 event、consumer、原 event/result、AccountingCommand、技术 ExecutionPolicy、intake key 及 hash。重复 intake 先取原记录，对技术预算异绑定拒绝，不刷新源/head/Policy。advance 先核 receipt，缺失才以原 command/key/budget 受理并 tick 一次现有 accounting Runtime，再核实 receipt 才 ack；Runtime 的 SUCCEEDED 不充当 ack。status 只读并核实已有 ack。
- migration `0023_fill_delivery` 仅新增 `platform.fill_deliveries(id,event_id,consumer,content,content_hash,created_at)`（event+consumer 唯一）及 `platform.fill_delivery_acks(delivery_id,content,content_hash,recorded_at)`；均 append-only，原 outbox 不改，原经济去重复用。最新总表数 114；全部旧迁移盾显式白名单同步，旧 schema+rowhash、精确新增集合/空表/reentry/health 必验。
- 锁序：delivery 技术身份（seed 27）→ Portfolio Run（23）→ Owner 来源/Policy；ack 同序，Owner 对账再按原 head→Fill（24）。账务 admission/publish 沿原 workflow intake/run→Portfolio Run→head/Fill；没有持 Owner 锁后取得 delivery 锁的路径。delivery/intake、accounting admission、经济提交、ack 独立事务；commit 后丢 completion/ack 先 reconcile，不创建新经济命令。
- CLI 冻结 `system fill-delivery-submit --event-id UUID --max-attempts N --elapsed-seconds N --lease-seconds N --backoff-seconds N`、`fill-delivery-status --delivery-id UUID`、`fill-delivery-resume --delivery-id UUID --limit N`；submit 仅持久 intake，resume 有界推进，返回 JSON status，ACKED=0、PENDING=2、拒绝=1，错误仅类型/类别不泄秘密。

Sol 主写入范围：Execution/Portfolio Owner 端口、`workflow/fill_delivery/infrastructure.py`、0023、bootstrap/历史迁移盾与总表数、主交付记录及必要集成修正。局部 TEST 包完整白名单：`src/trading_system/fill_delivery_cli.py`、`src/trading_system/cli.py`（仅三入口注册与参数/分发）、`tests/t17c_support.py`、`tests/t17c_delivery_worker.py`、`tests/test_t17c_delivery_support.py`、`tests/test_t17c_delivery_integration.py`、`docs/development/fill-delivery.md`、`docs/implementation/evidence/t17c-test-report.md`。包负责真实 TEST 环境/PG/CLI/跨进程实现、运行、定位、自修和原始证据，禁止改 Owner/DDL/共享 fixture/CI/主交付。Owner 问题报告 Sol，不绕过来源或降验收。

worker 采用闭集 packet v1：`schema_version,operation,mode,event_id,delivery_id,now,receipt_path`，operation=INTAKE/ADVANCE/STATUS/MANUAL_BOOK，mode=NORMAL/BEFORE_INTAKE/AFTER_INTAKE/PRECOMMIT/COMMITTED/ACK；now 显式时区 TEST 时钟，路径限制 RUNNER_TEMP 源码外。PRECOMMIT 在真实 accounting_outbox INSERT 后、事务 commit 前 os._exit(17)；COMMITTED 在 Runtime publish 返回后、complete/ack 前退出；ACK 在技术 ack commit 后退出。MANUAL_BOOK 走原 Owner Runtime，使用另一 command_id 和原 fill 绑定，禁止直接写账本。模式不适用的组合拒绝。进程及 CLI 结果均保存源码外，秘密不打印。

本轮不重做 A，不为 accounting outbox 造消费者；拒绝 Fill/源损坏、错 Run/path/Policy/expectedState、未入账 State 冲突无 ack。历史合法 Fill 后续 auth 失效仍可核账，不得获得新执行资格。至少覆盖用户列明的真实退出/重复/人工竞争/隔离/V0/rebuild 场景。T17 整票仍待范围汇总，未 preset PASS。

## 2026-11-01 主执行整合进展（未验收）

- 冻结提交 `4cdc3db`，主链首版 `120b1a2`；全项目 Ruff/format/mypy、架构 33 项通过。初次静态错误（长行、协议 identity 比较）已修，未记成首轮全绿。task runtime 经再次确认不存在后创建，所有本地新实例必须固定该根、`--test-only`。本 clone 缺 git identity，核 origin 与 gh Gudundun/id102340675 后仅设置 clone-local name/noreply email，未改全局。
- 首次完整 TEST 包：平台隔离分支 `t3/t17c-fill-delivery-test`，基线 `120b1a2`，原提交 `87ea44344f046b5bda541e1693590d8465880983`，主线整合 `b9c0e7b`（8 文件，原内容未接管重写）。详见[原报告](evidence/t17c-test-report.md)。原作者命令结果是 reused：60 passed/1 skipped 纯支持、10 passed 真实 PG/CLI/跨进程、标准 mypy 251 文件；原始日志在专用 runtime/final-evidence，首交 7 类自修及全部红报保留。此结果不含独立审查或 CI，主执行没有把原作者完成当作验收。
- 实际平台请求 `magpie`、driverKind=`claudeAgent`、model=`auto/deepseek-v4.1-flash[1m]`、effort=high/thinking=true，子会话存在原生 `provider:claudeAgent:native-item` 工具／消息项，属于可见原生 Claude 执行证据。Claude 本地环境标识由原作者报告；下游实际权重／档位／Token／缓存／费用 UNKNOWN，不由 catalog、作者或标签推断。原请求到完成的平台时刻为 06:34:10.533Z→08:03:42.302Z；这只是可观测任务经过时间，非有效推理时间或成本，不按 A/C 范围差异作速度排名。
- main 合并 CI [41280491038](https://github.com/Gudundun/TradingSystem/actions/runs/41280491038) 已亲查 completed/success，head=`a98ea66e237d898174c5f2a00e0fb4ee713a4208`。此前 in_progress 和候选1516不替代这一终态。
- 主核发现首版恢复缺口：经济提交后丢 completion 时可补 ack，却提前返回让原 Workflow 留 RUNNING；原测试未断言 Request/Attempt 收尾。Sol 在 `2be4ce9` 修复：同 intake 已有 Workflow 时，按原预算与命令核一致，只恢复这一 Run、补原 completion，然后正式经济对账/ack；不扫描其他 Run。不以“经济唯一测试通过”声称完整恢复。
- 原作者仍承担自身 TEST 包返修：补原 completion 身份/终态、不相干 Run 隔离、真实未入账 State 冲突、未登记旧 Genesis 来源拒绝、ACK 硬退出、过期后首次合法入账与竞争调度口径，并修 Linux 纯测试固定 Windows 路径缺口。Owner 主链修复由 Sol 承担，无权由测试包绕行。
- Sol 新增精确 0022→0023 112 旧表 schema/rowhash/经济结果盾，以及精确两新增空表/114总数/重入/health/技术历史不可变检查；既有 0018/0019/0020/0021→head 盾白名单保留，并改用本任务显式 TEST-only cluster，避免旧 helper 默认创建 DEV。主执行 fresh 运行五条盾全部通过：`5 passed in 104.00s`，日志 `D:\TradingSystem_Development\T17-C-runtime-20261101\sol-migration-r0.txt`。所有临时数据、CAS、凭据和日志留在 runtime，各新 cluster 文件完整保留。
- 主执行 fresh 运行支持+架构：`93 passed, 1 skipped`（Windows 不允许符号链接创建）；日志 `sol-pure-r0.txt`。标准全项目 mypy 252 文件通过、Ruff/format 通过，`pre-commit run --all-files` 四项全过（`sol-precommit-r0.txt`）。此处只声明当前树的对应检查，不替代待补 R1、独审或 exact-HEAD Linux CI。

经济唯一的判据是原 Fill 全局 receipt 与 Ledger 经济事件／Posting 唯一；不同合法技术 command/completion 可有不同 accounting publication/outbox 行，但均须指向同一原事件。没有真实下游，未创建 accounting outbox 空消费者。T17 原整票 FAIL、局部阶段证据与旧 CI 红不被本票改写。C 范围最终验收、独立双轴、exact-HEAD Linux CI 和 Premerge 均待完成；不 Merge、不启动 T18。

## R1 整合与候选准备

原作者 R1 提交 `0b045dc0cfb0074fda989db9a87f469c502215f5` 整合为 `950b2d7`，仅三个原白名单文件；原始首交与 R1 报告均保留。已亲核其实际日志与差异，复用 14 项真实 PG/独立进程（475.42s）、61 passed/1 skipped 支持测试。R1 实测：commit 后恢复同一 Request/Attempt/completion 为 SUCCEEDED、attempt_count=1；合法 Fill A/B 原 State 0，先 book B 后 A 三次恢复均无 receipt/ack、原 expected 恒0（首次 CAS WorkflowConflict，随后可 PENDING，未把 PENDING 说成成功）；未登记旧 Genesis Fill 拒绝；ACK 硬退出后不增经济 effect；过期后首次合法 Fill 入账可 ack。竞争允许符合真实调度的技术 publication 集合，不把技术行数当 Posting 次数。首交漏验由原作者明确纠正，Sol 源码修复与原作者 TEST 自修归属分开。

整合树主执行 fresh `pre-commit run --all-files` 四项通过（`sol-precommit-r2.txt`）；该标准入口包含全项目 mypy、Ruff、format 与架构。五条迁移盾沿用前述 fresh 证据，R1 未改其输入或生产代码。主执行另复跑两条关键恢复/冲突场景，终态另记；其余有效 PG 证据复用，不重复跑整包。

本地 pre-commit r0 的 PYTEST_ADDOPTS Windows 反斜杠被 pytest/shlex 解析，产生一个源码内临时目录；亲核精确绝对路径后，完整移至 runtime/pytest-sol-precommit-r0-relocated，未删除原件。改为正斜杠的 r1/r2 均通过，源码工作区恢复 clean；原命令与复验日志保留。

下一步固定 base `a98ea66e237d898174c5f2a00e0fb4ee713a4208` 到完整候选 HEAD，独立 Standards/Spec 各自只读审核；创建 Draft PR、推送并运行 exact-HEAD Linux CI。独审/CI 未完成前不标 Ready，Premerge 不预设 PASS。此处不声明整票 T17 完成。

## R01 独审与首轮 Linux CI 红（保留）

候选 `d61e39293af84e2a06a2a7885f42e03689cf4ba1` 已推送并建立 [Draft PR42](https://github.com/Gudundun/TradingSystem/pull/42)。主执行 fresh 定向 PG 复验 `2 passed, 12 deselected in 66.64s`（`sol-r1-impact.txt`）。R01 独立 Standards/Spec 分别由非实现者 GPT-6.1 Sol/Medium 在平台隔离 worktree 对完整 `a98ea66…→d61e392…` 审查，均 PASS_WITH_LIMITS：Standards 无硬违规、1项P3测试命名；Spec 发现0。fresh只读身份/图/源/断言/实时PR，reused为上述PG/静态；审查者未重跑测试。原回执保存在 runtime/standards-r01-receipt.md、spec-r01-receipt.md，并已同步PR正文，未冒充GitHub人工APPROVED。此结论不覆盖后续修复提交。

精确 HEAD 的 push [41289346230](https://github.com/Gudundun/TradingSystem/actions/runs/41289346230) 与 PR [41289380489](https://github.com/Gudundun/TradingSystem/actions/runs/41289380489) 均为 cancelled，GitHub annotation 明确 `The job has exceeded the maximum execution time of 30m0s`。不是用户主动取消，也不是成功。完整原日志保存在 runtime/ci-push-41289346230.log、ci-pr-41289380489.log。取消前两条日志已出现 governance/model_gateway/portfolio_governance fixture ERROR，且 T17-C 14项、A12项和旧T17 7项各自已跑过；这些局部绿不代替完整CI终态。

主执行漏同步了嵌在 `tests/test_governance.py` 与 `tests/test_model_gateway.py` 字符串脚本里的历史指纹查询；它们将新增 Platform 两表纳入“旧表”比较，触发 setup 失败并连带 portfolio_governance。R01两轴也没有识别该遗漏。明确这是本票迁移测试兼容遗漏，不能写成仅CI时限问题或旧无关故障。

最小反馈环：源码外 `reproduce-historical-shields.py` 只将上述两个旧 fixture 的 provision/stop 适配为本任务新建 TEST-only cluster（其余测试原封不动），`-x -q tests/test_governance.py` 12.62s 复现 `test_governance.py:114` 原 before==after 断言红。脚本/原红日志 `ci-governance-red.txt` 保留。修复仅在两段原指纹脚本的表/列查询中精确排除 `platform.fill_deliveries` 与 `platform.fill_delivery_acks`；旧表结构/行仍逐一比较，新表精确集合/空表/114总数由已有五盾和0023全112表盾负责。不放宽为忽略platform全部。

同批修复将CI job上限从30调为有界45分钟（新增真实进程链使旧30分钟无法跑完），保留完整测试选择并加 `--maxfail=1`，遇首错立即输出原异常，避免再次因超时丢掉错误摘要；成功仍须跑完整套件。原R01 P3 `Case.run_id` 已由Sol按建议改为 `fill_id` 并更新五调用，无行为变化。生产源码/契约/经济Owner未改。修后定向PG/标准检查、固定新HEAD影响复核及新完整CI终态另记，Premerge仍不成立。

修后 fresh 同一源码外反馈环运行 governance/model_gateway/portfolio_governance 完整39项：`39 passed in 79.62s`（`ci-shields-green.txt`）；源码未改的Owner链/新表全盾沿用有效证据。标准全项目mypy/Ruff/format、pre-commit四项fresh通过（`sol-ci-fix-precommit.txt`）。结果证实漏排除新增表是本次历史指纹失败原因；没有通过删除旧行、放宽旧表比较或清理数据求绿。精确新HEAD Linux完整CI仍必须另跑，旧两条cancelled永久保留。
