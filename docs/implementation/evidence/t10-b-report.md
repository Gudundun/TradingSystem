# T10-B 完成报告

## 1. 身份与绑定核对

| 项目 | 实际值 |
|---|---|
| 角色 | T10-B 独立实现子任务，属 `delegate_task` 派发，未再派子 Agent |
| 平台 thread/task ID | `thread:delegated-task:command%3Amcp%3A1159d2db-204b-425b-bb5b-8a27b166cca3%3Adelegate-task%3At10-candidate-b-20261028-01` |
| 实际 cwd | `C:\Users\tanghulu\.t3\worktrees\T10-20261028-163908\t3-77e3ed31` |
| Git 仓库根 | `C:/Users/tanghulu/.t3/worktrees/T10-20261028-163908/t3-77e3ed31` |
| branch | `t3/portfolio-candidate-handoff` |
| HEAD | `6f334d938294aa7c4d3d08f308dbf8bb327c7f6a` |
| worktree 绑定 | `attached: true`，路径同上 |
| project workspace root | `D:\TradingSystem_Development\T10-20261028-163908` |
| 基线核验 | HEAD == `6f334d9`；`0e4d9929e62406be731ff614ff6dbf8973ddca10` 是其祖先（`git merge-base --is-ancestor` 退出 0），`0e4d9929..HEAD` 仅 1 个文档提交 |
| 保护目录检查 | 未落入 `E:\ChatGPT\_Projects\TradingSystem`、旧 TradingSystem worktree 或 T09 保护目录；未写入这些路径 |

## 2. 已读输入与缺件

已读取：

- `C:/Users/tanghulu/.codex/AGENTS.md`、仓库 `AGENTS.md`、`invariants.md`
- `docs/implementation/T10-delivery.md`（授权、B 包白名单与冻结字段）
- `docs/implementation/sources/ip-6d-final-spec-user-20261021.md` §4.12–4.13（第 434–463 行）
- `docs/workflows/git-issue-development-v1.md`
- `docs/decisions/ADR-005_自动推进与异步人工评审.md`、`ADR-006_共享项目记忆与接续.md`（含模型能力准入节）
- `docs/reviews/2026-10-19_第三阶段模型能力档案与执行前方案.md` 当前有效能力策略
- `src/trading_system/thesis/contracts.py`（`VersionRef`）、`tests/architecture_guard.py`、既有契约测试风格

缺件：本 B 包无阻断性缺件。`T10-delivery.md` 记录的 readiness/反证/outcome 业务决定仍待用户回答，但该文件明确“不依赖该回答的候选契约可先实施”，本包未触碰该待决项。

## 3. 实现内容

仅新增白名单内两文件，未改任何既有文件：

- `src/trading_system/decision/candidate.py`：`PortfolioCandidateHandoff`，Pydantic `frozen=True, extra="forbid", strict=True`，复用 `thesis.contracts.VersionRef`；15 个字段严格按冻结清单；校验纯空白字符串/列表成员、时区、`invalidation_conditions` 至少一项、`valuation_refs` 精确重复；无目标权重、数量、金额、Plan、权限或执行字段。
- `tests/test_decision_candidate.py`：43 项实质测试，覆盖必填字段逐项缺失、枚举非法值、无时区/字符串日期、严格类型不转换、空白、空失效条件、重复引用、额外 Plan/Authority 字段拒绝、引用版本精确性、frozen 不可变。

未发明业务阈值、`PortfolioState`、Authority 或主链集成；未修改 `decision/__init__.py`，因此对外入口是 `trading_system.decision.candidate.PortfolioCandidateHandoff`（白名单不允许改 `__init__.py`）。

## 4. 实际验证（命令与退出码）

运行环境说明：DSH 沙箱拒绝写用户级 uv 缓存，使用被 `.gitignore` 忽略的 `.venv\uv-cache` 作为 `UV_CACHE_DIR`；首次建环境另用 `--no-cache`。`uv.lock` 未改动。

