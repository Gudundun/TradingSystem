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

## 2026-11-03 R01 双轴返修记录（原 FAIL 永久保留）

### 审核输入与异议响应

- 原 Standards 回执 `evidence/t18a-r01-standards-aa618b7.md`：绑定 `aa618b7`，P1×2、P2×5，FAIL；原 Spec 回执 `evidence/t18a-r01-spec-aa618b7.md`：绑定 `aa618b7`，P1×3、P2×6，FAIL。两份原报告、原 25 passed/1 skipped 结果和原 SHA 均保留，不改写为通过。
- **主调度对 StdF1 的具体异议已接受并记录**：源端静态 `cluster` junction 在原实现中会先经过 `backup` 开头的 `check_runtime_budget → directory_usage`，该遍历在 `STOP_WRITE` 前即拒绝 runtime 内链接；因此不能仅凭该静态源路径称旧库已被改写。此异议不否定 SpecF1（恢复端路径/创建证明不足），也不否定创建回执缺失；本轮仍把源/目标原始路径检查提前为显式 `_validate_cluster_path`，并用新隔离实例实测无写入。未据一处异议整体忽略身份修复。
- 本轮不自行独审、不委派；修复后由总调度固定新 SHA 再发起新独立复核。

### R1–R9 与原轴发现 ID 映射

| 返修 | 原 Standards | 原 Spec | 实际修复 |
|---|---|---|---|
| R1 身份/链接/创建 proof | StdF1 | SpecF1 | 原始 cluster/owner 路径在 resolve 前拒绝 junction/symlink；新增版本化 `CreationReceipt`（run/owner/cluster/system_identifier/port/database/revision/code SHA/自身摘要），provision 后保存为 runtime 受保护文件；backup/restore 在任何 DB 写入前、`pg_restore` 前和角色创建前核对实际连接。新增缺回执、junction、错 system_identifier 实测。 |
| R2 CAS 内容闭包 | StdF2 | SpecF2 | 新增 `validate_cas_contents`：扫描全部 CAS 对象，递归验证 CAS→CAS 依赖；对受解释快照按列 DTO 校验顶层成员、contract、self hash；按闭表解析 typed `{object_id,version}`（精确 id/已知后缀），校验对象/版本存在；PDF/文本按原类型。新增嵌套缺失对象、错误版本、缺成员单测/真实 DB 反例。 |
| R3 恢复前门 | StdF4 | SpecF3、SpecF5 | `pg_restore` 前完成目标回执/身份、`ts_test NOLOGIN`、现有客户端/prepared transaction、全应用 schema/relation/function/type/extension/default ACL 空库和空 CAS 检查；失败窗口保持锁定。新增已有登录、非空 CAS、应用函数、AFTER_RESTORE_DB 登录拒绝实测。 |
| R4 POSIX 根 | StdF3 | SpecF4 | `_posix_modes` 纳入 CAS 根自身并使用 POSIX 路径键；隔离/恢复同时处理根与成员，保留真实 OS 拒写探针。Windows 隔离保留；Linux 分支由正常 CI 补证。 |
| R5 中途硬退出 | StdF7 | SpecF6 | 新增 `DURING_DUMP`、`DURING_CAS_COPY`、`DURING_RESTORE_DB`：真实 `Popen` 等待工具/文件/活动 backend 后由父进程硬退出，边界 JSON 记录 in-progress/child PID/copied；测试核查工具/事务/部分文件/NOLOGIN/无完成标记或回执。原阶段后边界保留。 |
| R6 预算 | StdF5 | SpecF7 | provision、backup 预留/导出后/发布前、restore 前/恢复后均按实际 DB/CAS/archive 与预留核 10 GiB 和 512 MiB；目标实际 DB/CAS 复核。新增缩小预算正反例，不创建巨量文件、不清理旧证据。 |
| R7 只读权限 | StdF6 | SpecF8 | 严格核对角色属性、成员闭集、有效表写/schema CREATE/数据库 CREATE+TEMP；已有额外权限拒绝；仅删除精确两侧 `t18a_*=c/ts_test` 数据库 CONNECT 差异。新增 `pg_write_all_data`、数据库 CREATE、关闭默认只读后真实拒写实测。 |
| R8 审计 | — | SpecF9 | RestoreReceipt 增加本次 `operation_id`；独立 verify 生成 operation_id、SET_VALIDATION/TARGET_VALIDATION/VERIFY_STATE/OWNER_REBUILD 阶段、起止/exit/错误类别/证据哈希/日志引用和 `verify-receipt.json`；失败/拒绝在已验证 run evidence 下留 rejection，硬退出不伪造 END。 |
| R9 标准与交付 | Fowler 提示 | — | 保留旧 25/1 与 R01 FAIL；按 A1–A10 重新标注直接/间接/未验；补 Git 秘密扫描结论；不做 2299 行强拆或白名单外重构。 |

### 新增针对性证据（提交态最终结果见 runtime 日志）

- `tests/test_t18a_contracts.py`：新增未知嵌套、缺成员/错版本、POSIX 根模式、隔离失败回滚等单测。
- `tests/test_t18a_backup_restore.py`：verify receipt 阶段/日志/PASSED/FAILED 断言、restore operation_id、严格只读负例。
- `tests/test_t18a_process_recovery.py`：R1 缺回执/junction/错回执；R2 CAS 嵌套缺失/错误版本；R3 已有登录/非空 CAS/应用函数/AFTER_RESTORE_DB 登录拒绝；R5 三个 in-progress 边界；R6 预算负例；R7 额外角色授权；均使用真实新 TEST 集群、独立进程和 runtime 证据。

### R01 后 A1–A10 覆盖（保留直接/间接/未验区分）

| ID | 本轮证据 | 判定 |
|---|---|---|
| A1 | 创建回执缺失/junction/错 system_identifier 均在写前拒绝；成功源/目标身份不同；错误端口/PROD 拒绝 | 直接；真实历史旧库未用作负例 |
| A2 | NOLOGIN、已有会话拒绝、Windows ACL 真实探针、隔离失败回滚；POSIX 根修复与单测 | 直接；POSIX 端到端待 Linux CI |
| A3 | 完整集合；DURING_DUMP/AFTER_DUMP/DURING_CAS_COPY/AFTER_CAS_COPY/BEFORE_COMPLETION 无完成标记 | 直接 |
| A4 | 全新空目标成功；已迁移 DB、非空 CAS、应用函数目标在写前拒绝 | 直接 |
| A5 | 字节哈希/大小/配对；CAS 内容 DTO、递归依赖、typed ref 版本；坏 dump/CAS/closure、嵌套缺失、错版本、缺成员拒绝 | 直接；未注册文本列注入仍为代码路径+间接 |
| A6 | schema/内容/序列/权限一致；坏 archive/不支持版本拒绝；目标篡改被 verify 检出；角色权限闭集 | 直接 |
| A7 | 全部 accounting_states 原 Owner `read_state` 重建；目标内容篡改拒绝 | 直接正向；Ledger 单行损坏未单独注入 |
| A8 | WAITING/RUNNING Attempt/Fill/delivery/ack 保持；所有恢复失败窗口 `ts_test` 不可登录；未调用业务推进 | 直接 |
| A9 | 六个阶段后边界 + DURING_DUMP/DURING_CAS_COPY/DURING_RESTORE_DB 真实 in-progress 边界；父进程核查 child/事务/部分文件/NOLOGIN/无完成/回执；旧失败保留 | 直接 |
| A10 | manifest/receipt/verify 的 operation_id/阶段/起止/exit/错误类别/证据哈希/日志；拒绝 evidence；集合与 evidence 秘密扫描 | 直接；Git 精确秘密扫描见最终提交报告 |

### 实际验证、预算与限制（提交前）

| 检查/场景 | 实际结果 |
|---|---|
| `pytest tests/test_t18a_contracts.py -q` | 10 passed, 1 skipped（POSIX 端到端分支） |
| 原集成/进程回归（17 项） | 17 passed（1129.57s，修复过程中复跑） |
| happy manifest + verify receipt | 2 passed（208.57s） |
| R1 缺回执/junction/错回执 | 1 passed（103.68s） |
| R5 导出中/CAS 复制中硬退出 | 1 passed（124.46s） |
| R5 恢复中硬退出 | 1 passed（168.55s） |
| R3 已有登录/非空 CAS/应用函数（3 项） | 3 passed（415.57s；同组 AFTER_RESTORE_DB 断言经修正后单独 1 passed） |
| R3 AFTER_RESTORE_DB + R7 额外授权 | 2 passed（279.89s） |
| R6 缩小预算 backup/restore | 2 passed（310.26s） |
| R2 CAS 嵌套缺失 | 1 passed（128.06s）；错误版本反例在同组通过 |
| `pre-commit run --all-files` | Ruff lint、Ruff format、mypy 260 文件、architecture 33 项全部 Passed |

