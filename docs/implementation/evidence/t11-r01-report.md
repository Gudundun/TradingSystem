**T11 固定版本独立审核完成：Standards = FAIL（1 项 P2）；Spec = PASS_WITH_LIMITS（0 项发现）。当前不建议将 T11 标为独立工程验收通过或进入“可申请合并”。**

已确认 Genesis 的主链符合本票业务范围：Portfolio Owner 经 T02 创建 SHADOW 人民币 100 万元账本事实，由 reducer（确定性状态计算函数）形成 State V0；没有用 Fixture 绕过 Owner，也没有提前实现 Plan、审批或交易。本轮确认的问题位于新 CLI 的诊断日志：初始化成功取得 WorkflowRun 后发生异常，日志和错误输出仍丢失已经可得的运行身份，影响故障定位与恢复操作。该问题不等于已发现账本金额错误或重复入账。

**审核身份与固定输入**

本审核由新的独立 `codex / gpt-6.1-sol / medium` 会话完成，未参与实现，未再派 Agent。使用 code-review 技能的 Standards／Spec 两轴框架，按本轮指令由本人分别完成两轴。

审核会话：<t3-thread://v2/37ccf30f-321a-441e-b13c-5cb64d355e13/thread:delegated-task:command%3Amcp%3A1e9f8ea3-c11f-4d68-ab76-1ef3ee7f0afb%3Adelegate-task%3At11-r01-sol-full-20261028-01>

| 核对项 | 实际结果 |
|---|---|
| cwd／隔离 worktree | `C:\Users\tanghulu\.t3\worktrees\T10-20261028-163908\t3-8c6dd7d6` |
| 分支 | `t3/review-t11-genesis-ledger` |
| 平台 project | `mcp:dc0ac811-d046-43a4-8751-de4959c20672` |
| 平台 workspaceRoot | `D:\TradingSystem_Development\T10-20261028-163908` |
| 公共 `.git` | `D:/TradingSystem_Development/T10-20261028-163908/.git` |
| base／merge-base | `59414b045a5fdfe2d50caa4b7ca95748f974fccc` |
| HEAD | `4dfb361e0726eae9900498cbc1d9e536b13bcfba` |
| tree | `8023e20afe370f30b1d4bc85e74037a8dcede8e9` |
| 开始／结束 dirty | 均为空，工作区干净 |

平台会话的 branch、worktreePath 与实际 Git 状态一致。没有修改仓库、Commit、Push、评论 PR、Merge、清理、归档或 watch；未操作禁止目录，未启动或重启实现者 DEV 数据库。

完整范围使用：

```text
git diff 59414b045a5fdfe2d50caa4b7ca95748f974fccc...HEAD
git log --format=fuller 59414b045a5fdfe2d50caa4b7ca95748f974fccc..HEAD
```

完整提交列表为：

1. `88ad0b303354c9e7d3b6d6304cb33469f0787ecd` — `docs(t11): record genesis authorization and merged T10 baseline`
2. `4dfb361e0726eae9900498cbc1d9e536b13bcfba` — `feat(portfolio): publish SHADOW Genesis ledger and deterministic State V0`

共 **34 个变化文件，新增 1,337 行、删除 3 行**，包含准备文档，没有将范围缩成实现提交或工作区差异。

## Standards

**结论：FAIL。发现 1 项 P2，未发现 P0／P1。**

**S-01｜P2｜Portfolio CLI 在已取得运行身份后，异常诊断仍丢失身份与实际耗时**

位置：[portfolio_cli.py 第 74 行](C:/Users/tanghulu/.t3/worktrees/T10-20261028-163908/t3-8c6dd7d6/src/trading_system/portfolio_cli.py:74)、[第 90 行异常处理](C:/Users/tanghulu/.t3/worktrees/T10-20261028-163908/t3-8c6dd7d6/src/trading_system/portfolio_cli.py:90)。

规范依据：[prebuild 02 第 207 行](C:/Users/tanghulu/.t3/worktrees/T10-20261028-163908/t3-8c6dd7d6/docs/prebuild/02_契约与物理架构.md:207)：

> 结构化日志至少关联 module、operation、trace_id、可得时的 workflow_run_id / request_id / attempt_id、failure category 和 duration；尚未存在的 Workflow 字段可为空。

触发条件：正常 `portfolio-genesis` 命令已由 `admit_operation` 返回 WorkflowRun，随后 `Runtime.tick` 在领取或发布过程中抛异常，例如租约失效或数据库错误。

当前代码将返回的身份保存在局部变量 `run`，但异常日志使用：

