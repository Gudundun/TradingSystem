# 非零 PortfolioState 再规划兼容阶段

## 直接授权、基线与开工

2026-10-30 用户正式采用方案 B：独立阶段完成契约、限定实现测试、实现外 Standards/Spec、PR/Premerge 后等待 Merge。不是 T17；不新增 Ticket，不调整 T01–T24 编号或依赖。单标的 002594.SZ、BUY-only、SYNTHETIC/TEST/SHADOW；无自动业务意图、SELL、多资产再平衡、Replay、真实资金、真实服务费用或 T17 硬化授权。允许本地提交、分支推送及 PR，禁止自动 Merge/清理/归档。

唯一主执行 Sol；总调度为用户指定会话。实际 cwd/root/projectWorkspaceRoot 均为 `D:\TradingSystem_Development\nonzero-state-planning-20261030`；branch=`codex/nonzero-state-replanning`；初始 HEAD/base/live main=`94cc8aa63b131d7880de3b375974eaeace06e6a2`；porcelain clean。`.git` 是本 clone 的独立隐藏目录，`objects/info/alternates` 不存在；git worktree list 仅本 clone。平台 `attached=false`，worktreePath/branch=null，不声称附着 worktree。仅本 clone 与从其建立的平台隔离 checkout 可写，不关联旧 Git、不写任何旧目录。

正式输入均读取本 base：AGENTS/README/invariants、ADR-005/006/007、Git Workflow、project-coordination、当前能力策略、实施基线及 IP-6D 原文、任务依赖图、prebuild02 与其 OperationalContext/Authorization 原文、T16 delivery/accounting 及实际源码。T16 已合并的信息由用户提供；本阶段测试和审核不移用 T16 CI。

技术沿用 Python 3.14、PostgreSQL 18、SQLAlchemy/Alembic、T02 Workflow/CAS。必要追加迁移由 Sol 单写；不重写旧表内容、触发器或旧历史。当前仅契约冻结及分包准备，尚无实现/业务闭环/审核/CI/Premerge 通过。

## 六项最小契约

### 1. exact State 与 Portfolio PlanningSnapshot

PortfolioStateRef 已由 T16 定义为严格非负整数版本；旧 StateRef 仍严格整数零。Portfolio Owner 保留 V0 原 `portfolio.state@1` DTO；非零使用 T16 `portfolio.state@2`，必须经原 Ledger/Policy/publication/rebuild 核验。新规划使用显式 opt-in 的 PlanningSnapshot；同时绑定 exact StateRef、D&E market snapshot、OperationalContext、生成/可得/cutoff 时间及估值方法版本。规划快照是 Portfolio Owner 的不可变消费产物，不是账务事实，不因行情变化写 Ledger。

新 PC&R 构建请求/Plan、Approval 请求及 AUTO binding、Execution expected ref 分别显式版本化。旧请求类型、旧定义注册和旧哈希保持原行为；禁止直接放宽所有 @1。新 snapshot 能消费 V0 或非零 State，但非零仅允许已登记 T16 Run、同一 HUMAN/AUTO path、TEST/SHADOW 和单一 exact instrument。

### 2. 合法市值、权益与 PIT

持仓估值不是 total_cost。规划当前市值 M=H*p，权益 E=C+M，C 是确认现金，H 是持仓股数；p 为 D&E exact 未复权、合法交易日、已实际可得且不晚于 cutoff 的价格。快照保存 exact instrument/rule/calendar/bar refs、price、available_at、system_available_at、market_at 与用途。缺价格、用途不符、instrument 不符、未来/未知可得性均拒绝；不从成本倒推价格。记录账务成本与市场价值两个不同数值。

### 3. 可用现金、费用预算与运行中暴露

PortfolioOperationalContext 由 Portfolio Owner 提供，通过正式 Approval/Execution 只读端口认证相关事实。明确区分 KNOWN_PENDING_EXPOSURE、CONFIRMED_EFFECT_PENDING_LEDGER、UNKNOWN_EXPOSURE、RECONCILIATION_CONFLICT；任何非零或未知占用均阻断本限定 BUY 闭环，不把 UNKNOWN 或已成交待入账当零。仅正式链证明没有未结效果时可标 NONE_CONFIRMED。

