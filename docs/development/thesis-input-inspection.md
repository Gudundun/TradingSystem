# T09 PARTIAL｜精确 Research 输入诊断

2026-10-28 后续在用户明确采用后增加的正式TEST记录及Valuation工程入口见[Thesis/Valuation操作说明](thesis-valuation.md)。下述原PARTIAL只读API继续保留，本页原范围不替代新实现的独立验收。

这是可调用的只读 Python Application，未新增 CLI 或正式 Thesis 发布。使用入口为 `trading_system.thesis.application.inspect_assessment`；Research Owner 适配器为 `ResearchStore.thesis_assessment`。整体交付和未决事项见 [T09](../implementation/T09-delivery.md)。

调用方在本新 clone 的独立 TEST 环境组装既有 `ResearchStore`（参照 [Research composition root](../../src/trading_system/research_cli.py)），提供自己已开启的数据库事务，以及实际已发布 Assessment 的精确 Ref、instrument、period、as_of、cutoff_at：

```python
from trading_system.thesis.application import inspect_assessment
from trading_system.thesis.contracts import AssessmentRef

# research_store / engine 由 TEST composition root 注入。
# published 是该隔离 TEST runtime 中 Research 正式发布的结果，不是模型候选。
with engine.begin() as transaction:
    diagnostic = inspect_assessment(
        research_store,
        transaction,
        AssessmentRef.model_validate(published["assessment_ref"]),
        environment="TEST",
        instrument=published["scope"]["instrument"],
        period=published["scope"]["period"],
        as_of=published["as_of"],
        cutoff_at=published["cutoff_at"],
    )
```

目前仅支持 T08 `research.assessment@1` / 业务版本 `1`、SYNTHETIC_TEST_ONLY、原冻结时间范围。不存在/未发布 Ref、其他版本、不同 scope/time、非 TEST、源 Snapshot/CAS 损坏均拒绝；不读取 latest，不发起 Provider，不派发后续研究。

`actual_consumption` 是本次实际端口返回内容的内存拷贝，不是权威 ThesisInputSnapshot，也没有持久提交或消费资格。`authority=false`、`consumer_acceptance=UNKNOWN`；九维诊断保留 Research 自身 validity/gaps/conflicts，映射、过期策略、真实适用性无证据时 UNKNOWN。历史 Policy 撤销后仍可验证原 Assessment 的历史完整性，不能据此发布新的 Thesis 或绕过当前授权。

验证使用新 clone 的 `.venv`、合成 PDF、本地 Fake 和独立 PostgreSQL TEST runtime：

```powershell
$env:RUNNER_TEMP = 'D:/TradingSystem_Development/T09-runtime'
uv run --locked pytest tests/test_thesis_input.py tests/test_thesis_input_integration.py tests/test_research.py tests/test_research_integration.py tests/test_architecture.py -q
```

集成 fixture 为该运行新建外部数据库、凭据和日志并保留证据；不复用旧仓库环境。默认 PostgreSQL 二进制路径及可覆盖变量见测试 fixture 和 [bootstrap](bootstrap.md)。本接口不证明真实 BYD、真实投资假设、Strict PIT 或投资价值，也不完成 VAL-ALIGN-01、正式 Thesis 或完整 T09。