```python
TraceContext("portfolio-cli", args.run_id)
```

初始化命令通常没有传入 `--run-id`，所以此时 `args.run_id` 仍为 `None`。同时，循环直接创建并调用 `Runtime(store)`，没有保留 Runtime 供异常分支读取其 `active_claim`。日志固定使用相同 trace，duration 使用默认值 0，错误 stdout 也没有返回已知 run ID。

本轮独立无数据库复现已确认：在替身明确提供 `known-workflow-run / known-request / known-attempt` 后令 tick 抛错，实际得到：

```json
{
  "trace_id": "portfolio-cli",
  "workflow_run_id": null,
  "request_id": null,
  "attempt_id": null,
  "failure_category": "PORTFOLIO_COMMAND_FAILED",
  "duration": 0
}
```

错误 stdout 只有 `ok=false` 和通用错误类别，没有 `known-workflow-run`。复现脚本自身退出 **0**，被测 CLI 返回 **1**。

**影响：**已经持久化受理、甚至可能已经提交业务事实的失败调用，不能从该次诊断直接定位到具体 Run／Request／Attempt；并发或连续失败也共享相同 trace。数据库恢复机制仍然存在，但用户需要额外查库或按原 key 重提才能定位，未满足项目现行遥测规范。本轮没有据此认定经济事实损坏。

**最小修正：**沿用已有 Workflow CLI 的诊断方式，在进入 try 前保存唯一 trace、开始时间和 `run`，保留一个 Runtime 实例；异常时使用实际 `run` 及可得 `active_claim` 的 Request／Attempt，记录实际耗时和安全的错误类型。补一个“受理后 tick 失败”的身份断言即可，无需新增日志框架或重跑无关全库业务测试。

复现脚本保留在：[repro_cli_diagnostics.py](C:/Users/tanghulu/AppData/Local/Temp/t11-r01-readonly-4bef3e5b-8bba-43ef-b7ce-d148e85a87a4/repro_cli_diagnostics.py)。这是控制流与日志复现，**没有连接 PostgreSQL，不能当作数据库故障复演**。

其余 Standards 判断：

- contracts／reducer 保持纯逻辑，SQLAlchemy 留在 infrastructure；未修改 Kernel 的正版本引用。
- migration 为增量 `0012`，未重写既有迁移；六表的约束、唯一性及禁止 UPDATE／DELETE 的历史触发器与当前 Genesis 范围相称。
- 未确认需要处理的额外命名、重复代码或推测性抽象问题。没有为了微小重复建议新增框架。
- 架构守卫能检查当前命名和导入违规实例；它不构成恶意代码沙箱，也不证明数据库按每个 Python 模块实施独立权限隔离。交付记录已保留这一限制。

## Spec

**结论：PASS_WITH_LIMITS。发现 0 项；没有以 Standards 问题替代业务规格结论。**

依据直接用户任务、IP-6E T11 及 IP-6D 适用条款，核对结果如下：

| 本票要求 | 独立核对结果 |
|---|---|
| 正式 Owner 创建 Genesis | 命令先经 Owner AdmissionFreeze 持久化，只接受 contract、PortfolioRun UUID、DEV／TEST、SHADOW；不接受 State、持仓、本金覆盖、账户或 Fixture 输入 |
| 人民币 100 万元、State V0 | Owner 固定 `CNY / 1000000.00`；数据库列及事实契约均有限定；StateRef 明确要求严格整数 0，拒绝字符串、布尔、浮点和正版本 |
| Ledger 是权威、State 可重建 | reducer 仅接受一条合格 Genesis 事实；正式读取沿账本重建，再与保存的 State、命令、Run、Publication／Outbox 及 Request／Attempt／Completion 身份核对 |
| 实际时间与精确引用 | Genesis 时间来自 `clock_timestamp()`；事实带时区时间及 Run／Request／Attempt，发布链绑定 Completion；重建保持原时间及账本事件身份 |
| 幂等和冲突 | 同 key／同内容复用原 Run；同 key 内容冲突被拒；不同 key 复用同一 PortfolioRun 经 Owner 锁及持久 reservation 拒绝 |
| 原子发布与失败恢复 | 五张发布事实表位于 T02 本地事务；中途异常回滚；已提交但未 complete 的情况先查询原 Completion 的 publication，再完成原 Request |
| 租约提交边界 | T02 发布前后均执行 fence（租约有效性核验）；非固定 TEST 时钟路径重新读取数据库 wall clock，末尾核验失败会回滚事务 |
| 历史与损坏链 | 六表禁止业务 UPDATE／DELETE；读取校验投影、账本内容和发布链，缺失 Outbox 或不合法事实不能作为合格 State 返回 |
| 不提前进入 T12／真实业务 | 未实现 Plan、审批、订单、Fill、成本、T+1 或 CurrentState 多事件演进；环境限定 DEV／TEST，没有真实账户或真实资金入口 |