ConfirmedCash 与 AvailableCash 分列；AvailableCash=ConfirmedCash-已知占用，未知时无可用数值。费用预算来自 Governance exact Execution Policy 的已存在 proportional-cost 模型及费率/税率/允许价格偏移参数；不是确认费用，不写 Ledger，不重复扣 ZERO_V1 滑点。Execution 形成真实费用事实后，Portfolio 仍只按原事实入账。新规划绑定这一 exact policy snapshot；执行 policy 不一致或实际成本超预算拒绝。

### 4. 已有持仓增量 BUY 与费用闭包

10% 单标的/风险资产上限和 90% 现金底线不变；新方法计算增量 Q，不把 Q 当总持仓。设 C 为确认现金，H 为既有股数，p 为合法规划价，m 为 Governance 允许价格偏移上界，r=fee_rate+tax_rate，P=p*(1+m)。P 是保守边界，不伪装成实际可得成交价格。

新方法按 P 及费用预算 B=Q*P*r 约束交易后现金 C-Q*P-B、市值 (H+Q)*P、权益 C+H*P-B。两项风险上限与现金底线必须同时满足；固定 10%/90% 下等价于：

`Q <= (0.10*C - 0.90*H*P) / (P*(1 + 0.10*r))`。

以精确有理数计算，按真实 rule 的 buy_lot_shares 向下取整；规划价和真实执行价须符合 exact tick。无正余量/不足一手拒绝。上式同时覆盖首次 V0 BUY 和后续非零 BUY，避免首单照抄旧忽略费用的近上限数量。合成正向场景可选择已有政策内的合法价格余量，不改阈值。

实际执行以真实合法 opening price 及原 exact cost_quote 重验全部已有持仓和新增持仓的交易后约束，确保费用减少权益后仍闭包；拒绝超预算、价格不合法或政策不一致，不修改 Action 股数或目标。首次与第二次均需新 Plan/批准，不复用第一次批准。

纯计算分包接口冻结为 `size_incremental_buy(*, confirmed_cash: str, held_shares: int, price: str, price_tick: str, lot_shares: int, fee_rate: str, tax_rate: str, max_price_movement_fraction: str) -> dict[str, Any]`，模块 `pcr/replanning_math.py`。只接受有限十进制文本、严格整数股数/手数，金额/股数非负且价格/tick/lot 正；费率、税率、偏移分别 [0,1]；不受 ambient Decimal context 影响。返回字符串 `planning_market_value/equity/maximum_price/fee_budget/remaining_cash/post_equity/post_market_value` 与整数 `shares`，全部精确规范十进制；没有 authority/IO/时间/政策默认值。拒绝所有未知、无余量和非法精度。函数不决定政策、PIT、Owner 或执行资格。

### 5. State/Plan/Approval/Authorization/Execution 因果与事务

新业务意图由用户/操作人显式提交新的独立 DecisionProposal，经既有 Decision Owner 发布；不由 Fill 自动生成，不伪造 T15 stale。PC&R 消费新 Proposal 和 Portfolio PlanningSnapshot，再发布新 Plan/Action。

Admission 及事务发布重新验证 exact State head、Plan expected head、OperationalContext 和政策；State 或 Plan head 变化后旧规划不能取得新的发布/授权/执行效果。继续使用原 Portfolio Run advisory lock/State row lock、PC&R head、Approval 及 Execution consumption 的锁序，避免 check-then-act 窗口。Approval action-time/commit-time、Execution consumption-time 均绑定 exact 新版本引用与 Run path。

原 Fill 全局唯一 receipt、Portfolio CAS、HUMAN/AUTO 分账及 SHADOW/REAL 隔离不变。BOOK_FILL 验证 Fill 的 exact State 版本与期望版本因果；不能把另一基线 Fill 当作当前增量。原 Completion/publication/outbox 的事务回滚与丢完成恢复保持一次效果。