- **预算停止（如实）**：提交态正向 smoke 后 runtime 实测 `10,474,680,885` bytes（约 9.75 GiB），剩余 `262,737,355` bytes（约 250 MiB）。完整三文件合并套件在 contracts 通过后因预计余量不足而停止，未得到完整合并 PASS；未清理任何旧证据、未新建 runtime 根、未提高 10 GiB 限额。若要完成完整合并套件，预计还需约 2 GiB 新集群/集合空间；该量未获授权，故只保留已完成的逐项/回归证据。
- **提交态 smoke**：在实现提交 `fa07f92714563bf07619683b39d0c9d73acde24d` 上创建新源集群、一个 CAS 对象并完成 backup；`BACKUP_OK`，manifest `code_sha=fa07f92`，run `65257eab-8b59-4a8c-8ad9-820b9e844062`、set `37b69c5c-4259-4605-91b1-919982aaa87e`。这证明提交态备份/创建回执/闭包路径可运行；此前的 restore/verify/故障逐项证据产生于提交前工作树，且部分文件在逐项运行后又被修改（路径键、`directory_usage`、格式化等），不能统一声称“代码内容与提交相同”。按具体测试时点/文件差异复用；不冒称 exact-head CI 或完整提交态恢复。
- **Git 秘密扫描**：对改动/未跟踪实现路径做字面凭据模式扫描（`TS_DB_PASSWORD=` 长值、带凭据 PostgreSQL URL、长 password/secret/token 赋值），命中 0；未输出任何秘密值。该扫描不替代独立秘密审计。
- 原 R01 FAIL 不因上述逐项通过而自动关闭；完整合并套件、Linux CI、独立复审仍未完成。

### 本地提交

- R01 实现提交：`fa07f92714563bf07619683b39d0c9d73acde24d`（10 路径，2,143 insertions / 226 deletions；未改写历史、未强推）。
- 本段更新以 docs-only 提交保存；最终 HEAD 在向总调度回报时列明，不预设 PASS。

### 未决与边界

- POSIX CAS 隔离分支未在本地 Windows 实跑，需正常 Linux CI 证据；Windows ACL 与真实探针继续有效。
- 未 push、未创建 PR、未 Ready、未正式独审、未 Merge；未启动 T18-B/C/D/T19。原 R01 FAIL 不因本轮自修或测试通过自动关闭。
- R2 的 typed-ref 表/逻辑 ref 是封闭注册表，不声称穷尽 PostgreSQL 全部对象类别；未知结构继续拒绝。R8 早期路径拒绝若无法安全定位 runtime evidence 仍只返回可核类别，不写任意路径。

## 2026-11-03 R02 双轴返修记录（原 FAIL 永久保留）

### 输入与裁定

- 审核基线 `a68a52ed10d66c52cdcfb73a488837d8541cb9cc`；原 Standards R02 回执 `evidence/t18a-r02-standards-a68a52e.md`（P1×2/P2×5，FAIL）与 Spec R02 回执 `evidence/t18a-r02-spec-a68a52e.md`（P1×2/P2×7，FAIL）均保留，不改写、不重签。
- 原 R01 StdF1 源静态 junction 反例已由两轴接受异议：旧 backup 的 `directory_usage` 在 STOP_WRITE 前拒绝 runtime 内链接，不能据该反例称源旧库可被改写。本记录追加此裁定，不机械返修已纠正反例；恢复端路径与创建来源不足仍按 Q1 处理。

### Q1–Q10 映射与代码修复

| 返修 | 原发现 | 代码/测试/文档处理 |
|---|---|---|
| Q1 创建来源 | StdS1、SpecS1 | 新增 `CreationIntent`：在 `provision_postgres.py` 运行前写入 run 受保护 control 目录，绑定 run/owner/cluster 路径/端口/nonce/时间；`record_creation_receipt` 必须找到 intent，并核对 cluster `PG_VERSION`/owner 创建时间不早于 intent；事后 register 已有集群因缺 intent 拒绝。receipt 记录 `intent_sha256`、`provisioned_at`、provision evidence；backup/restore 在停写、角色创建、`pg_restore` 前核对，`app_admin` 连接也调用 `_verify_creation_on`。support provision 先写 intent；CLI register 的 set-id 校验移入集合命令分支。 |
| Q2 CAS 闭包 | StdS2、SpecS2 | 将字节访问去重与按用途类型校验分开：`columns_by_key` 保留同一 CAS 的所有登记用途，`scan` 只读一次，随后逐 `(key,column)` 验证 DTO。增加 Research 行 `model_request_id` 与 `model.runs` snapshot 绑定、PC&R plan_id、Decision decision_id、Thesis thesis_id、display/market 行绑定；嵌套成员/contract/self-hash 校验；typed ref 后缀 `:claim:N`/`:request:N`/`:proposal` 核实际成员，不只去后缀查父对象。缺成员单测改为真实字节哈希，确保进入 DTO 校验。 |
| Q3 预算 | StdS3、SpecS5 | `runtime_budget`/`round_budget` 只允许 ≤ 硬常量，超限直接拒绝；DB 与 CAS 分别 ≤512 MiB，不再相加；backup 在 dump/CAS 复制/发布前按实际 DB/CAS/archive 与预留复核；restore 写前用源实际 DB 字节（manifest `source.database_bytes`）乘保守增长因子 2、CAS×2、128 MiB 预留，写后重读 runtime 实际总量；不清理旧证据/不提额。 |
| Q4 空目标 | StdS4、SpecS3 | 空目标 relations 加入 `relkind='c','f'`；types 加入 `typtype='c'` 且不依赖 `typrelid=0`；schema inventory 增加 relations/columns 的 c/f 与独立 `types` 清单（composite/enum/domain 等）。 |
| Q5 未知会话 | StdS4、SpecN2 | `_require_no_other_sessions(admin, allowed_pids)` 只豁免本操作明确持有的 backend PID（admin/admin_db），不再按 ADMIN_ROLE 豁免；其他客户端会话（含遗留管理员）一律拒绝，不批量 kill。 |
| Q6 故障证明 | StdS5、SpecS4 | DURING_DUMP 在 pg_dump 启动前持有 `workflow.runs` ACCESS EXCLUSIVE 锁，pg_dump 实际阻塞于 Lock；DURING_RESTORE_DB 持有 `pg_catalog.pg_namespace/pg_class` 锁，使恢复 DDL 阻塞。progress 只认 `state='active' AND wait_event_type='Lock'`，标记含 `sync_label`；写标记前再次确认 child 未退出。测试用 `terminate_and_wait` 在 finally 中确认 child 终止/消失，再检查无完成/回执、NOLOGIN/空目标；不忽略终止返回。CAS 部分对象边界保留。 |
| Q7 权限负例 | StdS6、SpecS6 | 测试连接改为 `autocommit=True`；`SET default_transaction_read_only=off` 后显式断言 `SHOW transaction_read_only='off'`，再要求真正 `InsufficientPrivilege`；不接受 `ReadOnlySqlTransaction` 作为通过。 |
| Q8 审计 | SpecS7 | `_stage_log` 失败时生成带 error_category/证据哈希的 StageRecord 并附着异常；`_VerifyAudit` 将失败阶段加入 verify receipt 和日志引用。早期路径（尚无失败阶段记录）由 `_record_rejection` 生成 `REJECTION.log`（START/END、exit=1、类别、summary）与对应 `StageRecord`（起止时间、证据哈希），rejection JSON 记录版本、operation_id、run/set/case、阶段起止/exit/类别/证据哈希、日志引用、code SHA；无法安全定位 run 路径时不写任意路径。限制：`rejection.json` 的 `log_reference` 在回退路径指向 `REJECTION.log`，而 `_stage_log` 正常路径使用阶段日志；硬退出仍只有 START，不伪造 END，SpecS7 的“全部拒绝路径均有完整审计”仍属待验证，不宣称已关闭。 |
| Q9 CLI | StdS7、SpecN1 | `recovery-register` 不再无条件要求 `--set-id`；set-id 只在 backup/restore/verify/status 分支要求。文档 register 入口与 Q1 的 pre-provision intent 协调，注明事后注册被拒绝。 |
| Q10 证据纠正 | StdS6 | 保留两轮红色：第一轮路径分隔符已定位修复；第二轮原文 `.........s..F..F....`，两个 F 按顺序高度对应两个拒写测试但缺 traceback，Q7 事务时序为推断而非确证；预算停止只解释任务终止，不能解释 F。撤回“所有提交前代码同 fa07”及“完整返修通过”的笼统断言，按测试时点/文件差异复用。 |

### 本轮未运行与最小补证计划

- 本轮遵守资源门：**未新建/启动 PG、未运行任何测试或 pre-commit、未做备份/恢复/故障实验**；仅做代码/测试定义/文档修改与静态人工自查（Ruff/mypy 不连接 DB）。未清理旧证据、未换 runtime 根、未改端口/上限。
- 最小补证（需另行授权资源后执行）：
  1. 纯单元/契约：Q1 intent 缺失/链接/错身份、Q2 hash-correct 缺成员/多用途/成员后缀、Q3 预算收紧与 DB/CAS 分量、Q4 类型清单、Q8 失败阶段 receipt；不建 PG。
  2. 专用 PG 正反例：Q1 真实 provision 生命周期/事后 register 拒绝/app_admin 写前核对；Q2 Research A/B 正文错配与真实 typed refs；Q4 composite type；Q5 遗留管理员会话；Q7 真实授权拒写。
  3. 真实中途故障：Q6 dump lock-wait、restore catalog lock-wait；父进程终止并等待 child 消失/事务回滚；CAS 部分对象边界保留。
  4. 提交态完整 restore+verify 与 Linux CI：固定新 SHA 后执行，不沿用旧 SHA 证据。