限制分开保留：

1. 本轮未新建 PostgreSQL runtime，也未重跑 21 项 T11 PG 集成或 DEV 重启；数据库行为结论由源码审阅及下述已保存执行证据共同支持，不能称为本轮全量独立 PG 复验。
2. 当前只支持单一 Genesis。多事件账本、Fill、费用、T+1、CurrentState CAS 属于后续范围，不作为本票缺陷，也未要求扩建。
3. DEV 的正式 Owner 链证明本地 Owner 路径可运行；不证明 PROD、生产 Restore Drill、真实资金账户、Outbox 外部投递或投资价值。

**本轮实际检查、失败及复用证据**

独立临时目录为：

```text
C:\Users\tanghulu\AppData\Local\Temp\t11-r01-readonly-4bef3e5b-8bba-43ef-b7ce-d148e85a87a4
```

目录及环境已保留。首次尝试用全新空 cache 离线 `uv sync --locked --offline --no-install-project`，因 cache 无 mypy wheel 失败；未联网下载或循环重试。该原生命令的数值退出码未单独捕获，外层 PowerShell 最后输出目录后的 0 **不作为 sync 成功证据**。随后将同固定 HEAD 的实现 worktree 已有 `.venv` 只读复制到上述临时目录，通过 `PYTHONPATH` 明确运行审核 worktree 的源码，并设置 `PYTHONDONTWRITEBYTECODE=1`。

下列 `python` 均指临时目录 `venv-copy\Scripts\python.exe`，实际为 Python **3.14.7**：

| 本轮实际命令 | 结果 |
|---|---|
| `python -m pytest -p no:cacheprovider --basetemp <临时目录>\pytest-01 tests/test_portfolio.py tests/test_architecture.py` | **55 passed，exit 0**；25 项契约／reducer＋30 项架构 |
| `python -m ruff check --no-cache src tests migrations scripts` | **All checks passed，exit 0** |
| `python -m ruff format --check --no-cache src tests migrations scripts` | **133 files already formatted，exit 0** |
| `python -m mypy --cache-dir <临时目录>\mypy-cache` | **132 source files 成功，exit 0** |
| `python <临时目录>\repro_cli_diagnostics.py` | **exit 0**；确认 S-01，被测 CLI exit 1 |
| `git diff --check <base>...HEAD` | **exit 0** |

另有一次检查范围选择错误：最初 Ruff 对 `.` 运行，包含历史 `w4_*` 材料，lint／format 均 exit 1。随后核对 `.pre-commit-config.yaml`、bootstrap 和 CI，按正式规定的 `src tests migrations scripts` 检查通过。历史目录结果未归因于 T11，也没有修改历史文件。

已阅读全文并复用的执行证据：

- `t11-acceptance-final.txt`：101 passed／exit 0，覆盖 25 项纯测试、21 项 T11 PG 集成、30 项架构、4 项 PG 迁移／健康和 21 项 T02 回归。
- `t11-market-migration-final.txt`：市场空库迁移与重复升级适配 1 passed／exit 0。
- `t11-process-crash.txt`：独立进程提交后 `os._exit(71)`，新 Runtime 恢复 1 passed；结合对应测试全文核对，不将短回执单独当作完整证明。
- 初始 21 passed／1 failed、静态 2 个格式问题＋1 个过宽断言，均保留原记录。对比当前测试和 T02 `_time/_fence`，初始租约失败来自调用者未来时间假设；当前采用 TEST 固定时间负例，并新增实际 `pg_sleep` 耗尽租约的回滚负例。生产实现未因此放宽。
- DEV Genesis、Owner chain、health、DB stop/start、重建及比较回执：PortfolioRun `5e6cbfc9-09d6-4c7e-a193-b6addfd8f2db`，WorkflowRun `4caceba9-af1c-4223-8826-c412f152742a`。前后输出相同，事实标为 `OWNER_GENESIS / DEV / SHADOW`。本轮读取原件，未重启该库。

**读取覆盖、缺件与完整路径清单**