### 6. 历史兼容

旧 DTO、冻结 JSON、hash 和旧版本算法不可隐式迁移；旧 V0 JSON 往返仍逐字节/规范 hash 相同。原已发布记录可审计、恢复、完整 rebuild，但历史恢复不得授予当前资格。新版本 parse/dispatch 是显式 opt-in；旧 @1 仍拒非零 ref/新字段。T15 原 State 来源和公开引用仅按新版本的最小需要适配，不能把新独立业务意图标成 stale/re-evaluation。

## 正式验收链与故障边界

正向：正式 Genesis/登记 Run → 首次新版本 BUY Plan/Approval/Authorization → Execution Owner Fill → Portfolio BOOK_FILL/Ledger/V1 → 合法估值/PlanningSnapshot → 新独立 DecisionProposal → 新 PC&R Plan → 重新 Approval/Authorization → 第二次 TEST Execution/Fill → BOOK_FILL/V2 → 完整 Ledger rebuild 与在线 V2 相同。至少分别覆盖 HUMAN/AUTO Run；不得手改 State、直写 Ledger、复制 Fill 或复用第一次批准。

验收直接检查现金/费用/成本/市值/权益/股数/引用，不以测试数量替代链路。覆盖无余量、不足 lot、未知/在途/待入账暴露、未来价/错用途/错 tick、State/Plan 并发变化、旧规划授权与执行、重复 Fill/请求、回滚和丢 completion 无额外 effect、旧 V0 DTO/历史 hash/模式隔离。

必要迁移盾覆盖旧 schema/rowhash、空库/重入、health/bootstrap/head/tablecount。固定候选做实现外完整 base→HEAD Standards 与 Spec；修复按影响补验/复核，保留失败原件。新 SHA 完整 CI 沿用现有 job 30min，不随意调预算。PR 每次 push 后立即 link；完成事件驱动，不轮询。最终 Premerge 核 exact HEAD/main/checks/reviews/mergeability，然后等待用户 Merge。

## 状态与待决

以上为主执行本阶段最小工程契约，不变更真实金融政策。现有 Governance 参数足够提供比例费用及价格偏移预算，不新增数值费率/预算/放宽阈值；若实现核查证明还需要新的金融选择，仅暂停对应项并具体上报。当前无待用户采用的新增金融数值；尚未声称正式接口已实现。

DeepSeek 分包候选仅上述固定纯计算+测试+自修；Sol 保留 Owner/PIT、正式政策读口、跨模块 DTO opt-in、迁移、事务与最终验收。capabilities 实核提供 magpie / auto/deepseek-v4.1-flash[1m]、effort=high、thinking=true；实际后端构建/有效档位/token/费用/可靠耗时 UNKNOWN。待文档输入提交固定后才派隔离包。

## 分包接收与契约纠正

固定输入 `fc08df9b26d7a70e7211807a9d42cab12c88f0ee` 的原公式分母误写为 `P*(0.90+0.10*r)`。DeepSeek 按两条主不等式独立解出正确分母 `P*(1+0.10*r)`；Sol亲核代数后接受，这是 Sol 契约错误，不是分包实现返工。旧提交保留。分包在其白名单内自行修正 Ruff 格式/导入，未因测试改变规则。

原交付 `eeffe84f31a72199cac7f6f36d3e3d6b8e538240`，隔离 `C:\Users\tanghulu\.t3\worktrees\nonzero-state-planning-20261030\t3-a914d7c5`、实际 branch=`t3/portfolio-state-replanning`，两文件 blob=`9c207e0979fcabc88caf84de1e13331cbdae4324` / `e0be083ed867db91309f7da513d6e18544126b1e`；原字节整合 `2946eda`。主执行实际复跑 `uv run --locked python -m pytest tests/test_replanning_math.py tests/test_architecture.py -q`：96 passed in 1.78s。仅证明局部计算和当时架构守卫，不证明 PG/两次BUY链。子报告链接 UNKNOWN 的自述已由真实平台回执纠正：

