# T17 Crash-safe Action Loop：开工与故障契约

2026-10-30；直接用户授权任务，无关联 Issue，编号不映射 GitHub Issue。

## 身份、授权与输入

唯一主执行为 T17 Sol 会话，平台 project `mcp:be201be4-b762-44a1-8c8b-febbc5072be6`，项目根 `D:\TradingSystem_Development\T17-crash-safe-20261030`。平台 worktree_status 返回 attached=false、worktreePath=null、branch=null；实际 Git 分支 `codex/t17-crash-safe-action-loop`，开工 clean，base/首次实时 main 均为 `0f47bc67b60e7bff466b3e5c69a58ea8d6104a5e`。本地 `.git` 独立、无 alternates、仅本 clone。平台和 Git 字段分别报告。

用户授权规格核对、限定实现、必要本地真实进程故障测试、独审、提交、push、PR 和 Premerge；禁止自动 Merge、其他 Ticket、真实交易、完整 SELL/Replay、收费服务和生产 AUTO。只写本 clone、指定新 runtime 和平台隔离委派白名单；保护所有历史目录、实例、会话和证据。

runtime 执行安排来自总调度：`D:\TradingSystem_Development\T17-runtime-20261030`。创建前实核不存在。仅任务 TEST DB/CAS、秘密文件、日志和进程回执；不在源码下建运行数据库、不关闭 provisioner guard、不用历史 helper 默认目录。既有 provisioner 同时创建 DEV/TEST，需要最小显式 TEST-only 参数后才可创建。RUNNER_TEMP 固定此根；所有实际参数和端口另留回执。

规格来源：现行 AGENTS/Git Workflow/ADR-005/006/协调及模型能力策略；IP-6D §4.27–4.29、Owner/PIT/不可变事实、IP-6E T17 与批准依赖图。T17 直接依赖 T15/T16；现基线包含两轮非零 State BUY 链。旧证据只复用有效范围，不重记为 T17 新增。

## 最小故障切面

|范围|已有证据/接口|本轮新增目标|当前边界|
|---|---|---|---|
|A Approval wait|T13 明确处置、expiry/revoke、丢 completion、CLI|实际等待中硬退出，重启仍等待且不签发|尚未发现持久化 HUMAN wait 接口；DEFER/未提交不冒充 wait，需上报|
|B Execution|T14/非零链已有异常回滚、已发布丢 completion|同一 Owner 请求：提交前硬退出；已提交未 complete 硬退出；新进程先核 publication 再决定 retry|不重复已有合格 opening 算法实现|
|C delivery/ack|T02 通用 test_operation delivery/ack；正式 Fill/accounting 有 outbox|正式业务事件+已有消费者重复 delivery/丢 ack/重启|当前只有 test_operation 消费器；未覆盖业务 C，不能造消费者求 PASS；影响整票无条件 Premerge|
|D Fill/账务|T14/T16 原子发布、CAS、防重、rebuild；旧测试为异常注入|Fill publication/outbox 及账务 Ledger/State/head/outbox 关键写入后、commit 前真实硬退出；commit 后只补 completion；V2 对 Ledger rebuild|主执行独占共享事务、迁移与核心恢复写入|
|E 冻结与失效|现有精确 Plan/Policy/Run-path/State refs，HUMAN/AUTO 分离、V0|故障前/故障/新进程后持久快照；间隔失效不能得新权限，合法历史可核验|Recovery 不等于 Replay；不把历史读授权用于新执行|

每个新故障必须通过独立 Python 进程 `os._exit(17)`，父进程核退出码；异常、mock 回滚不是硬退出。最小场景复用真实 Owner 两轮 BUY 链，不直接 INSERT 业务事实。未提交应无经济事实；已提交应事实不增、原 Request/refs 不变，仅补 workflow completion。Lease 使用明确既有 TEST 时钟，不 sleep 等待。

## 进程/快照包接口 v1 与分工

局部包白名单：`tests/t17_process_support.py`、`tests/t17_crash_worker.py`、`tests/test_t17_process_support.py`。输入固定 base SHA；不改生产 Owner、Runtime、迁移、其他测试或本文件。局部包由平台隔离 DeepSeek `magpie / auto/deepseek-v4.1-flash[1m]`、effort=high、thinking=true 完整实现、自修、静态/局部验证；实际 provider/backend/Token/费用仅按回执，未知 UNKNOWN。独审与开发分离。

进程入口 `python -m tests.t17_crash_worker --packet <absolute-json>`。packet 恰有 `schema_version=1, operation, mode, run_id, now, receipt_path`；operation 为 APPROVAL/FILL/ACCOUNTING；mode 为 CLAIM/PRECOMMIT/COMMITTED/RESUME/SNAPSHOT。now 必须带时区，是 TEST 明示时钟；receipt/packet 必须源码外且在显式 RUNNER_TEMP 内。环境必须显式 TEST，DB/CAS 由既有配置/秘密入口取得，拒绝 PROD。不得由 packet 接收 SQL、任意模块或命令。

既有 Owner 组合可复用 thesis_cli.build_plan_store，构造 ApprovalStore/FillStore/AccountingStore 和正式 PostgresRuntime。不得用 Chain 构造器在恢复时创建新事实。仅对白名单实例 `_now` 与 runtime fixed_test_time 使用 TEST 时间；不修改生产时钟语义。

CLAIM：原 Run claim 持久化后回执+硬退出。PRECOMMIT：正式 publish 事务内，监听对应 Owner 最后 outbox INSERT 执行后回执+硬退出；不得另起事务伪造写入。COMMITTED：正式 publish 返回后快照回执+硬退出。RESUME：新进程 claim 原 Run（既有 reconcile 先查 publication），有新 claim 时才 publish/complete；无 claim 时报告实际 status，不造成功。SNAPSHOT：只读。

回执 JSON 至少包含 packet version、pid、mode、run_id、operation、requested now、实际 workflow status、选定权威表的 row count 与稳定内容 SHA256。快照用严格静态表白名单，覆盖 workflow requests/attempts/runs、Approval decisions/envelopes/publications/outbox、Fill results/fills/outbox、Portfolio Ledger/State/head/accounting publication/outbox（实际名称亲核）。不得输出 DB URL、密码、秘密值或原始 driver 异常。回执先 flush/fsync，再退出。PRECOMMIT 快照区分事务内可见与提交后，最终以新连接/新进程读为准。

主执行 Sol 保留契约冻结、集成用例、权限恢复判断、共享事务/核心恢复/迁移（如有）及最终核验。普通局部包问题由原执行者自修，连续问题只接管受影响部分。A/C 缺口不能由局部包默默补架构或降级验收。整票候选须完整 base→固定 HEAD 两轴独审和 exact-SHA CI，再 Premerge；当前尚未达到。
