# T21｜交易日调度与启动补跑契约

2026-11-26（Australia/Perth）。设计候选，适用 `SYNTHETIC_TEST / TEST / SHADOW`。本次开工范围为契约设计与单文件本地提交。实现、独立审查、运行和验收各自取证。

## 1. 基线与首包范围

起始 worktree 为 `D:/TradingSystem_Development/t21-scheduler-prep-20261126`，分支 `codex/t21-scheduler-prep-20261126`，起始 HEAD `34b6d947d2bb964931e8249b1cb5a327b4ccc209`，干净。本地 `origin/main` 快照与实际 merge-base 都是 `3a7c7645752e4dff053e2c8b25786875fcf7999f`，该提交包含 #45 合并 `6130933`。T20 正式依赖因 #45 已合并及主线 CI 成功而解除，CI 成功沿用协调方开工回执。本轮只读核实本地 Git 对象，远端实时状态未核。该主线含 T20 与 T22 的统一迁移头 `0025_learning_review`，T22 是迁移先行事实，T21 的业务直接依赖仍为 T02、T05、T20。

IP-6D §4.30 规定 Monitoring 负责 Observation → Condition → Trigger，OS Scheduler 只负责唤醒 Main。IP-6E T21 规定交易日驱动、开机补跑和四种策略。首包解决一个具体问题：电脑关机或工作器中断后，操作者可查每个应处理日期、所用证据以及原业务是否完成，并能在证明资格时接回同一 T20 因果链。Scheduler 是 Main 在入口处的调度模块，只生成周期、持久记录处置并调用既有 T20 入口。合成正链使用已正式发布且明确绑定本周期的 Trigger 及显式 NO_ACTION 声明，由 Main 完成重评。T20 既有 Observation 入口负责生产 Trigger。运行时按交易日搜集行情、自动生成 Observation、通过任意旧状态进行历史 Replay、生成投资声明或设置 OS 任务属于另行评估范围。T23 负责正式唤醒、运行健康和生产 Shadow 切换。