- 保守新增 runtime 估算（按实际 fixture/新集群次数，不是“纯单元 0 bytes”；单元测试也会留下 temp/log 约 10–50 MiB）：
  | 组 | 新集群/资源 | 保守估算 |
  |---|---|---|
  | Q1 | 2 个新 source/target 集群 + intent/result/log | ~260 MiB |
  | Q2 | 1 个全量合成 source + CAS/日志 | ~160 MiB |
  | Q3 | 单元 temp/日志（复用现有集合） | ~20 MiB |
  | Q4 | 1 个 target + 日志 | ~130 MiB |
  | Q5 | 1 个 target + 日志 | ~130 MiB |
  | Q6 | 1 source + 2 target + 故障 child/WAL/日志 | ~420 MiB |
  | Q7 | 1 个 target + 日志 | ~130 MiB |
  | Q8 | 复用/1 个 target + 日志 | ~130 MiB |
  | 最终提交态 | source+target 完整 restore+verify + 日志 | ~260 MiB |
  | 小计 | | **~1.64 GiB** |
  | WAL/集群增长/重试/安全余量 | 200–400 MiB | |
  | **合计申请** | | **约 1.8–2.0 GiB** |
- 当前 runtime 约 10.47 GB（剩余约 250.5 MiB），且低于 provision 的 256 MiB 预留；无法在 10 GiB 硬上限内完成全部补证。需要至少约 **2.0 GiB** 的额外授权空间（经批准清理旧证据或新资源），不得自行实施。
- **硬保证限制**：当前 reserve 是 `源 DB×3 + CAS×2 + 256 MiB` 的保守经验上界并配合写后实际总量复核，不是数学/系统级硬保证；无法在无 OS 磁盘配额或专用卷的情况下证明绝不越过 10 GiB。若要求冻结硬保证，最小方案是经批准的专用卷/配额；本轮不自行实现、不放宽契约。

### 本地提交

- R02 实现提交：`956d6381a3c36da1d29bff39fe3a570b0155fb3e`（9 路径，896 insertions / 201 deletions；未改写历史、未强推）。
- 本轮只运行静态 `ruff`/`mypy`（不连接 DB）并通过；**未运行 pytest、未运行 pre-commit、未启动 PG、未做备份/恢复/故障实验**。本段以 docs-only 提交保存，最终 HEAD 在向总调度回报时列明。

### R02 收口补修（2026-11-03）

- 实现提交：`65a34ab947a22a3c285af4fc50d35f4500fd56a1`（6 路径，683 insertions / 210 deletions）。相对审核基线 `a68a52ed10d66c52cdcfb73a488837d8541cb9cc` 的累计差异为 9 路径、1400 insertions / 227 deletions；未改写历史、未强推。
- 本段在上一轮基础上补充的静态修复：
  1. Q1：`record_creation_receipt` 不再使用 `PG_VERSION` mtime / owner ctime 推断创建时间，改为强制要求 pre-provision `CreationIntent`、provisioner 结束后写入的 provision result（绑定 intent 摘要、nonce、owner、case、返回码、起止时间、输出摘要）与 cluster 内 `.t18a-provision-nonce` 三方一致；旧集群复制无法自动满足该链。support 的 provision 流程在真实 provisioner 前后写入 intent/result/nonce。
  2. Q2：CAS 校验按 `(key, column)` 多用途逐次验证，单列行改为 `fetchall` 全量核对；Research 快照新增 `validate_research_owner`，以 admin 连接 `options=-c role=ts_test` 构造真实 `ResearchStore` 并对每个快照调用 `_load(historical=True)`；PC&R 用 `PlanStore._content` 重建冻结组合并与数据库 `p.content` 比对。
  3. Q4：`schema_inventory` 的 types 查询改用 relation/element 的 schema+名称而非 `typrelid`/`typelem` OID；空目标检查保留 composite/foreign-table relkind。
  4. Q6：锁不再由会 `os._exit(17)` 的 worker 持有；worker 在启动 pg_dump/pg_restore 前写 `sync-ready.json` 并等待父进程 `sync-go.json`，父进程用 `external_lock` 持有真实表/系统目录锁，再放行子进程，避免硬退出释放锁的竞态。
  5. Q8：早期拒绝在无失败阶段记录时生成 `REJECTION.log`（START/END、exit=1、类别）与对应 `StageRecord`（起止、证据哈希）；`rejection.json` 增加阶段起止/exit/类别/证据哈希/日志引用/版本/code SHA。仍不声称所有拒绝路径审计已完备。
  6. Q3：backup 预留改为 `DB×2 + CAS×2 + 64 MiB`（dump 后为 `dump + CAS×2 + 64 MiB`），restore 改为 `源 DB×3 + CAS×2 + 256 MiB` 并在写后重读实际总量；仍是保守经验上界，不是硬保证。
- 静态自查：`ruff check`、`ruff format --check`、`mypy`（4 个源文件）全部通过；`git diff --check` 通过。**未运行 pytest、未运行 pre-commit、未启动 PG、未做备份/恢复/故障实验、未做动态验证**；本 checkout 的 `.git/hooks` 只有 `.sample` 且未配置 `core.hooksPath`，提交不会自动执行 pre-commit。
- 仍待动态验证/未决：`recovery-provision` 已提供正式 CLI 创建链（intent→现有 provisioner→真实 result→cluster nonce→receipt），测试 support 也改为调用同一函数；`scripts/provision_postgres.py` 本身仍只创建集群、不写链，这是有意的分层且未修改该脚本。该链能阻止“复制旧集群后补登记”的常规路径，但不抵御同时可写 run 控制目录与 cluster 的本地伪造。Research/PC&R Owner 重建与真实数据的一致性、锁握手在 Windows 的真实阻塞、预算在真实峰值下不越 10 GiB，均需受控测试；POSIX 隔离与 Linux CI 仍待外部证据。

### 当前边界

- 本轮只完成代码/测试定义/文档返修与本地 commit，未验证、未关闭任何 R02 发现；不启动新一轮独审、不 push/PR/Ready/Merge、不启动 T18-B/C/D/T19。
- 原 R01/R02 FAIL、旧 25/1 和两轮红色日志保留；Q10 的准确 not-run 与证据时点见上。

## 2026-11-04 最后静态阻塞处理与资源核定

### Q1 正式 CLI 创建闭环

- 实现提交：`e34f59244a9ccfdc2830e21a7133680ccb6f1cb0`（5 路径，207 insertions / 104 deletions）。未修改 `scripts/provision_postgres.py`；复用其既有 `--bin-dir/--root/--port/--test-only` 接口。
- 受支持命令（仅文本，未执行）：
  ```powershell
  uv run --locked system recovery-provision --run-dir <runs/uuid> --owner-kind source [--pg-bin <pg18-bin>]
  uv run --locked system recovery-provision --run-dir <runs/uuid> --owner-kind target --case-id <uuid> [--pg-bin <pg18-bin>]
  ```
- 链路：校验全新 owner 路径 → 选择授权端口（Windows 63181/63182，POSIX 空闲 loopback）→ 校验 PostgreSQL 18 → 核有效停止线 `16,641,252,898 bytes`（16 GiB 累计、15.5 GiB 阶段线与本轮 0.6 GiB 新增取较小）→ 写 `control/creation-intents/` intent → 以子进程运行现有 provisioner → 记录真实返回码/起止/输出哈希为 provision result → 成功后在 cluster 写入 0600 nonce → source 运行 `alembic upgrade head`（target 不迁移）→ `record_creation_receipt` 复核 intent/result/nonce 并保存回执。
- 信任边界：intent/result 在 run `control/` 的当前用户受限 ACL 下，nonce 在 cluster 内 0600；三者绑定“同一用户本次实际执行”。可拒绝复制旧集群后补登记；不防御已拥有该用户全部本地写权限的进程。未扩大管理员权限、未绕过身份核验。
- 测试 support 的 `provision` 已改为调用同一 `provision_owner`，不再维护私有创建链；`recovery-register` 保留为复核/重写回执入口。

### Q2/Q4 遗留清理

- Q2：`PlanStore._content` 改为 `object.__new__(PlanStore)` 构造的纯重建器调用，去掉 `None` 作为 `self` 的类型忽略；`_content` 仍不读取实例状态，若未来改为使用实例状态需同步调整。
- Q4：`schema_inventory` 的 types 查询删除恒为 NULL 的 `element_schema/element_name` 及 `typelem` 连接，保留 composite 的 `relation_schema/relation_name/relation_kind`；`t.typelem=0` 过滤不变。

### 静态检查与未运行

- `ruff check`、`ruff format --check`（8 个允许路径）、`mypy`（4 个源文件）、`git diff --check` 全部通过。
- **未运行 pytest、pre-commit、PostgreSQL、备份/恢复/故障实验、动态验证**；未 push/PR/Ready/Merge、未新委派。原 R02 FAIL 保留。

### 资源方案 A/B/C（只核定，不实施）

当前累计占用 10,474,716,290 bytes（9.7554 GiB），10 GiB 上限 10,737,418,240 bytes，剩余 262,701,950 bytes（250.5 MiB）。只读抽样：单集群约 70–74 MiB；runtime 有 91 runs / 85 个 source/target owner 目录；D: 卷实测可用约 66 GiB（`df`，仅说明物理空间）。

| 方案 | 机制 | 所需权限/改动 | 物理磁盘 | 证据追溯 | 风险/结论 |
|---|---|---|---|---|---|
| A 归档旧证据 | 复制到受保护归档位并校验恢复后再删除原 evidence | 单独批准归档目标、复制/删除、恢复演练 | 归档位需先容纳 ≥2 GiB；删除后原根释放 | 需哈希清单与路径映射；receipt 中绝对路径可能失效 | 高风险；验证前零可用空间；不得当本轮空间 |
| B 提高原根累计上限 | 仅政策提案：14 GiB 累计、3 GiB 新补证、约 1.24 GiB 安全量 | 用户批准新上限；不改端口/根/证据 | 现有 9.7554 + 3 = 12.7554 GiB，物理可容纳 | 全部历史原地保留，追溯性最好 | 推荐：改动最小、可逆、不清理 |
| C 独立新资源池 | 新根 + 独立配额/隔离；并行需新端口 | 批准新根/配额/端口；修改 `authorized_runtime_root`/预算参数化/策略 | 新根额外约 3 GiB；D: 可容纳 | 两套根，审计需同时枚举 | 隔离最好但契约改动最大；适合后续并行/长期 |

