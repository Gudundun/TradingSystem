# T18 个人研究维护契约 v2

日期：2026-11-25。契约标识：`t18.personal-maintenance@2`。状态：**DESIGN_CANDIDATE / IMPLEMENTATION_NOT_STARTED / INDEPENDENT_REVIEW_NOTRUN**。本文是唯一设计产物及本次决定记录，不是运行手册、已批准实施声明或 T18 验收回执。

## 1. 决定、必要性与适用范围

2026-11-25 用户在正式工程总调度中批准：单用户 Windows、个人投资研究与决策辅助、按需开机；无券商、无真实资金，行动链继续模拟/影子；进入版本化维护契约和独立 Standards、Spec 审核。用户明确接受硬退出后持续 OS 文件拒写保证降低，不再默认要求多 Windows 账户、复杂 ACL 或 S4U。**只有新契约两轴审核通过，才可按它实施和验收。** 这是方向采用和设计授权，不把本文中的候选细节自行认定为已验收。

本任务来自[正式工程总调度](t3-thread://v2/37ccf30f-321a-441e-b13c-5cb64d355e13/31bae53c-d4d2-46db-8353-d3afeb2f9a2c)的设计子任务，原用户授权已只读回读；无关联 Issue。本轮只允许新增本文件、文档自检和本地精确提交。独立审核由总调度另行组织，本执行者不自签、不派子代理。

实际收益是让研究记录在维护、关机和恢复后仍能核查，减少不适合单人电脑的身份运维负担。复用 PostgreSQL、CAS（按内容哈希定位的原件存储）、既有 Workflow、维护门及事件，不另建数据库或工作流。纯锁没有崩溃后的持久状态；纯备份不能阻止迁移与业务写入重叠。因此保留持久门、事务许可、文件互斥与联合恢复。暂不实施时，T18 维护/恢复能力仍未完成，不能将其作为长期数据已受保护的依据。

本版本只定义本地 SYNTHETIC/TEST 验证契约，目标部署为个人研究；真实资料准入、正式研究环境和 PROD 另核授权。DEV/TEST/PROD 仍需独立数据库、身份和存储根；不能只换标签。T18-C 的正式影子入口、T18-D 整票验收、T19 依赖解除均为 PENDING。原 IP-6E 依赖图不改。

本轮禁止代码、迁移、数据库连接、运行资源、管理员/账户/ACL/任务计划变更、秘密读取、外部模型业务调用、付费调用、Push/PR/Merge。旧 D: 工程目录及提案仅只读。旧资源 `2ce3`、`d22` 不转成 v2、不解除、不重新配对；历史账户及证据保持原样。

## 2. 权威依据与版本隔离

规范性上游：

- [正式不变量](../../invariants.md)，尤其 1、3–6、8–12；[实施基线](README.md)与[正式依赖图](ticket-dependency-graph-v1.md)。
- [IP-6D 原文](sources/ip-6d-final-spec-user-20261021.md) §4.35–4.42、§5.10：联合恢复、真实干净目标、State 重建、环境隔离、实际 Release Manifest、维护迁移、关键未知拒绝、业务历史不回退。
- [IP-6E 原文](sources/ip-6e-ticket-breakdown-user-20261022.md) T18 及 T19/T23/T24；[T18-A 契约与交付](T18-A-backup-restore.md)。A 的限定通过不证明 v2 或任意 revision 可恢复。
- 原 B 固定对象：`d715445d08dde9359d67285864e226ab9045c682:docs/implementation/T18-B-release-gate.md`，309 行；§3 清单、§4 许可/关闭/角色/迁移/解除、§7 A/B 桥、§9 预算、§10 B01–B14。旧对象不修改。

只读调查输入：

- [原 B 当前交付](/D:/TradingSystem_Development/T18-B-release-gate-20261109/docs/implementation/T18-B-release-gate.md)，本轮实查 clean HEAD `689c0d4c7881ad05e46acbf52ea4260bab206372`；最新追加 R02-R14。
- [最新原总调度交接](/D:/TradingSystem_Development/T18-B-runtime-20261109/runs/2ce37c30-960b-4d55-8232-493bb6674b39/evidence/stage1a-20261116/TradingSystem-coordinator-handoff-20261116.md)，证据截至 2026-11-16，不冒称本日资源/账户/远端实查。
- [旧个人研究提案](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-26d5f859-88405cf9da838e7a/docs/implementation/personal-research-deployment-proposal-20261116.md)，仅建议来源；初稿 Standards/Spec 均 FAIL，修订无已知独立 PASS。其暂缓 T20/T22 等建议未被本文采用；本日用户集中授权优先。

新门记录、manifest、许可、兼容及验证回执都必须包含 `gate_contract=t18.personal-maintenance@2`。旧 B 版本、A RecoverySet 和 v2 证据不互换；缺版本不默认 v2。实现应复用 `platform.maintenance_gate` / `platform.maintenance_events` 两表和现有守卫；所需字段及约束迁移须先在实施包给出精确差异并审核，不增加平行权威库、研究 bypass 或 skip_gate 环境变量。本文不为未来修改路径/DDL 自动扩权。

## 3. 信任模型、保证及明确降低项

受信任对象是受版本管理的应用、运维入口及单用户操作者遵守协议。DB 应用/observer/operator/provision 凭证继续分工；单一 Windows 用户不是相互隔离的安全主体。`local_principal` 是实际执行账户审计字段，不是用户签名。一次性运维授权须由受控签发链产生，普通调用者不能自报 actor、hash 或“验证通过”取得能力。

不承诺抵抗同一用户的任意文件改写、恶意 DB owner/superuser、可读运维凭证的恶意程序、磁盘/内核破坏。也不承诺断电持久性超过经验证的文件系统与数据库保障。对这些情况以联合备份、字节/结构核验和人工处置降低后果；哈希不能防止有权者同时改写数据与证明。

| 保证 | 原冻结 B | v2 精确定义 |
|---|---|---|
| DB 新业务事务 | 非 OPEN 拒绝 | 保留，且 OPEN 还须满足本次运行准入条件 |
| 既有许可 | CLOSING 可完成 | 保留，不跨事务；不把“停止领取”当作静止 |
| 文件写互斥 | DB→OS 锁，全生命周期 | 保留；只对遵守协议的写者有效 |
| CLOSED 完成 | 排空、DB/OS 屏障、NOLOGIN、持续 CAS 隔离 | v2 屏障及排空成立时持久 CLOSED；不要求持续 ACL 拒写 |
| 维护进程硬退出后 | 持久门、NOLOGIN、持续隔离仍在 | 非 OPEN 与角色状态持久保留；进程锁会释放，**文件系统不持续拒写** |
| OPEN 后应用硬退出 | 原释放矩阵要求核验 | 持久运行未完成标记阻止下一次业务准入；须重新关闭、核验及显式放行 |
| 同用户离线直接写文件 | 原模型不覆盖全权限恶意程序 | 明确无法阻止；再次上线前逐字节/闭包核验，发现偏差保持关闭 |
| DB＋CAS 原子事务 | 不提供 | 仍不提供；孤件/未知发布保持原状，不能补造业务事实 |

`CLOSED@v2` 仅证明在记录的关闭完成点，受管写者已排空且未来受管入口拒写。它不证明此后离线字节从未被改动，不是原 B 的持续隔离合格证明。界面/回执必须显示契约版本和此限制。

## 4. 资源与 APP/provision 身份契约

每项操作在任何目标副作用（包括 mkdir、NOLOGIN、角色变更、工具启动、CAS 临时文件）之前核对闭集资源上下文：环境、配置 profile、创建证明与 nonce、cluster system_identifier/data_directory/loopback endpoint、DB 标识与实际 current/session user、角色成员及能力、CAS 根实际身份、无链接/交叉路径、resource_incarnation、契约/release/epoch/operation。仅 DB 名、端口、路径字符串、JSON 自述或 PID 不足以证明身份。进程以 PID＋启动时点＋实际资源/命令绑定；未知拒绝。

APP 只能读门、写各自 Owner 数据，不拥有门状态/授权消费能力，不继承 operator/provision 凭证。observer 真只读。operator 管理门、窄迁移及一次性解除；provision 仅在已授权的目标创建/角色准备阶段使用，不能成为普通 APP 工厂默认身份。所有正常 engine/CAS 构造点纳管；`workflow-status` 若会 recover、health 若会写探针，均作为写入口。

§5.1 的会话开始与结束通过同一条预先认证、专用于会话记录的 APP 连接调用窄 gate 接口。APP 不直接 UPDATE 控制表。开始 NONE/CLEAN→ACTIVE 仅允许在 OPEN；结束仅允许在原 OPEN 或本会话匹配的 CLOSING 中将 ACTIVE→CLEAN/COMPLETED。连接不能取得新业务许可、执行发布、变更 state/epoch/release/验证摘要、进行 RECONCILED 或消费释放授权。其实际 SQL 身份与权限在实施映射中独立验证；异常处置及 release 始终只由 operator 进行。

APP 验收须使用真实 APP 凭证，分别核实际 SQL 身份、角色成员、门写入拒绝与业务准入；不能用 provision 连接把业务正例跑绿。bootstrap/restore/verify 同样核各自真实身份。现有 `ts_test` 的 DB owner 历史不在本文静默改造；若该角色可改变 schema/对象，本版本仅声称防应用误用，必须记录该限制，不声称对恶意 owner 强制隔离。

资源状态保持 **UNQUALIFIED**。最新历史交接记载原 B 累计 8/8、最多 2 live、63281/63282、总 6 GiB/5 GiB 停止线；该额度不因为新文档重置。当前没有获批的新集群、合法空恢复目标、额外预算或可用独立介质证明。目录存在/旧失败目标不能变成“空目标”。先只读核验候选，不启动 PG 或复用失败现场；无合格目标即 BLOCKED。历史字节测量不是本日余量，不在本文重新扫描 runtime。

实施资源包需列实际目标、创建链、revision、DB/CAS/集群/WAL/日志/失败残留预算和停止点；无硬配额不宣称预算硬保证。停止前保留最低证据，不删除、换根、借系统 Temp、归档后重计数或扩容求绿。新增资源/权限仍需明确授权。

## 5. 持久门、事务与 CAS 协调

正常业务事务锁序固定：DB 共享事务 advisory 锁 → **锁取得后的独立下一条 SQL** 读 gate/release/schema/epoch/资源代际/运行身份 → Owner 行锁及业务 SQL。必须为非 autocommit 的 READ COMMITTED 真事务。缺表、缺版本、未知状态或许可连接失效均拒绝，不把连接上下文当持久门。许可不能跨事务、连接或资源重用。

已获许可的同一事务可在本次 OPEN→CLOSING 后完成：CLOSING 事件须保存其 from_epoch，原许可只对该 from_epoch、同 release/代际/连接/事务有效，不因状态变更被追溯撤销；新的许可始终拒绝。其他 epoch 跳变、失联或身份变化不沿用旧许可。运行会话根失效时只准结束已开始事务及文件清理，不开始新事务/新发布阶段。

CAS 每次写：同一许可 Connection → 固定 CAS 控制锁文件的 OS 独占锁 → 再核连接及上下文 → 首次 mkdir/临时写/fsync/发布/校验/finally 清理 → 释放 OS 锁 → 结束许可事务。Owner 事务内不得另开连接；CLI 预上传使用独立短许可事务；不可用整条 CLI 的 DB 共享 session 锁造成后续维护死锁。backend 消失但文件进程仍活时，OS 锁必须阻止维护宣称 CLOSED；不得以 DB 已排空推定文件结束。

运维单执行者先取得 operator 控制锁；短事务提交 `CLOSING`＋事件，再关闭所有已登记 APP 登录，核 SET ROLE 关系及现有会话/事务/prepared transaction。已登记的会话记录连接属于排空中的已知参与者，允许按 §5.1 完成并退出。依 §5.1 等生命周期释放和应用组退出，再按 DB 独占屏障 → CAS OS 写锁顺序确认排空。屏障使用已核 operator 连接，不另开会与自己冲突的连接。若有未知写者/失联进程/超时，保持 CLOSING/BLOCKED，不批量 kill。

在排空、角色拒写、身份、DB/CAS 屏障同时有效时提交 `CLOSED`＋事件，这才是关闭完成点。关机、复制原件、运行备份/迁移等离线处理必须发生在该持久提交之后；只停止 GUI、仅 NOLOGIN、仅写文件标记均不成立。关闭提交未知时先只读查询，不进入离线处理。自然断电无法预先关闭，按 §6 异常恢复处理，不能追认“已安全关闭”。

门行必需字段为 `gate_contract/state/epoch/resource_incarnation/resource_identity/operation_id/from_release_hash/to_release_hash/last_verified_hash/runtime_session/reason/actor/updated_at`；资源身份展开为 §4 的精确成员，不接受自由文本。状态闭集沿用 `OPEN/CLOSING/CLOSED/MIGRATING/VERIFYING/READY_TO_RELEASE`，本文表格的 READY 仅为 READY_TO_RELEASE 的显示缩写。缺表/缺行/多个当前门/未知版本/epoch 倒退均阻断。每次状态转换以 expected state＋epoch＋资源代际条件更新，epoch 严格递增，并与追加事件在同一事务提交；事件记录 expected/actual epoch、operation/authorization、证据及结果，授权消费有唯一约束。失败结果记录为事件 outcome，不创造自动 OPEN 状态。

维护阶段为 `CLOSED → MIGRATING → VERIFYING → READY_TO_RELEASE`，每步先持久记操作意图/阶段，再执行相应操作；DDL 失败不能回滚掉之前的非 OPEN 事实。维护能力只在已授权 operation、阶段、资源、工具链及数据范围内写，绝不借普通业务许可或通用布尔参数绕过门。操作期间失锁/失联即停止后续副作用，保留不确定状态。纯观察 status/verify-read 不触发恢复或业务写入。

### 5.1 OPEN 运行会话与异常默认关闭

为避免“OPEN 已提交，应用随后硬退出，下一次自动接着跑”，v2 在同一 gate/事件中增加最小运行会话语义，不新增表或调度框架：

1. 每个顶层可写应用命令组取得独占的本资源生命周期 OS 锁；同一时刻只允许一个命令组，组内子进程仍各自使用上述事务/CAS 守卫。该限制是当前个人使用最小范围，不能据此取消并发故障测试。
2. 根进程持生命周期锁，先按下一段完成只读启动资格核对；仅在 OPEN 时打开本资源的专用 APP 会话记录连接。首次业务副作用前，用该连接的短事务写入持久 ACTIVE 与开始事件，绑定 nonce、根进程实际身份、开始时 OPEN epoch、资源代际及该认证 backend 身份。连接由根进程独占，存活至正常结束；两个短事务之间保持 idle 且无业务事务、DB 屏障或 CAS 锁。开始必须从已核验的 NONE/CLEAN 条件更新；同一事务锁定门行后复核相同状态、版本、资源代际、epoch、上一会话及其完成证据，读写之间发生变更即拒绝。历史 ACTIVE/未知不继承、不覆盖。业务许可同时匹配当前 ACTIVE nonce、实际进程组与存活根进程。
3. 正常结束先等全部组内写者、事务、文件 finally 完成，并确认不存在未决提交、未登记写者或不确定的业务副作用。根进程仍持生命周期锁，并用原有已认证连接原子记录 `CLEAN/COMPLETED`＋结束事件。门行条件更新核对相同代际、nonce、实际根身份、backend 及原 OPEN epoch。允许当前仍为该 OPEN epoch，或当前为由该 epoch 直接进入的 CLOSING，并核对匹配的关闭事件与当前 epoch。该短事务只记录本会话结束。NOLOGIN 后只使用原 backend，不重连、不借用他人连接。正常结束的完成点是 PostgreSQL 对 CLEAN/COMPLETED 与匹配结束事件的同一持久提交。收到成功响应后关闭记录连接，再释放生命周期锁。连接失效或未收到提交结果时，调用方回报响应未知，不能自行宣布成功或重做结束操作；只读读取者取得持久证据后判定数据库实际结果。调用者是否收到响应仅是传输状态，不作为新的提交条件。

随后启动在持有生命周期锁且任何业务写入前，使用实际 observer 权限只读核对当前 gate、上一会话、开始/结束事件及已登记根进程组和 backend 均已结束。正常完成须同一 nonce、根身份、backend、资源代际和起始 epoch 的唯一 CLEAN/COMPLETED 与匹配结束事件，并可验证当前 OPEN 的版本和发布事件连续关系。初始 NONE 只接受经验证的安装来源，RECONCILED 只接受匹配 operator 核验事件及其后新 release。响应缺失但持久结束证据完整且确认无残留写者的，记录为已核实提交与原调用响应未知；随后可按普通 OPEN 准入，不补造正常响应。查不到完整一致的证据、前次仍 ACTIVE、终态不可读或旧写者仍存活均拒绝。operator 可用同一只读证据查实际结果；只有未完成或无法核实才按异常处置，业务不以重试确认提交。
4. 硬退出可能留下原始门行 OPEN，但 ACTIVE 未完成标记仍在；这时**有效准入为 CLOSED/BLOCKED**，不是可用 OPEN。新的 APP 进程只读拒绝，无权抹去标记。operator 重新取得锁、确认旧进程组与 backend 均结束，先持久关闭再完整核验；CLEAN/ACTIVE 字段不成为第二个开门权威。
5. 活着的旧文件进程继续持 OS 锁时，新的 close 不能完成；仅允许结束其已登记清理，不允许启动新的业务阶段。未知子进程不由自动重派发解决。正常应用不能脱离登记进程组启动后台写者。

`runtime_session` 为闭集对象 `{nonce, root_process_identity, backend_identity, start_epoch, state, outcome, verification_hash}`：state 仅 NONE/ACTIVE/CLEAN，NONE 只用于初始安装；ACTIVE 必须有新 nonce 和根进程 PID/启动时点/执行身份，不能覆盖另一个 ACTIVE；正常 CLEAN 的 outcome 为 COMPLETED。异常 ACTIVE 只能由 operator 在持久关闭、旧写者确认结束、DB/CAS/Owner/在途核验完成后条件更新为 CLEAN/outcome=RECONCILED，并引用验证 hash 及追加异常处置事件；这是“异常已解释”，不把历史标成正常完成，也不改变业务 Attempt/未知提交。其后仍需新的显式 release 授权。所有会话更新核同一代际/epoch/nonce并同事务写事件；nonce 不跨运行复用。

生命周期锁是独立于 CAS 写锁的单命令组串行锁。operator 先持久 CLOSING，**释放记录 CLOSING 的事务与行锁，不持 DB 独占屏障或 CAS 锁等待生命周期锁**，确认应用组退出后才按 DB→CAS 屏障顺序完成关闭；应用不能等 operator 同时持有的反向锁。只读查状态不取得生命周期写锁。会话字段只补足 OPEN 后硬退出的持久证据，不代替既有门/epoch/DB 许可；两表字段/约束的具体 DDL 属实施映射，不得改上述语义。不能拿内存变量、进程锁自动释放或 PID 存在作为替代。无法可靠证明这些条件时保持阻塞，不能删去此项来声称默认关闭。

## 6. 崩溃与释放边界矩阵

下表为必须新验证的防御性结果，不提供故障利用步骤。硬退出场景必须由独立父进程确认触达边界、实际退出及持久结果；进程退出不等于掉电演练。

| 边界 | 可持久状态 | 接续要求及禁止动作 |
|---|---|---|
| 首次 bootstrap 表不存在/intent 未完成 | 外部安装 intent 或未登记资源 | 无表一律拒绝 APP；核创建链与授权后继续，不自动建表 |
| CLOSING 提交之前退出 | 旧 OPEN 或未知、未完成运行会话 | 不能声称关闭；新 APP 拒绝脏会话，operator 先持久闭门 |
| CLOSING 已提交、旧许可仍工作 | CLOSING | 拒绝新许可；旧事务和文件清理完成后，既有 APP 记录连接可提交匹配的 CLEAN/COMPLETED 并退出；DB＋CAS 尚未排空不得备份/DDL |
| backend 断开而文件进程存活 | 非 OPEN / ACTIVE、CAS 锁仍被占用 | 等实际写者退出及核验；不因 DB 锁释放宣称 CLOSED |
| CLOSED 已提交、离线处理之前/期间退出 | CLOSED、NOLOGIN 保留，OS 锁可能释放 | 不承诺持续 OS 拒写；接续重取锁、核字节/引用及原件集合 |
| DB dump/CAS copy/completion 发布前退出 | 非 OPEN、不完整 RecoverySet | 不发布完成标志、不作为可恢复备份；原现场保留 |
| MIGRATING 提交后、DDL 事务中/提交响应未知 | 非 OPEN、迁移结果未知 | 核实际 revision/迁移链/内容；不推定回滚或成功，不自动回退历史 |
| VERIFYING/READY 未 release 时退出 | 非 OPEN | 原验证证据是否仍匹配需重新核；不会因为 READY 自动开门 |
| 新目标恢复后、门重新配对之前退出 | 外部 restore intent、NOLOGIN、未绑定代际 | 恢复出的旧 OPEN 无效；新代际 CLOSED 与独立核验完成才可申请解除 |
| release 恢复 APP 登录后、OPEN 提交之前退出 | READY/非 OPEN，LOGIN 可能已恢复 | APP 仍因门拒绝；接续核角色状态，失败保持关闭，不视作成功 |
| OPEN＋授权消费事务回滚/提交之前退出 | 原非 OPEN、授权未消费或结果未知 | 不写成功回执；按 operation 读持久事实，禁止盲重放 |
| OPEN＋事件＋授权消费已提交、响应丢失 | OPEN、持久已消费结果 | 同 operation 仅查询原结果；不再消费、不触发业务；授权重放拒绝 |
| release 成功后、首次 APP 命令之前退出 | OPEN、无业务会话或结果未知 | 独立启动仍核版本/资源/验证摘要；释放没有创建业务效果 |
| APP 会话结束事务未提交或无法证实完成 | OPEN 或非 OPEN、ACTIVE 或结果未知 | 下次有效准入关闭；先 DB/CAS/Owner/在途核验，再新授权；不自动 recover/补 ack |
| APP CLEAN 与结束事件已提交，响应丢失后根进程退出 | OPEN 或非 OPEN，持久 CLEAN/COMPLETED | 下次启动必须只读证明匹配的提交、已退出的写者和当前 OPEN 发布资格；保留原响应未知。证据不足或非 OPEN 时拒绝，不重做结束 |
| APP CLEAN 与结束事件已提交且响应已确认后退出 | OPEN 或非 OPEN，持久 CLEAN/COMPLETED | 同样只读验证持久记录、旧写者退出与当前 OPEN 资格；确认响应不替代证据 |
| 正常 CLEAN 后新运行/电脑长时间离线 | OPEN 或主动 CLOSED | 重新核身份、manifest、有效验证基线及 freshness；过期/偏差即闭门，不补造历史 as-of |

释放只能在 READY 且无未完成会话、无未知写者时，由 operator 验证一次性授权：版本、环境、精确资源代际、epoch、operation、release/manifest hash、完整验证证据 hash、实际 principal、有效期、authorization_id。先在非 OPEN 状态恢复必要 APP 登录并实查；随后**同一事务**条件更新 OPEN、追加事件、消费授权并保存可查询结果。失败不得提前消费或记录成功；验证依据在签发与消费处都要核对，不接受 caller 注册“已通过”。

解除后的 OPEN 只允许未来显式命令申请运行会话和业务许可。release 自身不 claim/recover/resume/renew/deliver/ack，不激活 AUTO，不复用投资 Authorization。正常退出前用户要求关机/离线维护时，执行 §5 的持久关闭；系统未运行时不承诺实时提醒。

## 7. Release Manifest 的精确性

清单版本为 `t18.personal-release@2`；未知/缺必需字段拒绝。所有 JSON 使用 UTF-8、固定规范化键序、无重复键、无非有限数值；摘要 SHA-256 不含自身摘要字段。声明值、实测值、对比结果分别保存，文件存在或自洽 hash 不证明运行组合一致。

| 字段组 | 权威与精确要求 |
|---|---|
| identity | release_id、operation_id、环境、gate_contract、创建时间、code commit/tree、worktree clean；实际加载代码/受测 SHA 与文档 SHA 分列 |
| schema/migration | 实查 alembic revision、目标 revision、完整有序迁移链 `{revision,parent,source_sha256}`；不把任意 head 当受支持 |
| contracts | 实际加载的每项 `{name,version,definition_hash}`；Owner/DTO 目录闭集，未知类型阻断 |
| workflows/capabilities | definition/operation/input contract/handler identity/hash，与实际 composition registry 比较；所有非终态所需成员必须存在 |
| prompts | 实际冻结 prompt 名/版本/template hash；非秘密模板身份，不包含 rendered prompt、业务输入或响应 |
| model routing | 版本、provider/model、非秘密参数白名单及摘要；自述不证明实际后端或费用 |
| policy | 正式 Owner 的精确 refs/version/hash/适用条件；不使用“最新”替换历史引用 |
| config/resource | profile identity、非秘密有效值及摘要、cluster/DB/实际角色/CAS 身份、resource_incarnation、运行协议版本；不保存连接串或秘密值的 hash |
| toolchain | 实际 Python/PG/pg_dump/pg_restore/uv 版本、依赖锁 hash、已核支持范围 |
| recovery | backup_required＋理由；set_id、原 manifest hash/code SHA/source identity/schema、独立验证回执 hash，不重写旧集合 |
| compatibility | 从/到 release、schema、gate_contract、资源代际、非终态枚举摘要、每项兼容判定及验证证据；未知成员拒绝 |
| completeness | 每个必需目录是否完整、原始证据引用/摘要、验证时间与结果；不能以空列表表达“查过且不存在” |

`N/A` 仅在该部署确无相应组件且闭集规则明确允许时，记录枚举理由和实测依据；未知、未读取、依赖不可用均不能 N/A。签发与释放时重新比对实际运行组合；修改配置、代码、schema、Policy 或原件后旧验证不可直接复用。秘密引用也不得泄露路径内容或凭证材料。

另存 `combination_hash`，只覆盖上述实际运行组合成员，排除 release_id、采集时间及结果回执等动态字段，不能排除任何代码/schema/契约/配置/资源身份成员。引用方向保持无环：Release 引用原 RecoverySet hash；独立验证回执引用 Release hash＋RecoverySet hash；gate/release 授权再引用验证回执 hash。manifest 内 compatibility 项只引用已存在的兼容性检查证据，不回引尚未生成、又引用本 manifest 的最终验证回执。旧集合/清单不为消除循环而改写。

## 8. 兼容性、备份恢复与合法目标

兼容目录必须列实际可验证的有序矩阵，未登记组合默认 BLOCKED。设计候选仅考虑 `empty → 0024_maintenance_gate` 和 `0023_fill_delivery → 0024_maintenance_gate`；它们**尚非 v2 实测支持声明**。A 原默认 profile/端口/revision/预算保持原行为。B 历史代码不在本工作树，本轮不拷入、不假称已集成。v2 运行会话/版本字段所需迁移如何落在新 0024 或独立后继迁移，须在实施候选明确；在该差异及恢复 adapter 经审核前，不宣称现有 0024 已支持 v2。

非终态检查覆盖 WAITING、静止未终态及所有 definition/capability/contract/Owner 成员。RUNNING/RECONCILING、已发布未 complete、已生效未 ack、未知提交、未知模型调用效果均保持 BLOCKED；超时/lease 过期不表示失败。关闭可以完成，迁移/开门未必可准入。兼容性核验只读，不调用 recover 或修改事实；旧授权过期是合法历史，维护不得重新激活。

联合 RecoverySet 包括 DB 原生逻辑 archive、全部最终 CAS 对象及精确引用闭包、版本/资源/结构/稳定内容/序列/权限摘要和操作证据。Authority 集合由各 Owner 声明，未知嵌套引用结构拒绝；不能靠 regex 扫字符串或只看 rowcount。库与原件取自同一已闭门静止边界，整个 dump/copy/verify 期间持协调锁并复核静止；v2 进程退出后锁失效，未完成集合不可发布。完成标志仅在所有核验成功后原子发布；备份成功不代表恢复能力成立。

恢复目标资格必须在写入前同时满足：明确授权的本地专用 TEST 资源；可核创建证明；合法空 DB（系统对象可在、应用对象不能已有）；全新空 CAS；源/目标路径及 cluster 身份不同且不交叉/不链接；版本/toolchain/profile 与 adapter 明确支持；可用容量及失败残留预留合格。失败目标/已迁移目标不清空后冒称新目标。无资格证明就不启动 restore。

仅受信来源的 RecoverySet 可进入恢复；不接受任意外部 archive/SQL。restore 单事务、遇错终止，不关闭约束求成功、不重写原环境或原 code SHA。新资源必须新 incarnation，旧 gate OPEN/epoch 不赋予准入。先外部 restore intent＋NOLOGIN＋协调锁保护，再建立新版 CLOSED，随后真只读验证。旧 A 集合与 B/v2 桥以独立 compatibility receipt 连接，原集合字节/hash 保持不变。

必须真实执行 `backup → clean target → restore → integrity → Owner rebuild → independent verification`：结构/约束/索引/触发器、稳定数据/序列/权限、CAS 字节/hash/大小/闭包、Ledger/State 重建均匹配。含 Portfolio 的集合必须由其 Owner 只读重建，不手写 Ledger/State、不复制 Fill 造事实；纯研究无 Portfolio 事实时不新建虚拟经济事实。保留 WAITING、Attempt、未知效果、publication/delivery/ack 的身份与状态；恢复不能产生新成交、posting 或 ack。

当前 A adapter 固定 0023 的事实不自动获得 0024/v2 恢复能力；若操作要求新的 0024/v2 恢复集合而 adapter 未支持，则 BLOCKED，不能降低 backup_required。empty 的无需备份仅适用已证明无 Authority 的全新目标。代码回滚不删业务历史；损坏表示通过经验证恢复流程处理，派生错误用 correction/new version/obsolete。

自动备份至独立介质、首次实际使用前演练、随后季度及重大存储变更复演的要求保留。另一盘符不证明独立介质。备份频率/保留、恢复点与恢复时间目标、介质及容量尚未核定；无这些证据不能声称灾难恢复可用。备份、恢复、验证耗时分别实测，不承诺生产 RPO/RTO。

## 9. 原 B01–B14 的处置与 v2 新验收

以下“历史”转录自 2026-11-16 原交接，未重跑；不改变原记录。原 B 最近正式两轴在 `2170d90ad7b0b7df893f1a8ea4976135e0f41eba` 均 FAIL；后续 `689c0d4` 的本地 114 passed/41 skipped 不构成新独立通过。v2 每项均 **NOTRUN**，版本不同不得合计为原 B 通过。

| 原 ID | 历史证据状态 | v2 处置及必须取得的新证据 |
|---|---|---|
| B01 | 离线部分；实际组合部分/NOTRUN | V01 保留完整清单；真实加载目录、未知/N/A/缺项拒绝、canonical/hash/秘密边界 |
| B02 | 安装与完整恢复链未补齐 | V02 两条明确迁移路径、初始 CLOSED/版本、APP/provision 实际身份与历史语义/序列/权限/CAS 保持 |
| B03 | PG 拒绝部分；并发正例 NOTRUN | V03 真 READ COMMITTED 事务：旧许可完成、新业务事务拒绝、锁后新 SQL、跨事务/连接拒绝，与已有记录连接的窄结束操作相互独立 |
| B04 | 结构及局部测试；真实竞争未完成 | V04 CLI 预上传、Owner 同连接 put、全 finally 与关闭竞争，先清理再记录 CLEAN；无自死锁 |
| B05 | 精确故障窗口 NOTRUN | V05 backend 已断而文件进程仍活，OS 锁阻止 CLOSED；根进程/子进程异常不产生新写阶段 |
| B06 | 硬退出矩阵 NOTRUN；持续隔离缺失 | V06 按 §6 全矩阵验证持久非 OPEN/脏会话默认拒绝；持续 OS 拒写是**明确降低**，旧 FAIL/NOTRUN 不改 N/A |
| B07 | 部分 PG 拒绝；完整矩阵 NOTRUN | V07 未知/prepared/旧写者、错 DB/CAS/nonce/契约、APP 改门等在目标副作用前拒绝 |
| B08 | 旧在途 BLOCKED；Research 正例未补 | V08 真事实保留 WAITING 与全部未知/未完成集合；不隐式 recover、不补事实 |
| B09 | 成员检查修复；完整 PG 部分/NOTRUN | V09 真实非终态完整成员与 Owner 版本目录；缺项/未知拒绝，检查本身无业务副作用 |
| B10 | 新空目标整链/持续隔离未完成 | V10 真实联合恢复、合法目标预拒绝、0023/0024/v2 支持目录、A 默认不放宽；v2 协作式隔离单列 |
| B11 | issuer/check 离线；真实释放矩阵 NOTRUN | V11 实际 principal/epoch/代际/hash/有效期/一次性授权；§6 OPEN 前后、回滚、消费及丢响应全真 PG/进程 |
| B12 | 静态/只读部分；真实释放未补 | V12 release/status 不产生 claim/recover/delivery/ack/授权；运行会话 CLEAN/ACTIVE 正常与故障边界；活动命令组遇正常 close，真实 NOLOGIN 后原连接仍能完成窄记录，维护随后提交 CLOSED。分别验证结束未提交、提交后丢响应和确认后退出时的启动资格；错 epoch/nonce/backend、缺匹配事件、残留写者或重复结束尝试均不得确认第二个结束或跳过准入 |
| B13 | 边界部分；持续权限未验/非硬配额 | V13 资源资格/预算、秘密卫生、链接/身份预拒绝；不作同用户强隔离及硬配额声明 |
| B14 | 本地固定 SHA；DEV/Linux 等 NOTRUN | V14 固定候选静态/架构、受影响回归、A 不放宽、Windows 真进程；Linux 适用分支与 exact-head CI 分别记录 |

“降低持续 OS 拒写”只影响明确标出的隔离性质，不删 B03/B04/B05/B11 的竞争与释放验证。V02/V07/V10 必须验证错误资源副作用为零，拒绝的错误类别正是目标条件，不能把无权限/连接失败当正确防护。命中测试替身的结果须标替身，不作为真 PG/文件/进程证明。

每项证据记录：实际执行 SHA/dirty、契约与受测代码版本、命令/起止/exit、资源身份、APP/运维实际 SQL 身份、operation/epoch/session、触达边界/错误类别、原始日志及回执 hash；标 `fresh/reused/notrun` 与适用理由。历史失败原件保留，返修后证据关联新 SHA。独立审查须检查全授权差异，不能只读作者交付文字。

## 10. 两阶段准入、审计与当前交付

第一阶段仅为**契约审核**：总调度在本地固定提交上分别组织只读 Standards、Spec，审查来源映射、保证降低、锁/事务/进程身份、APP/运维权限、崩溃两侧、manifest 精确性、恢复资格、历史状态及资源边界。本作者文档自检不替代两轴。存在必要阻塞则 REVISE，不预设 PASS。

第二阶段才是**实施及验收**：以已通过的契约为基准，列精确代码/DDL/测试路径和旧 B 复用差异、运行会话落库方案、支持矩阵及资源资格；仅在已有授权覆盖时实施。代码、真 PG/进程测试、独立实现审核、exact-head CI、Premerge/Ready、Merge、实际研究使用分别记录；缺一项不借另一项背书。新资源/管理员/账户/ACL/费用/PROD 仍未批准，不因契约通过自动启动。

审计事实只追加：关闭/阶段开始结束/验证失败/解除/授权消费/会话开始结束/异常接续均绑定版本及资源。受控恢复改变基础设施代际，不改变业务 Owner；DB 事件与契约要求存在的外部证据引用不一致或缺失即未知。APP 会话正常结束以 §5.1 的持久门行和结束事件证明，调用方传输回执单独记录，不替代数据库事实。只读核对不能产生业务事实。任何 Ledger/State、CAS/Evidence、Policy/授权、Current State、freshness 或 schema/runtime 关键未知均拒绝行动；允许的非行动研究降级必须显示缺口，不能绕过存储维护门写 Authority。

本轮实际绑定：cwd/Git root `C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-0f748b3a-71bdd43355979d09`；branch `t3/t18-maintenance-contract`；common Git dir `E:/ChatGPT/_Projects/TradingSystem/.git`。初始 clean HEAD `ba3856753e96d9f878e5bdfa0a29d9144ad733ee`；指定 `aee7c272ca5a1419cebaca109e20e5d06724bb41` 已在本地，确认祖先关系后仅本任务分支 fast-forward 至它。平台 cwd 未通过 cd 冒充，原 main 未移动；base/merge-base 为 `aee7c272`，本任务差异仅本文件。提交 SHA 由交付回执报告，避免在本文件内自引用。

本轮新增能力：一份可独立审查、可限定实施的新保证契约；**没有新增可运行产品能力**。新 V01–V14 及独立审核全部 NOTRUN；远端/CI 本轮未操作。耗时、token 与实际费用无完整计量，UNKNOWN；未调用付费业务服务。

最多三个当前主要问题及最迟需要点：

1. **精确 v2 契约尚待独立两轴通过**；尤其运行会话落库与 OPEN 后异常边界，实施前必须关闭必要设计阻塞。
2. **目标/预算/介质及恢复支持尚未合格**；真实恢复演练前需给出合法空目标和必要资源申请，不能复用旧失败现场求绿。
3. **T18-C/D 与 PROD 仍 PENDING**；本契约/未来 TEST 验收均不解除正式 T19 门，不冒称长期真实使用或投资效果已验证。

下一个可见成果是绑定本文本地完整 SHA 的 Standards/Spec 结论；复审点为任何实质契约修订。通过后下一可见成果才是有精确范围与资源证明的实施包，而非自动开门或启动正式影子运行。
