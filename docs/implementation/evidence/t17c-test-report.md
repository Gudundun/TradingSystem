# T17-C TEST 包：完整局部实现与运行报告

日期：2026-11-01

结论：本包在白名单内完成 `fill-delivery-*` 三条 CLI 入口、专用 TEST cluster 支持、闭集 packet 真实进程驱动、真实 PostgreSQL 18/独立进程验收与模块静态检查，并留下本地 commit。最终定向结果为纯支持测试 `60 passed, 1 skipped`、真实 PG/跨进程集成 `10 passed`；Ruff、格式、全项目 mypy 与 `git diff --check` 均通过。

范围声明：这是 T17-C 局部 TEST 包的工程与测试证据，不是独立验收、CI（持续集成）、Premerge（合并前核对）、Merge（合并）或真实投资资格结论。未 push、未建 PR、未合并、未清理、未启动 T18 或子 agent。

## 一、实际绑定与输入核对

- cwd：`C:\Users\tanghulu\.t3\worktrees\T17-C-fill-delivery-20261101\t3-6ce26e22`
- Git root：`C:/Users/tanghulu/.t3/worktrees/T17-C-fill-delivery-20261101/t3-6ce26e22`
- 隔离方式：平台创建 worktree（gitdir `D:/TradingSystem_Development/T17-C-fill-delivery-20261101/.git/worktrees/t3-6ce26e22`）；未用 shell 自建 checkout。
- 分支：`t3/t17c-fill-delivery-test`
- 输入 HEAD：`120b1a28e7df8bfde83b368c8a6e3008a86d8a6f`（与派单要求一致，含冻结文档 `4cdc3db`）
- 父基线：`a98ea66e237d898174c5f2a00e0fb4ee713a4208`（本次未改动该提交）
- 开始前 `git status --porcelain=v1`：clean
- 唯一 runtime 根：`D:\TradingSystem_Development\T17-C-runtime-20261101`（派单方已创建；本包所有 DB/CAS/凭据/log/packet/receipt 只在此根）
- 环境：Windows 11、Python `3.14.7`、`uv 0.12.3`、`uv sync --locked` 成功

实际读取（按派单要求亲读，非摘要替代）：

- `AGENTS.md`、`README.md`、`invariants.md`
- `docs/workflows/git-issue-development-v1.md`、`docs/decisions/ADR-005_自动推进与异步人工评审.md`、`docs/decisions/ADR-006_共享项目记忆与接续.md`
- `docs/reviews/2026-10-19_第三阶段模型能力档案与执行前方案.md` 的“当前有效能力策略”节（2026-10-28 结论：DeepSeek 已可承担接口明确的局部实现/测试/自修/交付；Sol 保留契约冻结、跨模块架构、PIT、金融关键规则与集成）
- `docs/implementation/T17-C-delivery.md` 全文，含末尾“主实施亲核与冻结 v1”（接口、CLI、packet v1、拒绝判据）
- 现有 Owner 源码：`src/trading_system/workflow/fill_delivery/infrastructure.py`、`portfolio/ledger/infrastructure.py`（`delivery_command`/`reconcile_fill`/`publish`/`_resolve`）、`execution/fill/infrastructure.py`（`read_event`/`read_fill`/`read_in`）、`accounting_cli.py`、`cli.py`、`migrations/versions/0023_fill_delivery.py`
- 现有测试驱动：`tests/test_nonzero_replanning_integration.py`（`Chain`）、`tests/test_portfolio_ledger_integration.py`（`LedgerHarness`/`command`）、`tests/test_execution_rejection_integration.py`（拒绝来源真实链）、`tests/test_target_opening_fill_integration.py`、`tests/test_market_integration.py`、`tests/test_t17_process_support.py`、`tests/t17a_support.py`、`tests/t17a_wait_worker.py`、`tests/private_process.py`
- 参考：“原 A 报告”`docs/implementation/evidence/t17a-b-test-report.md`（只作体例与红报保留方式参考，未复制其结论）

## 二、改动（严格白名单内）