- **B 已获用户授权并落地（2026-11-04）**：`MAX_RUNTIME_BYTES=14 GiB=15,032,385,536 bytes`；另设本轮新增基线 `10,474,716,290 bytes`、新增上限 `3 GiB=3,221,225,472 bytes`，有效停止线 `min(14 GiB, 基线+3 GiB)=13,695,941,762 bytes`。`check_runtime_budget`、backup/restore 的 `runtime_budget` 默认值与上限均改为该停止线；传入更大预算直接拒绝。provision/backup/restore 在写前按实际 runtime + 预留复核，不能只事后发现越线。
- 不再提供“10 GiB 不变又新增约 2 GiB 且不清理”的不可执行方案；A 仍需单独归档与恢复演练，C 需新根/配额/端口策略授权，本轮不实施。

### 最小补证计划（保守估算，非实测）

| 组 | 新集群/复用 | 增量估算 | 失败保留/峰值 |
|---|---|---|---|
| Q1 CLI 正例 | 2 新（source+target） | ~256 MiB | 失败保留 source/target；峰值约 150 MiB |
| Q2 Owner/typed refs | 2 新（source+target） | ~256 MiB | 失败保留 target；峰值约 150 MiB |
| Q3 预算单元 | 0（复用 temp） | ~20 MiB | 无集群 |
| Q4 composite 负例 | 1 新 target + 复用 minimal source | ~128 MiB | 失败 target 保留 |
| Q5 遗留管理员会话 | 1 新 target + 复用 minimal source | ~128 MiB | 失败 target 保留 |
| Q6 dump/restore 锁等待 | 1 新 source + 1 新 target + 复用 minimal set | ~288 MiB | 失败 source/target 均保留；双集群峰值约 250 MiB |
| Q7 权限负例 | 2 新（role 测试 source+target） | ~256 MiB | 失败 target 保留 |
| Q8 审计/拒绝 | 复用 minimal set | ~32 MiB | 无新集群 |
| 最终提交态 restore+verify | 2 新（source+target） | ~256 MiB | 失败 target 保留 |
| 小计 | **12 个新集群** | **~1.58 GiB** | |
| WAL/临时/日志/重试/安全余量 | | 0.3–0.4 GiB | 双集群+一个失败 target 峰值约 350 MiB |
| **合计** | | **约 1.9–2.0 GiB** | |

- 单集群基线按实测 70–74 MiB，另计 32 MiB WAL/临时、8 MiB dump/CAS、12 MiB 日志/evidence；失败目标不可复用、按保留计入。
- 3 GiB 新预算对上述**定向最小集**足够，余约 1.0–1.1 GiB；若一次运行两个完整模块（process 约 15 个 target + 6 个 source、backup_restore 约 2 个集群，含 WAL/日志），估算约 2.7–3.0 GiB，3 GiB 接近上限，应分批或提高到 4 GiB。
- 并行峰值与 WAL/临时增长为估算，不是实测；实际以每批前后 `directory_usage` 为准。

### 需额外授权

1. 资源方案选择：推荐 B（14 GiB 累计、3 GiB 补证预算、约 1.24 GiB 安全量）；若要求隔离则选 C（新根/配额/端口策略）。
2. 定向补证的执行授权（新建 TEST 集群、pg_dump/pg_restore、故障注入、pytest），按固定 SHA `e34f592` 记录。
3. Q1 正向路径使用 `recovery-provision`；如需直接使用 `scripts/provision_postgres.py` 而不经该命令，需另行批准修改脚本（本轮未改）。
4. 若选 A，需另行批准归档目标、复制/删除与恢复演练，验证前不得释放空间。

## 2026-11-04 R02 定向动态补证记录（原 FAIL 保留）

### 授权与计量

- 用户授权资源方案 B：原根 `D:\TradingSystem_Development\T18-A-runtime-20261102`，累计 14 GiB，本轮新增 ≤3 GiB，DB/CAS 分别 ≤512 MiB。起点实测 `10,474,716,290` bytes（91 runs、272,908 files），有效停止线 `13,695,941,762` bytes；代码以 `AUTHORIZED_RUNTIME_STOP_BYTES` 写前守卫，预算参数超过停止线直接拒绝。
- 最终实测 `13,184,438,336` bytes、342,507 files；本轮新增 `2,709,722,046` bytes（约 2.52 GiB），距停止线余 `511,503,426` bytes，距 14 GiB 余 `1,847,947,200` bytes。未清理、未迁移、未换根、未改端口。
- 模式：Windows 本地 TEST；每个新集群记录 port/system_identifier/data_directory；失败目标与失败 run 全部保留，不复用。

### 分批结果

| 批次 | 被测 SHA | 结果 | 本轮增量 |
|---|---|---|---|
| 1 CLI/身份/预算 | `7450c31` | 5 passed（46.04s）：CLI provision 链、post-hoc 拒绝、错端口/外部目录、预算收紧、backup 预算 | +144,077,065 bytes |
| 2 数据/恢复负例 | `7450c31` | 5 passed（75.52s）：非空目标、composite、未知管理员会话、restore 预算、错环境/端口 | +295,180,536 bytes |
| 3 真实故障 | `6244003` | 2 passed（80.83s）：dump lock-wait、restore catalog lock-wait，父进程持锁、worker exit 17、child 终止、无 completion/receipt | +1,595,568,922 bytes（含首次失败与诊断） |
| 4 提交态完整链 | `327f0e7` | 4 passed（124.32s）：manifest/completion/receipt、前后指纹、verify/status、角色 SQLSTATE | +231,597,299 bytes（含首次失败） |
| 补证 Q1/Q2 | `af629b2` | 2 passed（40.93s）+ 首轮 3 passed：CAS 缺失成员、未知嵌套引用、旧集群/junction/错回执、CAS 嵌套缺失/错版本 | +443,298,224 bytes（含首轮 2 个测试断言失败） |

### 动态暴露并修复的问题

1. **锁探针自阻塞**：父进程持 `pg_catalog` 锁时，进度查询 `pg_stat_activity` 无法解析；改为 `pg_stat_get_activity(NULL)`、预编译语句和 2s `statement_timeout`，worker 等待 180s 有界。
2. **恢复连接被锁拒绝**：持 `pg_class/pg_namespace` AccessExclusive 会使新连接超时；改为在连接后阻塞首个 TOC 语句的 `pg_catalog.pg_proc` 锁，探针在加锁前预编译。
3. **Decision 身份比较错误**：`decision.snapshots.id` 是快照行 id，内容绑定的是 `decision_id` 列；已改为比较 `decision_id`。
4. **ApprovalPolicy 成员过度要求**：基础 `approval.synthetic-exact@1` 不含 `authorization_model`；改为家族基础集 + 方法级扩展集。
5. **PC&R 重建参数错误**：`PlanStore._content` 的 `snapshot` 参数应为 `pcr.plans.snapshot_id`（输入快照），不是 plan id；已改。
6. **Research response 类型错误**：Owner 的 `model.response` 是序列化字符串（`assess` 接受 str），shape 检查改为 str。
7. **测试断言**：CAS 缺失成员错误文案、creation gate 在删除回执后仍读取回执；已改为当前文案并在删除前保存回执。

### 覆盖与未覆盖

- 已覆盖：Q1 CLI 正向/事后注册/错端口/外部目录/旧集群 junction/错回执；Q2 Research/PC&R 正例与 CAS 缺失成员/未知嵌套/错版本/嵌套缺失；Q3 预算收紧与 backup/restore 写前拒绝；Q4 非空目标/composite；Q5 未知管理员会话；Q6 dump/restore 真实阻塞与硬退出；Q7 角色 SQLSTATE（先确认事务 off）；Q8 失败阶段/rejection 证据；Q9 CLI 语法与 register；Q10 原失败证据保留。
- 未覆盖/NOTRUN：POSIX CAS 隔离、Linux CI、完整模块合并套件、部分 Q2 错误路径与 Q8 全部拒绝路径；AUTO/业务恢复/delivery/ack 未执行。
- 原 R01/R02 FAIL 与本次新增失败（首次 batch 3/4/补证）全部保留；定向通过不等于 R02 发现关闭。建议由总调度决定是否派发 R03，重点复核动态修复的 Decision/Governance/PC&R/Research 校验与故障测试同步机制。

## 2026-11-04 R03 四组阻塞定向返修（静态）

### 输入与范围

- R03 Standards FAIL：P1×1、P2×2（PC&R 权威成员组合、owned child/backend/事务终态、实际失败阶段审计）。
- R03 Spec FAIL：P1×1、P2×3（Decision/Thesis 成员组合、合法未发布 PC&R 快照、故障终态、CLOSURE 失败审计）。
- 原 R01/R02/R03 FAIL 全部保留，不重签不删改；本轮只做 B1–B4 代码/测试定义/文档、静态检查与本地 commit，未运行 pytest/PG/备份恢复/故障，未创建资源。

### B1 CAS 正确权威成员组合