依据：[AGENTS](../../AGENTS.md)、[不变量](../../invariants.md)、[开工门](code-start-gate-v1.md)、[IP-6D §4.30](sources/ip-6d-final-spec-user-20261021.md#430-monitoring-and-scheduler)、[IP-6E T21](sources/ip-6e-ticket-breakdown-user-20261022.md)、[批准依赖图](ticket-dependency-graph-v1.md#t21--schedulertrading-calendar-与-catch-up)、[T20 契约](T20-monitoring-reevaluation.md)、[T21 准备及研究案例](T21-scheduler-preparation.md)。

## 2. 定义、日历和时间

`ScheduleDefinition@1` 是本地显式 TEST 定义。首次启用先通过既有配置、数据库身份与 Producer 读取接口验证，再持久化规范化定义和注册时间。最小字段如下。

| 字段 | 约束 |
| --- | --- |
| 稳定 `schedule_id`、正整数 `version`、规范化内容摘要 | 同 ID 和版本内容相同可重读，异内容拒绝。ID 对应一个固定 TEST/SHADOW 组合、标的、场所及日周期系列。 |
| 精确 `calendar_ref`、场所、时区、首末逻辑日期 | 有限闭区间，最多 3,700 个本地自然日，注册时已正式读回原版本。新版本只能分配未来且与已登记日期不重叠的区间。登记时间必须早于首个逻辑时点，已错过的日期禁止倒签启用。旧版本可独立读取和续接。 |
| `local_due_time`、`on_time_seconds`、`catch_up_seconds`、`CatchUpPolicy` | 只接受固定场所本地业务时点。正常窗口和补跑截止均为正有界时长，`on_time_seconds < catch_up_seconds`，正常窗口不得跨到下一周期时点。半开窗口，等于截止即从相应窗口退出。 |
| 注册的精确 Monitoring Rule ref、已有 TEST 组合身份 | 检查 Producer、组合、标的、模式、场所和精确引用。规则或计划版本变化由后续未来日期生效；不得用新定义处理旧日期。 |

日历读取使用 `MarketCapability.read_calendar(transaction, exact_ref)`，它核验 Owner 发布及 CAS 原件并返回 `system_available_at`。按日历 `timezone` 解释日期及本地时点，首包只接受 T05 实际支持的 `Asia/Shanghai` 与合成场所。当前 T05 `Session` 只有 `day` 和 `OPEN/CLOSED`，`TradingCalendar.session` 对覆盖外日期拒绝。逐日判定，显式 `CLOSED` 可终结，无覆盖保留 `BLOCKED_CALENDAR`，周末和节假日也以原件为准。选定日期必须有精确日历版本在当时可得的证明：注册事务已正式读回已发布版本，且返回的 `system_available_at` 与实际登记时间均早于或等于逻辑时点。未知日期保留原引用及阻塞，后续日历修订只适用显式未来版本。固定唤醒点仅表示任务何时可检查，无法证明实际收盘、半日、临时停市或提前收盘。依赖这类市场时段的计划在定义入口拒绝。T20 合成规则的 `session_close` 仍由 Monitoring 核对自身证据。

一个周期的身份是 `(schedule_id, version, exchange_local_date)`，可用带版本域的规范化摘要编码。数据库还保证同一 `schedule_id` 的日期只归一个版本。原定义、日历 ref、逻辑时点和时间边界随周期可查。实际唤醒时间、机器时区、重试序号、执行配额、后来取得的行情以及日历内容更新均不参与周期身份。

| 时间字段 | 语义 |
| --- | --- |
| `due_at` | 逻辑日期 + 定义的本地时点，转换到 UTC。早于此刻不产生可执行意向。 |
| `tick_at`、Owner 实际时间 | `tick_at` 从 PostgreSQL `clock_timestamp()` 在取计划锁后采样，实际派发若有平台证据另记。观察、Trigger 发布、Main 和 child 准入、业务发布保留各 Owner 的实际时间。恢复和每次新的资格检查读取实际数据库时钟。 |
| `due_at` 上限与 Observation cutoff | 对本周期使用原 Observation 的 PIT cutoff，要求 cutoff ≤ 原 observed_at ≤ 原 Trigger published_at ≤ due_at。保留精确引用中的实际可得和发布时间。此限制证明一次已存在的合成触发适用于逻辑周期。随后的 Decision 是实际时点开展的重评，适用自己的 Policy、Thesis、证据及 expiry。 |

只接受带时区的时间，身份和比较用 UTC 瞬间。计划锁内记录最后接受的数据库采样时间。发现逆跳先拒绝该计划的新处置、意向及派发，待实际时间追平后由下一次 tick 再对账。系统时区和数据库会话时区变化应得到同一结果。单一数据库时钟无法自证向前漂移，首包依赖授权 TEST 时钟，正向跳变仍受固定窗口与 T20 资格限制。可控时钟只用于纯测试；持久集成用实际数据库时钟及相对日期夹具。

代码依据：[T05 值与日历](../../src/trading_system/de/market_contracts.py)、[T05 权威读口](../../src/trading_system/de/market/infrastructure.py#L447)、[T20 Observation 验证](../../src/trading_system/monitoring/application.py)、[T02 时钟及准入](../../src/trading_system/workflow/infrastructure.py#L65)。

## 3. 一次 tick 的输入、结果与四种策略

`system scheduler-tick` 执行一次有界扫描、准入或续接后退出。输入为指定计划版本、既有 Producer registry、按逻辑日期提供的显式合成工作项、正数周期处理额度，以及既有 `ExecutionPolicy` 和 T20 step limit。计划身份及内容摘要须和已登记定义一致。每个工作项包含精确 `trigger_ref` 和完整既有 Decision 输入（技术 ID 由 T20 规则派生）。首包由合成夹具或显式本地输入给出工作项，Scheduler 不按最近行情、当前 State 或新的声明拼接缺失部分。首次意向冻结规范化命令及完整技术预算，恢复只用持久内容。显式提交与已冻内容冲突时返回冲突，原记录可查。普通 tick 指定一个已注册版本。启动模式使用同一入口，按指定 schedule_id 枚举已登记版本，按首日顺序处理到期范围与旧版本的未结记录。未处理版本或日期范围在结果中明示，禁止用上次进程退出时间或 OS 最后成功时间推断覆盖。一个版本尚有未结工作时可继续按原版本调用。

新动作前按精确因果对账。保持三个可查询面：当次唤醒／派发状态（未提供外部证据时为 UNKNOWN）、各周期持久事由和 Main/Decision 的真实业务结果。到期分类为 `due_at <= tick_at < due_at + on_time_seconds` 的正常周期，以及超过该窗口的遗漏周期。正常周期在有合格工作项时允许新准入；遗漏周期按下表。首次冻结即确定最迟新准入时点：SKIP 与 RECONCILE 的正常意向用正常窗口截止，RUN_LATEST 与 RUN_ALL 用补跑截止。截止后仅可识别已提交的匹配父 run 并沿既有资格续接。已冻时限及 T02 run 保留原值。超过补跑截止而且经权威对账确定没有在途意向或业务提交的周期可显示 `EXPIRED`。缺覆盖及提交不明始终保持具体阻塞。返回以计划 ref、周期 key、due_at、tick_at、处置原因、已核实的因果引用和后续未处理范围为主体的 JSON，可通过重新运行同一入口复读持久结果。对证据的查询失败区分内容冲突、明确资格失败和暂时无法证明。只有权威接口提供可验证的失败事实才可落为确定拒绝，禁止根据通用异常字符串判定。

| 策略 | 遗漏周期的持久结果与继续规则 |
| --- | --- |
| `SKIP` | 已确认为 OPEN 且对账确认无既有意向或业务的遗漏周期记 `SKIPPED_POLICY`，不会由调度创建新 Main run。无工作项时处置只说明本计划范围内无既有意向。已确认或疑似进行中的周期先按原记录对账，不能以跳过覆盖。 |
| `RUN_LATEST` | 在本次数据库时间固定的遗漏范围内，按日期从新到旧选唯一最新合格周期。资格包括 OPEN、时间窗口、已证明的 exact Trigger 及可接受的 T20 当前前置条件。更新的日期若未能证明是否合格，保留阻塞并暂不选旧日期。选择与旧 OPEN 周期的 `SKIPPED_SUPERSEDED` 处置同一计划事务提交。已知 CLOSED、EXPIRED 等保留原因；日历缺口、在途及已有业务继续保留其独立状态，不被 supersede。选择后 T20 可能因竞争或实际过期拒绝，原选择仍可查，同一固定批次不改选。同批已处置日期永远不因下一次小额度 tick 重选。 |
| `RUN_ALL` | 按逻辑日期从早到晚，逐个按原资格执行。确认 CLOSED、EXPIRED、已发布或权威拒绝且确认无上游未知提交后可越过该日期。首个待确认、提交未知或尚未完成的业务周期停住本计划新的派发，重启先从该点复读。超过每次 tick 额度，未处理日期保留到下次，不算跳过。 |
| `RECONCILE` | 对账已知意向、Main intake、已有尝试及正式发布。已发布回读原 ref；匹配的已受理父 run 可走原 T20 续接，包括其已确定的 child 路由。只有调度意向且确认父 run 尚未提交时报告无已准入业务，不创建新的遗漏周期父 run。无意向且无可核业务的遗漏周期记 `RECONCILED_NO_ADMISSION` 或具体未知。无工作项而无法定位业务因果时仅能证明本计划尚无本地意向。 |

先对账受影响的已有周期，再决定新工作。所有策略检查本计划有限日期全集；`RUN_LATEST` 的选择不得拿逐批 dispatch 额度截断搜索范围。T21 首包允许在一个有限计划锁事务中计算最多 3,700 天的日历分类，Owner 资格检查只针对需要定位的候选，超出调用处理额度时继续保存已证实的不可逆排除事实和原批次边界，未确认者在下一次复查。候选选择提交前重检可能变化的资格，不以旧的预检通过作为授权。正常周期和遗漏周期分别显示原因；在 `RUN_ALL` 下，正常周期也不能越过尚未解决的更早日期。

## 4. 权威输入和中断协议

1. **先确认工作项，再持久化意向。** Scheduler 经 `TriggerReader.read_in` 取得正式 T20 Trigger 并校验精确规则、组合、日历 ref、两会话、当前会话等于周期日、Observation 时序及证据边界。现行 Trigger 返回 observation_id 及证据，但不返回观察命令和 observed_at；其正式读回已重建并校验观察和发布先后。若需将原 cutoff 与 observed_at 显示为周期审计输出，沿 Monitoring Owner 新增窄只读投影，复用同一次重建。行情截止、requested as-of、快照发布和组合 State 均保留原值；Portfolio 现有 State 投影的 as_of 来自原 Ledger event recorded_at，V0 来自已核验的 Genesis 发布事实。快照和 State 绝不从当前版本替换。按 `eligible` 做当前资格预检。缺工作项、上游晚到、日历不完整、权限和完整性不明分别记原因。缺 Trigger 的输入不能推断条件 FALSE 或 `NO_ACTION`。明显的晚发布时间、错误日历或错误组合在该次依赖写入之前拒绝。对于未知（例如访问失败）保持阻塞。较晚送达的工作项只有在证明正式 Trigger 已在逻辑时点前发布时才可能通过 PIT 条件。
2. **持久意向与 Main 发布之间允许断电。** 在短计划事务中用计划级事务锁、日期归属及唯一约束冻结一次意向，保存原 T20 命令、`ExecutionPolicy`、预期保留 intake、版本/摘要及实际时点。保证一个 Trigger 的精确 ref 至多被一个调度周期认领，其他计划冲突时拒绝。计划事务提交后才调用 T20。调度身份和 T20 intake 各有用途，Main 的 key 仍为 `monitoring:<Trigger object_id>:MAIN`，Decision 仍用其既有子因果键。手工 T20 与定时入口可碰到同一个因果，只有经 T02 验证完全匹配的已冻输入及技术预算才可认领原 run，否则显式冲突。无匹配不得先写一个业务成功或重新生成技术身份。
3. **已提交与无提交要有不同证据。** 在 T02 保留 intake 锁的同一语义下提供窄只读 lookup，返回 `ABSENT`、匹配 run 或冲突，比较完整 admission specification、定义、operation、环境、预算和预期因果。现行 `status(run_id)` 没有此能力。查询失败、尚不可确认或仍可能有相同 intake 的调用在途时保留待对账，尤其不可将一次无行查询当成永久失败。对于政策允许继续的已冻意向，可以用完全相同的命令和 intake 安全重试 `admit_operation`。T02 对同 key 先比较原已提交 specification，再进行任何新的资格检查。若已提交，读回原 run 即使当前日期已超窗口。若尚未提交，只允许在原持久绝对截止前且满足原守卫的同一意向。需新建父 run 时，在 intake 锁及 Owner freeze 的锁等待之后、写入 run 前，用实际数据库时间重验该意向的绝对准入窗口；此调度时限守卫只适用新准入，复用原 run 时绕过该新准入检查。实现可用 T02 新受理前的可选事务校验，随后仍调用注册的 `MonitoringMain.freeze`，保持原命令和 specification；失败回滚，禁止替换注册 Owner。调度侧在再次取计划锁后追加精确回执，重复回执不能改变语义。执行前进与恢复均经注册的 T20 组装及 T02 claim、发布、Outbox、completion 和 lease；调度锁不得跨 T20 事务，恢复只作用于目标 parent/child。当前 Runtime.tick 内调用无 run_id 的 recover，局部能力组装可能将其他 run 标为 HANDLER_UNAVAILABLE。T21 必须用 T02 已有 PostgresRuntime.recover(now, run_id=...)，并在调用链上提供定向版本的 tick/advance，保持其他入口现行行为并测试旁路 run 无变化。
4. **T20 才决定业务准入和完成。** Main parent 的新受理和发布重验 Trigger 当前资格与 Decision 有效期。监测 Decision child 的资格线性化点为持有现行 Portfolio fence 的同一事务提交 child run 与新 Decision 输入：检查已发布的同一 Main 原因，复核当前 State、实际数据库时钟和 Trigger 时效，调用普通 Decision Owner freeze。Scheduler 的预检不授予资格。T20 在原 Observation 用实际观察时间检查收盘年龄与规则有效期；现有 Trigger 的新准入检查原证据和当前 State、规则截止及 Decision 有效期。几天前的收盘未经原时点证明、已过期或 State 已换头时，按具体状态阻塞/拒绝，绝不调大 `max_age_seconds`、延长期限或倒拨时钟。child 已原子提交后，由 Decision 的自身期限和证据规则继续，原 Trigger 后来过期仍可历史核验。只有 `MonitoringRunner.status` 通过 T20 因果链读回已发布的匹配 Decision 时才能标记 `COMPLETED / NO_ACTION`；Main 父 run 成功、OUTBOX 存在、恢复被唤醒及 worker 成功退出各有独立意义。

实施时以 T02 自身处理并发和业务去重。对于两个 worker 同时采用同一冻结意向，两个提交均受相同 intake 锁与最新实际守卫约束；不建立调度执行租约。对由于管线发生并发而失去明确结果的拒绝，随后在精确 intake 上复读并保留歧义，直到取得权威结果。已开启日期的未知原因及确认过程保留追加历史。

代码依据：[T02 准入／恢复／状态](../../src/trading_system/workflow/infrastructure.py)、[AdmissionFreeze 与 Runtime](../../src/trading_system/workflow/application.py)、[T20 Observe／Trigger/eligible](../../src/trading_system/monitoring/infrastructure.py)、[Portfolio read/fence](../../src/trading_system/portfolio/infrastructure.py)、[MonitoringMain／MonitoredDecision](../../src/trading_system/workflow/monitoring/infrastructure.py)、[MonitoringRunner 和 CLI](../../src/trading_system/monitoring_cli.py)。

## 5. 布线、迁移与验收包

将 `scheduler-tick` 接入现有 `system` CLI 和 TEST 配置／数据库身份验证，在组装层复用 `MonitoringRunner`、注册的 Main/Decision capabilities、Market 及 Portfolio 公开读口。最小改动可把现有监测组装提取给两个 CLI 入口复用；T20 公共行为和保留 key 应覆盖回归。Scheduler 持久适配器只写 Main 所辖的计划定义和周期处置。对 Main 因果及 Owner 结果走公开接口，避免跨 Owner SQL。错误输出只包含安全的原因码和公开身份。

建议唯一新迁移 `0026_scheduler`，`down_revision = "0025_learning_review"`。需要两份持久记录：不可变的计划分段定义，以及按计划追加的采样／周期处置记录（含选择、冻结意向、匹配 run 和最终引用）。在已有 `workflow` schema 内实现，受计划锁保护的日期不重叠、可唯一索引的首次意向及 Trigger 认领、稳定事件排序及索引要随迁移交付。定域的时间采样与处置可存同一事件表，避免为游标另开设施。复用 Main/Decision 的 run、request、attempt、publication 和 Outbox。新增结构是为保存没有 Main run 的跳过、等待和提交未知，以及在重启时恢复原命令和预算；进程内游标与 T02 现有 run 单独使用均无法覆盖这些状态。同步 bootstrap 精确 head、受影响的健康检查及旧表保全测试，检查 Learning 入口对 schema head 的既有要求。旧 0024/0025 上既有表和历史保持，通过 0025 → 0026 精确迁移与重复升级验证。T18-A 支持的备份恢复修订仍以其固定契约为准。

| 后续实施包 | 可观察验收 |
| --- | --- |
| A　纯合同和日历／策略 | OPEN/CLOSED、节假日、缺覆盖、前一日到次日、系统时区或 offset 改变、边界等号、未到期、时钟倒退、重叠或倒签定义、错版本。用同一遗漏批次证明四种策略差异，RUN_LATEST 测新版块未知与小额度，RUN_ALL 测有界推进及暂停，RECONCILE 测已有与无原父 run。 |
| B　持久意向和 CLI | 单一迁移与新表唯一性、历史行保全、空计划结果、并发同计划和跨计划同 Trigger、手工与调度竞争、不同内容／预算冲突。进程在意向提交前后、Main 提交且回执丢失、父发布后、child 提交后分别中止，重开进程后查同一原因、原 run/attempt/发布以及状态。父受理后 child 前推进 State 或等待过期应拒绝新 child。child 已提交后走原 Decision 恢复。用真实锁等待跨越截止验证实际而非调用方时间。 |
| C　正式合成端到端 | 通过 Market/Portfolio/Monitoring Owner 先发布 T20 合成 FALSE→TRUE Trigger，设在该交易日的更晚固定时点，显式送入既有 NO_ACTION。正常 tick 与在 Trigger 有效期内的迟到 tick 均可形成精确业务/发布回执。RUN_ALL 的多日排序与继续规则先在纯策略测试覆盖，真实 PostgreSQL 至少证明同一到期周期续接和过期旧周期不创建 run。多个可补跑日期的真实阳性需要跨日建立预登记计划、按日及时发布各 Trigger，且满足同一组合的现行 State 与时效。不得为快速构造夹具倒填发布时间或改 T20 时钟。若未取得多日阳性证据，保留该验收限制。负例包括晚发布或迟到修订、错误 PIT/State/ref、历史年龄或当前 expiry 不满足、晚提交与跨时区重读；拒绝前检查 Main/Decision 新业务、Plan/Approval/Authorization/Execution/Fill 与账本经济事实的净新增为零。 |
| D　研究故障对照 | 固定研究对象 `3a9b583a1003ef7c627205957d8b2e6ccc0ac200` 的 `plan_requests`／`test_update.py` 用于覆盖漏日、已有意向及边界。按 `01f15b88b20bce38e1ab206d64f2a9ae5cc751bf` 构造 15:30 计划、19:09 实际派发、工作器限额失败、20:59 恢复的合成对照。第一次失败在本机计划之前，实际请求和本批意向均为零，延后原因 UNKNOWN。后续计划尚无额度回执，旧截面报告不构成本周期发布证据。用测试注入故障，不接研究任务、真实额度检查或模型调用。 |

正式持久验收需在已授权 TEST PostgreSQL 中以正常 CLI 和跨进程故障点实跑。纯逻辑测试、收集测试和设计审查各自留证。资源授权见后续实施回执，本次没有运行产品测试、启动 PostgreSQL 或执行迁移。依据：[统一迁移](../../migrations/versions/0025_learning_review.py)、[BOOTSTRAP_REVISION](../../src/trading_system/platform/database.py)、[现有 T20 集成测试](../../tests/test_monitoring_integration.py)。

## 6. 需要决定的范围

1. **采用首包“调度已发布的明确 Trigger”。** 当前切片能证明调度、补跑和 Main 受理；如果验收期待定时首次采集并生成 Observation，需另定当期证据如何由 Owner 决议、操作员声明来源及可延后的时效。这里采用保守 PIT 上限和在原有效期内续接。需要精确交易时段、旧日历缺口的回补裁决或超期历史 Replay 时，须先给出相应 Owner 证据与契约；日粒度及现行 T20 时效下保持相依路径阻塞。
2. **授予产品写入和 TEST 运行资源。** 包 A 可作为下一实施授权的首个写入和纯测试包；包 B/C/D 以当前 TEST 数据库、受支持的现有 CI 或明确获准测试设施为前提。后续固定候选独立审查应检查新增 Main 新受理事务校验是否保护过期边界、使用原 intake 的对账是否会错认其他 run、单一迁移是否保持旧版本。T23 的 OS 安装、唤醒及 PROD Shadow 验收保持独立。
