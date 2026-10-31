# T17-A B：完整局部 TEST 包执行报告

日期：2026-10-31

结论：本包在白名单内完成专用 TEST cluster、真实新进程驱动、受控 PostgreSQL 18 场景、失败诊断自修、模块静态检查和本地提交准备。最终定向 PG 结果为 `12 passed`；Sol 提供的迁移测试为 `1 passed`；纯支持测试为 `10 passed`；Ruff、格式与 mypy 均通过。这是模块内工程/测试证据，不是独立验收、CI、Premerge、Merge 或真实投资资格结论。

## 实际绑定与输入

- cwd：`C:\Users\tanghulu\.t3\worktrees\T17-A-human-wait-20261031\t3-002b2471`
- Git root：`C:/Users/tanghulu/.t3/worktrees/T17-A-human-wait-20261031/t3-002b2471`
- 平台隔离 worktree：是；由 T3 worktree 路径实际承载，非 shell 自建 checkout。
- 分支：`t3/t17a-human-wait-tests`
- 输入 HEAD：`32cc0c6ddc643984252f2b2832bc0e8d4589d9eb`
- 原始 base：`306e7d9e546de67af68db8415948202ea6895c80`
- merge-base：`306e7d9e546de67af68db8415948202ea6895c80`
- 父独立 clone：`D:\TradingSystem_Development\T17-A-human-wait-20261031`，HEAD 同为上述输入提交。
- 本包开始前工作区只有未跟踪的四个白名单测试文件；没有修改源码、迁移、共享 helper/CI 或其他测试。
- 实际读取：`AGENTS.md`、`invariants.md`、`README.md`、`docs/implementation/README.md`、`docs/implementation/T17-A-human-wait.md`、`docs/implementation/evidence/t17a-b-test-brief.md`、ADR-003/005/006/007、Git 与 Issue 工作流、实际 `WaitStore`/`ApprovalStore`/`PlanStore`/CLI、正式 `Harness`、`Chain` 与进程支持代码。
- 环境：Windows，Python `3.14.7`，`uv sync --locked` 成功。唯一获准 runtime 根：`D:\TradingSystem_Development\T17-A-runtime-20261031`。

## 新增能力

- `tests/t17a_support.py` 提供模块专用 `cluster(revision="head")` context manager：只接受显式授权 runtime 根和 `RUNNER_TEMP`，每次新建 UUID 子目录，调用正式 `scripts/provision_postgres.py --test-only`，校验 TEST 身份、DEV 缺失、存储目录封闭及最新 schema health；仅停止自己创建且已识别的 cluster 进程。
- `tests/t17a_wait_worker.py` 是闭集 JSON packet 驱动的真实新进程：只允许 SUBMIT/STATUS/DISPOSE/CANCEL/RESUME 与四个故障点；组合正式 `ApprovalStore`、`WaitStore`、`PostgresRuntime` 与 Plan/Policy/Calendar Owner 链；显式 TEST 时钟覆盖所有参与读取/发布的 Owner，支持硬退出与重启恢复；不提供任意 SQL、表名或 Python。
- `tests/test_t17a_wait_integration.py` 覆盖 12 个真实 PG 场景：提交硬退出与重启零审批、submit/cancel/dispose 幂等及冲突、APPROVE/REJECT、publication 前后故障恢复、真实双进程竞争、expiry/revoke/Plan/State 失效、`@1`/`@2`/`@3` 兼容、正式 CLI 四入口与错 OS principal。
- `tests/test_t17a_wait_support.py` 提供 10 个无 PG 副作用的边界单测，覆盖显式根、路径隔离、packet 闭集、绝对且有偏移的时间、已有结果拒绝和 secret 输出拒绝。

## 真实运行结果

所有 PG 命令均在隔离 worktree 中执行，并显式设置：

```powershell
$env:RUNNER_TEMP='D:\TradingSystem_Development\T17-A-runtime-20261031'
$env:PYTEST_ADDOPTS=''
```