- `recovery.py:2507` 新增 `validate_owner_history`：通过正式组合根 `build_plan_store` 构造真实 Research/Thesis/Decision/PC&R 存储，对全部已登记快照调用 Owner `_load(historical=True)`，由 Owner `_resolve` 重建权威成员并比较冻结字节。覆盖 Decision 的 thesis/valuation/policy、Thesis 的 assessment/policy、Research 的 model 调用、PC&R 的 candidate/market/state/policy 与 replanning planning/execution。
- 删除 `_validate_snapshot_row` 中对 `PlanStore` 的 `object.__new__` 和 `_content` 字段级重算；PC&R 输出重建改在 `validate_owner_history` 内用真实 `PlanStore._content` 执行。
- 测试定义：`test_owner_history_rejects_decision_thesis_hypothesis_mismatch`（Decision 全部 id/refs 正确、仅 `thesis.hypothesis.text` 错、CAS 哈希自洽）、`test_owner_history_rejects_pcr_market_published_at_mismatch`（`market.published_at` 晚于 `as_of`、`_content` 输出不变仍拒绝）。

### B2 合法未发布 PC&R 快照

- `_validate_snapshot_row` 的 PC&R 分支不再因无 `pcr.plans` 行拒绝；先接受冻结输入快照，`validate_owner_history` 用 `PlanStore._load` 独立验证输入，存在 Plan 时才核 `_content` 与 publication completion 绑定。
- 测试定义：`test_owner_history_accepts_unpublished_pcr_snapshot` 通过正式 `PlanStore.freeze` 生成无 Plan 的快照，备份应成功；不破坏在途/WAITING/Attempt。

### B3 owned child 生命周期与终态

- 边界标记新增 `child_start_token`（创建时间）、`backend_pid`、`backend_start`、`xact_start`；`_process_start_token` 在 Windows 用 `Get-CimInstance`、POSIX 用 `/proc/<pid>/stat`。
- `t18a_support.py` 的 `terminate_child`/`terminate_and_wait` 同时核对名称与创建令牌；PID 被同名新进程复用时视为原 child 已消失且不误杀。新增 `backend_state`/`wait_backend_gone`，有界等待 backend、prepared xact、锁归零；测试把 child 终止放入 `finally`，并在释放父锁后核终态。
- 测试定义：`test_in_progress_timeout_cleanup_is_bounded` 覆盖 `finish_worker` 超时后的 worker 清理与无 backend。

### B4 阶段内执行与审计

- backup 的 `reference_closure`/`owner_rebuild`/`validate_owner_history` 移入 `CLOSURE` 阶段 action（`recovery.py:2991`）；restore 的 `owner_rebuild`/`validate_owner_history` 移入 `OWNER_REBUILD` 阶段 action（`recovery.py:3732`）。失败时 `_stage_log` 生成真实阶段起止/exit/类别/证据哈希，`_record_rejection` 绑定该 StageRecord 与 `CLOSURE.log`/`OWNER_REBUILD.log`。
- `backup`/`restore` 的预算参数上限拒绝移入 operation 审计 try（`recovery.py:2801`/`3427`），安全定位 run 后不再在 try 前漏记录。hard exit 仍只有 START，结束状态保持 UNKNOWN/未完成，不伪造 END。
- 测试定义：`_assert_closure_failure` 校验 rejection 的 stage=`CLOSURE`、日志引用、START/END、exit=1、类别与日志哈希；已挂到 CAS 缺失/错版本及 Decision/PC&R 成员错配测试。

### 静态检查与未运行

- `ruff check`（9 个允许路径）、`ruff format --check`（9 个允许路径）、`mypy`（4 个源文件）、`py_compile`、`git diff --check` 全部通过。
- **未运行 pytest、preflight、pre-commit、PostgreSQL、备份/恢复/故障实验**；未连接历史集群、未创建资源、未清理/迁移/提额/换根/改端口；未 push/PR/Ready/Merge、未新委派。Linux/POSIX/CI、完整组合套件、全部 CAS 错误/拒绝路径、prepared transaction 变体 NOTRUN。
- 实现提交：`69960fa949ed819fdbe34d0342b9db6301a3bcab`（3 路径，534 insertions / 115 deletions）＋ `6870c501ded9e2785b875a3bdf8a3691f9870689`（1 路径，37 insertions / 28 deletions；Owner `_load`/`_content` 的 `IntegrityError`/`ValueError` 映射为 `IntegrityFailure`，使失败类别为 `RECOVERY_INTEGRITY_FAILED`）。最终实现 SHA 为 `6870c50`。

### R04 补证资源估算（仅估算，不执行）

- **R04 已授权（2026-11-04，取代上方旧估算）**：总预算 15 GiB=`16,106,127,360` bytes，停止线 14.5 GiB=`15,569,256,448` bytes，本轮新增 ≤1.8 GiB=`1,932,735,283` bytes；起点 `13,184,438,336`，有效操作停止线 `min(14.5 GiB, 起点+1.8 GiB)=15,117,173,619` bytes。旧停止线与旧测量保留为历史，不再作为本轮有效线。
- 最小 R04 定向集（每项新 source，失败/成功后不可复用；B3 restore 可复用专用最小 source+backup set）：
  | 项 | 新资源 | 估算 |
  |---|---|---|
  | B1 Decision 成员错配 | 1 新 source + 生成/失败保留 | ~220 MiB |
  | B1 PC&R published_at 错配 | 1 新 source + 生成/失败保留 | ~220 MiB |
  | B2 未发布 PC&R 快照成功 | 1 新 source + 完整 backup 集合 | ~180 MiB |
  | B3 dump 故障 + restore 故障 | 1 新 source + 1 新 target（restore 复用最小集合） | ~420 MiB |
  | B3 超时清理 | 1 新 source | ~120 MiB |
  | B4 CLOSURE 失败审计 | 1 新 source + 失败保留 | ~180 MiB |
  | 小计 | 6 source + 1 target | ~1.34 GiB |
  | WAL/临时/日志/失败保留/安全余量 | | 0.2–0.3 GiB |
  | **合计** | | **约 1.5–1.65 GiB** |
- 上述旧估算的缺口已由 R04 授权的 1.8 GiB 覆盖；本轮实际可用 `1,932,735,283` bytes（约 1.8 GiB），三批最小集预计 1.5–1.65 GiB，保留约 0.15–0.3 GiB 安全量。仍不得清理/提额/换根。
- 峰值：单项 source+target 约 150 MiB 集群 + 60 MiB WAL/临时 + 20 MiB 日志/证据 ≈ 230 MiB；失败目标/集合保留按项累计。未实测。

## 2026-11-04 R04 定向动态补证结果

### 授权与最终被测版本

- 授权：总 15 GiB、停止线 14.5 GiB、本轮新增 ≤1.8 GiB；起点 `13,184,438,336`，有效停止线 `15,117,173,619` bytes。旧停止线仅保留为历史。
- **最终被测 SHA `f9544054cbe3268faeb41c8fa66f67e990388980`**（产品代码 `71cb2eb`；`a726e08`/`4d38ff3`/`f954405` 为测试夹具/断言修正）。新候选不得沿用 `6870c50` 冒充 R04 版本。
- 最终 runtime `14,481,187,274` bytes、132 runs；本轮新增 `1,296,748,938` bytes（约 1.21 GiB），距停止线余 `635,986,345` bytes。未清理、未迁移、未换根/端口。

### 第一批 B1/B2

| 项 | 运行/结果 | 证据 |
|---|---|---|
| Decision `thesis.hypothesis` 错位（对象全在、hash 自洽、仅成员错） | run `919c65d7…`；backup exit1 | rejection stage `CLOSURE`、category `RECOVERY_INTEGRITY_FAILED`、`CLOSURE.log` 哈希前缀 `230e1029744ce433`；source system_identifier `7704339816372594072`、port 63181 |
| PC&R `market.published_at` 晚于 `as_of` | run `08c8bebe…`；backup exit1 | rejection stage `CLOSURE`、`RECOVERY_INTEGRITY_FAILED`、日志哈希前缀 `034553146e6c242b`；source `7704340014383649568`、63181 |
| 正式 Owner 生成、无 Plan 的 PC&R 快照 | run `c6c3010c…`；backup exit0、completion 写入 | source `7704341009366864892`、63181；`pcr.plans` 无新行；未误拒合法在途快照 |

夹具修正链：`4138504` 使用当前 active policy/head；`a726e08` 改用 genesis 命令（replanning 有更严格精确 policy/planning 要求）。两次失败运行 `5069eecf…`、`4203050c…` 保留；修正仅影响测试夹具，不改变产品 SHA。

### 第二批 B3

| 项 | 运行/结果 | 证据 |
|---|---|---|
| dump 实际阻塞并硬退出 | run `3e482d27…` 首次通过（a726e08）；最终代码 `f52958c5…` 通过 | marker `DURING_DUMP`：child 37700、创建令牌非空、backend 3312、`xact_start` 存在；CAS 复制 marker `copied=1,total=2`；worker exit17；无 completion |
| restore 实际阻塞并硬退出 | `4dd8e96b…` 首次失败（marker None）；`71cb2eb` 去掉探针 text cast 后 run `b34ed5b6…` 通过 | marker `DURING_RESTORE_DB`：child 37460、创建令牌、backend 7136、`xact_start`；target system_identifier `7704342672393317204`、port 63182；无 restore receipt |
| 超时清理 | run `aee5e509…`（a726e08）通过 | `finish_worker(timeout=1)` 有界杀 worker；无 `t18a-pg-dump` backend；该路径不含探针 no-cast 改动，按影响复用 |
| PID 复用/终态 | 代码静态核对 + 测试定义 | 名称+创建令牌不匹配即视为原 child 已消失、不误杀；`wait_backend_gone` 有界等待 backend/prepared xact/lock 归零；异常 finally 保留 |