<t3-thread://v2/37ccf30f-321a-441e-b13c-5cb64d355e13/thread:delegated-task:command%3Amcp%3Ad42d24aa-9156-4667-b75a-1ba29b8de0cc%3Adelegate-task%3Anonzero-sizing-deepseek-20261030-01>

## Sol 集成工作稿与当前真实阻塞

目前是未通过 PG 验收的工作稿，不是最终候选。新命令显式 opt-in：`pcr.construct@2` / `pcr.single-buy-replanning@2` → `pcr.plan@2`；`approval.decide@2` 与 Governance `approval.synthetic-replanning-opening@3` → `approval.replanning-opening-authorization@3`；`execution.target-opening-fill@2` 与严格新 ExpectedAuthorization。旧类保持原严格零版本；新 StateRef 类型移至 Portfolio 公共 contracts，原 T16 accounting_contracts 原名称重导出，内容形状不变。T15 仅加新 opt-in construction/ref 承载，不自动发起重评，不造 stale，也未声称非零 stale 全链已验收。

Portfolio 的 `PlanningStore.create/read_snapshot/assert_current` 提供不可变读投影缓存，正式 PC&R T02 请求引用该 exact snapshot；不引入独立审批/授权生命周期，不写账务 State。`portfolio-planning --command-file` 是入口，文件只含 exact `state_ref/market_ref/as_of`；新 Approval Policy 使用 `approval-replanning-policy`，其余提交/审批/执行入口沿用现有 CLI 并由 command_version 显式选择新 DTO。Governance Portfolio policy 显式方法 `portfolio-constraint-replanning@2` 复用原 10%/90% typed 参数；预算通过 exact ExecutionPolicy 读口提供，规划 cutoff 的价格年龄复用其 max_data_age_seconds，不新增数值阈值。

Portfolio 通过正式 Execution 暴露 inventory 及 Approval grant inventory 保守判定：任何未消费且未过期/撤销的授权算已知占用，任何 Fill 尚无 Portfolio receipt 算已确认待入账，缺来源/发布不完整/receipt 不一致拒绝。inventory 不重授资格，不以当前政策重放替代已发布事实；Portfolio Run 锁覆盖当前版本与暴露检查。原成功 Fill 的完整认证读口仍用于 BOOK_FILL。Admission/发布验证当前 State/Plan head；Approval/消费验证 exact 新版本、当前 State/Plan 与 Run path。Execution 按真实合法 opening 复核全持仓市值、实际费用、预算及含费 10%/90%，不改股数。

必要追加 migration 为 `0021_nonzero_planning`：一张不可变 `portfolio.planning_snapshots` 表；仅版本化原 `pcr.plans` 的 `plans_base_state_version_check`，同时要求 stored base_state 与 content State version 相符，非零只能 `pcr.plan@2`。无旧行 UPDATE，无新账务机制。bootstrap/head/tablecount 改为110；旧 migration 盾只允许这一项确切约束变化，仍比对其余 schema/行哈希；另加覆盖 T16 全109表、真实 Fill/State、重入/health 的迁移盾。以上 migration 测试尚未运行，不宣称兼容通过。

失败与定向修复保留原文件：

| 回执 | 实际结果 | 归属/当前处置 |
|---|---|---|
| [chain-r0](evidence/nonzero-chain-r0.txt) | 1 failed/49.88s | Sol 新行情 published_at 带小数秒，违反原 SECOND 精度正则；fixture 改为明确整秒，没有放宽 D&E |
| [chain-r1](evidence/nonzero-chain-r1.txt) | 1 failed/40.77s | Sol 合成 cutoff 早于真实新 Decision/政策提交；受控 TEST 时钟调整，未删 PIT 检查 |
| [chain-r2](evidence/nonzero-chain-r2.txt) | 1 failed/23.43s | 新 Plan 的生成时间跨 UTC/上海 DB 表示导致回读不同；仅 @2 生成内容转 UTC，旧算法/历史不动；修复尚未 PG 复验 |
| [chain-r3](evidence/nonzero-chain-r3.txt) | 1 setup error/3.28s | 新测试运行目录放入 clone 后，现有 provisioner 明确拒绝；未创建该轮数据库，不能算链路通过 |
| [unit-r0](evidence/nonzero-unit-r0.txt) | 1 failed/220 passed | 旧展示回归发现只改 header 即冒充新 Plan；增加 @2 method/PlanningSnapshot 结构要求，旧拒绝用例保留 |
| [unit-r1](evidence/nonzero-unit-r1.txt) | 299 passed/1.86s | 新 refs/预算与原展示/执行/架构定向组合；不含 PG |
| [unit-r2](evidence/nonzero-unit-r2.txt) | 1066 passed/337 deselected/12.58s | 当前所有非 integration 测试，包括 CLI/旧公开契约；不是完整 CI/PG 或业务闭环 |