已读取当前 HEAD 的 AGENTS、README、invariants、implementation README／final-spec 入口、开工门、DAG 与 IP-6E T11 原文；IP-6D §4.1–4.3、4.15、4.24–4.29、4.35–4.38 及适用测试条款；prebuild 01 §5.9、02 的 Owner／契约／版本／存储／事务／模式／遥测／账务／恢复条款；Git Workflow §5／6.1、ADR-005／006；只读 `git show 30ac17e:docs/workflows/project-coordination-v1.md`。另读取 T02 交付／最终独审证据，以及 `_admit / _publication / recover / claim / _fence / publish / complete` 等关键实现和现有 CLI 诊断方式。

全部 Portfolio 文件、CLI、migration0012、改动架构守卫、25 项纯测试与 21 项集成测试、数据库测试及市场空库迁移测试均已读取。T11-delivery 和全部 `evidence/t11-*` 已阅读全文。未发现阻止本票审查的必要输入缺件；历史 Main／Workflow 全文未恢复债务沿原记录保留。

完整 34 路径如下：

```text
docs/implementation/T11-delivery.md
docs/implementation/evidence/t11-acceptance-final.txt
docs/implementation/evidence/t11-dev-db-restart.txt
docs/implementation/evidence/t11-dev-genesis.json
docs/implementation/evidence/t11-dev-health.json
docs/implementation/evidence/t11-dev-owner-chain.json
docs/implementation/evidence/t11-dev-rebuild-after-restart.json
docs/implementation/evidence/t11-dev-restart-compare.txt
docs/implementation/evidence/t11-format-final.txt
docs/implementation/evidence/t11-format-second.txt
docs/implementation/evidence/t11-integration-initial.txt
docs/implementation/evidence/t11-market-migration-final.txt
docs/implementation/evidence/t11-mypy-final.txt
docs/implementation/evidence/t11-mypy-initial.txt
docs/implementation/evidence/t11-process-crash.txt
docs/implementation/evidence/t11-provision.txt
docs/implementation/evidence/t11-ruff-final.txt
docs/implementation/evidence/t11-static-initial.txt
docs/implementation/evidence/t11-static-second.txt
docs/implementation/evidence/t11-targeted-final.txt
docs/implementation/evidence/t11-unit-initial.txt
migrations/versions/0012_portfolio_genesis.py
src/trading_system/cli.py
src/trading_system/platform/database.py
src/trading_system/portfolio/application.py
src/trading_system/portfolio/contracts.py
src/trading_system/portfolio/infrastructure.py
src/trading_system/portfolio_cli.py
tests/architecture_guard.py
tests/test_architecture.py
tests/test_market_integration.py
tests/test_portfolio.py
tests/test_portfolio_integration.py
tests/test_postgres.py
```

**范围必要性、模型包与远端状态**

本票补上此前缺失的正式 Genesis Owner 闭环，有直接用途；复用现有 T02、PostgreSQL、SQLAlchemy 和 Alembic，六表及有限 reducer 与授权范围相称。未发现需要删除的通用会计框架、未来事件抽象或新增治理体系。

开发采用同一 Sol 会话的三个自然逻辑包，账本校验、事务恢复及负例关联紧密，拆分少量结构代码的收益不足，决定合理。DeepSeek 目录确认但未调用的情况按交付记录保留；本轮没有重新作能力调用，不能据此产生新的 DeepSeek 能力、路由或用量证明。模型 Token、总耗时、费用及平台 capacity／usage 无可靠计量，均为 **UNKNOWN**；未收到需要按 `next` 暂停的容量提示。

对 [PR #31](https://github.com/Gudundun/TradingSystem/pull/31) 作了一次只读查询，快照显示：

- PR **OPEN**，HEAD／base 与本次固定范围一致，`MERGEABLE`。
- 一项 quality check **SUCCESS**；另一项 quality check **IN_PROGRESS**。
- GitHub `reviews=[]`，`reviewDecision` 为空。本报告没有提交为 GitHub review。
- 未等待、轮询或 watch；上述是查询快照，不宣称最终 CI 全部成功。本报告也不代替后续 Pre-merge Check。

**一句话核对：Standards 1 项 P2，最严重为受理后异常诊断丢失已知身份；Spec 0 项发现，在 Genesis／DEV／TEST 及复用 PG 证据限制下通过。** 无需新增业务决策；下一步由原实现者修复 S-01，对新 SHA 核对相关差异和针对性验证，再处理独审结论及 Pre-merge。当前未执行任何修复或下一任务。

PR https://github.com/Gudundun/TradingSystem/pull/31, head 4dfb361e0726eae9900498cbc1d9e536b13bcfba, checks and reviews checks snapshot: 1 SUCCESS, 1 IN_PROGRESS; GitHub reviews empty; independent Standards FAIL (1 P2), Spec PASS_WITH_LIMITS (0 findings).
