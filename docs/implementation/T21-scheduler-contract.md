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

只接受带时区的时间，身份和比较用 UTC 瞬间。计划锁内记录最后接受的数据库采样时间。发现逆跳先拒绝该计划的新处置、意向及派发，待实际时间追平后由下一次 tick 再对账。系统时区和数据库会话时区变化应得到同一结果。单一数据库时钟无法自证向前漂移，首包依赖授权 TEST 时钟，正向跳变仍受固定窗口与 T20 资格限制。纯测试可用可控时钟。持久集成的时间权威为数据库；真实锁等待后的截止、回滚、租约及 PIT 时间证明须使用未偏移的数据库时钟。包 C 中旧期过期拒绝和已提交运行跨日续接，可采用已批准的组合证据：独立 TEST PostgreSQL 与 CLI 使用统一墙钟偏移的实际跨日事务，并以白天未偏移的 PostgreSQL 回归验证真实锁后时序。详见本契约的专项证据记录。

代码依据：[T05 值与日历](../../src/trading_system/de/market_contracts.py)、[T05 权威读口](../../src/trading_system/de/market/infrastructure.py#L447)、[T20 Observation 验证](../../src/trading_system/monitoring/application.py)、[T02 时钟及准入](../../src/trading_system/workflow/infrastructure.py#L65)。

## 3. 一次 tick 的输入、结果与四种策略

`system scheduler-tick` 执行一次有界扫描、准入或续接后退出。输入为指定计划版本、既有 Producer registry、按逻辑日期提供的显式合成工作项、正数周期处理额度，以及既有 `ExecutionPolicy` 和 T20 step limit。计划身份及内容摘要须和已登记定义一致。每个工作项包含精确 `trigger_ref` 和完整既有 Decision 输入（技术 ID 由 T20 规则派生）。首包由合成夹具或显式本地输入给出工作项，Scheduler 不按最近行情、当前 State 或新的声明拼接缺失部分。首次意向冻结经校验的原 T20 命令 JSON 值及完整技术预算，恢复只用持久内容。显式提交与已冻内容冲突时返回冲突，原记录可查。普通 tick 指定一个已注册版本。启动模式使用同一入口，按指定 schedule_id 枚举已登记版本，按首日顺序处理到期范围与旧版本的未结记录。未处理版本或日期范围在结果中明示，禁止用上次进程退出时间或 OS 最后成功时间推断覆盖。一个版本尚有未结工作时可继续按原版本调用。

新动作前按精确因果对账。保持三个可查询面：当次唤醒／派发状态（未提供外部证据时为 UNKNOWN）、各周期持久事由和 Main/Decision 的真实业务结果。到期分类为 `due_at <= tick_at < due_at + on_time_seconds` 的正常周期，以及超过该窗口的遗漏周期。正常周期在有合格工作项时允许新准入；遗漏周期按下表。首次冻结即确定最迟新准入时点：SKIP 与 RECONCILE 的正常意向用正常窗口截止，RUN_LATEST 与 RUN_ALL 用补跑截止。截止后仅可识别已提交的匹配父 run 并沿既有资格续接。已冻时限及 T02 run 保留原值。超过补跑截止而且经权威对账确定没有在途意向或业务提交的周期可显示 `EXPIRED`。缺覆盖及提交不明始终保持具体阻塞。返回以计划 ref、周期 key、due_at、tick_at、处置原因、已核实的因果引用和后续未处理范围为主体的 JSON，可通过重新运行同一入口复读持久结果。对证据的查询失败区分内容冲突、明确资格失败和暂时无法证明。只有权威接口提供可验证的失败事实才可落为确定拒绝，禁止根据通用异常字符串判定。

| 策略 | 遗漏周期的持久结果与继续规则 |
| --- | --- |
| `SKIP` | 已确认为 OPEN 且对账确认无既有意向或业务的遗漏周期记 `SKIPPED_POLICY`，不会由调度创建新 Main run。无工作项时处置只说明本计划范围内无既有意向。已确认或疑似进行中的周期先按原记录对账，不能以跳过覆盖。 |
| `RUN_LATEST` | 计划版本最多有一个未结遗漏批次。首个分段扫描前提交稳定批次标识、已进入遗漏窗口且未归属旧批的逻辑日期、采样时间及扫描前沿；日期归属唯一，关闭后仍保留。重启先续原批，新遗漏日期留给下一批。按最新至最早查资格。更新日期未确定时不得选更早日期。在同一计划事务写入唯一选择及其冻结意向，已选择后不重选。较早日期仅在取得下述肯定证据后才可记为 `SKIPPED_SUPERSEDED`。扫描可跨 tick，取得新证据后重取计划锁，核对原批次、原选择及该日期原状态，再为该日期追加处置。匹配的手工运行按原因果对账，未知日期继续留在原批。肯定证据须包括权威日历 OPEN、无本地意向、固定 intake 的锁内查询无已提交运行，以及不存在独立终态或阻塞。无法定位 intake、尚未扫描或提交未知均不能视为无业务；处置落盘时保留锁内查询时点、精确 Trigger／intake 和经过安全检查的完整原比较命令及预算，供重启复查，处置本身不构成调度意向。批次关闭只终止候选扫描；正常入口的有界只读对账可根据计划 ref 和周期键复查已关闭批次的原处置。遇到后来手工提交，追加原运行匹配或冲突回执，保留早先处置及查询时点，从该对账入口不会新准入。仅当所有归属日期均有已证明的最终扫描处置时关闭，已选择的日期可带原冻结意向独立续接。全批均已确定无候选时以 `NO_ELIGIBLE_PERIOD` 关闭；缺证据保持未结。后一批排除所有已归属旧批的日期。 |
| `RUN_ALL` | 同一计划跨正常与补跑窗口都从早到晚推进。后续日期即使处在正常窗口，也不能越过处于阻塞、待重试或提交未知的更早周期。只有明确 CLOSED、EXPIRED、已完成、权威拒绝，或下述已证实终态失败且无待确认提交时才可越过。首个需重试、子运行资格待判或提交未知的周期阻止后续新派发。超出额度的日期保留待处理。 |
| `RECONCILE` | 按精确工作项对账已有意向、父 run 和正式发布。有可验证工作项但无本地意向时，可以只读识别完全匹配的手工 T20 run。已发布回读原 ref；匹配的已受理父 run 可按原 T20 续接。只有意向且固定 intake 未见提交时，保存查询时刻与无已提交证据，后续仍可复读；本策略不会为遗漏周期新建父 run。连因果也无法定位时，只能报告本地无意向，业务结果为未知。 |

先核对已有周期，再决定新工作。计划事务可以计算有限日历区间并保存批次定义、已确认事实和扫描进度。获取 intake 锁的对账在计划写事务和持有任何 Owner 锁的事务之外完成；预检后的写入须重取计划锁并验证原意向版本与批次标识。Owner 预检不能充当业务准入。选择搜索覆盖完整固定批次，每次扫描额度只限制进度；可变化的结论在选择前重验。

## 4. 权威输入和中断协议

1. **验证历史与命令后先对账。** Scheduler 从 `TriggerReader.read_in` 核验精确规则、组合、日历、原 Observation 和当时可得性。在同一次 Owner 历史重建中，要求原 Observation 的精确日历引用等于计划版本冻结的 `calendar_ref`，且 Trigger 的当前会话本地交易日等于本调度周期的 `exchange_local_date`。在认领、冻结或发起准入前核对；必要时由 Monitoring 提供同一次重建上的只读投影。按现有命令契约校验，复用敏感内容拒绝检查。解析和规范化只用于校验，不以模型重新序列化的输出替换通过检查的原 T02 命令 JSON 值。保留原字符串及原字段值供意向、lookup 和同一 intake 的重试使用，按 T02 的完整 admission specification 精确比较，不用时间或数值语义等价改写记录。意向、其他事件和 CLI 输出均不保留被拒绝的原文、秘密或未过滤异常。对通过校验的工作项按其固定 intake 对账，在检查当前资格前识别已提交的完全匹配父 run。匹配后沿原历史因果读回；冲突保留，暂不可证明时记录 UNKNOWN。只有锁内查询为 ABSENT 且策略允许新的受理时才作当前 `eligible` 预检。缺工作项、晚到证据和错绑保留各自原因，不能推定条件 FALSE 或 NO_ACTION。
2. **持久意向与 Main 发布之间允许断电。** 在短计划事务中用计划级事务锁、日期归属及唯一约束冻结一次意向，保存原 T20 命令、`ExecutionPolicy`、预期保留 intake、版本/摘要及实际时点。保证一个 Trigger 的精确 ref 至多被一个调度周期认领，其他计划冲突时拒绝。计划事务提交后才调用 T20。调度身份和 T20 intake 各有用途，Main 的 key 仍为 `monitoring:<Trigger object_id>:MAIN`，Decision 仍用其既有子因果键。手工 T20 与定时入口可碰到同一个因果，只有经 T02 验证完全匹配的已冻输入及技术预算才可认领原 run，否则显式冲突。无匹配不得先写一个业务成功或重新生成技术身份。
3. **新准入在 Owner freeze 之后判断截止。** T02 提供窄只读的加锁 lookup，对固定 key 比较完整 admission specification、定义、operation、环境、预算和预期因果。锁内 ABSENT 只证明该查询时刻无已提交 run；手工入口随后仍可提交，后续须重新对账并保留原处置时间。新受理的唯一顺序是锁定 intake → 匹配既有 specification 就返回原 run → 仅新建分支执行已注册的 Owner freeze → 同一事务读取数据库实际时间并核验 `now < frozen_admission_deadline` → 插入 run/request。跨过截止则整笔回滚，包括 freeze 的 `monitoring_inputs`。截止后原 run 仍可按精确因果识别及续接；不得从原截止派生新预算。调度侧重取计划锁后追加回执，计划锁不跨 T20 事务，任何持有 Owner 锁的事务都不得获取 intake 锁。T21 使用定向 `recover(now, run_id=...)` 及对应的 parent/child tick，保留其他入口现行行为。
4. **T20 才决定业务准入和完成。** Main parent 的新受理和发布重验 Trigger 当前资格与 Decision 有效期。监测 Decision child 的资格线性化点为持有现行 Portfolio fence 的同一事务提交 child run 与新 Decision 输入：检查已发布的同一 Main 原因，复核当前 State、实际数据库时钟和 Trigger 时效，调用普通 Decision Owner freeze。Scheduler 的预检不授予资格。T20 在原 Observation 用实际观察时间检查收盘年龄与规则有效期；现有 Trigger 的新准入检查原证据和当前 State、规则截止及 Decision 有效期。几天前的收盘未经原时点证明、已过期或 State 已换头时，按具体状态阻塞/拒绝，绝不调大 `max_age_seconds`、延长期限或倒拨时钟。child 已原子提交后，由 Decision 的自身期限和证据规则继续，原 Trigger 后来过期仍可历史核验。只有 `MonitoringRunner.status` 通过 T20 因果链读回已发布的匹配 Decision 时才能标记 `COMPLETED / NO_ACTION`；Main 父 run 成功、OUTBOX 存在、恢复被唤醒及 worker 成功退出各有独立意义。

实施时以 T02 自身处理并发和业务去重。对于两个 worker 同时采用同一冻结意向，两个提交均受相同 intake 锁与最新实际守卫约束；不建立调度执行租约。对由于管线发生并发而失去明确结果的拒绝，随后在精确 intake 上复读并保留歧义，直到取得权威结果。已开启日期的未知原因及确认过程保留追加历史。

失败映射使用精确父／子 run 的权威状态。已证实 `TERMINAL_FAILURE` 且无待确认提交或相依发布缺口时，记录运行引用、失败阶段和原因，允许 RUN_ALL 推进；仍可重试、已发布父结果而 child 资格待判，或提交未知时，各自续接或保持阻塞。顶层 PENDING 不能掩盖已证实的子运行终态。只有精确读回 Decision 发布才可记 COMPLETED / NO_ACTION。

**已受理父运行的到期终结。** 仅对 T21 核实匹配的 T20 Main 父运行，在 T02 定向恢复中、通用当前资格 `validate` 之前走以下分支。原运行写锁从核对开始持有到同一事务提交；锁忙、未穿透未知状态或查验异常均不作终结。

1. 经注册的 T20 publication 入口按原 request 的 `completion_id` 核验精确发布。有发布即按原 T02 恢复完成并沿原 T20 处理 child；发布完整性无法证明时保留阻塞。
2. 已权威确认无发布时，由 T20 Main 的窄只读事实入口重建原冻结输入、原 Trigger 及规则。等待所需 Owner 锁后以同一事务的数据库实际时间判断原 Trigger 到期和尝试租约。有效租约等原尝试；已过期但仍为 `RUNNING` 等活动记录的尝试，由 T02 复用原提交查验、尝试对账和写锁隔离机制，在这一事务中撤销旧 worker 的发布资格。发现提交后仍按步骤 1 恢复；任何未知保留。
3. 只有权威历史完整、明确到期、无精确发布、无有效租约且无未知提交时，才由同一 T02 事务按现有失败机制写尝试处置（如适用）、请求终态、运行终态和持久到期事由。已证明过期的旧尝试留原身份和对账历史，终结分支不再将该请求转回 READY。Scheduler 只消费最终回执。未到期按既有路径处理；普通 `INPUT_INTEGRITY` 仍保持阻塞。T21 的 parent tick 和 child tick 均使用各自 `run_id` 的定向恢复，child 不套用这个父运行到期分支。

代码依据：[T02 准入／恢复／状态](../../src/trading_system/workflow/infrastructure.py)、[AdmissionFreeze 与 Runtime](../../src/trading_system/workflow/application.py)、[T20 Observe／Trigger/eligible](../../src/trading_system/monitoring/infrastructure.py)、[Portfolio read/fence](../../src/trading_system/portfolio/infrastructure.py)、[MonitoringMain／MonitoredDecision](../../src/trading_system/workflow/monitoring/infrastructure.py)、[MonitoringRunner 和 CLI](../../src/trading_system/monitoring_cli.py)。

## 5. 布线、迁移与验收包

将 `scheduler-tick` 接入现有 `system` CLI 和 TEST 配置／数据库身份验证，在组装层复用 `MonitoringRunner`、注册的 Main/Decision capabilities、Market 及 Portfolio 公开读口。最小改动可把现有监测组装提取给两个 CLI 入口复用；T20 公共行为和保留 key 应覆盖回归。Scheduler 持久适配器只写 Main 所辖的计划定义和周期处置。对 Main 因果及 Owner 结果走公开接口，避免跨 Owner SQL。错误输出只包含安全的原因码和公开身份。

建议唯一新迁移 `0026_scheduler`，`down_revision = "0025_learning_review"`。需要两份持久记录：不可变的计划分段定义，以及按计划追加的采样／周期处置记录（含选择、冻结意向、匹配 run 和最终引用）。在已有 `workflow` schema 内实现，受计划锁保护的日期不重叠、可唯一索引的首次意向及 Trigger 认领、稳定事件排序及索引要随迁移交付。定域的时间采样与处置可存同一事件表，避免为游标另开设施。复用 Main/Decision 的 run、request、attempt、publication 和 Outbox。新增结构是为保存没有 Main run 的跳过、等待和提交未知，以及在重启时恢复原命令和预算；进程内游标与 T02 现有 run 单独使用均无法覆盖这些状态。同步 bootstrap 精确 head、受影响的健康检查及旧表保全测试，检查 Learning 入口对 schema head 的既有要求。旧 0024/0025 上既有表和历史保持，通过 0025 → 0026 精确迁移与重复升级验证。T18-A 支持的备份恢复修订仍以其固定契约为准。

| 后续实施包 | 可观察验收 |
| --- | --- |
| A　纯合同和日历／策略 | OPEN/CLOSED、节假日、缺覆盖、前一日到次日、系统时区或 offset 改变、边界等号、未到期、时钟倒退、重叠或倒签定义、错版本。用同一遗漏批次证明四种策略差异，RUN_LATEST 测新版块未知与小额度，RUN_ALL 测有界推进及暂停，RECONCILE 测已有与无原父 run。 |
| B　持久意向和 CLI | 单一迁移与新表唯一性、历史行保全、空计划结果、并发同计划和跨计划同 Trigger、手工与调度竞争、不同内容／预算冲突。进程在意向提交前后、Main 提交且回执丢失、父发布后、child 提交后分别中止，重开进程后查同一原因、原 run/attempt/发布以及状态。父受理后 child 前推进 State 或等待过期应拒绝新 child。child 已提交后走原 Decision 恢复。用真实锁等待跨越截止验证实际而非调用方时间。 |
| C　正式合成端到端 | 通过 Market/Portfolio/Monitoring Owner 先发布 T20 合成 FALSE→TRUE Trigger，设在该交易日的更晚固定时点，显式送入既有 NO_ACTION。正常 tick 与在 Trigger 有效期内的迟到 tick 均可形成精确业务/发布回执。RUN_ALL 的多日排序与继续规则先在纯策略测试覆盖，真实 PostgreSQL 至少证明同一到期周期续接和过期旧周期不创建 run。多个可补跑日期的真实阳性需要跨日建立预登记计划、按日及时发布各 Trigger，且满足同一组合的现行 State 与时效。不得为快速构造夹具倒填发布时间或改动 T20 运行时授时。第 34 行已批准的隔离 TEST 组合证据仅对两条跨日业务路径适用；只偏移调度扫描的多日 SKIP 用例是补充回归。若未取得多日阳性证据，保留该验收限制。负例包括晚发布或迟到修订、错误 PIT/State/ref、历史年龄或当前 expiry 不满足、晚提交与跨时区重读；拒绝前检查 Main/Decision 新业务、Plan/Approval/Authorization/Execution/Fill 与账本经济事实的净新增为零。 |
| D　研究故障对照 | 固定研究对象 `3a9b583a1003ef7c627205957d8b2e6ccc0ac200` 的 `plan_requests`／`test_update.py` 用于覆盖漏日、已有意向及边界。按 `01f15b88b20bce38e1ab206d64f2a9ae5cc751bf` 构造 15:30 计划、19:09 实际派发、工作器限额失败、20:59 恢复的合成对照。第一次失败在本机计划之前，实际请求和本批意向均为零，延后原因 UNKNOWN。后续计划尚无额度回执，旧截面报告不构成本周期发布证据。用测试注入故障，不接研究任务、真实额度检查或模型调用。 |

正式持久验收需在已授权 TEST PostgreSQL 中以正常 CLI 和跨进程故障点实跑。纯逻辑测试、收集测试和设计审查各自留证。资源授权见后续实施回执，本次没有运行产品测试、启动 PostgreSQL 或执行迁移。依据：[统一迁移](../../migrations/versions/0025_learning_review.py)、[BOOTSTRAP_REVISION](../../src/trading_system/platform/database.py)、[现有 T20 集成测试](../../tests/test_monitoring_integration.py)。

独审验收补充：A 验证小额度扫描、重启及新日期进入下一批后原批选择一致；B 验证同批只提交一次持久选择、只冻结一个意向、最多产生一个权威父 run；允许针对原意向重试调用、Owner 锁等待跨截止时 `monitoring_inputs`／run／request 净新增为零、截止后原 run 可读；手工以原 JSON（如原时间偏移字符串）提交后，调度用相同输入和预算跨窗认领，重新序列化的异形命令按既有精确比较拒绝、敏感内容在调度落盘和 CLI 均未留下原文，以及两日场景中即使次日仍处正常窗口，首日终态失败才可按证据越过，首日提交未知时次日仍不得新派发；C 经正常 CLI 重启扫描多个逻辑日，至少读回旧日过期或阻塞以及原因果续接。多个日期均合格的阳性仍有独立证据要求。 新增反例：D1 的仍有效 Trigger 首次提交给 D2 必须在认领与冻结前拒绝；RUN_LATEST 额度为 1 且旧日手工 intake 未查时不得 supersede，整批无候选关闭后下一批排除原日期；父 run 入库后 Trigger 到期且没有发布、活跃尝试或未知提交时，需由原 Owner 与 T02 凭确定的终结回执让 RUN_ALL 继续，缺证据时保持阻塞；RECONCILE 另测无本地意向的完全匹配手工运行。 R3 反例补充：额度为 1 选定并冻结后中断，重启核清旧日、关闭原批再启动新批；同场所同日但日历版本不符时，认领／意向／Main 准入均无新增；父运行到期分别覆盖有效租约、过期租约的旧尝试撤销、正式发布响应丢失优先恢复、锁忙与普通完整性未知保持阻塞，以及父子定向恢复不影响其他 run。 Standards 追加反例：领取后中断，Trigger 和租约都到期、无发布，检查原 attempt 历史与原子终结且无 READY；旧日锁内 ABSENT 后批次关闭，手工随后提交，重启通过有界对账复查记录匹配结果，同时保留原处置及其查询时刻。

## 6. 需要决定的范围

1. **采用首包“调度已发布的明确 Trigger”。** 当前切片能证明调度、补跑和 Main 受理；如果验收期待定时首次采集并生成 Observation，需另定当期证据如何由 Owner 决议、操作员声明来源及可延后的时效。这里采用保守 PIT 上限和在原有效期内续接。需要精确交易时段、旧日历缺口的回补裁决或超期历史 Replay 时，须先给出相应 Owner 证据与契约；日粒度及现行 T20 时效下保持相依路径阻塞。
2. **实施与资源。** 现有正式工程授权覆盖 T21 本地产品代码、纯测试和标准 CI。包 B/C/D 的真实 PostgreSQL 用例仍须使用受支持的现有 CI 或明确获准测试设施。T23 的 OS 安装、唤醒及 PROD Shadow 验收保持独立。

## 跨日专项的组合验收证据

按用户直接授权，包 C 的两条跨日业务路径采信独立 TEST PostgreSQL 上的模拟跨日实跑，配合白天未偏移的数据库时钟回归。方案只在隔离 CI 测试进程中统一调整墙钟视图，时间按实际速率推进；使用实际 Market、Monitoring、Main、Decision Owner、数据库事务和跨进程 CLI。没有倒填业务记录。两个用例都须执行并通过，跳过或建库失败不得认定。

| 证据 | 固定对象与结论 |
| --- | --- |
| 旧周期过期、新周期休市及零业务新增 | 证据提交 `5b4e7ce5268762f9be947317d351418129df40c5` 的 [过期作业](https://github.com/Gudundun/TradingSystem/actions/runs/46097321067/job/140831561682)，1 通过，0 跳过 |
| 已提交运行跨日续接 | 同一证据提交的 [续接作业](https://github.com/Gudundun/TradingSystem/actions/runs/46097321067/job/140831561776)，1 通过，0 跳过。同一父运行、原意向和业务发布引用，重启去重 |
| 实际时间与锁后守卫 | 产品代码候选 `9af9a0eb0494af9ac5e576065cb991268617f0f8` 的 [白天标准 CI](https://github.com/Gudundun/TradingSystem/actions/runs/45963576906)，1808 通过、5 跳过，调度恢复 12 项和 Monitoring 15 项实跑；维护原真实锁、租约、时间边界和 PIT 取证 |
| 历史限制 | 原自然午夜窗口 `NOTRUN`；[模拟首轮](https://github.com/Gudundun/TradingSystem/actions/runs/46097025161) 仍为建库超时失败；多个合格交易日的阳性补跑 `NOTRUN`，保留为独立覆盖限制 |

两条模拟跨日用例基于上述产品代码候选，证据分支只改一次性 workflow 和测试时间门/诊断。保留实际自然午夜 `NOTRUN`；已经等效验证的两项不再要求个人电脑夜间开机。跨多个合格交易日阳性仍需明确记录，最终合并以完整候选的独立双轴及同 SHA 标准 CI 为准。
