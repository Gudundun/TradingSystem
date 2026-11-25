# T22：限定 TEST 正式复盘

本入口复用 Main 工作流受理、冻结、发布和恢复。验收状态及历史 artifact 阶段见 [交付记录](../implementation/T22-delivery.md)。仅使用已确认授权、已迁移的现有 TEST 数据库及独立 storage；不创建数据库、迁移、抓取行情或调用外部模型。

```powershell
uv run --locked python -m trading_system.learning_cli --help
uv run --locked python -m trading_system.learning_cli submit --input-file <operation.json> --key <intake-key> --max-attempts 3 --elapsed-seconds 600 --lease-seconds 30 --backoff-seconds 0 --limit 3
uv run --locked python -m trading_system.learning_cli status --run-id <Main-run-id>
uv run --locked python -m trading_system.learning_cli resume --run-id <Main-run-id> --limit 3
uv run --locked python -m trading_system.learning_cli read --result-id <Learning-operation-id>
```

`operation.json` 对应 `learning/workflow_contracts.py:OperationCommand`，显式指定 `learning.operation@1`、`SYNTHETIC_TEST_ONLY`、operation_id UUID 与 kind，未使用字段显式 null。

| kind | 有效字段 | 结果 |
|---|---|---|
| DECLARE | horizon；修订时另加 predecessor_ref | 观察开始前发布版本化基线与 horizon，返回 result_ref、body.horizon_key |
| REVIEW | horizon_ref、review | 消费正式声明，冻结精确 Owner 输入，发布 ReviewCase/ActionDelta/Finding |
| PROPOSE | source_review_ref、change_kind、reason | 引用正式 ReviewCase，保存不具激活权的建议 |

predecessor_ref、horizon_ref、source_review_ref 均为 Learning 权威结果的 `{object_id,version:"1"}`，不是 CAS key。operation_id 是业务身份，--key 是 Main intake 身份。重复 intake 要求全部内容一致；另一个 intake 不能创建相同 operation 或相同业务输入的第二份权威结果。求值时间在准入冻结，发布、恢复不改成新的时间。

`horizon` 对应 `learning/contracts.py:EvaluationHorizon`：`learning.horizon@1`、`SYNTHETIC_TEST_ONLY`、`learning.single-buy-mark-to-market@1`、horizon_id/version/supersedes_key、original_plan_ref、initial_state_ref、baseline_at/start_at/end_at、benchmark、baseline_kinds、dataset_role、dataset_ref、experiment_ref。第一版 supersedes_key=null；修订须同时引用原 key 和正式 predecessor_ref，原观察开始后禁止修订。

数值与引用来自原 Owner，禁止手填现金、持仓、费用或 Fill。baseline_at 是原 Plan 所用行情事件时间，声明时须已实际可得；start_at 是正式声明发布后待观察行动开始时间；end_at 是终点 DailyBar 的精确事件时间。时间均带时区。

基线方法为 `BYD_UNADJUSTED_BUY_HOLD_GROSS@1`，三项顺序为 `NO_ACTION_HOLD`、`ORIGINAL_PLAN`、`SIMPLE_MARKET`；样本用途可为 DISCOVERY/VALIDATION/HOLDOUT/SHADOW。一个合成样本不证明策略效果；不能靠把 DISCOVERY 标签改成 VALIDATION 获得有效性结论。

`review` 对应 ReviewCommand，包含 `learning.review@1`、`SYNTHETIC_TEST_ONLY`、与正式声明一致的 horizon_key、decision_ref、plan_ref、fill_ref、accounting_ref、end_market_ref。Plan/Fill/accounting 三个 ref 要么全有，要么全空。全空只接受 Owner 明确 NO_ACTION Decision，实际数量/现金增量未知，不以缺 Fill 证明 Run 没有经济效果。BUY 要求同一初始 State、一个合法 Fill、其 BOOK_FILL 回执及紧接的一版 Ledger State，不吞入其他经济变更。

CLI 核对 TEST 身份后返回 Main workflow 和 Learning 权威结果。Result、Publication、Outbox、声明注册在同一事务提交，Main 独立复核 lease。中断后用原 run-id 做 status/resume，不因 CLI 没响应重新造业务身份。read 校验冻结字节、重算结果及 Main/Attempt/completion/Outbox；旧 artifact 的独立 CAS key 不能冒充正式发布。

Research、Decision、Action、Resource 分开评价，未知价格、Token、费用及投资价值不补零，不输出综合总分。原 Plan 假设成交费用不足时，净增益 UNKNOWN。精确分数如 `1/10` 使用有理数，避免舍入改变比较。

PROPOSE 只接受 REMOVE/MERGE/SIMPLIFY/REVERT/INVESTIGATE，引用正式 ReviewCase 的描述性 Finding，状态 PROPOSED_UNVALIDATED、activation_authority=false。它不会修改 Prompt、路由、Policy、决策逻辑、研究方法或成交模型；正式变更仍需 Governance。

可在不连接数据库的情况下验证纯计算与真实临时 CAS：

```powershell
uv run --locked pytest tests/test_learning_review.py tests/test_learning_cli.py tests/test_learning_workflow_contracts.py tests/test_architecture.py -q
```

标准 GitHub Actions 的 T22 测试使用明确设置的外置 `RUNNER_TEMP`，通过项目现有 `--test-only` 入口创建隔离 TEST 库。各领域 Owner 在隔离库中生成完整事实链，无需外供案例。Linux GitHub Actions 以外的环境会在建库前跳过这组 T22 集成和迁移用例。

旧 `test_learning_owner_integration.py` 仅保留 artifact 阶段可选外供案例检查，不作为正式发布验收。`tests/test_learning_migration.py` 复用既有 CI fixture 检查升级保全；本地未获资源确认时，不运行会 provision 的 fixture。