失败链：`4dd8e96b…` 保留为真实失败；`71cb2eb` 只改探针列选择（避免 `::text` 在父锁下的额外解析），产品 owner 校验未变。

### 第三批 B4

| 项 | 运行/结果 | 证据 |
|---|---|---|
| CLOSURE 实际失败（缺嵌套对象） | run `74f064de…` 通过 | rejection stage `CLOSURE`；START/END、exit=1、类别、日志哈希断言通过 |
| CLOSURE 实际失败（错 typed version） | run `de8af751…` 通过 | 同上 |
| OWNER_REBUILD 实际失败 | `2c1d8c66…` 首次因测试期望类别失败；`f954405` 修正为 `RECOVERY_VERIFICATION_FAILED` 后 run `d78218d2…` 通过 | rejection stage `OWNER_REBUILD`、category `RECOVERY_VERIFICATION_FAILED`、`OWNER_REBUILD.log` 哈希前缀 `3464a5d2bc32c216`；START/END、exit=1；target `7704343750088551396`、63182；无 restore receipt |
| 预算拒绝审计 | 代码路径静态核对 | backup/restore 的 budget 上限拒绝在 operation_id/审计 try 内；未单独运行边界值 |

### 静态与未运行

- `ruff check`、`ruff format --check`（9 路径）、`mypy`（4 源文件）、`py_compile`、`git diff --check` 通过。
- 未运行完整模块套件、Linux/POSIX/CI、prepared transaction 变体、全部 CAS/拒绝错误组合；未读 PROD/Secrets；未 push/PR/Ready/Merge；未启动 B/C/D/T19。
- 原 R01/R02/R03 FAIL 全部保留；R04 定向通过不等于正式 R04 审核结论。

### 是否建议进入正式 R04 审核

**建议**由总调度在核对上述证据后，考虑派发 R04 Standards/Spec 独立审核。理由：三批目标证据已取得，B1/B2 的真实 Owner 完整性拒绝与合法未发布快照正例、B3 的真实阻塞/身份/终态、B4 的 CLOSURE/OWNER_REBUILD 失败阶段均已直接落盘；但仍有 Windows-only、完整套件与 POSIX/CI 未跑，且测试夹具修正链较多，独立复核有实际价值。最终是否派发及结论由总调度决定。

## 2026-11-05 R04 收口补证

### 追加修复与最终候选

- 产品修复：`0271faa`（预算拒绝进入 operation 审计、`child-start.json` 在锁等待前落盘、创建令牌改为 UTC ticks、marker 缺失时用 child-start 收口）。
- 测试/夹具：`0f02d8e`（预算拒绝审计测试改在授权 runtime 根）、`7d790fc`（post-tool 超时用 timeout=0）、`90b4470`/`946cbbe`（marker 缺失路径测试定义）。
- **最终被测 SHA `946cbbeb8888250d2f60306968f6caa7d118a0fe`**（产品代码 `0271faa`；后续均为测试定义/断言）。不得沿用 `f954405` 冒充收口版本。

### 动态结果

| 项 | 结果 | 证据 |
|---|---|---|
| B4 预算拒绝审计（backup/restore 公开入口，无 PG/DB） | **PASS** | run `9a0b856a…`（BACKUP）与 `39c12de3…`（RESTORE）：stage `REJECTION`、exit 1、category `RECOVERY_CONTRACT_REJECTED`、`REJECTION.log` 哈希前缀 `67ce7daaed0810c6`/`ac345d95576ade46`；operation_id/run/set/case/codeSHA 均断言 |
| PID/token 不匹配不误杀 | **PASS**（无 PG） | 受控 Python 进程：错误 token 返回 True 且进程仍存活；正确 token 后终止；无真实无关进程被误杀 |
| dump/restore 正常故障终态 | **PASS**（`0f02d8e`） | run `a7653101…`：child-start 与 marker 均为 child 10916、token `639294396572037200`、backend 32888、xact；run `2747c55b…`：child 23312、token `639294396898576430`、backend 39000、xact；worker exit17 |
| post-tool 超时 | **PASS**（`7d790fc`） | run `ec33e143…`：child-start + marker，timeout=0 抛 SupportError，child 终止，无 backend |
| marker 缺失时用 child-start 收口 | **NOTRUN** | 测试 `test_in_progress_missing_marker_uses_child_start` 已定义并两次修正；最终 setup 因剩余 `221,716,783` bytes < provision 预留 256 MiB 被预算拒绝，未创建新集群。不得以静态定义冒充动态证明 |

### 资源与最终边界

- 最终 runtime `14,895,456,836` bytes、141 runs；本轮新增 `1,711,018,500` bytes（约 1.59 GiB），距停止线余 `221,716,783` bytes。
- 失败 setup 的 run 目录保留；未清理、未提额、未换根/端口。所有首次失败与重试保留。
- 影响核对：B1/B2 owner 校验代码自 `6870c50` 未变，原负例/正例证据仍适用；B3 旧证据在 token/child-start 改动前，生命周期结论以 `0f02d8e` 后为准；Q1/Q3/Q4/Q5/Q7/Q9/Q10 未受本次 helper 修复影响（Q3 预算常量已按 R04 授权更新）。
- 是否具备正式 R04 独审：**暂不建议**。B4 审计、正常/超时/生命周期不匹配已有动态证据，但 marker 缺失分支因预算不足未实跑；建议追加约 0.3 GiB 新一轮预算以完成该最小测试，或由总调度明确接受该分支为 NOTRUN 限制。最终由总调度决定。

## 2026-11-05 Sol B3 复核采纳与最小收口

### Sol 输入与采纳

- Sol（GPT-6.1 Sol / Medium）完成一次只读 B3 技术分析，非正式 R04 两轴审核；其建议由总调度采纳后，本轮只落实 S1–S3，不新增通用进程框架。
- **S1 采纳**：`process_identity` 返回 `PRESENT(name, UTC ticks)`、`ABSENT` 或 `None`（查询失败/超时/不可解析）。`None` 保持 UNKNOWN，`terminate_and_wait` 抛 `SupportError`，不按 PID 盲杀、不返回清理成功。
- **S2 采纳**：worker 在 `Popen` 成功后用局部 `try/except` 覆盖令牌查询、child-start 写入、progress、marker 写入的普通异常；异常时用原 Popen 有界 kill/wait，清理二次异常以 `add_note` 保留，原异常继续传播。`os._exit(17)` 仍直接硬退，由父进程接管。
- **S3 采纳**：父侧通过本 operation 的 `sync_directory` 读取 child-start（`read_child_start`/`owned_child_identity`），不信任损坏 marker；marker 缺字段时回退 child-start，二者都不可用明确失败。backend 查询加 `statement_timeout='2s'`。
- 未采纳/限制：不为 `backend_start`/`xact_start` 增加完整生命周期匹配（当前专用串行 TEST 下仅记录，报告不称完整绑定）；不引入原生进程句柄框架；`taskkill` 与校验之间仍有 TOCTOU，未宣称严格防复用。

### 低资源动态结果（无 PG/DB）

- 受控 Python 进程：错误 token 不杀、正确 token 终止；**PASS**（历史 2 passed / 3.66s，`0f02d8e`）。
- 身份查询返回 `None` 或抛异常：`terminate_and_wait` 抛 `SupportError`，受控进程保持存活；**PASS**（本次 `d671ea4`）。
- 损坏 marker + child-start 读取失败：`owned_child_identity` 回退/拒绝，不盲目索引坏字段；**PASS**（本次 `d671ea4`）。
- B4 公开 backup/restore 预算拒绝审计：**PASS，复用** `9a0b856a…`（BACKUP，哈希前缀 `67ce7daaed0810c6`）与 `39c12de3…`（RESTORE，`ac345d95576ade46`），未重跑。
- 本次 4 个 no-PG 节点：`4 passed in 6.24s`（`d671ea4`）。

### 失败证据更正（保留旧记录）

- `dcbcd322…` 在 `90b4470` **不是 setup 失败**：它进入 `DB_DUMP`，因 `tool process identity is unavailable` 拒绝；随后测试等待 child-start 失败。原因是未加锁时 pg_dump 很快退出，令牌查询返回 None。
- `946cbbe` 首次是端口 63181 setup 拒绝（`dcbcd322` 遗留集群），清理集群后才出现预算 setup 拒绝。此前“dcbcd322 为 setup 失败”的表述不准确；旧记录保留，本段为准。

### 新增待真实 PG 验证（NOTRUN）

- S2 worker 普通异常（令牌查询抛异常/child-start 写入失败）后的 kill/wait 与清理异常保留。
- S3 cleanup→backend 终态→父锁释放顺序；`backend_start`/`xact_start` 参与匹配尚未实现。
- marker 缺失最终分支；剩余 `221,712,809` bytes 小于 provision 256 MiB 预留，未创建 PG。
- 最小新增资源估算：S2 一项 ~120 MiB、S3 一项 ~200 MiB、marker 缺失 ~120 MiB、安全余量 ~200 MiB，合计约 **0.6–0.7 GiB**；需新一轮定向预算授权，当前余额不足，不自行扩容/清理。

### 版本与结论

- 产品修复 `5ac39c3`；测试 `d671ea4`；**最终被测 SHA `d671ea43821f1c44f80e595cafb1c04ba81d3c57`**。
- B1/B2/B4 既有有效证据按代码差异适用；B3 正常/超时/错误 token/未知身份已有证据，S2/S3 异常 PG 分支仍 NOTRUN。**暂不建议正式 R04 独审**；需先完成上述最小 PG 补证或由总调度明确接受限制。

