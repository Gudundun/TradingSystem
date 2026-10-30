# T16 B 原始平台报告

## T16 限定局部实现包交付

### 实际身份与输入核对
- 隔离 checkout：`C:\Users\tanghulu\.t3\worktrees\T16-20261030-095500\t3-4ddb3f93`（T16 项目 `D:\TradingSystem_Development\T16-20261030-095500` 的链接 worktree）
- 分支 `t3/portfolio-accounting`，输入 HEAD `654eb8bbee4d7b93a4da34761e2b6ffd590f84e1`（= 指定输入，开工时 clean）
- 平台绑定：T3 项目列表确认 T16 `workspaceRoot=D:\TradingSystem_Development\T16-20261030-095500`；`git worktree list` 仅主 clone 与本隔离 worktree
- 已读：`AGENTS.md`、`invariants.md`、ADR-006 模型准入、`docs/workflows/project-coordination-v1.md`、`docs/reviews/2026-10-19_第三阶段模型能力档案与执行前方案.md`「当前有效能力策略」、`docs/implementation/T16-delivery.md` 最后采用声明、`docs/development/portfolio-accounting.md`、`portfolio/accounting_contracts.py`、执行侧 Fill 合同/`fill_application.py`/`application.cost_quote`、`de/market_contracts.py` 的 `TradingCalendar` 与 `read_calendar` 返回结构

### 变更路径（仅白名单）
- `src/trading_system/portfolio/accounting.py`（新增）
- `tests/test_portfolio_accounting.py`（新增）
- 本地提交：`c9cf1533d6af22fba23bc701bd4c5ec44e3434b0`，提交后工作区 clean；**未 push/PR/Merge**

### 实现要点
- `post_fill`：严格校验已确认费用事实、CNY、正整数量、精确有限价格、`notional=price*shares`、`total_cost=fee+tax`、`ZERO_V1` 零滑点、`EXACT_DECIMAL_NO_ROUNDING@1`；拒绝 float/bool/NaN/Infinity/缺失/矛盾值，不以未知费用为零。BUY 费用税资本化；SELL 按 `current_cost*Q/current_shares` 12 位 HALF_EVEN 分摊并 clamp，清仓全额结转，realized = 净现金 − 分摊成本。金额用 `Decimal`/`Fraction` 精确计算，输出不依赖 ambient Decimal context。
- `settlement`：校验 aware 时间、ExactRef 严格匹配、日历时区 Asia/Shanghai、日历 `system_available_at ≤ Fill published_at`、显式完整连续覆盖；按上海时区派生交易日，下一显式 OPEN 日上海 00:00 转 UTC；缺日历/缺覆盖/无下个 OPEN 返回 UNKNOWN，不推断周几；覆盖内显式 CLOSED 拒绝。
- 未引入数据库/网络/时钟/随机，无权威写入；未改其他源码/合同/迁移/依赖/文档。

### 红绿与自修归属
| 命令 | 结果 |
|---|---|
| `uv sync --locked` | 成功，CPython 3.14.7，未改 lock |
| `pytest tests/test_portfolio_accounting.py -q -W error` | 首次 **2 failed / 68 passed**；修复测试参数传递后 **70 passed** |
| `pytest tests/test_portfolio_accounting.py tests/test_architecture.py -q -W error` | **100 passed in 0.56s** |
| `ruff format --check`（两文件） | 2 files already formatted |
| `ruff check`（两文件） | All checks passed |
| `mypy`（两文件） | Success: no issues found |
| `git diff --check` | 无输出 |

自修均在白名单内、且仅涉及测试/类型标注：① 参数化测试误把方向当作持仓数量传入，导致 2 个用例未触发拒绝，已改为显式 `direction`/`quantity`；② mypy 对测试内非法 ref 字面量的注解报错，已放宽测试 helper 的 ref 注解为 `Any`。实现逻辑未因红灯改写。未运行无关全量回归，未记录 Token/费用（UNKNOWN）。

### 明确限制
- 纯函数与纯 SELL 数值向量**不证明**端到端 SELL 生产链存在；本包不含存储/CAS/权威写入/事务/审批。
- 本包通过不等于 T16 整票验收，需主执行核验原差异、整合与独立审核。
- 输出字符串口径为「普通十进制、无指数、去尾随小数零、零为 `0`」，数值全程精确；若整合方另有格式约定需显式对齐。
- `settlement` 即使 `calendar=None` 也要求 Fill 提供 `published_at`；日历结构按 D&E 信封做本地结构校验（受架构边界约束，未导入 `de` 私有模型）。
- 实际运行平台为 `auto/deepseek-v4.1-flash[1m]`；底层真实路由/档位/用量费用无遥测，标 UNKNOWN。

本会话真实引用：worktree `t3-4ddb3f93`、分支 `t3/portfolio-accounting`、提交 `c9cf153`；无独立 T3 子线程链接可提供。

