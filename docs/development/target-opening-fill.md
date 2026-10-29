# T14 SYNTHETIC 目标开盘授权与 Shadow Fill

本版本仅TEST数据库、SHADOW组合、SYNTHETIC来源。用户采用的合成时刻为Asia/Shanghai 09:30开盘，09:35排他截止；不是实际市场规则、价格或真实账户权限。

## 新旧版本

旧 `approval.authorization@1` 仍签发最多五分钟的授权；旧记录、哈希和拒绝工作流保留原样，不延长、不隐式升级。新 `approval.target-opening-authorization@2` 只由显式 `approval.synthetic-target-opening@2` TEST ApprovalPolicy启用，HUMAN/AUTO仍为既有独立路径。

新Policy参数继承旧TEST权限声明/本机principal/exact AUTO白名单，另外必填：

```json
{
  "authorization_model": "approval.target-opening-authorization@2",
  "calendar_ref": {"object_id": "<已发布的精确SYNTHETIC日历>", "version": "1"},
  "timezone": "Asia/Shanghai",
  "opening_time": "09:30:00",
  "exclusive_cutoff_time": "09:35:00"
}
```

使用 `system approval-target-policy --command-file <JSON>` 注册、approve_test、activate_test（生命周期JSON与原approval-policy相同，激活需expected_generation）。原 `approval-human/approval-auto` 请求显式引用这个新PolicySnapshot才签发@2；原policy入口/参数不能隐式注册跨日授权。

日历由D&E Owner核验原件和发布回执，签发时须已系统可得。目标为实际签发日之后第一个显式OPEN日，不推断工作日、不选事后最佳。授权只绑定该日历、目标日/09:30时刻、09:35绝对UTC截止与Plan已知的历史市场基底引用；不预绑未来开盘价格。

Candidate在正式Decision生成前显式声明覆盖目标开盘和发布窗口的期限，再经PC&R发布新Plan/Action；已有接口支持显式期限，无固定五分钟Candidate限制。禁止修改/续期历史已过期对象。签发时Plan期限必须至少覆盖09:35截止；消费时再次核当前Plan/Action/State与授权期限。

## 开盘价格证据

`de.opening-observation@1` 是独立开盘观测，不能用事后DailyBar.open替代。全部字段必填，含exact instrument/rule/calendar引用、SYNTHETIC身份、09:30 market_at、价格/单位/状态和Provenance。TRADED须正的精确十进制价格；NO_DATA/SUSPENDED须null价格和原因。

原始字节、使用依据、可得时间依据均须存在CAS；时间满足market_at≤published_at≤available_at≤first_observed_at，D&E实际发布时刻不早于这些时刻。未知、日精度、未来记录、wrong tick/引用/休市均不能成为合法开盘证据。D&E保存实际system_available_at和T02发布/outbox关系，重读核原始CAS及Owner成员。一个instrument/calendar/开盘事件只接受一个权威观测，不能反复提交不同价格供事后挑选；修订/复杂多源择价不在本版本范围。

入口 `system execution-opening-submit --command-file <完整观测JSON> --key <key> --max-attempts <n> --elapsed-seconds <s> --lease-seconds <s> --backoff-seconds <s> --limit <n>`。所有预算显式提供；来源JSON中的CAS依据须事先通过本地证据流程保存，不接受不存在的键。

## Fill与恢复

请求契约 `execution.target-opening-fill@1`：execution_id(UUID)、decision_ref、authorization_ref、expected（exact Plan/Action/State/Approval Policy/Mode）、execution_policy_ref、opening_ref，加contract_version和SYNTHETIC_TEST_ONLY声明。没有caller价格、签发/发布时刻或期限覆盖字段。

`system execution-fill --command-file <精确请求JSON> --key <key> --max-attempts <n> --elapsed-seconds <s> --lease-seconds <s> --backoff-seconds <s> --limit <n>`；`execution-fill-status --run-id <id>` 只读，`execution-fill-resume --run-id <id> --limit <n>` 通过T02对账/恢复。成功Fill退出0、已保存拒绝退出3、未完成2、输入/执行错误1。

Execution读取实际PriceObservation后，在同一发布事务取得Policy/Plan及权限锁、Action消费锁，重验当前授权、撤销、精确基底、Source实际可得时间、年龄与价格偏离。当前时间≥09:35拒绝，即使market_at是09:30也不回填。所有写入之后再次取时检查，写入等待跨到截止会整体回滚，重试只能拒绝。费用/税费沿用显式场景Policy与精确比例计算，ZERO_V1固定；不重写Action股数或目标。

FillFact保存exact授权/Plan/Action/State、PriceObservation、calendar/instrument/rule、模型版本、实际发布时刻、价格/单位、费用税费事实和Policy引用。`execution.fills`同时是权限消费事实，以Authorization唯一约束及不含HUMAN/AUTO路径的Mode+Plan/Action/State逻辑身份防重复成交；重复技术key返回同一run，不同请求重复同一Action只产生一次Fill。

Fill结果/消费/Outbox原子提交。相同completion的已发布结果经原输入与回执核验后可恢复，即使随后到期或撤销；历史恢复不调用旧权限创建新Fill。未发布请求必须重新检查当前资格。读取历史Fill不表示今天仍有授权。

迁移0018新增D&E两表和Execution四表，表数91→97，所有事实只追加。Portfolio账本/状态完全不写；T15重评、T16入账、真实源/账户/收费均不在本轮。工程测试使用显式合成观测时钟，不实际等待跨交易日；实际Owner签发时间不回填。真实日历开盘、实际来源许可、Strict PIT、身份/AUTO、跨全链DB时区恢复及投资价值仍未证明。
