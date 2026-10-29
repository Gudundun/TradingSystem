# T14 限定阶段：显式计算与拒绝恢复

此页保留PR35合并的限定阶段契约与入口；后续显式opt-in正向版本见[目标开盘Fill](target-opening-fill.md)。旧@1五分钟授权与拒绝路径保持原行为，不因新版本自动升级。

当前版本只允许 TEST/SYNTHETIC 拒绝评估；正向 Fill、权限生命周期变更、T15 重评执行和 T16 入账均未实施。整体 T14 为 PARTIAL/BLOCKED。

模型：候选价格 `execution.next-trading-day-open@1`，费用试算 `execution.proportional-cost@1`，政策方法 `execution.synthetic-rejection@1`，工作流 `execution.assess-rejection@1`。费用试算不是费用事实，不形成成交。

## 显式 TEST 参数

每个场景注册独立参数版本，经现有 Governance `register → approve_test → activate_test` 形成精确 PolicySnapshot。下列数值仅为执行者给定的合成测试向量，非用户逐一认可的真实数值，无生产默认。所有字段必填；数值使用十进制字符串，拒绝浮点、bool、缺失、NaN、负值、非法单位和模型版本。

```json
{
  "provenance": "SYNTHETIC_TEST",
  "declaration": "EXPLICIT_TEST_VECTOR_NOT_PRODUCTION_POLICY",
  "scenario_version": "SYNTHETIC:T14:vector@1",
  "execution_model": "execution.next-trading-day-open@1",
  "cost_model": "execution.proportional-cost@1",
  "slippage_model": "ZERO_V1",
  "currency": "CNY",
  "price_unit": "CNY_PER_SHARE",
  "rate_unit": "FRACTION_OF_NOTIONAL",
  "age_unit": "SECOND",
  "movement_unit": "ABSOLUTE_FRACTION_OF_PLAN_PRICE",
  "fee_rate": "0",
  "tax_rate": "0",
  "max_data_age_seconds": "86400",
  "max_price_movement_fraction": "0.01"
}
```

费用公式：notional=原始open×原Plan股数；fee=notional×fee_rate；tax=notional×tax_rate。明确 `EXACT_DECIMAL_NO_ROUNDING@1`，不隐藏分币舍入或最低收费；滑点成本0。当前仅支持这个简单合成比例模型，不声明真实费率或税适用性。

数据年龄为评估时刻减日线自身 `market_at`，以秒计算；不是补造的开盘时间。未来市场事件、未来Snapshot发布/cutoff/成员system_available_at或超龄均 stale。价格偏离为 `abs(open−Plan原参考价)/Plan原参考价`，使用精确有理数比较；年龄和偏离等于显式限额时允许通过该项检查，但阶段总结果仍拒绝。缺少合法候选价直接拒绝。

## 入口与返回语义

公共计算入口：`execution.application.cost_quote`、`assess`；纯函数只做显式输入计算，不认证外部字典。正式拒绝记录必须由 `ExecutionStore` 读取 Approval/D&E/Governance Owner 后经 T02 受理发布。

CLI：

```powershell
system execution-policy --command-file <显式政策生命周期JSON>
system execution-assess --command-file <精确引用JSON> --key <本场景幂等key> --max-attempts 3 --elapsed-seconds 600 --lease-seconds 30 --backoff-seconds 0 --limit 1
system execution-status --run-id <已返回run_id>
system execution-resume --run-id <已返回run_id> --limit 1
```

技术重试预算也是每次调用显式给出，示例不是默认。政策命令与既有CLI一致：注册需 `action=register,version,parameters,reason`；approve_test需action/version/reason；activate_test、revoke_test另需expected_generation。操作者来自本机OS，不能传caller身份冒充。

评估JSON含 `contract_version=execution.assess-rejection@1`、`applicability=SYNTHETIC_TEST_ONLY`、execution_id(UUID)、decision_ref、authorization_ref、expected、execution_policy_ref、market_snapshot_ref。expected精确绑定Plan/Action/State/Approval Policy/Mode五项，结构与T13 `approval-check` 一致；不接受caller覆盖签发时间、到期时间、经济目标、股数或评估时间。当前时刻在发布锁与Owner当前检查之后从数据库读取。

退出码：3=拒绝已持久保存（包括status读取），2=工作流未完成，1=输入/执行错误，0仅用于政策管理成功。结果总是 `outcome=REJECTED, execution_success=false, fill_count=0, authorization_consumed=false, positive_fill=BLOCKED`。T02的SUCCEEDED只表示拒绝评估已原子保存，不能解释为执行成功。

## 恢复和边界

同一key同一输入返回原run；改内容冲突。Execution身份不得由另一个key重复受理。拒绝评估/Publication/Outbox原子提交；未提交的失败可用相同completion重试。恢复仅核验匹配的已发布拒绝记录，政策或授权后续撤销不改历史记录；历史核验不授予新成交权限。新发布重验Execution Policy与当前Authorization；Owner完整性或DB错误不包装成业务成功。

迁移0017在既有execution schema新增4表：inputs/assessments/publications/outbox；无Fill、Order、消费表，无Portfolio写入。所有4表append-only。只支持TEST数据库身份；DEV/PROD/REAL不适用。上游全链跨DB时区恢复、真实身份/AUTO/Strict PIT/业务价值仍UNKNOWN。