类型检查早轮错误及修正见 `nonzero-types-r0/r1/r2/r3.txt`；最新实际完整 mypy 229 文件通过。新数学包首轮 Ruff 导入/格式自修归 DeepSeek；上述集成/时间/展示/测试环境问题均归 Sol，不转记分包。

**必要待决仅运行目录写边界。** `scripts/provision_postgres.py` 的 `provision` 明确拒绝源码 checkout 内数据库/凭据；本轮用户又限定 clone+平台隔离为唯一写范围。前 r0/r1/r2 沿现有 helper 默认在用户本地 `.local/share/tradingsystem-t05/integration-*` 创建本任务全新独立库，均已按原 helper 停止并保留，未触碰任何旧实例；这是 Sol 漏设任务专用运行目录，不能把既有 helper 默认视为本轮无限写授权。r3 移至 clone 后命中现有 guard。没有删/改 guard、没有清理历史。

已异步请求仅为本任务授权 `D:\TradingSystem_Development\nonzero-state-runtime-20261030`，用于独立 TEST 库/凭据/运行证据并保留不清理。未答复不视为授权；当前暂停后续 PG provision/复验，不扩大到真实数据、付费调用或其他目录。此阻塞不是金融政策缺口，不涉及重新批准整项实施。

下一步在目录决定后固定 `RUNNER_TEMP` 到该任务目录，先跑修正后的真实两 BUY 链及新增 V2 回滚/丢完成/旧规划拒绝，再补并发/未知暴露/迁移盾与旧 PG 回归。实现外完整 Standards/Spec、PR、固定新 SHA CI、Premerge 均未完成，禁止报告可合并。尚无 push/PR/远端写入；live main 最近亲核仍 `94cc8aa63b131d7880de3b375974eaeace06e6a2`。

## 运行目录采用、真实闭环与事务修复

用户已明确选择“授权该专用运行目录（推荐）”。主执行亲核 `D:\TradingSystem_Development\nonzero-state-runtime-20261030` 不存在后创建，后续 PG 命令显式固定 RUNNER_TEMP 到此目录。旧实例/目录未写入或清理。本段覆盖上面的历史待决状态；原失败和暂停事实保留。原始直接任务及该次采用见[任务来源](evidence/nonzero-direct-task.md)。

本地正式链已完成：真实 Owner Genesis/OPEN → 新版本含费首次 BUY Plan → HUMAN/AUTO 各自新批准/授权 → Execution Fill → Portfolio Ledger/V1 → 合法当前 D&E mark/PlanningSnapshot → 操作人显式新 DecisionProposal → PC&R 新 Plan → 再批准/新授权 → 第二次真实 TEST Fill → Ledger/V2 → 完整原 Ledger rebuild 等于在线。两次 Proposal、Plan、Action、Authorization、Fill 均独立；HUMAN/AUTO Run/账本隔离。测试逐项检查股数、确认现金、真实费用、成本、市值与权益；两次价格相同时权益下降额正是确认费用，不以成本充当市值。新风险预算不放宽 10%/90%，不足一手的 V2 新意图构建被拒绝。