| 检查 | 实际命令 | 结果 |
|---|---|---|
| 目标测试 | `$env:UV_CACHE_DIR="$PWD\.venv\uv-cache"; uv run --locked pytest tests/test_decision_candidate.py -q` | **43 passed, 1 warning，exit 0**（warning 为 `.pytest_cache` 写权限被沙箱拒绝，非测试失败；格式化后复跑仍 43 passed） |
| Ruff lint | `uv run --locked ruff check src/trading_system/decision/candidate.py tests/test_decision_candidate.py` | `All checks passed!`，exit 0 |
| Ruff format | `uv run --locked ruff format --check src/... tests/...` | `2 files already formatted`，exit 0 |
| mypy | `uv run --locked mypy src/trading_system/decision/candidate.py tests/test_decision_candidate.py` | `Success: no issues found in 2 source files`，exit 0 |
| 架构守卫（直接调用） | `uv run --locked python -c "from tests.architecture_guard import violations; ..."` | `[]`，exit 0 |
| `git diff --check` | `git diff --check` | exit 0 |

补充说明：`pytest tests/test_architecture.py` 在沙箱下因 `tmp_path` 目录 `PermissionError` 得到 exit 1，属测试夹具临时目录被拒绝，不是代码失败；同一守卫函数直接运行返回空违规列表。这是本轮唯一未能按 pytest 形式完成的检查。

## 5. 文件哈希与 Git 状态

| 文件 | SHA-256 |
|---|---|
| `src/trading_system/decision/candidate.py` | `722caab02d9b12d317cac110f2cbcf5eda0637295d232d9e373cde8da7d3d2ab` |
| `tests/test_decision_candidate.py` | `675c36fc2323e0b0bcb0cea28c46f6eb849c8bbd8ae87010a0e853c27e5f67ea` |
| `uv.lock`（未改） | `26d5be13886b2abf3ef80508b88e9dfc0d762625fe4c52ca2740583b37d9d413` |

`git status --porcelain=v2` 仅显示两个未跟踪交付文件；**未 Commit、未 Push、未开 PR、未 Merge、未清理/归档**。主执行者核验后可直接取回两文件。

附带产物：pytest 缓存回退在工作区根创建了 7 个空的 `pytest-cache-files-*` 目录，当前 ACL 拒绝访问、未进入 diff 或暂存区；因无清理授权且沙箱拒绝，未删除。

## 6. 完整 diff

