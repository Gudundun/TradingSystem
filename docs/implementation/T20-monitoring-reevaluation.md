# T20｜监测信号与 Main 重评接口 v1

状态：候选契约，待独立 Standards 与 Spec 审核。范围为 SYNTHETIC／TEST。来源为 IP-6E T20、IP-6D §4.23、§4.30、冻结 Owner 图及本轮集中授权。正式依赖为 T05、T15、T16。

## 唯一职责

Monitoring 通过统一的 `MonitoringSpec<MarketBehavior>` 接收业务规则，读取 Data & Evidence 的已发布市场快照和 Portfolio 的精确 State 引用，拥有规则执行状态、Observation、Condition 和 MonitoringTrigger。Main 验证触发及其原因并负责正式 Workflow 准入、重评和后续路由。Decision、PC&R 照常核验各自输入；Monitoring 无调用这些模块或 Execution 的入口。原 T15 的执行拒绝和原 Authorization 入口按原规则保持。

## 监测事实与三值规则

首个规则为两个相邻有效交易会话的收盘价向下穿过同一有效阈值。版本化规则绑定 TEST 合成标的、运行模式、精确组合身份（组合与影子通道）、阈值 Decimal、允许的证据年龄以及生效时间。阈值语义由本切片 Portfolio 监测的业务 Producer 提供，具体是 TEST 合成组合 Owner 绑定的显式操作员声明。Main 装配时只接受版本化合成配置中注册的该 Producer 声明，核对配置的精确组合与模式；Monitoring 不接受任意调用者提供新阈值。`MonitoringSpec<MarketBehavior>` 的精确引用包含 Producer、稳定规则标识、版本与规范化内容摘要；同一 Producer／规则标识／版本不得指向不同内容。Observation、Condition 与 Trigger 均引用该对象。禁止根据行情补填阈值、时间及组合身份。

Observation 绑定精确 Market Snapshot refs（上一会话、当前会话）、Portfolio State ref、规则 ref、检查时间和证据截止。行情由 Market Owner 正式读口复核来源、标的、日历、会话和可得时间。本规则只接受 `SYSTEM_AVAILABLE`、人民币 CNY 未复权收盘价，且两份快照引用同一精确标的、交易规则和日历版本；阈值使用同一价格口径和币种。每份快照的证据 cutoff ≤ 请求 as-of ≤ 本次 Observation cutoff ≤ 实际观察时间，独立发布时刻也须 ≤ 本次 Observation cutoff。两次行情使用已闭市会话，当前证据年龄为实际观察时间减当前会话结束时间，按带时区的会话边界取值；上一会话只按相邻和证据可用性核验。迟到导入或修订不回写原观察时点。版本均精确，时间点必须带时区。当前 State 由 Portfolio 正常读口绑定运行模式、组合和标的范围；记录有效持仓依实际账本，缺事实时保持 UNKNOWN。

Condition 对每个会话分别求值。合法收盘价严格低于阈值为 TRUE，大于等于为 FALSE。缺行情、停牌、证据不可得、过期、缺适用 State 或缺相邻会话为 UNKNOWN，各记明确原因。错标的、错 State 身份、错误通道、非法数据引用或矛盾时间为拒绝。TRUE 只有在相邻上个会话可证 FALSE 时形成触发；连续 TRUE、由 UNKNOWN 进入 TRUE、重复读和乱序且无法确认原相邻证据均无新触发。Monitoring 语义去重与 Main 固定 intake 执行幂等分属两个 Owner。超过规则有效期或适用 State 已变，未经准入的 Trigger 失效。已发布历史回执仍可只读核验。

## 触发、准入与持久恢复