新增并发测试首先捕获真实死锁：Plan 发布先持 Scope/Portfolio Policy，而 BOOK_FILL 的历史认证先持 Execution/Approval Policy，交叉等待。按 diagnosing-bugs 技能保留原全链反馈、隔离最小公开 Policy reader 反馈：原 `FOR UPDATE` 消费读锁反向取得两个 family 会死锁，`FOR SHARE` 允许只读事务共存，同时阻止生命周期变更直至消费提交。Governance 生命周期 register/activate/revoke 保持排他锁，未改变政策参数或撤销语义。真实撤销测试用 TEST-only lock_timeout 检验持读锁时 revoke 被数据库阻断，消费事务结束后 revoke 成功，当前消费拒绝、历史读取可用。

Portfolio Run fence 在跨 Owner Policy 读取前取得，不代表当前资格；原 CurrentState/Plan head/CAS/授权三时点检查仍执行。Plan/Decision/Fill 的错 Run 父引用在跨 Run 持锁前由各自 Owner 做保守 exact 预检，完整历史认证仍在后续原读口完成。真实 pg_locks 断言证明错误引用未新增另一 Run 的 advisory lock；不引入全局业务锁或平行 Authority。原 Fill 去重与两路径隔离保持。

| 原始回执 | 实际结果 | 适用范围 |
|---|---|---|
| [chain-r4](evidence/nonzero-chain-r4.txt) | **2 passed / 112.37s** | 首次正式两 BUY/HUMAN+AUTO/新授权/V2 重建；尚未加入后续并发增强 |
| [owner-r5](evidence/nonzero-owner-r5.txt) | **1 failed / 82.84s** | Sol 并发实现捕获真实 PostgreSQL Policy head 死锁，未报通过 |
| [owner-r6](evidence/nonzero-owner-r6.txt) | **3 passed / 171.01s** | Run fence 初修、两条完整链/并发旧规划/回滚恢复、完整109表历史迁移盾 |
| [legacy-pg-r0](evidence/nonzero-legacy-pg-r0.txt) | **15 passed / 386.46s** | 原 T16/T15/T12 PG 与迁移批次；锁修复前已启动，不冒称最终锁代码的完整验证 |
| [fence-r7](evidence/nonzero-fence-r7.txt) | **6 passed / 10 deselected / 180.43s** | exact 错父引用持锁预检、两 BUY、旧 T13 时区端口、原 CAS/path/并发去重；在 Governance shared-read 改动前 |
| [policy-lock-red](evidence/nonzero-policy-lock-red.txt) | **1 failed / 2 deselected / 9.60s** | 两真实公开 Policy 读口反序最小死锁反馈，无假 Policy/State/Fill |
| [policy-lock-green](evidence/nonzero-policy-lock-green.txt) | **1 passed / 2 deselected / 7.98s** | 共享消费读锁修复后同一反序反馈；不代替后续撤销/整链组合 |
| [integrated-r8](evidence/nonzero-integrated-r8.txt) | **11 passed / 141.33s** | 当前金融源码组合：反序读取+撤销阻断、两条完整链、V2 并发/旧规划/回滚/丢完成/去重/UNKNOWN/模式拒绝、全109表历史及新迁移、旧 T13 时区与 Portfolio Governance |
| [unit-r3](evidence/nonzero-unit-r3.txt) | **1066 passed / 337 deselected / 12.07s** | Run fence/预检后的非 integration 组合；后续 shared-read 只改基础设施锁模式，最终新 SHA 全 CI 仍必需 |

各批为分别实际运行，不合并成一次全量通过。上述金融规则、锁顺序/模式、DTO/迁移/CLI 与集成测试改动归 Sol；DeepSeek 原两文件在接收后仍保持原字节，没有将 Sol 的并发返工转归分包。未启用真实市场数据、账户、资金、生产 AUTO、收费模型或 T17。当前尚未有最终固定候选独审/远端 CI/Premerge 结论，下一步仅按原授权完成这些门。

