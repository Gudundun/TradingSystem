**T05-R01 独立只读审核结论：Standards = FAIL；Spec = FAIL。当前固定 HEAD 暂不建议合并，即使仅按合成工程范围评估。**

共确认 **2 项 P2 时间边界问题、1 项 P3 测试证明局限**，未发现 P0/P1。真实供应方尚未选择本身不计为本次工程失败；失败依据是合成工程中已经存在的可执行逻辑。

完整报告已通过 `t3_thread_send` 主动发送至 [T05｜BYD 最小市场参考链｜Sol](t3-thread://v1/mcp:93e56fe8-90ab-4b6f-ac85-26dc29d2900e) 和 [TradingSystem 长期总调度](t3-thread://v1/a4b4bd32-c462-4592-87e0-ff1b34adda3d)，工具分别返回 `steered`、`started`。这证明消息已送达平台，不代表接收方已经采纳或完成处置。报告未写入仓库。

**身份、范围与实际读取**

本窗口为 [T05-R01｜独立审核｜Sol](t3-thread://v1/mcp:d9cb6386-34f9-4958-af9b-55a26069b444)。已通过 T3 `thread_read`、`worktree_list` 核验：

- 实际 provider/model 为 `codex/gpt-6.1-sol`，`interactionMode=default`；本轮运行配置为 Medium，未切换模型或路由。
- `parentThreadId`、`relationshipToParent` 均为空，属于普通顶层任务关联。
- 启动与结束时，cwd/root/worktree 均为 `C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t05-r01-independent-review`。
- 分支为 `codex/t05-r01-independent-review`，HEAD 为 `9e690946f3000d3cc96611b2b2b98a145249bab5`，工作区干净。
- 固定 base 为 `bc4457c76ac0d71997464eef1651db7ba2d15c7b`，实际 merge-base 与之相同。

完整读取了 base→HEAD 的 **21 个变更文件、2524 行新增及 2 行删除**，覆盖 `94e981c`、`9e69094` 两个提交。逐个检查了市场 Contract（契约）、Adapter（适配器）、基础设施、CLI、0005 迁移、三份市场测试、全部 fixtures（测试样本）、开发说明、交付说明及原始证据；三处最小适配差异也已核验。

S01 原提交 `4e377ab2a43b2f89757899ea5205e6be386cf08a` 与整合提交 `94e981c` 的六个交付文件内容差异为空。

实际读取的规范包括 AGENTS/README/invariants、实施 README/final-spec 入口、IP-6D §4.6–4.8、§5.1–5.3、§5.9–5.10、IP-6E T05、依赖图、ADR-005/006/007、Git 与自主执行 Workflow，以及 prebuild01/02 的 Owner、Contract、PIT、时间和来源用途约束。按需核对了现有 SourceUsage、ExactRef、CAS、T02 Runtime 的发布与恢复逻辑，以及 T02–T04 的交付限制，没有重做旧票全面验收。

本轮由本窗口自行完成双轴审核，未委派、安装、运行测试、编码或写文件；未作 Git/GitHub 写入、push、merge、清理或归档，未访问旧 E: dirty 材料。关联 Issue 不适用。

**发现与修复建议**

**P2／F1：未知可得时间可打断修订链的时间顺序，之后的改价版本能够进入旧 cutoff。**

位置：[market/infrastructure.py:255](C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t05-r01-independent-review/src/trading_system/de/market/infrastructure.py:255)，重点为 260–264 行；消费路径位于同文件 353–365 行。

触发路径如下：同一 identity 的 v1 使用 `available_at=2024-01-08`；v2 改价并将 `available_at` 留为 `null`；v3 再改价，使用 `available_at=2024-01-07`。各版 provider 相同、source_version 不同、first_observed_at 严格递增，并提供相应 CAS 依据，其他字段合法。

v1→v2、v2→v3 都会因比较的一侧为 `null`，跳过可得时间顺序检查。随后 `MARKET_AVAILABLE` 只比较 v3 自己的 `available_at`，允许它进入 2024-01-07 的 cutoff。

影响是：虽然旧行和旧 Snapshot 没被覆盖，新 Workflow 仍可把后续修订作为更早已知的事实消费。这违反本轮“不能当前修订冒充历史已知”的要求，以及 invariants §4、IP-6D §4.6–4.8。

建议不要只比较相邻且均非空的 `available_at`。应明确保留未知修订的消费资格限制，并检查整条修订链已有的时间边界；对“补充可得性证明”和“修改市场事实”明确各自允许的处理，避免 `null` 成为重置时间顺序的通道。应增加正式 Workflow 上 `known→unknown→earlier-known` 的反例，证明更早 cutoff 拒绝，原版本与原 Snapshot 保留。

这是**静态可达路径推导**，本独审没有执行新反例。既有 74 项覆盖了 `known→later-known`，没有覆盖该三版本路径。

**P2／F2：DATE 精度发布时间未完整进入时间校验，未来日期可进入系统快照；日期比较还受时区表示影响。**

位置：[market/infrastructure.py:71](C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t05-r01-independent-review/src/trading_system/de/market/infrastructure.py:71)，重点为 76–85 行。Contract 在 `market_contracts.py:156–174` 只验证 DATE 的格式。

存在两种触发：

- `published_precision=DATE`、`published_at=2099-01-01`，同时 `available_at=null`、`availability_basis_key=null`，其余观察、用途和市场事件时间合法且不晚于当前时刻。DATE 分支没有检查该日期是否位于未来；该记录可发布，并在 `SYSTEM_AVAILABLE` 下通过 `_eligible` 形成 Snapshot。
- `published_at=2024-01-06` 时，同一个 `available_at` 时刻写为 `2024-01-06T00:01:00+08:00` 或 `2024-01-05T16:01:00Z`，对于 RULE 等记录会因直接使用 `available_at.date()` 得到不同结论。两种写法表示的真实时刻相同。

影响是：未来来源时间未被一致拒绝，等价时刻的接纳结果不一致；现有“未来时间拒绝”证据不能覆盖这两条路径。

建议在保留 DATE 精度、不伪造午夜的前提下，按明确的来源或市场日期时区进行日期范围比较；缺少比较依据时保持 UNKNOWN，并阻断相依资格。应补充“未来 DATE＋未知 availability”及“等价 UTC／+08:00 表示”的正式链反例。

这也是**静态可达路径推导**，没有运行新测试。

**P3／F3：锁等待 cutoff 反例存在其他成员干扰，不能单独证明目标 Bar 被时间门拒绝。**

位置：[test_market_integration.py:624](C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t05-r01-independent-review/tests/test_market_integration.py:624)。

测试在等待结束后才调用 `h.chain()` 创建其他三类成员，再把整个快照 cutoff 退回等待期间。Instrument、Rule、Calendar 自身的 `system_available_at` 已晚于该 cutoff。因此，即使目标 Bar 的 cutoff 判断出现问题，测试也可能因其他成员先失败而继续通过。

该断言无法独立支持“等待时 cutoff 因目标 Bar 被拒绝”。**611 行直接比较目标行时间戳的断言，以及原始日志中的时间先后证据仍有效**，本发现不否定它们。

建议在等待前准备其他三类成员；等待后的反例只替换目标 Bar，并增加相同输入在足够晚 cutoff 下成功的正对照。

**Standards 与 Spec 分别判断**

| 审核轴 | 结论 | 依据 |
|---|---|---|
| Standards／项目规范 | **FAIL** | F1/F2 违反 invariants §4 和 prebuild02 §3.2 的时间/PIT 约束；F3 限制测试声明强度。路径、唯一 Owner、分层、秘密日志及授权边界未发现其他需要阻断的问题。 |
| Spec／本次直接任务 | **FAIL** | 本次允许的合成工程明确要求修订不冒充历史可得、未来来源时间拒绝及确定性时间判断；F1/F2 在该范围内未满足。没有因为真实 Adapter 或许可尚缺而判 FAIL。 |

**逐项验收与既有原始证据**

本轮只复核已有证据。[t05-engineering-tests.txt:1](C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t05-r01-independent-review/docs/implementation/evidence/t05-engineering-tests.txt:1) 记录 **74 passed in 37.79s**。另已回读主执行 T3 activity position 68 的原始 `command_execution`，确认最终 pytest 命令和返回一致，没有以聊天自述代替回执。

[t05-static-checks.txt:1](C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t05-r01-independent-review/docs/implementation/evidence/t05-static-checks.txt:1) 记录 Ruff check、format、mypy 均 `exit=0`；`git diff --check` 另见主执行 activity position 70 的原始命令记录。本轮未重跑上述检查。

| 验收项 | 结论 | 具体证据与边界 |
|---|---|---|
| PG TEST 空库→0005、0004 增量、重复迁移 | **PASS** | `test_market_integration.py:99、294`；原始回执 1–9 行。0004 上实际形成 T02/T03/T04 发布后，比较迁移前后身份和结果相等。0001–0004 未改。 |
| 四类对象经正式 Workflow 形成精确 Snapshot | **PASS** | 集成测试 268、322 行；基础设施 293–350 行保存输入命令、四个精确 Ref、CAS key、完整记录/来源/用途、系统时间、cutoff、单位和时区。CLI 回执有实际 Run 与 Snapshot Ref。 |
| Decimal、货币/价格/量/额单位、交易时区 | **PASS_WITH_LIMITS** | Contract 与值测试覆盖行情数值、非法单位、float 拒绝及有时区时间。DATE 来源时间另见 F2，不能据此整体宣布时间校验通过。 |
| 非交易日、停牌、缺数据区分 | **PASS** | 值测试 67、100 行，集成测试 428 行；显式逐日日历、覆盖外拒绝、停牌需原因、未知报价不补零，休市不能带正常报价。 |
| 未复权交易价、显式分析派生 | **PASS** | 集成测试 463 行；交易用途拒绝 `ADJUSTED_DERIVED`，分析需精确原价 Ref 和方法版本，核验原价适用性与 PIT。未实现交易或账务消费。 |
| 重复输入、追加修订、旧 Snapshot 保持 | **PASS_WITH_LIMITS** | 集成测试 322、633 行；相同 CAS 返回原 Ref，DB trigger 保留历史。正常 known→later-known 通过；跨 null 修订的 PIT 边界 FAIL，见 F1。 |
| unknown/future availability、cutoff、来源发布时间 | **FAIL** | 集成测试 388、644 行覆盖 unknown、未来 SECOND 和正常 cutoff；F1/F2 表明完整时间拒绝条件仍有遗漏。`SYSTEM_AVAILABLE` 与 `MARKET_AVAILABLE` 的两类声明本身有区分。 |
| 来源用途与 CAS 损坏阻断 | **PASS** | SourceUsage 四用途、本票处理用途和 CAS 依据明确；集成测试 484 行分别损坏原件、用途、可得依据，恢复阻断且无新结果。只证明合成许可工程门。 |
| 事务失败、响应丢失恢复、lease | **PASS** | 集成测试 503 行；Outbox 插入前故障使新版本/快照和发布整体回滚；已发布未 complete 经 T02 对账恢复；过期或旧 Claim 拒绝。 |
| 锁后系统时间与 lease 等待 | **PASS_WITH_LIMITS** | 先取得目标表锁和身份锁，再读 PG 时钟；T02 提交边界重核 lease。原始回执 10–12 行记录释放前后时间及过期零发布。cutoff 单因子证明受 F3 限制。 |
| 安全诊断 | **PASS_WITH_LIMITS** | CLI 仅输出异常类别与控制身份；集成测试 716 行有坏输入 sentinel 不泄漏断言。未发现新泄漏路径；日志器自身故障未做注入，不声称生产保证。 |
| S01 整合 | **PASS** | 六文件内容与原提交一致；18 项自足测试加正式链映射，3 发布、3 PIT 阻断，null amount 保持。测试样本形状没有冒充生产 Contract。 |

**必要性、复杂度与完整性声明**

现有 PostgreSQL、LocalCAS、SourceUsage、ExactRef 和 T02 Runtime 的复用合理。本票新增市场事实、精确快照及对应发布表和必要 CLI 装配，未发现调度器、研究策略、交易引擎、供应方 SDK 或外部网络调用扩建。没有候选 TTL，未照搬 T04 的 TTL；lease 是执行租约，与业务有效日期分开。上述问题不需要引入新框架才能修复。

新增能力是**单标的合成市场参考数据经正式 Workflow 持久发布及冻结**。代码中的 TEST、`fixture=True`、SYNTHETIC identity/SourceUsage 门与文档限制一致；正式直接依赖仍仅 T02，没有把 T04 加为硬依赖。

Tushare daily 在交付文档中只是基于官方资料的条件推荐。本独审未重新做供应方调研，也没有把推荐视为用户选择或逐用途许可。首个实际 Adapter、真实 Instrument/Rule/Calendar/行情、真实许可、Strict PIT 与业务价值继续 **UNKNOWN**。T04 真实 PDF、真人 Verification、Gate A 等 UNKNOWN 原样继承。

缺少真实输入不计作本次合成工程失败，同时**整体 T05 仍未完整完成**。

开发包按两个自然交付记 Sol 1/2、DeepSeek 1/2，各 50%；审核单列，不入分母。六文件与提交相等性已经核验。平台配置、底层真实后端、Token、实际费用和贡献率属于不同证据；后四者没有可靠计量，保持 UNKNOWN。独审没有新增付费服务或更换路由。

**主要风险、Merge 建议与下一步**

最多三项主要风险：

1. F1/F2 的工程时间资格缺口。
2. 真实供应方、许可、规则、日历、数据和 Strict PIT 仍 UNKNOWN。
3. 当前仅单标的 TEST，Outbox 无下游消费者，尚无交易、账务或投资使用能力。

建议主执行在既有范围内修复 F1/F2，并收紧 F3 的测试证明；针对新 SHA 补充必要反例，保留原失败和本报告，再做固定版本独立复核。

**当前不建议合并这个 SHA。** 即便后续通过，Merge 建议也只能限定为合成工程，不构成 Merge 授权或完整 T05 业务验收。本窗口报告完成后停止，不启动其他票、不归档。

结束时只读核验：[PR #23](https://github.com/Gudundun/TradingSystem/pull/23) 为 OPEN，base/head 与本次固定范围一致。两项 quality CI 均 SUCCESS，运行编号为 `40439406287`、`40439400094`；`reviews=[]`、`reviewDecision` 为空，尚无 GitHub 正式审查意见。本报告属于聊天独立审核，没有写入 GitHub Review。

PR https://github.com/Gudundun/TradingSystem/pull/23, head 9e690946f3000d3cc96611b2b2b98a145249bab5, checks and reviews checks SUCCESS (2/2), GitHub reviews NONE, R01 Standards FAIL / Spec FAIL


