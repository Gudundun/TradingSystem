# T18-A：专用 TEST 静默备份与隔离恢复闭环

## 2026-11-02 开工声明与冻结契约 v1

来源：用户在[总调度会话](<t3-thread://v2/37ccf30f-321a-441e-b13c-5cb64d355e13/a7290a3a-550a-475c-ad9d-31ada48df87a>)明确采用冻结契约 v1 并正式授权 T18-A 开发、测试、故障验证、独立审核、Commit/push/Draft PR，质量满足后 Ready；不授权 Merge。直接任务，无关联 Issue。原消息 ID 未另行定位，不补造。

原始输入 main `87040a758a8f35bef52bb86c9bec94eb1dddba97`；main CI41317465200 已复核 completed/success（1593 passed），不沿用其他 SHA。T17 限定 PASS_WITH_LIMITS 不等于完整 T18/生产通过。源码根 `D:\TradingSystem_Development\T18-A-backup-restore-20261102`，branch `codex/task-t18-a-backup-restore`；本文件是先行契约，未声明实现或验收完成。

## 范围和唯一写入者

开发默认 Claude Code + Magpie + DeepSeek V4.1 Flash High / Thinking On，完整源码/测试/普通自修/文档；Sol 负责停写、闭包、身份、账本和安全边界核验及必要独审，不默认重复编码。Provider/model/options 与实际后端、usage、费用分别记录，缺证据 UNKNOWN。

仅允许以下11路径（源码/测试可新建，cli仅注册有界TEST入口）：

1. `src/trading_system/platform/recovery_contracts.py`
2. `src/trading_system/platform/recovery.py`
3. `src/trading_system/recovery_cli.py`
4. `src/trading_system/cli.py`
5. `tests/t18a_support.py`
6. `tests/t18a_worker.py`
7. `tests/test_t18a_contracts.py`
8. `tests/test_t18a_backup_restore.py`
9. `tests/test_t18a_process_recovery.py`
10. `docs/development/backup-restore-test.md`
11. `docs/implementation/T18-A-backup-restore.md`

不得修改原业务授权/Portfolio Owner/PROD guard/迁移/依赖图/模型配置/CI workflow/依赖锁。需要其他路径先报告申请。不得在runtime偷放实现脚本规避白名单。不得启动T18-B/C/D/T19或正式生产服务；不清理历史，不读PROD数据/Secrets，不自动Merge。

## 资源与身份

runtime唯一授权根 `D:\TradingSystem_Development\T18-A-runtime-20261102`，累计10GiB，每轮合成DB/CAS分别<=512MiB。每轮`runs/<run_uuid>/`全新，source/cluster与source/storage/test、targets/<case_uuid>/cluster与storage/test、sets/<set_uuid>/、evidence/分离。端口source63181/target63182，loopback-only；两个独立集群均`ai_investment_test`/owner `ts_test`，source只读备份role`t18a_backup`、target只读验证role`t18a_verify`。管理员仅本轮新建实例初始化/停写/恢复控制；凭据分离，只在runtime受限控制目录，禁止进入RecoverySet/Git/普通回执。

2026-11-02创建前核验：源码/runtime根不存在、远端分支无同名引用、63181/63182无监听、D盘约77.74GiB可用；这是观察不是预留。每次创建重新核验，冲突停止，不擅自换值或接管既有实例。使用既有PostgreSQL18.6工具和`provision_postgres.py --test-only`，新源迁移到head；新目标仅空库/角色，不先迁移。不使用旧T17固定runtime helper。Linux CI只用job显式RUNNER_TEMP/t18a/<uuid>新资源，动态端口核实际身份，不使用共享DEV/TEST。只停止能用创建回执/cluster路径/端口/pid确认属于本任务的进程，保留全部成功/失败数据。

## 备份与恢复契约

1. 正式Owner生成合成数据，禁止手写Ledger/State、复制Fill伪造事实。覆盖CAS关联事实、正式Genesis和两轮BUY、WAITING、未终态Attempt/提交结果未知、pending delivery/ack。
2. 停止所有受控数据生成/应用进程并排空连接；ts_test NOLOGIN仅阻止新登录，另查现有应用连接/写事务/prepared transaction，发现不明会话拒绝，不批量kill。专用只读备份role不授写入/管理员权限。源CAS在整个dump/copy/verify期间用有效OS权限隔离写入，Windows须验证ACL，不能把chmod/标志文件或口头约定当停写证据；有写者/无法保证静默则拒绝。不覆盖恶意管理员威胁模型，不冒称完整Maintenance Gate。
3. pg_dump原生完整应用DB逻辑archive + 全部最终CAS对象清单/复制。RecoverySet包含版本/源身份/DB与CAS哈希/大小/结构及稳定数据/序列/权限/引用闭包/操作回执，绝无Secrets。引用闭包按明确列/DTO及嵌套成员契约核验，未知引用结构拒绝，不能只regex扫字符串；不漏Governance/用途依据/模型快照/审批展示等。先保存未完成集合，所有必要核验成功才原子发布完成标记；失败/中断不得被当成完成。
4. RecoverySet版本信息仅用于恢复，不是完整Release Manifest；规范化摘要不包含自身摘要字段。来源须可信；不接受任意外部SQL/archive代码。源角色/ACL重建定义不含口令，不dump整个集群globals或导出密码hash。
5. 只恢复到本轮全新目标，应用对象为空(默认系统schema可以存在)，CAS新根；路径同源/交叉/源码内/历史路径/链接/非空/身份或版本不符均拒绝。源目标必须用本轮创建证明和实际cluster身份核对，不仅比较DB名；不继承通用TS_*/PG*环境导致误连。
6. pg_restore单事务、遇错终止，不disable triggers/constraints，不忽略错误；原TEST历史环境/身份不重写。恢复后ts_test禁止应用登录，验证role只读。还原不是准许执行，不调用业务recover/resume/deliver/ack。
7. 核完整schema/constraints/indexes/triggers/稳定内容/序列/权限，以及CAS字节/大小/哈希/引用闭包；rowcount和工具exit0不能独立证明成功。通过原Owner只读接口核所有样本Run/State的Ledger重建。业务表恢复前后指纹一致，Fill/消费/Posting/ack身份与数量不增。
8. 保留原WAITING/Run/Request/Attempt/publication/未知效果和delivery/ack关系，未知不作零/false；失败目标不自动清空重试，使用新case目录；耗时分backup/restore/verify实测，不承诺生产RPO/RTO。

## A1—A10 验收

|ID|必须验证|
|---|---|
|A1|新TEST身份正确；错端口/集群/历史/共享/PROD输入拒绝，不碰真实历史资源做负例|
|A2|NOLOGIN与排空同时成立；真实应用写/不明会话/源CAS写入隔离失败不发布集合|
|A3|DB/CAS/版本/清单齐备；导出或复制中断无完成标记|
|A4|全新空目标；已有应用对象/非空CAS/源目标交叉拒绝|
|A5|每字节哈希/大小/闭包；缺失/损坏/错配/未知引用结构拒绝|
|A6|DB结构/稳定内容/序列/权限一致；工具失败/不支持版本拒绝|
|A7|样本全部Run/State Owner重建一致，不增经济事实；损坏拒绝|
|A8|WAITING/Attempt/未知提交/delivery状态保留，不推进业务|
|A9|导出/复制/完成标记前/恢复中/验证中真实独立进程硬退出，父进程核实到达边界及退出码；旧失败保留|
|A10|Secrets不进入集合/日志/Git；JSON版本/操作id/代码SHA/资源身份/阶段/起止/exit/错误类别/证据哈希与原日志齐备|

缺件/不确定/预算超限时停止对应操作，保留证据，禁止扩权或放宽校验求绿。完整执行成功、不完整、拒绝分别报告。测试包括契约单测、专用PG/CLI/真实进程故障、必要静态/架构检查及正常CI；不无意义重复全库。最终固定候选后独立Standards/Spec、CI、Premerge，质量满足才Ready，等待Merge授权。

## 当前状态

IMPLEMENTATION_NOT_STARTED：2026-11-02主调度完成资源/基线/模型能力核验和本契约记录，尚无备份或恢复运行证据。后续原作者在本文件追加实际读取、身份、实现/红绿/自修/资源/最终SHA与审核CI状态，保留失败；使用时间和真实费用缺数据UNKNOWN，代码贡献与工作时间不作无据占比。

## 2026-11-02/03 本地实现与验证记录（未推送、未 Ready）

### 输入与身份

- 契约提交 `b8204c8f7eec5d3fb3b31c826ba4a280698aae17`（完整冻结 v1）；原始 base/main `87040a758a8f35bef52bb86c9bec94eb1dddba97`。
- 实际 native cwd、git root 均为 `D:\TradingSystem_Development\T18-A-backup-restore-20261102`；branch `codex/task-t18-a-backup-restore`；HEAD `b8204c8`；开工及收尾 `git status` 仅本票 11 路径，无暂存、无脏文件。
- 已读 AGENTS.md、README.md、invariants.md、ADR-005/006、Git Issue 与直接任务流程 V1、项目总调度协作 V1、IP-6E T18 条目、IP-6D §4.35–4.41/§5.10、prebuild 02 §6/§12 与当前能力策略；T18 契约全文 65 行。
- 平台请求配置：provider `magpie`、model `auto/deepseek-v4.1-flash[1m]`、options `effort=high`、`thinking=true`（launch 回执）；实际底层档位、usage、缓存与费用无可靠遥测，UNKNOWN。

### 实现范围（仅授权 11 路径）

1. `src/trading_system/platform/recovery_contracts.py`：RecoverySet v1 DTO、路径/环境/端口/预算校验、CAS 引用列与嵌套成员闭表、原子 JSON、manifest/completion/receipt 绑定。
2. `src/trading_system/platform/recovery.py`：源身份核对、NOLOGIN+会话排空、Windows ACL/POSIX 写位隔离与真实探针、`pg_dump`、CAS 全量复制、结构/内容/序列/权限/闭包、Owner State 重建、`pg_restore` 单事务、目标核验、硬退出边界。
3. `src/trading_system/recovery_cli.py`、`src/trading_system/cli.py`：仅注册 `recovery-backup`、`recovery-restore`、`recovery-verify`、`recovery-status` 四条有界 TEST 入口。
4. `tests/t18a_support.py`、`tests/t18a_worker.py`：新 TEST 集群/固定端口、真实 Owner 数据生成、独立进程 packet 闭集。
5. `tests/test_t18a_contracts.py`、`tests/test_t18a_backup_restore.py`、`tests/test_t18a_process_recovery.py`：契约、真实备份恢复、真实硬退出/拒绝。
6. `docs/development/backup-restore-test.md`：操作入口、布局、安全边界、退出码与测试范围。

未改业务 Owner、Portfolio Owner、PROD guard、迁移、依赖图、模型配置、CI workflow、依赖锁；未在 runtime 放实现脚本；未启动 T18-B/C/D/T19 或生产服务。

### 本地验证（实际命令与结果）

| 检查 | 结果 |
|---|---|
| `ruff check` / `ruff format --check`（全部改动路径） | 通过 |
| `mypy`（全项目） | `Success: no issues found in 260 source files` |
| `pytest tests/test_architecture.py -q` | 33 passed |
| `pytest tests/test_t18a_contracts.py -q` | 8 passed, 1 skipped（POSIX CAS 分支跳过） |
| `pytest tests/test_t18a_backup_restore.py -q` | 10 passed（64.04s） |
| `pytest tests/test_t18a_process_recovery.py -q` | 7 passed（89.60s） |
| 三条 T18 测试合并最终复跑 | **25 passed, 1 skipped（189.56s）** |
| `pre-commit run --all-files` | Ruff lint、Ruff format、mypy、architecture 全部 Passed |

原始日志保留在 runtime `evidence/t18a-final-targeted.log`、`t18a-precommit.log`；早期失败集合、目标、阶段日志与边界标记均保留。共享 DEV/TEST 环境下的全库 pytest 未在本地以 CI 等价方式运行（本轮不 push，无 exact-HEAD CI）；未把裸 `pytest` 的缺环境结果当作通过或失败证据。

### 红绿与自修（实现错误，非契约变更）

首轮真实端到端运行依次暴露并修正：read-only role 缺 `CONNECT`；`public.alembic_version` 被误判为未知对象；`ORDER BY 1 COLLATE "C"` 绑定整数序号而非行文本；漏登记 `model.runs.snapshot_ref` 与嵌套 `snapshot_ref`；数据库 ACL 比较包含每侧不同的恢复角色；restore 误把已 provision 的目标目录当作“已存在”；restore 用 `manifest.set_id` 而非请求集合路径定位 dump；verify 在错误目录查找验证角色凭据；测试把只读角色拒绝误期望为权限错误；复制集合未重新绑定集合身份。均在白名单内自修，未降低校验；旧失败现场保留。

### A1–A10 覆盖

| ID | 本地证据 | 判定 |
|---|---|---|
| A1 | 环境/路径/端口/PROD 负例；目标与源 system_identifier、data_directory、port 均不同；错误端口/PROD 恢复拒绝；不触碰真实历史资源 | 直接；跨集群/共享历史未用真实资源做负例 |
| A2 | `ts_test` NOLOGIN；不明客户端会话拒绝；应用登录失败；`t18a_backup` 只读；Windows ACL 创建/追加拒绝+读取探针；隔离探针失败回滚并恢复写权限 | 直接；POSIX 写位分支本地跳过 |
| A3 | 完整集合（DB/CAS/版本/manifest/6 证据文件）；AFTER_DUMP、AFTER_CAS_COPY、BEFORE_COMPLETION 硬退出均无 completion | 直接 |
| A4 | 全新空目标恢复成功；已迁移/非空目标恢复拒绝且无 receipt | 直接 |
| A5 | 每对象 SHA-256/大小/闭包；坏 dump、坏 CAS、坏 closure、嵌套未知成员拒绝 | 直接；未注册文本列检测为代码路径，未单独注入真实 DB |
| A6 | 目标 schema/内容/序列/权限与集合一致；坏 archive 工具失败；不支持版本拒绝；目标内容篡改被只读 verify 检出 | 直接 |
| A7 | 全部 `portfolio.accounting_states` 经原 Owner `read_state` 重建，源/目标摘要一致；目标内容篡改拒绝 | 直接；未单独破坏 Ledger 行（append-only 触发器） |
| A8 | WAITING、RUNNING Attempt、2 delivery（1 ack/1 pending）、2 Fill、3 State 数量与全表内容保持；未调用业务 recover/resume/deliver/ack | 直接 |
| A9 | 六个真实独立进程边界（AFTER_DUMP、AFTER_CAS_COPY、BEFORE_COMPLETION、AFTER_RESTORE_DB、DURING_VERIFY、BEFORE_RECEIPT）exit 17、边界标记、无 completion/receipt、旧失败保留 | 直接 |
| A10 | manifest/receipt 版本、operation id、code SHA、源/目标身份、阶段起止/exit/错误类别/证据哈希；集合与 evidence 扫描无源/管理/恢复角色口令 | 直接；Git 秘密扫描待提交后复核 |

### 资源与状态

- runtime `D:\TradingSystem_Development\T18-A-runtime-20261102` 提交态复跑后实测 4,608,923,590 bytes（约 4.61 GB），低于累计 10 GiB；单轮集合 DB 约 288 KiB、CAS 约 322 KiB，远低于 512 MiB。
- 共 23 个 run；所有测试/冒烟集群已停止，63181/63182 无监听；数据、失败集合、目标与日志保留，未清理。
- 未 push、未创建/更新 PR、未 Ready、未 Merge、未独立审查；未启动 T18-B/C/D/T19。生产 RPO/RTO、真实数据、Secrets、费用与 Linux CI 均未验证，标 UNKNOWN/待后续。

### 本地提交与提交态复跑

- 本地实现提交：`cf24e23947877e241834fb38ce103881ad88861e`（11 路径，5011 insertions；未改写历史、未强推）。
- 在该提交上复跑三条 T18 测试：**25 passed, 1 skipped（208.06s）**；新生成的 RecoverySet manifest `code_sha` 均为 `cf24e23`，不是先前的契约提交 `b8204c8`。原始日志 `evidence/t18a-committed-cf24e23.log`。
- 本段更新以 docs-only 提交保存；最终 HEAD 与该 docs-only 提交另在交接回报中列明。未 push、未创建 PR、未 Ready、未正式独审、未 Merge。
