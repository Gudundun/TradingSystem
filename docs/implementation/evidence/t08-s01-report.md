S01 已按冻结契约实现并本地提交；目标测试命令仍为红，唯一原因是白名单外的 `tests/test_model_fake.py` 中 4 条与新契约冲突的旧断言。

## 实际绑定与身份

- 工作目录：`C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-af525669`（隔离 worktree）
- 开始核对：branch `t3/af525669`，HEAD `179db363f53b51a5964f6c30410604ccac7d1bb8`，工作区 clean，与派单一致
- 期间外部重命名：reflog 显示 2026-10-28 08:00:51 分支由 `t3/af525669` 改名为 `t3/t08-research-fake-adapter`，基点仍为 179db36（非我操作，同一 worktree）
- 实际模型：`workbuddy/deepseek-v4.1-flash[1m]`；provider/options 实际路由、Token、费用、耗时均 **UNKNOWN**（无可靠遥测）

## 改动与本地 Commit

`b56e49421557e15c300d7c34ba7b7ce450acb00b`（父提交 179db36，仅 2 个白名单文件，+332 行，工作区 clean，未 push/PR/merge/清理）：

- `src/trading_system/model/fake.py`
  - 新增 `research_proposal` 分支：解析 `input_json`，要求 JSON object 且 `schema_version == "research.model-input@1"`，`synthetic_proposal` 必须为 object；返回其规范 JSON（`sort_keys=True`、紧凑分隔符、`ensure_ascii=False`、`allow_nan=False`）。
  - 仅回声，不做任何 Research Proposal 业务校验；越出 Context 的断言或业务畸形候选原样交给 Research 拒绝。
  - 缺键、错 schema、非 object、非法 JSON、NaN/Infinity 统一抛固定 `ValueError(RESEARCH_INPUT_ERROR)`，消息不含任何输入字节（`from None` 抑制链式泄漏）。
  - 身份/用量沿用既有 Fake：`FAKE_PROVIDER`/`FAKE_MODEL`、字符计数、`DETERMINISTIC_FAKE`、费用字段 UNKNOWN；旧模式代码路径未改动。
  - `contracts.py` 及其他文件未改。
- `tests/test_research_fake.py`（新增 37 项纯测试）：合法提案/空提案、零与 false 保留、UTF-8 与排序紧凑、Context 外断言仅回声、业务畸形候选不校验、15 类非法输入固定异常且不泄漏、身份/用量/费用、可复现性、旧模式字节回归（硬编码 success 全文）及旧模式形状。

## 原始检查结果

| 命令 | 退出 | 结果 |
|---|---|---|
| `uv run --locked pytest tests/test_research_fake.py` | 0 | 37 passed |
| `uv run --locked pytest tests/test_research_fake.py tests/test_model_fake.py tests/test_model_contract.py` | **1** | **96 passed, 4 failed** |
| `uv run --locked ruff check <两文件>` | 0 | All checks passed |
| `uv run --locked ruff format --check <两文件>` | 0 | 2 files already formatted |
| `uv run --locked mypy <两文件>` | 0 | Success, no issues |

修复过程：初版自测有 2 处**测试自身**断言错误（`"1"` 是固定消息子串导致误判泄漏；`{}` 实为合法候选却期望报错），已修正测试；实现未改。

## 4 项失败归因与建议（需主线处理，超出白名单）

均位于 `tests/test_model_fake.py`：

1. `test_every_frozen_mode_is_covered_here`：**基线 179db36 就已失败**，其精确集合未包含 179db36 新加的 `research_proposal`（与本包实现无关）。
2. `test_cost_is_unknown_in_every_mode[research_proposal]`、3. `test_usage_provenance_is_declared[research_proposal]`、4. `test_identical_inputs_are_reproducible_across_calls`：三者遍历 `get_args(FakeMode.__value__)`，用非研究 schema 的 `DEFAULT_INPUT` 调新模式，按冻结契约必须抛固定 `ValueError`，故失败。

最小修法（由主线或获白名单扩展后执行）：该文件用 `LEGACY_MODES = tuple(m for m in MODES if m != "research_proposal")` 驱动三个通用循环，并把 `"research_proposal"` 加入精确集合；研究模式的费用/身份/可复现性已由 `tests/test_research_fake.py` 覆盖，不会留空档。

## 限制

- 本包只承担 Fake 适配；证据核验、PIT 与跨模块一致性由主线 Sol 负责。
- 未触碰数据库、网络或外部业务服务；未验收工程/业务完成。
- 分支重命名为外部行为，已在报告中如实记录。
