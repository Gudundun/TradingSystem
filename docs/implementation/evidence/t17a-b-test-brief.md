# T17-A B：完整 TEST 进程支持与受控 PG 包

授权：2026-10-31 用户直接授权 T17-A；主执行 Sol，见 [阶段原交付与冻结契约](../T17-A-human-wait.md)。基线为包含本简报的精确提交（由派单给出）；不继承父会话。禁止再次委派。

先实核实际 cwd/root/branch/HEAD/dirty、平台 project/worktree 绑定，读 AGENTS/invariants/ADR006（含现行模型策略）/GitWorkflow、IP6D4.18/4.19、原交付、本简报、实际源码与测试 helper。报告真实读到的路径/版本/缺件。代码只在平台 `isolation:worktree` 中写，不能只 cd 主目录或 shell 自建 checkout。

## 冻结 API 与白名单

实现白名单仅 `tests/t17a_support.py`、`tests/t17a_wait_worker.py`、`tests/test_t17a_wait_integration.py`、`tests/test_t17a_wait_support.py`、`docs/implementation/evidence/t17a-b-test-report.md`。这是可独立验收完整局部包：专用TEST环境管理、真实新进程驱动、必要场景组装、PG验证、诊断自修及交付；不是只写几个单测。不得改源码、迁移、共享 helper/CI、主交付或其他测试。发现关键事务/权限/跨模块问题报给 Sol，保留红，不改冻结语义求绿。普通本包问题自主修复。

- `WaitStore(authority: ApprovalStore)` 位于 `approval.wait.infrastructure`。submit(dict WaitCommand) → 包含 wait_id/request/state/closure；status(wait_id) → WAITING/SUBMITTED/CANCELLED/INVALIDATED 或原 disposition，SUBMITTED 携带 workflow_run_id，有原 Decision 则携 decision。
- WaitCommand：contract_version=approval.human-wait@1，applicability=SYNTHETIC_TEST_ONLY，wait_id=UUID，path=HUMAN，approval_contract_version=approval.decide@1 或 @2，精确 plan_ref/action_ref/state_ref/policy_snapshot_ref/display_ref。`@2` 必须匹配 pcr.plan@2 与原 replanning ApprovalPolicy @3，旧 @1 不升级。
- `dispose({wait_id, disposition}, admit_callback)`，callback(adapter: ApprovalStore, original_command: dict) → str。callback 在组合入口建立原 PostgresRuntime，definition=approval.decide@1 / operation=approval.decide，capabilities={operation:adapter}，调用 admit_operation；key 必须 `approval-wait:<wait_id>`，原 BUDGET 和 clock.now 显式传入。这样原审批 DTO/Workflow specification 不变。随后原 runtime/ApprovalStore 执行、query/resume，不能自己写审批表冒充。
- `cancel({wait_id,cancellation_id:UUID,reason})`。只缩减 pending，已提交不可cancel。submit/dispose/cancel 同内容重试保留身份，异内容冲突；同精确绑定换wait UUID返回原wait或冲突，不创造第二效果。
- CLI 新入口 approval-wait-submit/status/dispose/cancel，均 --command-file，dispose 还要显式 --max-attempts/--elapsed-seconds/--lease-seconds/--backoff-seconds。dispose 只原子受理，输出 run ID；用原 approval-resume 有界执行。等待不产生 lease/Attempt/Decision/Envelope；审批后原 revoke 保留。
- Sol 已写迁移测试 `tests/test_approval_wait_migration.py`，依赖你提供 `tests.t17a_support.cluster(revision: str = "head")` context manager，yield dict[str,str] 完整子进程环境。不得修改此测试；可以运行并报告发现。

## TEST 环境硬边界

本机唯一获准 runtime 根 `D:\TradingSystem_Development\T17-A-runtime-20261031`，主执行已实核不存在后创建空目录；所有环境/cluster/packet/receipt/日志/pytest临时目录放在其下。每条测试命令显式固定 RUNNER_TEMP 为此根；新进程完整继承同一 env。禁止旧 `tests.test_market_integration.provision()` 默认（它会建 DEV）；只可复用 migrate/private。不要读/写任何旧 runtime、旧 clone、E 两路径、源码 DB/CAS；不输出env秘密，不建DEV/PROD，不清理数据。

`cluster` 强制显式 RUNNER_TEMP，根身份/非源码/非link/新UUID子目录核验，现有 `scripts/provision_postgres.py --test-only --root <new-uuid-root> --port <free> --bin-dir <actual>`。PG18 Windows默认bin `C:\Users\tanghulu\.local\share\tradingsystem-t01\binaries\pgsql\bin`，Linux CI默认 `/usr/lib/postgresql/18/bin`；可用现有 TS_T05_PG_BIN。注入 .test.env 仅内存或runtime文件，不打印，不进报告/Git；核 ts_test/ai_investment_test、DEV absence、真实health（latest revision）。模块专用 cluster 避免既有相同文档身份不同 PDF 污染；fixture仅停止自己创建进程，保留实例/失败证据。父进程真实 subprocess/硬退出 os._exit(17)/新进程重建，不能用 mock WAITING。

## 最小验收

1. 正式 Owner 上游链/实际 Display，submit COMMITTED硬退出，新进程同wait仍 WAITING，0新增Approval action/Decision/Envelope/Attempt，精确refs/hash/截止不变，无长期lease。
2. 明确 APPROVE/REJECT/CANCEL 各终点；可增加原 DEFER/REQUEST_REEVALUATION，不把其冒充等待。合法approve原 decide形成最多一个auth；reject/cancel无auth。
3. 重复submit（含换UUID同精确绑定）、disposition/cancel重试与异内容冲突；并发两个真实进程approve/cancel至多一个有效关闭/至多一个auth；错OS principal拒绝（TEST注入身份不冒充真实人）。
4. 等待间 expiry/ApprovalPolicy revoke/Plan superseded/State变化拒绝新权，保存失效事实；原字段/政策不刷新，不改 cutoff。时间仅TEST显式时钟；可复用现有测试重建能力但不伪造金融权限。若时钟注入需 patch 原 ApprovalStore._now，它被受理adapter委托复用。
5. disposition受理前/后崩溃原子，合法审批 publication已提交后硬退出/丢completion，新进程原恢复，不再签发；其后cancel冲突不能抹合法auth。publication前失败无半份auth。保留attempt/request/completion身份。
6. 新 @2 Plan/@3 authorization兼容至少一条链；旧 V0/@1依然可用。原BDE证据可复用，不把重跑旧测试当新A证明。
7. 模块自身 Ruff/format/mypy（可限定新文件但应真实可用）和定向PG结果，Sol迁移测试一并运行；完整LinuxCI由主执行后续做。失败不删除/覆盖，报告每个原红/修复/未运行项与实际日志位置。

可读原正式链：`tests.test_approval_integration.Harness`（@1）、`tests.test_nonzero_replanning_integration.Chain`（@2/@3）及 `tests.t17_process_support` 的正式重建/时钟注入/故障点。勿把已有 Harness.approve 自动签发的结果当未决等待；应构造相应 Plan/Policy/display 后走新 wait。纯support单测与真实PG分开。

## 交付

在白名单内自主完成实现、模块内集成、受控PG运行、自修；commit 自己精确文件，不 push/PR/merge。报告实际绑定、输入SHA、改动文件、完整命令/终态、失败证据、未覆盖项、核心异议、最终SHA与可整合路径。原输入与用户范围不变，不按PASS预设结论。费用/Token/底层实际路由与thinking无遥测均 UNKNOWN。等待完成由平台事件唤醒，不让主执行轮询。
