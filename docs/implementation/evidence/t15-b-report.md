## 结论

T15 限定局部契约包已完成：新增纯函数式 `main.reevaluation@1` 契约与 77 项测试，仅本地提交，未推送/未建 PR、未改白名单外文件。测试、Ruff、格式、strict mypy、架构守卫均通过。

## 实际绑定与环境

- worktree：`C:/Users/tanghulu/.t3/worktrees/T15-20261029-222000/t3-bc5fe4f2`（root 与 cwd 一致）
- branch：`t3/reevaluation-contract-tests`
- 输入 HEAD：`86e4dfb`（父 `c93d8d1`），开工时 clean
- 已读：`AGENTS.md`、`invariants.md`、ADR-006 模型准入节、`docs/reviews/2026-10-19_第三阶段模型能力档案与执行前方案.md` 当前有效策略、`docs/implementation/T15-delivery.md`、T14 交付、`decision/contracts.py`、`pcr/contracts.py`、`thesis/contracts.py`、`execution/fill_contracts.py`、`execution/fill_application.py`、`execution/fill/infrastructure.py`、`approval/application.py`、`portfolio/contracts.py`、`tests/architecture_guard.py`

## 交付

- Commit：`74bfdae8620a129117de6d6cc16e2664f8d20611`（`feat: add pure T15 stale reevaluation contract`）
- 新文件（仅两项）：
  - `src/trading_system/workflow/reevaluation_contracts.py`
  - `tests/test_reevaluation_contracts.py`
- 契约：常量 `DEFINITION='main.reevaluation@1'`、`OPERATION='main.reevaluation'`；`ReevaluationCommand` 严格 frozen/extra forbid，字段与格式按派单；模型层强制 `execution_ref.version=='1'`、仅 PROPOSAL 候选、direction 仅 BUY、`construction.candidate_ref == decision.decision_id+':proposal' v1`（State v0 由既有 `StateRef` 强制）。
- `validate_replacement(command, source)` 纯函数：校验 execution 为纯 stale 拒绝（owner/contract/applicability/outcome/零 Fill/未消费/`reasons` 非空且集合恰为 `{STALE_REQUIRES_REEVALUATION}`，重复 stale 接受）、`execution_ref` 精确匹配、原 auth 的 TEST+portfolio SHADOW、plan/action/state 存在、新 plan_id 与旧 plan 不同、新 state 精确等旧 state、candidate 的 instrument/direction 等原 action_scope（BUY，禁止反向）、可选 `old_decision_id` 时新 Decision 身份必须不同。未实现存储、金融阈值或新权限。

## 需上级知悉的两处判定（未自改契约）

1. **`execution_mode` 键不存在**：现有 `approval.target-opening-authorization@2` Envelope 的 `mode` 实际只有 `environment`/`portfolio_mode`/`approval_path`（`approval/application.py:71`，`execution/fill/infrastructure.py:76` 也只核前两项）。按派单“实际键请查现有 Envelope、不能改现有契约”，实现为：必须 `environment=TEST`、`portfolio_mode=SHADOW`；源若显式带 `execution_mode` 则必须 `SHADOW`。若强制该键必须存在，所有真实 Owner 源都会被拒；应否另立 Envelope 版本超出本包。
2. **旧 candidate Decision 身份无法从 Envelope 取得**：Envelope/`plan_input` 不携带 `plan.candidate_ref`。按派单“不猜”，未提供 `old_decision_id` 时跳过该身份比较；提供时必须是精确非空字符串且不等于新 `decision_id`。集成方宜从 Owner Plan 内容取 `candidate_ref.object_id` 去掉 `:proposal` 后传入。另：source 未知键被严格拒绝（按给定格式）。

## 验证（本 worktree 实际命令与退出码）

| 命令 | 结果 |
|---|---|
| `uv sync --locked` | exit 0 |
| `uv run --locked pytest tests/test_reevaluation_contracts.py -q` | exit 0，77 passed |
| `uv run --locked pytest tests/test_architecture.py -q` | exit 0，30 passed |
| `uv run --locked ruff check <两文件>` | exit 0 |
| `uv run --locked ruff format --check <两文件>` | exit 0 |
| `uv run --locked mypy <两文件>` | exit 0，strict 无问题 |

测试覆盖：正常闭环、重复 stale 原因接受、六类混合原因拒绝、执行事实逐字段/布尔冒充拒绝、execution_ref/command 版本、非法环境/模式、显式 execution_mode 收紧、新旧 Plan/Decision 身份、candidate_ref、instrument/direction 与反向、state 精确及 v0、auth 缺 ref、extra（顶层/嵌套/source）、naive 日期、NO_ACTION 走私、冻结性与源不突变。全部纯值，无 PostgreSQL。

## 自修与 UNKNOWN

- 失败驱动自修：**0 轮**（首轮 77 项即通过）。提交前有 1 次非失败性整理（`assert` 改显式检查、把 Plan 身份检查并入 `_original_binding`），复验仍 77 passed。
- 模型实际路由、下游推理档位、Token、费用、可靠耗时：**UNKNOWN**（平台显示 `auto/deepseek-v4.1-flash[1m]`，配置/自述不证明底层遥测）。
- 集成、真实 Owner 源核验与独立验收：未执行，按派单由主执行另做。