- 定义 Monitoring 所有的 `monitoring.trigger@1`，绑定规则 ref、可空的 `route_hint`、转换 `FALSE_TO_TRUE`、前后交易会话、两份证据 ref、State ref、精确标的与运行范围、证据时点及有效截止。去重键绑定规则内容身份、组合/影子通道、标的、两个会话及转换。重取证据、改调用时间或重试 budget 不产生新触发；相同去重键而冻结证据内容不同按冲突拒绝。
- Trigger 是持久的 Monitoring 发布结果，由 PostgreSQL 在唯一身份约束下原子存储。Main 只接受精确 Trigger 引用或其派生的固定 intake key。校验包含读回权威 Trigger、以原观察时点重建规则及证据、当前时点重检过期/适用性、确认目标 Decision 的标的和精确冻结输入、核对新 Decision 身份与适用性。Decision/PC&R 的新输入随准入冻结，并走既有 Owner 常规检查。存在待发冲突时拒绝，已发布因果链用历史规则可重读。
- 使用 `main.monitoring-reevaluation@1` 表达独立原因的 Main 准入。可以共享 T15 的持久工作流运行时、Main 发布／路由与处理器，但经闭集区分两类原因。Monitoring 引用没有 Execution 或 Authorization 字段。冻结记录必须绑定领域原因、Main run/request/attempt/completion 和下游 Decision 运行；已完成发布重试返回同一回执。Main 决定下游，Trigger 只携带证据和建议信息。
- 复用 T02 claim、completion、Outbox 与持久路由。准入失败不得留下重评或业务副作用。Trigger 已提交、Main 尚未准入时可按原引用续接；Main 后续 dispatch 在响应丢失或重启后安全恢复。Main 在父准入与父发布时重核当前资格。下游资格的线性化点为 **Decision run 与其冻结输入一起提交**。使用一个在 T02 中显式注册的受监测 Decision 准入适配器：在同一数据库事务内，在 T02 intake lock 后绑定已发布 Main 请求、取 Portfolio 现行 State fence、核精确 State 和实际数据库时钟下的 Trigger 时效、执行普通 Decision Owner 的 freeze 并创建下游 run。资格检查失败整笔回滚。提交成功后，监测资格成为该次只读 NO_ACTION 的历史调度事实；随后的行情变化或旧 Trigger 到期阻止新的准入，已准入 run 仍按普通 Decision 的自身期限、Policy 与证据守卫恢复。禁止通过裸 Decision 入口复用该监测 intake key 或用其他 Main 因果认领已发布 Decision。状态读取保留已发生的历史结果。
- 首个可验收正链使用合成 BYD 阈值变化和正式 `NO_ACTION` Decision 完成重评，不产生 Plan 或 Authorization。若同一版本支持 `PROPOSAL`，仍通过现行 PC&R 发布独立新 Plan；其审批和执行由后续已有 Owner 执行，超出本切片。当前切片必须在入口拒绝任何未验证结果分支。

## 验收与范围

| 检查 | 可观察结果 |
|---|---|
| 正常路径 | 正式 Market/PIT 和 Portfolio 读口 → FALSE／TRUE → exact Trigger → Main → 持久重评 → 精确因果 NO_ACTION |
| 重复、并发与重启 | 一次转换只有一个 Trigger 和 Main run；在 child run 创建前中断且 State 变化或 Trigger 过期须拒绝，child run 已提交但结果未发布时中断则按冻结资格和现有 Decision 守卫恢复。另验证响应丢失及竞争 State 更新，重复经济事实为零 |
| UNKNOWN／到期／错绑 | 缺、停牌、时钟或证据截止不满足时无 Trigger；复权与未复权混用、不同 PIT 模式、后补发布、过期、错标的/通道/状态、内容冲突在第一相依写入前拒绝，已有历史可审计 |
| 原入口与隔离 | T15 原执行拒绝入口、原填写要求和行为回归；Monitoring 只经 Main；TEST/SYNTHETIC 边界，真实行情、实盘及 PROD 入口超出本轮 |

实现阶段核对当前数据库版本、现有 TEST/CI 资源与迁移兼容，使用明确授权资源。正链、并发及重启须有实际持久化运行证据，测试替身仅用于局部逻辑。正式限界以实际审核及固定候选证据报告。
