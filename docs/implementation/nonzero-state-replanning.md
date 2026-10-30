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

`Q <= (0.10*C - 0.90*H*P) / (P*(0.90 + 0.10*r))`。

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