## 2026-11-05 B3 最终异常补证

### 授权与预算

- 新轮起点 `14,895,460,810`，新增 ≤0.7 GiB=`751,619,276`，有效停止线 `min(15 GiB, 14.7 GiB, 起点+0.7 GiB)=15,647,080,086` bytes。旧轮失败/占用保留，不重置起点。
- 最终 runtime `15,432,749,717` bytes、154 runs；本轮新增 `537,288,907` bytes；剩余 `214,330,369` bytes。未清理/迁移/换根/扩容。

### 采纳与实现

- 产品代码 `8713542`（预算常量；recovery.py 行为自 `5ac39c3`）；最终被测 SHA `b1f698c`（support/test 修正）。
- S1：`process_identity` 三态；查询未知/异常保持 UNKNOWN，不杀、不虚报成功。
- S2：worker 在 Popen 后用局部异常保护 kill/wait，原异常与 cleanup 异常分别保留（`add_note`）。
- S3：父侧从本 operation `sync_directory` 读取 child-start；不信任坏 marker；在释放父锁前用预编译 probe 确认 backend 消失；若仍存在，用绑定 `backend_pid` 执行 `pg_terminate_backend(<literal>)`，再等 backend 消失；cleanup/backend 错误分别保留。

### 动态结果

| 场景 | 结果 | 证据 |
|---|---|---|
| S2 worker 身份查询异常后 Popen kill/wait（受控进程，无 PG） | **PASS** | 5 个 no-PG 节点 `5 passed in 7.10s`（`8713542`）；受控 child 被终止，原 RuntimeError 传播 |
| 未知身份/错误 token 不误杀 | **PASS** | 同名进程错误 token 存活；未知/异常抛 SupportError，不杀 |
| 损坏 marker / child-start 读取失败 | **PASS** | `owned_child_identity` 回退/拒绝，无坏索引 |
| 真实 backup cleanup→backend→父锁释放 | **PASS** | run `a6bae84d…`：child-start child 13064/token `639294523550438510`；marker backend 10724、`xact_start`；probe 在锁内确认 backend 消失；worker exit17；无 completion |
| 真实 restore 同顺序 | **NOTRUN（预算）** | `993fa7b1…` 的 target provision 因剩余 `214,330,369` bytes < 256 MiB 预留被拒，未创建 target |
| marker 缺失最终分支 | **NOTRUN（预算）** | 低资源 helper 证据可复用；真实 child/backend 分支未跑 |
| 真实 PG tool 已创建后身份查询/child-start 写异常 | **NOTRUN（预算）** | 受控 Popen 证据已覆盖 S2 代码路径；未在真实 pg_dump 上注入 |

### 首次失败与修复链

- 首次 backend-before-release：`bqfxanuqp` 两项 FAIL（backend 在锁内仍存在），因为只杀 client 不足；修复 `eb6a674` 增加 `pg_terminate_backend`。
- 第二次：`bch2eix2e` 两项 FAIL（`EXECUTE` 参数不被接受，`UndefinedParameter`）；修复 `b1f698c` 用字面量 pid。
- 第三次：backup PASS，restore 因 target provision 预算不足 FAIL；未再重跑。全部失败 run/日志保留。
- `dcbcd322`/`946cbbe` 的准确首次失败链见上一节更正，不改写。

### 结论与缺口

- B3 的“cleanup→backend→父锁释放”已在真实 backup 路径 PASS；restore 路径、marker 缺失、真实 PG tool 异常注入仍 NOTRUN。
- 最小剩余缺口：restore 场景 ~200 MiB + marker 缺失 ~120 MiB + 真实 PG tool 异常 ~120 MiB + 安全余量 ~150 MiB ≈ **0.55–0.6 GiB**；当前剩余 214 MiB 不足。
- **暂不建议正式 R04 两轴独审**；需追加约 0.6 GiB 定向预算完成上述最小场景，或由总调度明确接受 NOTRUN 限制。B1/B2/B4 现有证据按代码差异适用，不因本轮支持代码改动失效。

## 2026-11-05 B3 最后动态补证（新 0.75 GiB 轮）

### 授权与最终候选

- 起点 `15,432,749,717`，新增 ≤0.75 GiB=`805,306,368`，有效停止线 `min(16 GiB, 15.5 GiB, 起点+0.75 GiB)=16,238,056,085` bytes；旧轮记录不改写。
- 产品代码 `0ad999b`（预算常量与 backend 身份绑定；`recovery.py` 行为未变）；最终被测 SHA `3759df2c69fc5cd46b4abe4b9bb9964b48968f0e`；docs HEAD `0ad999b`（本段提交后更新）。
- 最终 runtime `15,997,007,804` bytes、162 runs；本轮新增 `564,258,087` bytes；剩余 `241,048,281` bytes。未清理/迁移/换根。

### 结果

| 场景 | 结果 | 证据 |
|---|---|---|
| B3-1 真实 pg_dump 已启动后 token 查询异常 | **PASS**（`2d2242d`） | 1 passed / 9.70s；真实 pg_dump 由 Popen 启动，注入令牌查询 RuntimeError；局部 kill/wait 后无 `t18a-pg-dump` backend；原异常传播 |
| B3-2 真实 restore cleanup→backend→父锁释放 | **FAIL→NOTRUN（预算）** | 备份路径此前 `a6bae84d…` PASS（child 13064/backend 10724，probe 锁内确认消失）。restore 多次未达目标：首次 backend 未先终止；修复 `eb6a674` 后 `EXECUTE` 参数错误；修复 `b1f698c` 后仍因 `pg_terminate_backend` 在锁下超时；`a73eae7` 增 5s 等待；最终 `3759df2` 仍未完成——run `29c97401…` 的 RESTORE 因剩余预算不足在 `_restore_impl` 前置 `ContractError` 拒绝，未进入 DB_RESTORE。无 target 故障证据 |
| B3-3 marker 缺失真实分支 | **NOTRUN（预算）** | 低资源 helper 证据（损坏 marker/child-start）可复用；真实 child/backend 分支未跑 |

补充：B4 公开 budget 审计复用 `9a0b856a…`/`39c12de3…`；no-PG 6 节点 `6 passed in 6.78s`（`0ad999b`）覆盖预算收紧、未知身份/异常、错误 token、坏 marker、worker Popen 异常清理。

### 关键修正与实际采用

- `BackendProbe.terminate` 现同时约束 `pid + datid + application_name + backend_start + xact_start`（`pg_stat_get_activity` 无 `datname`，用 `datid` 对当前库）；不匹配/查询失败保持 UNKNOWN，不操作。
- 父侧 `cleanup→backend 终止→probe 确认消失` 在释放父锁前执行；backup 路径已 PASS；restore 因 budget 未到达该路径。
- 失败链保留：`bqfxanuqp`（backend 未先终止）、`bch2eix2e`（EXECUTE 参数）、`bgi8qunrq`（terminate 超时/参数）、`bi4ke3cmp`（restore 预算拒绝后 worker 等待超时，已停止并停 cluster）。均未改写。

### 缺口与建议

- 当前剩余 `241,048,281` bytes **低于 provision 256 MiB 预留**，无法再创建 restore source/target；B3-2 restore 与 B3-3 无法在剩余额度内完成。
- 最小缺口：restore 场景 ~300 MiB（source+target+restore 预留）＋ marker 缺失 ~120 MiB＋安全余量 ~150 MiB ≈ **0.55–0.6 GiB**；需追加约 0.6 GiB 新一轮授权。
- B1/B2/B4 证据未受产品代码改动影响；B3-1 PASS、B3-2 backup PASS、B3-2 restore/B3-3 NOTRUN。**暂不建议正式 R04 两轴独审**，直至 restore 顺序与 marker 缺失补齐或总调度明确接受限制。

## 2026-11-05 B3 两项最终补证（0.6 GiB 轮）

### 授权与候选

- 起点 `15,997,007,804`，新增 ≤0.6 GiB=`644,245,094`，有效停止线 `min(16 GiB, 15.5 GiB, 起点+0.6 GiB)=16,641,252,898` bytes；旧轮记录不改写。
- 产品代码 `9eb0af6`（预算常量；`recovery.py` 行为自 `5ac39c3` 未变）；测试/夹具至 `ea62569`；**最终被测 SHA `ea625698c8b2f42674a5428e0e88eac7e43c066f`**。
- 最终 runtime `16,265,112,286` bytes、165 runs；本轮新增 `268,104,482` bytes；剩余 `376,140,612` bytes。未清理/迁移/换根。

### 结果

| 场景 | 结果 | 证据 |
|---|---|---|
| B3-2 真实 restore：cleanup→backend/txn 终态→父锁释放 | **PASS（`9eb0af6` 实测，按未变路径复用于 `ea62569`/`d91d221`）** | run `c239f17a-82f8-48eb-b865-4eccc335594f`：source `7704588832072711428`/63181，target `7704588904633372160`/63182；child-start child 34672/token `639294612003409420`；marker backend 40772、`backend_start`/`xact_start`；probe 按 pid+datid+app+start+xact 身份匹配后终止，`wait_absent()` 在父锁释放前通过；worker exit17；无 `restore-receipt.json` |
| B3-3 真实 PG child/backend 存在后 marker 缺失 | **PASS**（`ea62569`） | run `0ec4ac2b-fa31-4b58-8fe2-fb9ecbf79b7d`：source `7704589248375109640`/63181；child-start child 20744/token `639294612826838180`；worker 在锁下 exit17 后由测试删除 marker（受控“不可读”），`_boundary` 为 None；按本 operation child-start 清理 child，probe 按唯一 app/datid 身份终止 backend 并 `wait_absent()`；无 completion |
| B3-1 真实 pg_dump token 异常 | **PASS（复用）** | `2d2242d`：1 passed / 9.70s；真实 pg_dump 启动后注入 RuntimeError，Popen 有界 kill/wait，无 backend |