| 文件 | 性质 | 内容 |
|---|---|---|
| `src/trading_system/fill_delivery_cli.py` | 新增 | 三条入口的组合根：复用与 `accounting_cli`/`build_plan_store` 相同的正式 Owner 组合，构造 `FillDeliveryStore(engine,'TEST',fills,accounting,runtime)`；submit 只持久受理，status 只读，resume 有界推进；ACKED→0、PENDING→2、失败→1；失败只输出类别/类型/trace_id，不输出驱动异常原文 |
| `src/trading_system/cli.py` | 修改（+9 行） | 仅新增三个 `fill-delivery-*` 命令名、`--event-id`/`--delivery-id` 两个参数和一条分发分支 |
| `tests/t17c_support.py` | 新增 | 模块私有 `cluster(revision="head")`：只接受固定 T17-C runtime 根（Windows）/源码外显式根（Linux），每次新 UUID 子路径且不预建，调用正式 `scripts/provision_postgres.py --test-only`，复用 A 的无副作用 helper，只停自己创建的实例 |
| `tests/t17c_delivery_worker.py` | 新增 | 闭集 packet v1 真实进程驱动：`operation=INTAKE/ADVANCE/STATUS/MANUAL_BOOK`、`mode=NORMAL/BEFORE_INTAKE/AFTER_INTAKE/PRECOMMIT/COMMITTED/ACK`，组合正式 Fill/Accounting Owner 与 delivery store；PRECOMMIT 在真实 `accounting_outbox` INSERT 后的 `after_cursor_execute` 写 receipt（flush+fsync）再 `os._exit(17)`；不提供 SQL、表名或任意代码 |
| `tests/test_t17c_delivery_support.py` | 新增 | 61 项无 PG 的契约单测（60 passed + 1 平台 skip）：runtime 根、Linux 源码外分离、packet 闭集/字段/模式适用性/UUID/时区/路径、worker 入口不泄露细节、CLI 参数与退出码 |
| `tests/test_t17c_delivery_integration.py` | 新增 | 10 项真实 PG/独立进程验收（见第四节） |
| `docs/development/fill-delivery.md` | 新增 | 操作入口说明 |
| `docs/implementation/evidence/t17c-test-report.md` | 新增 | 本报告 |

未改动（按派单禁止项）：Owner 源码、DDL/迁移、共享 fixture/conftest、CI workflow、主交付记录 `T17-C-delivery.md`、其他测试文件、`scripts/provision_postgres.py` 及其 guard。

## 三、命令、退出码与原始日志