T17 后续研究可复用的入口与未验收故障面见[操作说明末节](../development/nonzero-replanning.md#限制与研究接口)；该信息不构成启动授权。旧研究链任意跨数据库会话时区重算仍未声称修复；本阶段保证已发布 Ledger 历史重建与新版本规划入口，实际投资价值 UNKNOWN。模型后端构建、有效档位、token/费用/可靠总耗时仍 UNKNOWN。

## R01 实现外完整两轴审核

固定 base=`94cc8aa63b131d7880de3b375974eaeace06e6a2`，固定实现候选=`e5a5328878061e2c6aa79bff86e8af1d4bad8b70`，完整三点差异70文件、4提交。两位审核者均未参与实现，平台实际 codex/gpt-6.1-sol/reasoningEffort=medium/serviceTier=default；各自隔离目录首尾 clean，亲读全部相关源码/契约/测试/迁移/原始回执及直接任务，未以摘要代替源码。均复用已保存测试，未独立重跑 PG/单元；实际新跑的只读 Git 检查与证据边界见原报告。

Standards：**PASS_WITH_LIMITS**，无尚未处置的源码硬规范发现、无 Fowler heuristic。保留 **S-H01/P2 历史授权范围偏差**：早期 r0–r2 默认 helper 在当时 clone+平台隔离范围之外创建本任务全新 TEST 目录；后续专用 runtime 授权与路径已纠正，不追溯授权、不擅自清理。原[报告](evidence/nonzero-r01-standards-report.md)及[简报](evidence/nonzero-r01-standards-brief.md)按平台原文保存，不改原发现/原路径。

<t3-thread://v2/37ccf30f-321a-441e-b13c-5cb64d355e13/thread:delegated-task:command%3Amcp%3Ad42d24aa-9156-4667-b75a-1ba29b8de0cc%3Adelegate-task%3Anonzero-r01-standards-20261030-01>

Spec：**PASS_WITH_LIMITS**，missing/partial、scope creep、错误实现三类检查未形成有源码反例支持的发现，无修复项。仅本阶段 SYNTHETIC/TEST/SHADOW，不代表 T17、真实投资、远端 CI/PR/Premerge。原[报告](evidence/nonzero-r01-spec-report.md)及[简报](evidence/nonzero-r01-spec-brief.md)按平台原文保存。

<t3-thread://v2/37ccf30f-321a-441e-b13c-5cb64d355e13/thread:delegated-task:command%3Amcp%3Ad42d24aa-9156-4667-b75a-1ba29b8de0cc%3Adelegate-task%3Anonzero-r01-spec-20261030-01>

主执行已分别通过 thread read 读取完整原报告，核对实际父子/隔离/输入SHA/首尾状态及完整覆盖，接受各轴原结论，不把聊天完成当验收。两轴分开：Standards 保留1项历史偏差，Spec 无阻断发现；不相互抵消、不将复用测试冒称独立实跑。

本次审核后只新增四份原始简报/报告及本接续段，源码、测试、迁移、依赖、配置、工作流和入口均未修改；主执行用 Git 差异核对该文档增量不改变规格/授权/完成范围。R01 原报告仍绑定 e5a5328，不冒称与后续文档提交 SHA 相同。后续 PR HEAD 的审核适用性以这一确切文档增量及 Git 源码树一致性为依据记录，完整 CI 必须运行于实际交付 HEAD，不移用任何旧SHA。

当前阶段继续：将该文档证据提交后按已授权范围 push/创建PR并立即link；等待实际新HEAD全CI，再只读核对 current main/HEAD/checks/review/mergeability 并完成 Premerge。未授权 Merge/清理/归档/T17。远端当前状态、最终 Premerge 与精确新SHA以本任务 PR 正文/最终回执为准；此段不预先宣布成功。

模型表现与后续分配建议（仅研究）：DeepSeek 固定纯计算实现/独立性质测试有效，发现 Sol 冻结公式错误，仅自行修正格式/导入；两交付文件整合后原字节保持。Sol 契约公式、时间/精度 fixture、跨 Owner 并发锁与测试目录返工分别保留。后续固定内聚计算包可继续采用 High，Owner/PIT/并发/迁移及最终验收仍由 Sol 承担；不据本样本推定真实金融研究能力或费用节省。
