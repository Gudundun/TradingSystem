## 交付结论

已在隔离 worktree 完成 T14 局部包 B 的实现、局部测试、自修和本地提交。只改动白名单内两个文件，未 push / PR / merge，未接触真实服务或旧目录。

## 基线核验（实际执行）

| 项目 | 实际值 |
|---|---|
| cwd | `C:/Users/tanghulu/.t3/worktrees/T14-20261029-153300/t3-1d9d79a9` |
| 仓库根 | 同 cwd（独立 worktree） |
| 起始 branch | `t3/1d9d79a9`；工作中被外部改名为 `t3/opening-candidate-parser`（HEAD 未变，非我操作） |
| base / 起始 HEAD | `d1dd0fecb0bbc0b8e2a93008030b5977a54309b9`（与用户给定 base 一致） |
| 起始 dirty | 无（`git status --porcelain` 为空） |
| 最终 HEAD | `77aa91d4f37f621a99ae7deea1b4a8e8e4f519db` |
| 最终 dirty | 无 |

已亲读：项目 `AGENTS.md`、`invariants.md`、`docs/decisions/ADR-006`（含模型能力准入当前有效段）、`docs/workflows/git-issue-development-v1.md`、`docs/implementation/sources/ip-6d-final-spec-user-20261021.md` §4.20–4.22、`src/trading_system/de/market_contracts.py`、`src/trading_system/de/market/infrastructure.py` 的 `read_snapshot`/`_freeze_content`/`_member` 实际输出结构。未假定继承上下文。

## 实现内容

`src/trading_system/execution/opening.py`：

- 冻结接口：`OpeningUnavailable(ValueError)`、`next_opening_day(calendar, eligible_at) -> date`、`opening_candidate(snapshot, eligible_at) -> dict[str, Any]`。
- 纯函数，无 IO / ORM / SDK / 其他域 infrastructure；仅使用标准库与 D&E 公共门面 `trading_system.de.application` 的四个 Pydantic 值模型。
- `eligible_at` 必须带 offset，按 `calendar.timezone` 取当地日；要求日历覆盖该日；从严格下一自然日起逐个显式 `calendar.session`，返回第一个 `OPEN`；覆盖耗尽即 `OpeningUnavailable`，不推断星期/节假日，不接受同日。
- `opening_candidate` 严格校验读快照外层、`de.market-snapshot@1`/owner `de`/fixture、10 字段 input、4 成员顺序与 ref 精确匹配、record 形状与 fixture 来源、四类数据模型、venue/timezone/currency/symbol/rule_ref 一致性、`TRADING_ACCOUNTING`、session `OPEN`、日期三方一致、`TRADED` + `UNADJUSTED` + 有 open + 符合 `price_tick`；停牌/NO_DATA/缺价/错误日期直接失败，不跳日找后价。
- 只返回候选字典（15 个字段，`model_version=execution.next-trading-day-open@1`、`ZERO_V1`、`SYNTHETIC_TEST_ONLY`），不产生 Fill、不校验授权/政策/freshness/tolerance。

`tests/test_execution_opening.py`：43 项局部测试，覆盖跨 UTC/上海同一时刻、同日不接受、显式周末开关、覆盖不足/naive、后日 OPEN 跳过拒绝、停牌/NO_DATA 不跳日、精确 ref/成员冲突、ADJUSTED/tick、不以 high/low/close 择优、输出精确绑定、形状异常包装、无外部导入检查。

## 需要上报的架构冲突（关键限制）

要求中的 `ExactRef` 与 `MarketRecord` 无法从允许路径导入：`trading_system.de.application` 只重导出四个值模型，而直接 `import trading_system.de.market_contracts` 会被 `tests/architecture_guard.py` 判为 `private neighbor dependency`（已实测复现）。由于白名单禁止修改 `de/application.py`，本包选择：

- 四个值模型继续用现有 Pydantic 契约校验；
- `ExactRef` 与 `MarketRecord` 外层（contract_version、fixture、identity、validity、usage basis）做等价结构校验，完整 Provenance 语义交由 Owner 端口（`read_snapshot` 已回放并做内容哈希校验）。

建议主线在 `de/application.py` 增加 `ExactRef`、`MarketRecord` 的公共重导出后，把 `_member_data` 切回正式模型校验（一行导入调整）。这不是“整票通过”，也不扩大为真实业务验收。

## 实际验证命令与结果

| 命令 | 结果 |
|---|---|
| `uv run --locked pytest tests/test_execution_opening.py -q` | 首次 42 passed / 1 failed（测试 fixture ref 字典共享导致突变未生效），修复后 **43 passed** |
| `uv run --locked pytest tests/test_execution_opening.py tests/test_architecture.py -q` | **73 passed** |
| `uv run --locked pytest tests/test_market_reference.py tests/test_market_reference_fixtures.py tests/test_execution_opening.py tests/test_architecture.py -q` | **105 passed** |
| `uv run --locked ruff check`（两文件） | All checks passed |
| `uv run --locked ruff format --check`（两文件） | 2 files already formatted |
| `uv run --locked mypy`（两文件） | Success: no issues found |
| `git diff --cached --check` | exit 0 |

自修次数：3 次（1 次测试 fixture 别名逻辑失败、1 次 ruff 导入排序、1 次格式化）。环境失败：0 次。未运行 PostgreSQL 集成测试（本包不涉及 DB，且禁止真实服务）。

## Commit

- `77aa91d` `feat: derive T14 synthetic next-opening-day candidates`
- `src/trading_system/execution/opening.py` SHA-256 `79260d16…3592df`
- `tests/test_execution_opening.py` SHA-256 `370dabd…cfddcff`
- 本地提交使用仓库既有作者身份；提交尾部含 `Co-Authored-By: Claude Code <noreply@anthropic.com>`。

## 未做与后续

- 未 push、未开 PR、未合并、未清理；远端状态：本地领先 base 1 个提交。
- 未验证完整 T14（费用模型、Action expiry、授权链、Freshness、集成读快照）；TTL/freshness/costs 与是否放行 5 分钟等属用户裁决，不在本包。
- 建议下一步：主线复核消费 `read_snapshot` 实际回执并决定是否在 `de.application` 增加两个公共重导出；独立审查应覆盖本提交 `77aa91d` 的完整差异。
