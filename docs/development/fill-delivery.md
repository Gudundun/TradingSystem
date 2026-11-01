# T17-C Fill delivery 入口（SYNTHETIC/TEST）

此入口把一条已发布的 Execution Fill 事件接入 Portfolio 的正式记账工作流，只保存技术 delivery 与经济确认（ack）。它不写 Ledger/State、不签发交易许可，也不是真实投资或交易资格。契约与冻结范围见 [T17-C 交付](../implementation/T17-C-delivery.md)，实施与验证证据见 [T17-C 测试报告](../implementation/evidence/t17c-test-report.md)。

## 职责边界

- **Execution** 仍是 Fill 发布的唯一权威。消费者只取得事件的精确身份，随后通过 Execution Owner 的 `read_event` 读取并经 `read_fill` 全链核验的 `FILLED` 结果。
- **Portfolio** 仍是唯一的经济账务写入者。AccountingCommand 的 Run、approval_path、accounting_policy、settlement_policy 与 expected_version 来自 Fill 的因果 StateRef 和该 Run 的不可变登记，不读取当前 head 代填。
- **Platform** 只保存 delivery 记录与 ACK 内容及哈希。ACK 只有在 Portfolio 已提交的 receipt 被核实后才写入；Runtime 的 `SUCCEEDED` 不等于经济确认。

固定 consumer 为 `portfolio.book-fill@1`。delivery_id 由 `(consumer, event_id)` 确定性生成，同时作为原会计命令的 `command_id` 与 intake key 组成来源，因此重复受理无法产生第二个经济事实。

## 命令

三条入口都只在 `TS_ENVIRONMENT=TEST` 且连接 `ai_investment_test` 的显式环境内工作。

```powershell
uv run --locked system fill-delivery-submit --event-id <Execution fill_outbox UUID> --max-attempts 3 --elapsed-seconds 600 --lease-seconds 30 --backoff-seconds 0
uv run --locked system fill-delivery-status --delivery-id <delivery UUID>
uv run --locked system fill-delivery-resume --delivery-id <delivery UUID> --limit 1
```

`--event-id` 是 Execution 的 `execution.fill_outbox.id`（即该 Fill 的 completion 身份），不是 `fill_result` ID 或 Run ID。

- `fill-delivery-submit` 只持久受理：冻结 event、consumer、原 event/result、AccountingCommand、技术执行预算与 intake 身份及哈希。不推进工作流、不产生账务、不写 ACK。重复提交相同事件返回原 delivery；同一事件换预算返回冲突。
- `fill-delivery-status` 只读：核实冻结身份/哈希、当前 Execution 来源与 Portfolio 命令绑定，并在已 ACK 时重新核实经济 receipt 仍精确存在。
- `fill-delivery-resume` 有界推进：已有 accounting Workflow 时沿原 command、intake key 与预算恢复该 Run、补原 completion；未受理 Workflow 时先核经济 receipt，人工已入账则直接对账，否则受理原命令并推进一次。随后核实 receipt 才写 ACK。`--limit` 必须是显式正整数。

## 退出码与输出

| 退出码 | 含义 |
|---|---|
| 0 | delivery 状态为 `ACKED`（经济事实已提交并核实） |
| 2 | 状态为 `PENDING`（已受理，尚无经济确认） |
| 1 | 命令失败，仅输出失败类别与错误类型 |

输出为单行 JSON。`PENDING` 输出含 `delivery_id`、`state`、`binding`（冻结内容）与 `receipt: null`；`ACKED` 输出额外含已核实的经济 receipt。失败输出包含 `failure_category`、`error_type`、`trace_id` 与已知的 `delivery_id`，不含驱动异常原文、SQL、数据库 URL 或凭据。

## 人工先入账时的对账

若运维先用另一 `command_id` 人工完成 `BOOK_FILL`，delivery 仍可正常 ack：`advance` 会先核实全局 Fill receipt 对应的原经济命令（Run/path/政策/expected_version/Fill/费用/calendar/event/State 发布），只要其绑定字段与交付命令一致就接受，不要求 command_id 相同，也不重复 Posting。ACK 内容记录的是原经济命令的 `command_ref`，因此重建、状态与 resume 都能回到同一经济事件。

## 不会被确认的情况

以下情形不产生新的账务或 ACK；错误返回失败，已受理但被阻断的恢复也可保持 `PENDING`：

- 未知的 `--event-id`，或该 outbox 事件对应的结果不是 `FILLED`（例如零成交拒绝结果）。
- Fill 与 Run 不匹配、Run 未以 TEST SHADOW 登记，或 State/政策/路径与冻结命令不一致。
- expected State 不是 Fill 的因果版本，或历史 State 已损坏、与 Ledger 重建不一致。
- 交付记录的内容哈希、consumer、intake key 或 command_id 与确定性身份不一致。

授权后来过期或撤销不会抹除合法的历史 Fill 与 receipt，历史状态仍可读取和对账。已经合法发布的 Fill 仍可首次入账或补 ACK；这不赋予新的交易执行资格。未入账 State 冲突持续阻断，恢复不会刷新原 expected_version。

## 已验证与未验证

真实 PostgreSQL 18 TEST cluster、独立进程硬退出与恢复、重复受理、人工先入账、双进程竞争、拒绝来源、历史对账与 Ledger 重建、HUMAN/AUTO/SHADOW 隔离均由 [T17-C 测试报告](../implementation/evidence/t17c-test-report.md) 记录。未验证：真实交易所、真实数据源、真实账户、生产部署、Linux CI（由主执行复核）、以及任何投资判断价值。