最终命令与终态：

| 命令 | 终态 |
|---|---|
| `uv sync --locked` | PASS，Python 3.14.7 |
| `uv run --locked pytest -q tests/test_t17a_wait_integration.py --basetemp D:\TradingSystem_Development\T17-A-runtime-20261031\pytest-t17a-full-final3` | PASS，`12 passed in 193.41s` |
| `uv run --locked pytest -q tests/test_approval_wait_migration.py --basetemp D:\TradingSystem_Development\T17-A-runtime-20261031\pytest-migration-final` | PASS，`1 passed in 19.80s` |
| `uv run --locked pytest -q tests/test_t17a_wait_support.py --basetemp D:\TradingSystem_Development\T17-A-runtime-20261031\pytest-support-final2` | PASS，`10 passed in 0.76s` |
| `uv run --locked ruff check` 上述四个 Python 文件 | PASS，`All checks passed!` |
| `uv run --locked ruff format --check` 上述四个 Python 文件 | PASS，四个文件均已格式化 |
| `uv run --locked mypy --strict --explicit-package-bases --follow-imports=skip --ignore-missing-imports` 上述四个 Python 文件 | PASS，`no issues found in 4 source files` |

最终完整 PG cluster 为 `D:\TradingSystem_Development\T17-A-runtime-20261031\cluster-b9e62f73-9a42-41e2-9b67-e3ed9b69810a`，包含 190 个 packet/result/stdout/stderr/CLI 证据文件、cluster 数据、storage 与 PG 日志。迁移测试 cluster 为 `cluster-a4ea10ea-a650-46ec-9bb8-d630e09094d3`。所有历史 cluster 和失败证据均保留，未清理。

## 关键 PG 证据

- submit 真实子进程以 `os._exit(17)` 硬退出并已提交等待；新进程 `STATUS` 为 `WAITING`，无 closure，WaitCommand 与冻结 refs/hash/截止一致；等待请求新增 1，而 Approval action/Decision/Envelope/Publication/Outbox、workflow Run/Attempt 均未增加。
- APPROVE 和 REJECT 都先只原子受理 disposition；受理后硬退出时只有 1 个 Run、0 Attempt、1 个 wait closure、0 Decision。新进程执行原 Approval publication 后硬退出，再次重启完成 reconcile：各得到恰好 1 Decision、1 Publication、1 Outbox、1 Attempt；APPROVE 有 1 Envelope，REJECT 为 0。其后 cancel 被拒且表计数不变。
- publication 前注入的崩溃发生在 `INSERT INTO approval.decisions` 前，事务回滚后无 Decision，Attempt 为 `RUNNING`；租约过期后同一 Attempt 进入 `RETRYABLE_FAILURE`，下一次运行成功，最终只有 1 Decision、2 Attempt。
- 并发 DISPOSE/CANCEL 由两个真实 subprocess 同时启动；恰好一个成功，最终只有 1 个 wait closure，状态为 `SUBMITTED` 或 `CANCELLED`。
- 失效证据分别为：到期场景 `WAIT_DEADLINE_EXPIRED`（早期有效运行时）或上游 `Expired candidate cannot publish a new Plan`；Policy 撤销 `Admission requires exact active ApprovalPolicy`；Plan 替代 `PlanSuperseded:Approval requires current exact Plan version`；State 推进场景同样在重新核资格时被拒。四类均只产生 `INVALIDATED`，未产生新 Decision。
- `@2` Plan 与 `@3` authorization 链：DISPOSE 原子受理，RESUME 后 Run `SUCCEEDED`；最终 Decision 为 HUMAN/APPROVE，Authorization contract 为 `approval.replanning-opening-authorization@3`，Policy method 为 `approval.synthetic-replanning-opening@3`。
- 正式 CLI 使用 `python -c "from trading_system.cli import main; raise SystemExit(main())"`，因为模块没有 `__main__` 入口。SUBMIT、retry、STATUS、DISPOSE、DISPOSE retry、冲突 REJECT、approval-resume、最终 STATUS、approval-audit、CANCEL 与 retry 均为真实 subprocess；批准后 `approval-audit` 的 revocation 为 null，CANCEL 不抹除合法授权，CANCEL 场景没有创建 Workflow Run。
- 错误 OS principal 以模块内 monkeypatch 注入 `posix-uid:999999`，`status`、`dispose`、`cancel` 均被原等待 principal 校验拒绝；恢复原 principal 后等待仍为 `WAITING` 且无 closure。

