# T22：限定 TEST 复盘 artifact

本入口提供本地不可变文件成果，不是正式 T22 完成声明。状态、缺口和依据见 [交付记录](../implementation/T22-delivery.md)。不创建数据库、运行迁移或抓取真实行情；只使用主线程已经确认授权的现有 TEST 环境。

```powershell
uv run --locked python -m trading_system.learning_cli --help
uv run --locked python -m trading_system.learning_cli declare --input-file <horizon.json>
uv run --locked python -m trading_system.learning_cli review --input-file <review.json>
uv run --locked python -m trading_system.learning_cli read --review-key <artifact-key>
uv run --locked python -m trading_system.learning_cli propose --review-key <artifact-key> --kind INVESTIGATE --reason <reason>
```

`declare` 输入对应 `learning/contracts.py:EvaluationHorizon`，显式指定 `learning.horizon@1`、`SYNTHETIC_TEST_ONLY`、`learning.single-buy-mark-to-market@1`、horizon_id/version/supersedes_key、original_plan_ref、initial_state_ref、baseline_at/start_at/end_at、benchmark、三类 baseline_kinds、dataset_role、dataset_ref、experiment_ref。数值与引用必须来自原 Owner；禁止输入手写的现金、持仓、费用或 Fill。baseline_at 是原 Plan 所用行情的事件时间，应已实际可得；start_at 是声明之后待观察行动开始时间。end_at 是终点 DailyBar 的精确事件时间。时间均带时区。

基线方法为 `BYD_UNADJUSTED_BUY_HOLD_GROSS@1`，三项顺序为 `NO_ACTION_HOLD`、`ORIGINAL_PLAN`、`SIMPLE_MARKET`；样本用途可为 DISCOVERY/VALIDATION/HOLDOUT/SHADOW。一个合成样本不证明策略效果；不能靠把 DISCOVERY 标签改成 VALIDATION 获得有效性结论。

`declare` 返回 CAS key；在正式 Owner 完成行动与记账后，`review` 输入 `learning.review@1`、`SYNTHETIC_TEST_ONLY`、该 horizon_key、decision_ref、plan_ref、fill_ref、accounting_ref 和 end_market_ref。Plan/Fill/accounting 三个 ref 要么全有，要么全空。全空时仅接受 Owner 明确 NO_ACTION Decision，结果是 Decision-only，实际数量/现金增量保持未知。BUY 路径要求同一初始 State、一个合法 Fill 和紧接的一版 Ledger State；不把中间其他经济变更吞成这一笔效果。

CLI 沿既有配置加载 TEST 数据库与独立 storage 路径并核对身份，仅返回 artifact key 和摘要。Review 保存本次完整实际输入快照，`read` 校验 CAS 字节并重算。更晚重评使用新的求值时间和 key，旧字节保留；相同冻结输入与相同求值时间可去重。未知的价格、Token、费用及投资价值不补零，不输出综合总分。精确分数如 `1/10` 为有理数表示，避免浮点舍入改变比较结果。

`propose` 只接受 REMOVE/MERGE/SIMPLIFY/REVERT/INVESTIGATE；它引用 ReviewCase 的第一个描述性 Finding，状态为 PROPOSED_UNVALIDATED、activation_authority=false。它不会修改 Prompt、路由、Policy、决策逻辑、研究方法或成交模型；任何正式变更仍需 Governance。

可在不连接数据库的情况下验证纯计算与真实临时 CAS：

```powershell
uv run --locked pytest tests/test_learning_review.py tests/test_learning_cli.py -q
```

这些 fixture 端口并非正式 Owner 身份或 PostgreSQL 全链证明。当前真实 Owner CLI 路径动态 NOTRUN；不要为验证本入口自行启动新 PG cluster。

既有环境动态接续入口是 `tests/test_learning_owner_integration.py`。主线程正向核验现有 TEST 数据库、身份、独立原件根及已声明 horizon 后，可将 `TS_T22_EXISTING_REVIEW_COMMAND` 指向引用这些现有事实的 `review.json` 并运行该文件；未提供时明确 skip/NOTRUN。该测试不创建事实、不迁移、不 provision，只通过原 Owner 读取并保存本次 ReviewCase artifact。
