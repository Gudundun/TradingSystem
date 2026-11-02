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