所有 PG 命令均显式设置 `RUNNER_TEMP=D:\TradingSystem_Development\T17-C-runtime-20261101`、`PYTEST_ADDOPTS=''`，basetemp 也在该根内。原始输出保存在 `D:\TradingSystem_Development\T17-C-runtime-20261101\final-evidence\`：

| 命令 | 终态 | 原始日志 |
|---|---|---|
| `uv run --locked ruff check <6 个白名单 Python 文件>` | exit 0，`All checks passed!` | `final-evidence/ruff-check.txt` |
| `uv run --locked ruff format --check <同 6 文件>` | exit 0，`6 files already formatted` | `final-evidence/ruff-format.txt` |
| `uv run --locked mypy`（标准全项目，无 ignore/skip 降级） | exit 0，`Success: no issues found in 251 source files` | `final-evidence/mypy.txt` |
| `git diff --check` | exit 0 | `final-evidence/git-diff-check.txt` |
| `pytest -q tests/test_t17c_delivery_support.py` | exit 0，`60 passed, 1 skipped in 0.85s` | `final-evidence/pytest-support.txt` |
| `pytest -q tests/test_t17c_delivery_integration.py` | exit 0，`10 passed in 385.82s` | `final-evidence/pytest-integration-final.txt` |

- 唯一 skip 是 Windows 未授予创建符号链接权限的链接型 packet 用例；同文件的非链接路径用例覆盖同一拒绝逻辑。
- mypy 为项目 `pyproject.toml` 中配置的 251 文件标准扫描（含 `src`、`tests`、`migrations`、`scripts`），未使用 `--follow-imports=skip` 之类降级，因此不重复 A 包“限定 PASS 被误当全项目证据”的问题。
- 全项目 mypy 的最终裁决仍由父 Sol 复跑确认；本包只对当前 HEAD 工作区给出上述实际输出。

最终完整 PG cluster：`D:\TradingSystem_Development\T17-C-runtime-20261101\cluster-366a23d3-7e7f-41f7-b123-863dd1b73c18`（154 个 packet/receipt/stdout/stderr/CLI 证据文件、cluster 数据、storage 与 PG 日志）。所有历史 cluster 与失败现场均保留，未清理、未停止非本包实例。

## 四、逐项验收证据

对应派单与冻结 v1 的每一条验收要求：

1. **intake 前/提交后硬退出**（`test_intake_crash_boundaries_persist_only_the_frozen_delivery`）
   - `BEFORE_INTAKE` 返回 17，receipt `boundary=before_intake`，`platform.fill_deliveries` 计数不变，全表计数与崩溃前完全一致。
   - `AFTER_INTAKE` 返回 17，receipt `boundary=intake_committed`，delivery 恰增 1；`workflow.runs/requests/attempts`、会计事件/receipt/publication/outbox、`platform.fill_delivery_acks` 全部未增。
   - 新进程 `STATUS` 为 `PENDING`，`binding.event_id`、`consumer=portfolio.book-fill@1`、`intake_key=fill-delivery:<id>`、`receipt=null`；重复 INTAKE（换时间）返回同一 delivery 与同一冻结内容，表计数不变。

2. **`accounting_outbox` INSERT 之后、commit 之前硬退出，新进程证明全回滚**（`test_outbox_precommit_crash_rolls_back_and_restart_publishes_once`）
   - PRECOMMIT receipt 记录 `visibility=IN_TRANSACTION`、`boundary_reached=true`、事务内 outbox 计数 = 崩溃前 +1。
   - 硬退出后提交态读回：`portfolio.accounting_outbox`、`accounting_events`、`accounting_receipts`、`accounting_publications`、`accounting_states`、`fill_delivery_acks` 全部等于崩溃前；`workflow.runs` 只多 1（受理事实），`FILL` 事件与 Fill receipt 均为 0。
   - 新进程按租约到期重试后达到 `ACKED`；重复运行复用原 admitted Run（Run 仍只 +1），最终各经济表恰 +1。

3. **publish commit 后丢 completion/ack，重启恢复原请求**（`test_publish_commit_with_lost_completion_and_ack_recovers_original_request`）
   - COMMITTED 在 Runtime `publish` 返回后退出，receipt `boundary=publish_returned`、`published=true`；经济表已 +1，`fill_delivery_acks` 未增。
   - 崩溃后 `STATUS` 仍为 `PENDING` 且 `binding` 与崩溃前逐字段相同。
   - 新进程 `ADVANCE` 先 reconcile 原 receipt 再 ack，得到 `ACKED`，`receipt.workflow_run_id` 等于崩溃时记录的 run，`command_ref.object_id` 是原 delivery_id；经济表与崩溃后完全相同，只有 `fill_delivery_acks` +1（未创建新经济命令或新 Run）。

4. **重复 delivery / 重复 ack**（`test_duplicate_delivery_and_ack_are_stable_and_budget_conflict_refused`）
   - 两次 INTAKE（不同 now）返回同一 delivery 与同一冻结 binding；同事件换技术预算被 `WorkflowConflict` 拒绝。
   - 两次 ADVANCE 与一次 STATUS 的 `status` 输出对象完全相同，表计数在第二次 ADVANCE 与 STATUS 后完全不变。

5. **人工 BOOK_FILL 补 ack，不以成功代替经济确认**（`test_manual_book_then_delivery_ack_reuses_the_single_economic_effect`）
   - 以另一 `command_id` 经原 Owner Runtime 真实入账，`receipt.command_ref.object_id` 是人工命令 ID，与 delivery_id 不同。
   - 随后 `ADVANCE` 达到 `ACKED`：`binding.command.command_id == delivery_id` 而 `receipt.command_ref.object_id == 人工命令 ID`；经济四表相对人工入账后不再增加，只有 `fill_delivery_acks` +1。即：不重复 Posting、不以 Workflow 成功或 `accepted` 充当经济 ack。

6. **人工 BOOK_FILL 真实双进程竞争**（`test_two_real_processes_compete_for_one_economic_effect`）
   - 两个独立 subprocess（`MANUAL_BOOK` 与 `ADVANCE`）同时启动、同一 TEST 时刻；两者都成功返回，说明 Owner 锁与全局 Fill receipt 正确串行化了竞争，而不是靠一方失败。
   - 两个进程观测到**同一个**经济原件（`command_ref` 与 `event_id` 相同）；FILL 事件恰 +1、全局 Fill receipt 恰 +1、ACK 恰 +1。
   - 技术层各保留自己的 `accounting_publications`/`accounting_outbox` 行（按 completion/command 唯一），但所有 FILL 类 publication 都指向同一 `event_id`，outbox 命令集合 = `{delivery_id, 人工 command_id}`；重建输出的 `accounting` 等于在线 receipt，`PortfolioStore.result(state_ref)` 等于在线 State。

7. **错误 Run / path / Policy / expectedState、未知源、拒绝 Execution 结果不得 ack**（`test_unknown_rejected_and_forged_sources_never_receive_ack`）
   - 未知 event UUID：独立进程 exit 1、无 receipt、全表计数不变。
   - 拒绝结果：用正式 `execution.target-opening-fill@1` 链在下一交易日观测已过期授权，得到真实 `REJECTED`/`fill_count=0` 的零成交结果，并以该结果实际存在的 `completion_id` 作为 event 提交：进程 exit 1、无 receipt、`platform.fill_deliveries` 不增。
     （该场景不能预先知道 completion_id，因此“用真实拒绝事件去 intake”是通过取真实结果身份完成的，未伪造事件。）
   - 伪造 Run / path / expectedState / Policy：直接对正式 `reconcile_fill` 端口提交，分别被拒绝（`ValueError`/`IntegrityError`/`NoResultFound`），其中 Policy 是封闭字面量，异值无法通过类型校验。
   - 上述伪造均未产生 `fill_delivery_acks`，delivery 仍为 `PENDING`。

8. **历史合法 Fill 后续授权过期仍可对账；未入账 State 冲突持续阻断**（`test_historical_ack_survives_expiry_and_rebuild_matches_online_state`）
   - 在授权窗口内合法入账并 ack；随后在 `expires_at + 1h` 的 TEST 时刻用新进程 `STATUS`：仍为 `ACKED`，`receipt` 与过期前逐字段相同，全表计数不变（授权过期不抹除合法 Fill 与 receipt）。
   - `portfolio-accounting-rebuild` 真实 CLI 返回 `SUCCEEDED` 且 `accounting == [在线 receipt]`，`accounting.result(delivery_id)` 与在线 receipt 相同，表计数不变 → 重建等于在线 State 且无重复经济 effect。
   - “未入账 State 冲突持续阻断”由第 7 项 `expected_version` 伪造与 Owner 侧的 `Fill base State does not match exact accounting expected version` 共同覆盖：冲突时既不写入经济事实也不 ack。该分支的 Owner 断言由现有 T16 测试与本次伪造用例共同证明；本包未新增 Owner 代码。

9. **HUMAN/AUTO/SHADOW 隔离与 V0 兼容**（`test_human_auto_shadow_isolation_and_v0_basis`）
   - HUMAN 与 AUTO 各建一条完整正式链：V0 Genesis 版本为 0 且 `PortfolioStore.result(v0.state_ref)` 等于原 V0（V0 兼容，未因交付改变）。
   - 冻结 `binding.command.approval_path` 分别等于 `HUMAN`/`AUTO`；Fill 的 `mode` 恰为 `{environment: TEST, portfolio_mode: SHADOW, approval_path: <path>}`。
   - 两条链 ack 后各自 FILL 事件恰 1，`state_ref.object_id` 互不相同、delivery_id 互不相同。

10. **正式 CLI：submit 只持久、status 只读、resume 显式 limit 有界**（`test_cli_submit_status_and_bounded_resume`）
    - `fill-delivery-submit --event-id ... --max-attempts/--elapsed-seconds/--lease-seconds/--backoff-seconds` 用真实子进程返回 exit 2、`state=PENDING`、`delivery_id` 等于确定性身份。
    - `fill-delivery-status` 只读返回 `PENDING` 且 binding 与 submit 完全一致。
    - 先由真实 worker 提交经济事实后崩溃，再用 `fill-delivery-resume --limit 1` 返回 exit 0、`ACKED`、`receipt.command_ref.object_id == delivery_id`，随后 `status` 仍为 `ACKED` 且 receipt 相同。
    - 未知 event 的 submit 与未知 delivery 的 resume 均 exit 1，只有 `failure_category=FILL_DELIVERY_FAILED` + `error_type=ValueError`，不含驱动文本、SQL 或凭据；表计数不变。
    - 参数越界（缺 event/budget、resume 缺 limit 或 limit<1、status 带 budget/limit）由纯单测以 `SystemExit` 覆盖。

另外的证据覆盖：`STATUS` 只读在任何分支都不写表（对照 `_counts` 快照）；所有 worker 进程退出码按 packet 模式区分 0/17/1，receipt 一律先 flush+fsync 再 `os._exit(17)`；秘密探测在 `private_process.require_private_result` 中按 `TS_DB_PASSWORD` 检查 CLI/worker 输出。

## 五、自修轮次与保留红报

本包共 **7 轮**实现级自修（不含纯格式/导入整理），每轮都保留了失败现场：

1. 首版 `fill_delivery_cli.py` 与支持测试各有 1 处 101 字符超限（Ruff `E501`）→ 折行修正。
2. `uv run --locked mypy` 报 2 处 `arg-type`（`args.event_id`/`args.limit` 为 `Any | None`）→ 用显式 `cast` 收窄，未用 `type: ignore`。
3. `test_outbox_precommit...` 首跑 FAIL：断言 `_accounting_events(...) == 0` 得到 1。根因是辅助函数把该 Run 的 **V0 Genesis 事件**也计入；经济 FILL 事件并未增加。修正为按 `content->>'kind'='FILL'` 计数（不弱化经济断言）。红报现场：`pytest-t17c-crash-r0`。
4. `test_duplicate...` 首跑 FAIL：`KeyError: 'binding'`。worker 的 INTAKE 返回 `{delivery_id, status}`，而断言按顶层取 `binding`。修正为 `second["result"]["status"]["binding"]`。现场：`pytest-t17c-dup-r0`。
5. `test_two_real_processes...` 首跑 FAIL：`portfolio.accounting_publications` 增量为 2 而非 1。核查为：这条新 Run 除 FILL 外还有 1 条 OPENING_CASH/Genesis 发布，且两个技术命令各自保留 publication 行。把断言改为“经济效果唯一”（FILL 事件、全局 Fill receipt、ACK 各 +1），并单独断言所有 FILL 类 publication 指向同一 event。现场：`pytest-t17c-manual-r0`、`pytest-t17c-race-r1`。
6. `test_cli_submit...` 连续失败（多轮）：CLI 子进程读真实系统时钟，而 `Chain` 把合成日历/目标开盘放在“构造时刻 + 2 分钟”，正式 Market Owner 因此正确拒绝 `Published known calendar required` / `Unknown or future availability at cutoff`。期间尝试过四类时钟注入（仅 Python `datetime`、再加各 Owner `_now`、再加 SQL `clock_timestamp()` 文本改写、以及全局统一偏移），其中 SQL 文本改写被实测证伪——SQLAlchemy 2.0 不采纳 `before_cursor_execute` 的返回值。最终判定这些都属于“给生产塞测试时钟”的错方向，改为**按 Owner 自己盖下的 `system_available_at` 精确等待**，让真实时钟自然越过声明可用时刻。红报现场保留：`pytest-t17c-cli-r0`…`r20`。
7. 集成文件与支持文件的多处 Ruff 导入排序/格式化、`datetime.UTC` 未使用、`event` 未导入等静态问题，均由 `ruff check --fix` + `ruff format` 消除后复验。

首交质量说明：接口与 Owner 端口本身没有返工（未改 Owner 代码）；失败集中在“测试如何正确地与真实时钟/PIT 共处”和“如何区分 Genesis 与经济效果”，两者都是验收证据口径问题，不是实现缺陷。

## 六、Owner 异议与实施观察（未在本包修改）

1. **同一经济事件的多个技术发布行**：人工 BOOK 与 delivery 命令并行时，`portfolio.accounting_publications` 与 `accounting_outbox` 各有一行（按 completion/command 唯一），但都指向同一 `accounting_events` 行与同一 Fill receipt。这符合冻结条款“只允许一次 Posting”，但读表时若把 publication 计数当作经济次数会误判。建议 Sol 在后续文档或对账端口说明中明确“经济唯一边界是 event/receipt，不是 publication 行数”。本包不修改 Owner。
2. **CLI 无 TEST 时钟参数**：`fill-delivery-*`（与全部既有 CLI 一致）只能读真实时钟，因此凡是用测试合成时钟造出的“未来可用”事实，都无法被 CLI 立即消费；必须等待真实时刻越过 Owner 盖章的 `system_available_at`。本次通过真实等待解决（约 2 分钟），没有给生产加测试时钟开关。若后续希望 CLI 级证据不必等待，需要 Sol 决定是否引入显式 TEST 时间参数——这是契约变更，不在本包授权内。
3. **拒绝结果无法预知 event ID**：`execution.fill_outbox` 的 id 是 completion，只能在拒绝实际发生后取得。因此“拒绝的 Execution 结果不得 ack”这一项，本包做法是先真实产生拒绝事实、再以其真实 event 身份尝试 intake。若 Sol 希望有“先声明候选 event 再验证”的入口，需要新的 Owner 读口。

## 七、未覆盖与边界

- 未运行 Linux CI；Linux 分支只有纯支持单测覆盖（`_authorized_runtime_root` 的 posix 分支），实际 Ubuntu runner 未在本机执行，最终 CI 由主执行按候选 SHA 复核。
- 未运行 `tests/test_approval_wait_migration.py` 等迁移盾测试：`0023` 的 DDL、总表数与历史迁移盾属 Sol 写入范围，本包只在 cluster 迁移到 head 时实际经由该迁移建表（`platform.fill_deliveries`/`fill_delivery_acks` 在真实测试中被写入并核验），但不宣称迁移盾已验收。
- 未执行独立 Standards/Spec 审查、Premerge、Push、PR、Merge、清理或 T18。
- 未测试真实交易所、真实数据源、真实账户、真实投资授权或部署。
- 断言“未入账 State 冲突持续阻断”主要依据 Owner 现有 `expected_version` 校验与本次伪造用例；本包未新造该冲突的独立跨进程场景，故标为**部分由本包直接覆盖、其余由既有 T16 证据承担**。
- 平台底层模型路由、thinking 开关、Token、缓存与费用无遥测，均为 `UNKNOWN`；不按不可比耗时或 Token 排名。

## 八、模型与回执

- 派单方记录的本包平台配置为 Claude Code + Magpie + `auto/deepseek-v4.1-flash[1m]`、effort=high、thinking=true。
- 本会话实际可见的只是本地 Claude Code 会话标识（`AI_AGENT=claude-code_2-1-316_agent` 出现在子进程环境）与本地工具回执；**未取得**下游 WorkBuddy 实际模型权重、推理档位、有效上下文、逐任务 Token、缓存命中、耗时分解或费用的可归因回执，全部标 `UNKNOWN`。
- 本次交付的实际质量为自修 7 轮后的状态；原始失败现场（第 5 节的 cluster 与 basetemp 目录）全部保留，未追改为绿。

## 九、待父执行核验的整合清单

本包只提交以下 8 个路径：

- `src/trading_system/fill_delivery_cli.py`
- `src/trading_system/cli.py`
- `tests/t17c_support.py`
- `tests/t17c_delivery_worker.py`
- `tests/test_t17c_delivery_support.py`
- `tests/test_t17c_delivery_integration.py`
- `docs/development/fill-delivery.md`
- `docs/implementation/evidence/t17c-test-report.md`

未 push、未建 PR、未合并、未清理工作区。最终本地 commit SHA 由父执行在提交后读取，不能从本文预先推断。