```diff
diff --git a/src/trading_system/decision/candidate.py b/src/trading_system/decision/candidate.py
new file mode 100644
index 0000000..12480a5
--- /dev/null
+++ b/src/trading_system/decision/candidate.py
@@ -0,0 +1,58 @@
+"""T10 decision-to-PC&R handoff contract; no PortfolioPlan, authority or execution."""
+
+from datetime import datetime
+from typing import Literal
+
+from pydantic import BaseModel, ConfigDict, Field, field_validator
+
+from trading_system.thesis.contracts import VersionRef
+
+
+class PortfolioCandidateHandoff(BaseModel):
+    """Frozen candidate semantics only; PC&R owns every plan and economic target."""
+
+    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
+
+    contract_version: Literal["decision.candidate@1"]
+    applicability: Literal["SYNTHETIC_TEST_ONLY"]
+    instrument: str
+    direction: Literal["BUY", "SELL", "HOLD"]
+    thesis_ref: VersionRef
+    valuation_refs: list[VersionRef]
+    conviction: Literal["LOW", "MEDIUM", "HIGH"]
+    confidence: Literal["LOW", "MEDIUM", "HIGH"]
+    expires_at: datetime
+    key_unknowns: list[str]
+    invalidation_conditions: list[str] = Field(min_length=1)
+    rationale: str
+    portfolio_context_ref: VersionRef
+    policy_context_ref: VersionRef
+
+    @field_validator("instrument", "rationale")
+    @classmethod
+    def nonblank(cls, value: str) -> str:
+        if not value.strip():
+            raise ValueError("Explicit nonblank text required")
+        return value
+
+    @field_validator("key_unknowns", "invalidation_conditions")
+    @classmethod
+    def nonblank_members(cls, value: list[str]) -> list[str]:
+        if any(not member.strip() for member in value):
+            raise ValueError("Explicit nonblank list members required")
+        return value
+
+    @field_validator("valuation_refs")
+    @classmethod
+    def unique_refs(cls, value: list[VersionRef]) -> list[VersionRef]:
+        keys = [(ref.object_id, ref.version) for ref in value]
+        if len(keys) != len(set(keys)):
+            raise ValueError("Duplicate valuation references are not allowed")
+        return value
+
+    @field_validator("expires_at")
+    @classmethod
+    def aware_expiry(cls, value: datetime) -> datetime:
+        if value.tzinfo is None or value.utcoffset() is None:
+            raise ValueError("Timezone-aware expires_at required")
+        return value
diff --git a/tests/test_decision_candidate.py b/tests/test_decision_candidate.py
new file mode 100644
index 0000000..d42c4ab
--- /dev/null
+++ b/tests/test_decision_candidate.py
@@ -0,0 +1,162 @@
+"""T10-B candidate handoff: real negative checks, no plan or authority leakage."""
+
+from datetime import UTC, datetime, timedelta, timezone
+from typing import Any
+
+import pytest
+from pydantic import ValidationError
+
+from trading_system.decision.candidate import PortfolioCandidateHandoff
+
+FIELDS = (
+    "contract_version",
+    "applicability",
+    "instrument",
+    "direction",
+    "thesis_ref",
+    "valuation_refs",
+    "conviction",
+    "confidence",
+    "expires_at",
+    "key_unknowns",
+    "invalidation_conditions",
+    "rationale",
+    "portfolio_context_ref",
+    "policy_context_ref",
+)
+
+
+def payload() -> dict[str, Any]:
+    return {
+        "contract_version": "decision.candidate@1",
+        "applicability": "SYNTHETIC_TEST_ONLY",
+        "instrument": "SYNTHETIC-AAPL",
+        "direction": "BUY",
+        "thesis_ref": {"object_id": "thesis", "version": "1"},
+        "valuation_refs": [{"object_id": "valuation", "version": "1"}],
+        "conviction": "MEDIUM",
+        "confidence": "LOW",
+        "expires_at": datetime(2026, 12, 31, tzinfo=UTC),
+        "key_unknowns": ["SYNTHETIC unknown"],
+        "invalidation_conditions": ["SYNTHETIC invalidation"],
+        "rationale": "SYNTHETIC rationale",
+        "portfolio_context_ref": {"object_id": "portfolio-context", "version": "1"},
+        "policy_context_ref": {"object_id": "policy-context", "version": "1"},
+    }
+
+
+def handoff(**changes: Any) -> PortfolioCandidateHandoff:
+    return PortfolioCandidateHandoff.model_validate({**payload(), **changes})
+
+
+def test_valid_handoff_carries_candidate_semantics_only() -> None:
+    candidate = handoff(valuation_refs=[], key_unknowns=[])
+    assert candidate.contract_version == "decision.candidate@1"
+    assert candidate.applicability == "SYNTHETIC_TEST_ONLY"
+    assert candidate.instrument == "SYNTHETIC-AAPL"
+    assert candidate.thesis_ref.object_id == "thesis"
+    assert candidate.valuation_refs == []
+    assert candidate.invalidation_conditions == ["SYNTHETIC invalidation"]
+    assert set(candidate.model_dump()) == set(FIELDS)
+    for forbidden in ("target_weight", "quantity", "amount", "portfolio_plan", "authority"):
+        assert forbidden not in candidate.model_dump()
+    with pytest.raises(ValidationError):
+        candidate.__setattr__("instrument", "MUTATED")
+
+
+@pytest.mark.parametrize("field", FIELDS)
+def test_each_frozen_field_is_required(field: str) -> None:
+    values = payload()
+    del values[field]
+    with pytest.raises(ValidationError):
+        PortfolioCandidateHandoff.model_validate(values)
+
+
+@pytest.mark.parametrize(
+    "change",
+    [
+        {"contract_version": "decision.candidate@2"},
+        {"applicability": "REAL"},
+        {"direction": "SHORT"},
+        {"direction": "buy"},
+        {"conviction": "CERTAIN"},
+        {"confidence": "UNKNOWN"},
+    ],
+)
+def test_unknown_literals_are_refused(change: dict[str, Any]) -> None:
+    with pytest.raises(ValidationError):
+        handoff(**change)
+
+
+def test_expiry_must_be_timezone_aware_and_datetime() -> None:
+    with pytest.raises(ValidationError, match="Timezone-aware"):
+        handoff(expires_at=datetime(2026, 12, 31))
+    with pytest.raises(ValidationError):
+        handoff(expires_at="2026-12-31T00:00:00+00:00")
+    offset = timezone(timedelta(hours=8))
+    candidate = handoff(expires_at=datetime(2026, 12, 31, tzinfo=offset))
+    assert candidate.expires_at.utcoffset() == timedelta(hours=8)
+
+
+def test_strict_types_are_not_coerced() -> None:
+    with pytest.raises(ValidationError):
+        handoff(instrument=123)
+    with pytest.raises(ValidationError):
+        handoff(valuation_refs=[{"object_id": "valuation", "version": 1}])
+
+
+@pytest.mark.parametrize(
+    "change",
+    [
+        {"instrument": ""},
+        {"instrument": " \t"},
+        {"rationale": " "},
+        {"key_unknowns": ["", "SYNTHETIC unknown"]},
+        {"key_unknowns": ["SYNTHETIC unknown", "  "]},
+        {"invalidation_conditions": [" "]},
+        {"invalidation_conditions": ["SYNTHETIC invalidation", "\n"]},
+    ],
+)
+def test_blank_text_and_list_members_are_refused(change: dict[str, Any]) -> None:
+    with pytest.raises(ValidationError):
+        handoff(**change)
+
+
+def test_invalidation_conditions_need_at_least_one_member() -> None:
+    with pytest.raises(ValidationError):
+        handoff(invalidation_conditions=[])
+
+
+def test_valuation_refs_may_be_empty_but_never_duplicate() -> None:
+    reference = {"object_id": "valuation", "version": "1"}
+    with pytest.raises(ValidationError, match="Duplicate"):
+        handoff(valuation_refs=[reference, reference])
+    candidate = handoff(valuation_refs=[reference, {"object_id": "valuation", "version": "2"}])
+    assert [(ref.object_id, ref.version) for ref in candidate.valuation_refs] == [
+        ("valuation", "1"),
+        ("valuation", "2"),
+    ]
+
+
+@pytest.mark.parametrize(
+    "extra",
+    [
+        "target_weight",
+        "quantity",
+        "amount",
+        "order",
+        "portfolio_plan",
+        "execution_permission",
+        "approval",
+        "authority",
+    ],
+)
+def test_plan_and_authority_fields_are_forbidden(extra: str) -> None:
+    with pytest.raises(ValidationError):
+        handoff(**{extra: "forbidden"})
+
+
+@pytest.mark.parametrize("version", ["0", "01", "v1"])
+def test_reference_versions_must_be_exact(version: str) -> None:
+    with pytest.raises(ValidationError):
+        handoff(thesis_ref={"object_id": "thesis", "version": version})
```

## 7. 模型选项与可见用量/费用

`t3_thread_configure` 返回的实际配置：

- instance：`acpRegistry_deepseek_harness`
- model：`["deepseek-official","deepseek-v4-flash"]`
- options：`reasoning_effort = "high"`
- interactionMode：`default`

Token 数量、耗时、费用：本会话无可关联遥测或账单证据，**UNKNOWN**。未调用外部真实服务、未购买额度、未产生额外费用的可核验记录。模型自述或目录配置不构成实际后端/计费证据。

## 8. 边界确认与残留

- 仅写白名单两文件；未改 `uv.lock`、主链、`PortfolioState`、Authority 或业务阈值。
- 未 Commit、未 Push、未 PR、未 Merge、未清理、未归档、未启动新 Agent。
- 待主执行者独立核验并取回：`src/trading_system/decision/candidate.py`、`tests/test_decision_candidate.py`。
- 残留：7 个不可访问的空 pytest 临时目录；`pytest tests/test_architecture.py` 的 tmp_path 沙箱失败（已用直接调用复核守卫通过）。