补充：no-PG 6 节点 `6 passed in 6.78s`（`0ad999b`）；B4 budget 审计复用 `9a0b856a…`/`39c12de3…`。

### 失败→修复→重测

- B3-2：`bqfxanuqp` backend 未先终止 → `eb6a674` 加 terminate；`bch2eix2e` EXECUTE 参数错误 → `b1f698c` 字面量；`bgi8qunrq` terminate 超时 → `a73eae7` 5s 等待；`aa337059` EXECUTE 参数数量 → `3759df2` 只传 pid；`29c97401` 预算前置拒绝。最终 `c239f17a` PASS（实测 `9eb0af6`，按未变路径复用于 `ea62569`/`d91d221`）。
- B3-3：首次 `c3ee35f1` 因双锁下进度仍先写 marker，`marker is None` 断言失败；`ea62569` 改为 worker 在锁下 exit17 后由测试删除 marker，保证 child/backend 已存在而 marker 不可读；`0ec4ac2b` PASS。该“缺失”是受控删除，不是自然写入失败，报告如实区分。
- 全部失败 run/日志保留；`dcbcd322`/`946cbbe` 首次失败链不改写。

### 结论

- B3-1、B3-2、B3-3 均取得 PASS；剩余风险：marker 缺失为受控删除而非自然写失败；`pg_terminate_backend` 依赖 10s statement/5s server wait；TOCTOU 未消除；Linux/POSIX/CI、完整模块未跑。
- B1/B2/B4 与 Q1/Q4/Q5/Q7/Q9/Q10 证据按未变产品范围适用；Q3 按新轮预算。
- **建议**总调度考虑启动正式 R04 两轴独审（仅建议，本次未授权启动）。

## 2026-11-05 R04 第 1 轮修复（F1–F4）

### 修复与候选

- 产品代码 `ca07815`（CIM 适配层、restore CAS 闭包阶段化；`recovery.py` 行为基线仍含 `5ac39c3`）；测试 `7b24b9d`；**最终被测 SHA `7b24b9d4e83f9a0303543a545cce4b6b94cb9792`**。
- F1：Windows `Get-CimInstance` 加 `-ErrorAction Stop` 并 `try/catch` 输出 `ERROR|`；Python 仅在接受明确 `ABSENT` 且 stderr 为空时判 absent，`ERROR|`/stderr 非空/不可解析均 UNKNOWN。适配层测试直接伪造 subprocess 返回（error+ABSENT）验证不假 gone。
- F2：`test_in_progress_timeout_after_tool_start_cleans_child` 改为锁内 `BackendProbe` 收口；测试在释放 sync 前终止本 operation 的 progress backend，使 worker 必然等待，`finish_worker(timeout=0)` 确定性超时；child 清理/backend 终止/`wait_absent` 均在父锁释放前，body/cleanup 错误分别保留。
- F3：restore 的 `_cas_inventory`、`reference_closure`、`_compare_closure` 移入 `VERIFY_CAS_CLOSURE` action（`_verify_cas_closure_action`），真实失败获得阶段 START/END、exit、类别、日志哈希，不再回退 generic REJECTION。
- F4：B3-2 版本标注更正为 `9eb0af6` 实测、按未变路径复用于 `ea62569`/`d91d221`。

### 动态结果

| 项 | 结果 | 证据 |
|---|---|---|
| F1 CIM 适配层 error+ABSENT | **PASS** | `test_cim_error_does_not_become_absent`；与 F3/身份/坏 marker 共 4 节点 `4 passed in 3.12s`（`ca07815`）；`process_identity` 返回 None，不判 absent |
| F2 工具启动后超时 | **PASS** | run `5cf2359a-a3f8-4755-9d07-7b388a78bfc8`；`1 passed in 17.26s`（`7b24b9d`）；worker 等待、`finish_worker(0)` 抛 SupportError；child 终止、probe 锁内 `terminate`+`wait_absent`；无 completion |
| F3 restore CAS 闭包失败阶段 | **PASS（helper/stage）** | `test_restore_cas_closure_failure_is_staged`：真实 `_verify_cas_closure_action` 在 `VERIFY_CAS_CLOSURE` action 内触发 `_cas_inventory` 失败；日志 START/END、exit1、`RECOVERY_INTEGRITY_FAILED`，无 `REJECTION.log`。未用 public restore+PG，属直接 stage helper 证据；旧真实 restore 链按未变路径复用 |
| F4 版本标注 | **PASS（docs）** | 文档已改为 `9eb0af6` 实测、复用至 `ea62569`/`d91d221` |

失败→修复：F2 首次 `bvws0i3cg` 因 worker 在 timeout 前已 mark/exit，`finish_worker(0.0)` 未抛错；改为先终止本 operation progress backend 使其等待，再固定超时，`5cf2359a` PASS。F1/F3 无首轮失败。

### 资源与结论

- 最终 runtime `16,410,258,580` bytes、168 runs；本轮新增 `413,250,776` bytes；剩余 `230,994,318` bytes。未清理/迁移/换根。
- F1–F4 均已静态/定向证据收口；F3 为 stage helper 直接证据，未声称 public restore 全链重跑；F2 的超时由测试受控终止 progress backend 触发，非自然网络超时。
- B1/B2/B4 既有证据按未变范围适用；R01/R02/R03 FAIL 与首次失败保留。
- **建议**总调度启动新的独立 R04 受影响范围复审（新 delegate，非原 reviewer 续聊）；本次未授权启动。

## 2026-11-05 R04-R1 正式两轴复审结论

- 被审 docHEAD `965aeae0e85fd497291bf406274ba3ea03d63c9c`；被审测试树 `7b24b9d4e83f9a0303543a545cce4b6b94cb9792`；产品 `ca078150ba688db0e4c5fc97296313824a081944`。后续 `14976a2` 仅为严格 mypy 类型修正，行为等价；不得把 docs 后续 SHA 冒充被审 SHA。
- **Standards R04-R1：PASS_WITH_LIMITS，必要阻塞 0，新增 P1/P2/P3 均 0。** 入口：`thread:delegated-task:command:mcp:4ea5d0b8-fc46-4259-a3fa-3c806f280599:delegate-task:3de22e28-8658-4fc1-8a40-dc828eef747b`。
- **Spec R04-R1：PASS_WITH_LIMITS，必要阻塞 0，新增 P1/P2/P3 均 0。** 入口：`thread:delegated-task:command:mcp:4ea5d0b8-fc46-4259-a3fa-3c806f280599:delegate-task:5f0137fe-d6b7-4a0f-a506-5200909f637c`。
- 原 R04 两轴 FAIL（各 2×P2）保留不改写；本轮 F1 CIM 适配层、F2 锁内超时收口、F3 restore CAS 闭包阶段化、F4 版本标注均判定关闭。F2 为受控终止本 operation progress backend 后的真实工具超时，不是自然网络超时；F3 为真实 stage action 直接证据＋公开入口静态集成＋未变审计链复用，未新跑 public restore+PG；自然 marker 写失败、POSIX/Linux、正常 CI、完整组合模块、prepared transaction、严格 TOCTOU 仍 NOTRUN。旧完整链 `c3dc538d` 属 `327f0e7`，不升级为最终完整 PASS。
- 范围仅冻结 T18-A TEST/SYNTHETIC；非 PROD 恢复、真实交易、T18-B/C/D/T19 验收，不授权 Merge。

### PR #44 正常 Linux CI 失败与修复

- 失败绑定 `a2c637d`：PR run `41992787782` / job `127128746278` 与 push run `41992715553` 均 failure；PG18/provision DEVTEST/ruff/format/mypy/migrate DEV 成功，Full tests 失败，health/precommit skipped。pytest collected 1655，**1 failed / 1454 passed / 1552.61s**；`tests/test_t18a_backup_restore.py` 10 项全通过。
- 失败 node：`tests/test_t18a_contracts.py::test_terminate_and_wait_does_not_kill_reused_token`（Linux Python 3.14）。错误 token 后进程仍存活；正确 token 后 `terminate_and_wait` 30s 超时。根因：POSIX `process_identity` 仅看 `/proc` 存在与 comm/stat/starttime，未看 stat state；Popen owner 尚未 `wait()`，SIGKILL 后为 Z zombie，`/proc` 仍存在，循环误判 alive。
- 修复 `59d8dad`：POSIX 解析 `/proc/<pid>/stat` state，`Z`/`X`/`x` 返回新 `EXITED` 状态；`terminate_and_wait` 将 `ABSENT`/`EXITED` 视为终止成功，`terminate_child` 只对 `PRESENT` 操作；`process_name`/`process_start_token` 仅对 `PRESENT` 返回值。`EXITED` 表示不可再执行但可能尚未 reap，不称已 reaped，也不对未知 PID 盲杀。Windows CIM 分支保持原三态，不回退。
- 局部 no-PG 回归：`test_posix_process_identity_running_zombie_absent`（真实解析 R/Z/absent/读失败/malformed）、`test_terminate_and_wait_accepts_exited_lifecycle`、CIM 适配层与错误 token 节点共 `4 passed in 3.97s`；本地未创建 PG，POSIX 真实由正常 CI 覆盖。CI 新 exact-head 运行待触发，不重跑旧 SHA。