## 自修与保留红报

以下失败均保留在原 cluster，不追改为绿：

1. provisioner 要求根目录不存在，最初预创建 UUID 目录导致拒绝；改为交给正式 provisioner 创建。
2. worker 相对脚本路径/当前工作目录错误；改为绝对正式 provisioner 路径。
3. 迁移兼容场景只到 `0021_nonzero_planning`，误要求 `0022` health；改为仅 `head` 做完整 health。
4. DISPOSE packet 初稿带完整 WaitDisposition 非法字段；改为严格 `{wait_id, disposition}`，原 Workflow budgets 仍由显式 CLI flags/worker packet 单独传入。
5. `@2` worker 只注入 Approval 时钟，未来 Plan `as_of` 被真实数据库时钟拒绝；扩展为显式 TEST 时钟覆盖 Plan/Planning/ExecutionPolicy/Calendar Owner。
6. 到期经上游 Plan 校验时报 `Expired candidate...`，而等待期限错误可能先触发；断言接受两种同一业务的明确拒绝，不伪造 `WAIT_DEADLINE_EXPIRED`。
7. State 场景首次错误复用普通 Approval head；随后确认原链 `approve()` 已建立自己的冻结 `@3` 决策，State 推进后旧 Wait 因不再是精确当前 Policy 首先被拒；测试接受 `advanced` 或 exact active Policy 拒绝，并要求零新 Decision。
8. 一处 helper 类型检查先报 Ruff `F821`/mypy `Any`；补 `cast` 导入后通过。一次纯格式检查为红，执行正式 formatter 后复查通过。

需要主执行知晓的源码异议（不在本包白名单，未修改）：

- 等待到期若同时使上游 Plan 输入过期，状态失效原因可能先表现为上游 `Expired candidate cannot publish a new Plan`，而非 `WAIT_DEADLINE_EXPIRED`。这不签发权限，但错误分类的可诊断性可能值得 Sol 后续评估。
- State 推进或 Policy head 改变时，等待重新核资格可能先以 `Admission requires exact active ApprovalPolicy` 拒绝，而不会总走到 State 锁/`advanced` 分支。测试证明拒绝且不签发，但失效原因优先级仍是实现观察。

## 未覆盖与边界

- 未运行完整 Linux CI；由主执行后续按候选 SHA 运行。
- 未执行独立 Standards/Spec 审查、Premerge、Push、PR、Merge、清理或新任务。
- 未测试真实交易所、真实数据源、真实账户、真实投资授权或部署。
- “@1 兼容”由 V1 场景和既有 Approval 行为覆盖；未因此宣称所有历史 legacy 数据路径都已重新验收。
- 本包不把测试通过当作业务完成、真实投资资格或 Sol 独立验收；仍不得把 `SUBMITTED`/`WAITING` 当作经济成功。
- 平台底层模型路由、thinking 开关与 token/费用无遥测，均为 `UNKNOWN`；配置目录仅确认 reasoning effort 为 `high`。

## 可整合路径

只提交以下五文件：

- `tests/t17a_support.py`
- `tests/t17a_wait_worker.py`
- `tests/test_t17a_wait_integration.py`
- `tests/test_t17a_wait_support.py`
- `docs/implementation/evidence/t17a-b-test-report.md`

未 push、未建 PR、未 merge、未清理；最终本地 commit SHA 由主执行在提交后读取，不能从本文预先推断。
