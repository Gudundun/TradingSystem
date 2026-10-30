# T16 — 规格核对与实施接续

日期：2026-10-30（Australia/Perth）。本记录保留阶段事实；建议不等于用户采用，核对不等于实现或验收。

## 授权与实际身份

用户直接授权 T16 规格核对、限定实现/测试、独审、审核通过后 PR、Premerge；未授权 Merge、其他 Ticket、完整 OfflineReplay、真实账户/资金/收费服务或历史资源清理。无关联 Issue，Issue 状态与原生依赖不适用。唯一主执行使用 codex/gpt-6.1-sol，medium/default；总调度为用户指定会话。

亲核 cwd/root=`D:\TradingSystem_Development\T16-20261030-095500`，branch=`codex/t16-portfolio-ledger`，首次 HEAD/base/live main=`ec54cb1d35ff98f4df3629a68c3a5a9a988b1f50`，clean；git-dir/common-dir 都是本 clone `.git`，无 objects/info/alternates，worktree 清单仅本 clone。T3 `projectWorkspaceRoot` 精确为此目录，`attached=false`；不从空 branch/worktree 字段推断目录错误。

实时 PR #37 为 MERGED，merge=`ec54cb1d35ff98f4df3629a68c3a5a9a988b1f50`；`git diff 2761379 ec54cb1 --stat` 为空，确认全树一致。合并 CI [40988019805](https://github.com/Gudundun/TradingSystem/actions/runs/40988019805) 本次首次实查为 `in_progress`、conclusion 空；不报告成功，也不将旧候选 CI 移用到新 SHA。

## 已核正式依据与实际端口

已读当前 AGENTS、README、invariants、实施基线/正式规格入口、开工门、IP-6E T11/T14/T16、ADR-005/006/007、Git Workflow、Issue 自主执行流程、项目协调、有效模型能力档案；IP-6D §4.15–4.21、4.24–4.29、5.8；冻结 prebuild 01 Owner 链和 prebuild 02 事务/PIT/模式/最低账务契约及其相关原文。

- 正式 T16 直接依赖只有 T11/T14。Portfolio 独占 Ledger/Posting/State/Snapshot；Execution 独占 Fill/费用事实；Governance 拥有版本化政策。Portfolio 不重新试算费用。移动加权成本已采用，不重选方法。
- `portfolio/contracts.py:StateRef` 仅允许整数 0；`PortfolioStateV0` 固定 100 万 CNY、空持仓；`PortfolioStore.read` 从唯一 Genesis Ledger 重建并检查完整 T02 发布链。0012 的 Ledger/State 都限制每 Run 一条、sequence/version=0，且全部历史表有 UPDATE/DELETE 拒绝触发器。
- `pcr/application.py:construct` 解析 `PortfolioStateV0`，明确只支持 TEST/Genesis/空持仓 BUY；Approval 展示也拒绝非零 StateRef。仅放宽 StateRef 类型不足以证明后续 PC&R/Approval/Execution 已支持有持仓状态。
- `execution/fill/infrastructure.py:FillStore.read_in` 校验输入、历史政策/授权、重算结果、Fill、Action 消费身份、工作流请求/attempt/outbox。可在其 application contract 增加 exact 只读 Fill 口，复用此核验，不跨 Owner 读取 execution 表。
- `effect_identity` 只含 Plan/Action/State 与 environment/portfolio_mode，刻意不含 approval_path/Envelope；不可静默改键以获得双成交。Fill 的 mode 带审批路径，state_ref 指原 Genesis Run，没有独立目标 portfolio_run 字段。
- Execution `cost_quote` 明确 `EXACT_DECIMAL_NO_ROUNDING@1`，保存 notional/fee/tax/total_cost；Fill 将 `is_fill_cost_fact` 置 true。未知费用不等于零，slippage 不另扣现金。
- 冻结来源规定 State 每次转换新版本、禁止 last-write-wins、Ledger 与 CurrentState 原子提交、同 Ledger+RuleSet 确定性重建、late economic entry 必须重建、sequence gap 拒绝；effective_at 与 recorded_at 分离。AccountingPolicy 与 SettlementPolicy 引用分开。

## 真实缺口与最小建议（尚未采用）

### A. Run/Fill 唯一归属与旧 V0

建议旧 T11 Genesis、旧授权与旧 Fill 保持历史审计原样，不自动迁入任何新隔离账本；旧 Fill 不因“补 T16”自动获得一个新目标 Run。为后续测试显式创建 Portfolio Owner 签发的 HUMAN/AUTO 各自独立 SHADOW Genesis Run，从各自 V0 经原 Owner 生成新 Plan/Authorization/Fill；授权与消费核对 Run 的固定 approval_path。共享上游 Research/Decision，但首实现不要求跨路径共享同一 Plan。原防重键不变，同一 Plan/Action 不能因为换路径再成交。

新 Run、Genesis/State 兼容契约需显式版本化；旧 @1 reader 与冻结 JSON 保持原行为。新非零 StateRef/State 供 T16 exact 读取与重建；下游新交易入口对未支持的非零状态明确拒绝，不宣称多笔交易/SELL 全生命周期可运行。新 Run 的 V0 能否经 PC&R/Approval 正式消费需有针对性兼容测试，不能手造 State。

影响：历史 Fill 只审计，不算 T16 入账成功样本；正向闭环必须重新通过 Owner/Plan/Approval/Execution 生成新 TEST Fill。若用户要求旧 Fill 也入账，须另行采用一次性、不可变、全局唯一的迁入归属与原基底验证合同，不能自动猜归属或复制到两个 Run。

### B. TEST Accounting/Settlement Policy

正式来源只有成本法、现金增减与费用事实边界，没有找到已采用的资本化/卖出分摊/舍入细则。建议仅用于 SYNTHETIC TEST 的显式版本化参数（无生产默认）：买入已确认 fee+tax 计入持仓成本；现金按 Execution 原始 gross+fee+tax 精确扣减；卖出净现金为 gross-fee-tax，realized P&L 为净现金减已分摊持仓成本；滑点不另扣。持仓总成本按 12 位小数、ROUND_HALF_EVEN，部分卖出成本同比例分摊并在最后清仓时结清全部余数；均价为派生展示，不能反乘后覆盖总成本。任何费用事实与该 TEST Policy 的适用性不符均拒绝，不暗中把 Execution 金额舍入到分。

T+1 由独立 SettlementPolicy 冻结 exact 交易日历/规则，按成交交易日后的下一开放交易日解锁；cutoff 前未知的日历版本不得消费，成本与 sellability 独立，周末/休市/缺日历/时区边界需测试。TEST 参数不是生产市场规则。

影响：上述数值规则必须获用户 TEST 采用后才能实现；不以“移动加权已采用”推出费用资本化和舍入也已采用。纯 reducer 的 SELL 算例可以验证公式，但没有正式 SELL Fill 生产链时不冒称端到端 SELL 已交付。

### C. Adjustment 范围

建议首实现只做显式 TEST 会计纠错：引用原 Portfolio Posting、纠错理由/证据/操作者和精确 Policy，追加 reversal 与 replacement，不 UPDATE 原 Authority，不改 Execution Fill，不把 reversal 冒充 SELL。原 Fill 的全局唯一归属保留，纠错关联同一归属链，不能重新记成第二笔成交；迟到经济变化从原 Ledger/对应 Policy 重建，并通过 CurrentState CAS 发布。禁止任意余额覆盖、虚构费用、企业行动与真实人工资产调账。

影响：追加原则有来源，但具体可纠错范围/操作者与前置条件未获本轮明确采用，相依命令/DDL 暂停；不得以一个无经济作用的注释冒充 Adjustment 已完成。

## 实施与验证准备（非已完成）

确定性状态链拟为 Owner Genesis → exact Fill/费用核验 → 全局 Fill 归属/消费回执 → LedgerEvent/Posting → immutable StateVersion → CurrentState CAS，与 publication/outbox 在 Portfolio 本地事务原子提交；重试先按原 Request/Completion 对账。Governance 政策与 Execution 事实只读，锁序按现有事务 DAG 核定，不引入反向 Owner 写入。

采用后风险相称验证应包括：新旧 V0 与非零引用兼容；真实 Owner 正向链；费用未知/错币种拒绝；移动加权、部分处置/最后余数、T+1；同 Fill 跨请求/跨 Run/跨路径全局唯一；并发 CAS/乱序/回滚/提交后丢 completion 恢复；原 Ledger+原 Policy 完整 rebuild；HUMAN/AUTO/SHADOW 隔离。迁移必须保留旧 101 表结构与 rowhash，不能放宽旧历史触发器；核新 Alembic head、BOOTSTRAP_REVISION、空库/重入 health、硬编码表数及两数据库会话时区 UTC/Asia-Shanghai。当前主线 migration head=`0019_reevaluation`。

平台已核 `magpie/auto/deepseek-v4.1-flash[1m]` 有 effort=high、thinking=true。暂不派开发包：账务规则和 Run 输入尚未冻结；不把金融规则决定交给局部实现者。采用后再评估一个已给定契约的内聚源码+测试+自修包。T15 B 合同正确与 Sol NO_ACTION/时区集成失败分别保留归属，不能以 CI 失败归咎 B。底层实际模型/Token/费用/可靠耗时 UNKNOWN。

当前只完成主执行规格/源码核对与本记录；未改业务源码/迁移、未运行 T16 测试、未有候选完整独审、Commit/push/PR/Premerge。下一步为独立只读规格复核及用户对 A/B/C 最小方案的采用决定；仅暂停依赖缺口的实现，不扩大其他票或历史目录写入。

## 独立规格核对完成与主执行修正

独立原报告：<t3-thread://v2/37ccf30f-321a-441e-b13c-5cb64d355e13/thread:delegated-task:command%3Amcp%3Ac60b8cdc-4937-4f99-bc64-f781f6e1fd83%3Adelegate-task%3At16-spec-gap-review-20261030-01>。平台回执 codex/gpt-6.1-sol、medium/default，隔离目录 `C:\Users\tanghulu\.t3\worktrees\T16-20261030-095500\t3-80a69b32`，branch=`t3/review-t16-spec`，HEAD/base=`ec54cb1d35ff98f4df3629a68c3a5a9a988b1f50`；审核者首尾 clean，无修改/测试/再委派。主执行已通过 thread read 读取完整原报告，不把 completed 状态当验收。

该核对确认三衔接缺口，但指出不应全部上报新架构决策。主执行接受以下纠正，前段为历史建议而非当前暂停边界：

- C 限定为原 Posting、原 Fill 与原已绑定 Policy 确定的 reversal/replacement，属于已授权 T16。无需再次请求用户批准；改变费用事实/政策或允许自由调账才需决定。经济时间与实际记录时间分开。
- A 新独立 Run 方案不要求首轮跨路径共享 Plan，未扩展 PC&R/Approval/Execution 的经济目标。但 Run→path 必须由不可变 Owner 事实确定，在授权提交及消费时核验；State 推进后不得继续以旧 V0 产生新效果。新 Run V0 必须通过正式上游链实测，不向严格旧 DTO 塞字段。
- B 移动加权、现金方向、确认费用、不重复滑点、成本与可卖数量分离可直接实施。资本化、部分卖出舍入/余数、具体 T+1 解锁时刻仍需 TEST 采用。进一步细化建议：买入总成本保留 Execution 原始精度，仅部分卖出分摊取 12 位 HALF_EVEN 并不得超过剩余成本，最后清仓结清；不把原 Fill 费用改成 12 位。T+1 建议下一 OPEN 日 Asia/Shanghai 00:00，缺日历覆盖时 sellability UNKNOWN、阻断新卖出而不伪造日历。两项均未采用。

已向用户发起 A 旧 Fill 处置、新隔离 Run，以及 B 会计/结算细则三项异步采用问题。无回复不代表采用。继续非相依工程：新增 `FillFactReader.read_fill`，复用 FillStore 原有完整冻结输入/历史 Policy/授权/发布/消费链核验，严格 exact ref，只允许已确认正向 Fill 及费用事实供 Portfolio 读取；该读口不指定 PortfolioRun、不重算费用、不改防重身份、不授新执行资格。相应真实 PG 定向测试检验正向读取/非法版本类型或额外字段/拒绝结果不可入账。源码尚未构成完整 T16 候选。

## 非相依读口的定向验证

- `uv sync --locked` 成功，实际解释器 CPython 3.14.7，未改 uv.lock；本 clone 新建 .venv。缓存跨盘 hardlink 回退 copy 是安装提示，不是测试失败。
- `uv run --locked python -m pytest tests/test_target_opening_fill_integration.py -k 'legal_new_grant or late_revoked_missing' -q -W error`：**6 passed, 11 deselected in 76.21s**。[原始回执](evidence/t16-fill-reader-pg-r0.txt)。实际专用 PostgreSQL Owner 链；有正向 Fill、cutoff/late price/revoke/missing/not available 五类拒绝。拒绝结果通过原端口仍可审计，通过新 Fill 读口不能被消费为成交。该批不证明 Linux 或双数据库会话时区验收。
- 三个改动 Python 文件 Ruff check、format check、mypy 均成功；`tests/test_architecture.py` **30 passed in 0.55s**；`git diff --check` 成功。未运行无关全量回归。

当前依然没有 Ledger/State/CAS/Correction 的 T16 实现或验收，没有候选完整两轴审核/远端 CI/PR/Premerge。待用户三项采用回复；未采用前停止相依业务规则与迁移，不将本读口通过当作 T16 通过。

## 用户采用与限定开工声明

2026-10-30 用户直接逐项选择三项推荐方案：A 旧共享 Genesis/Fill 只审计、新 HUMAN/AUTO Owner 独立 Run 与新 Plan/审批/Fill，原防重身份不变、非零状态首轮只读/重建；B 买入 fee+tax 资本化且原始金额精度保留、部分卖出分摊 12 位 ROUND_HALF_EVEN/不超过剩余成本/清仓结余、卖出费扣净款/滑点不另扣/均价派生；C TEST T+1 下一 OPEN 日 Asia/Shanghai 00:00 解锁、缺原 exact 日历覆盖 sellability UNKNOWN 并阻断新卖出、不补造日历、成本独立。此段为采用决定，覆盖前述尚未采用状态；不追改旧记录。

据此开工：仅本 clone 与平台隔离 checkout，Python 3.14/PostgreSQL 18/既有 SQLAlchemy、Alembic、T02 Workflow；Portfolio Owner 新版本化 Run/Ledger/State/CurrentState/回执与 outbox，新表保留旧 T11 历史表及 DTO/reader 行为。Run-path 在授权提交/消费核验，旧 V0 历史读取保持可用，State 变更后旧 V0 不得产生新效果。费用只读 Execution exact 事实；Accounting/Settlement TEST 版本分别固定并随 Run/Posting 记录，不建立新 Policy DSL 或平行审批系统。限定纠错按原 Fill+原政策重算 Posting，追加旧 Posting 的冲销/替代并按完整 Ledger 重建；不是政策重估或自由资产调账。

Sol 保留契约、金融规则、跨 Owner/PIT/迁移/事务/恢复集成。拟委派 DeepSeek High 实现固定规则的纯 Posting/Settlement 局部函数及测试/自修，允许路径限定 `portfolio/accounting.py` 和 `tests/test_portfolio_accounting.py`，不涉及存储/权威写入/事务/审批。主执行核验原差异、测试与原字节整合，模型失败/自修和 Sol 集成问题分别记录。

## 局部包交付与真实归属

B 包实际平台回执：magpie / `auto/deepseek-v4.1-flash[1m]` / effort=high / thinking=true，隔离 worktree `C:\Users\tanghulu\.t3\worktrees\T16-20261030-095500\t3-4ddb3f93`，branch=`t3/portfolio-accounting`，输入 `654eb8bbee4d7b93a4da34761e2b6ffd590f84e1`，产物 `c9cf1533d6af22fba23bc701bd4c5ec44e3434b0`，首尾 clean。原字节整合提交 `329362e`；两白名单文件 Git 对象与原提交相同，后续 Sol 集成未改写两文件。主执行独立复跑70局部+30当时架构=100passed/0.53s。[B原报告](evidence/t16-b-report.md)按平台原文保存；报告自述“无独立链接可提供”不代替平台实际返回的以下真实子会话链接。

<t3-thread://v2/37ccf30f-321a-441e-b13c-5cb64d355e13/thread:delegated-task:command%3Amcp%3Ac60b8cdc-4937-4f99-bc64-f781f6e1fd83%3Adelegate-task%3At16-b-posting-settlement-20261030-01>

B 首次2 failed/68 passed 为参数化测试把方向当持仓数量，另有测试 helper 类型标注自修；均为 B 在白名单内自修，实现逻辑未因失败重写。下列集成、事务、来源恢复及测试 harness 问题归 Sol，不转记 B；底层构建/路由/实际档位/Token/费用/可靠总耗时 UNKNOWN。

## 已实现的最小权威链及兼容边界

入口与合同见 [操作说明](../development/portfolio-accounting.md)。原 T11 `portfolio-genesis` 通过原 T02 定义先创建一个全新 Run；T16 `portfolio-accounting@1` 的 OPEN 再为同一 Run 显式登记 HUMAN/AUTO、两项 TEST Policy 和原 Genesis 引用。登记在首次 Plan 前完成，通过 PC&R 只读 `assert_unused` 拒绝已用于 Plan 的共享历史 Run；共享 Run 资格锁与首次 Plan 发布串行化。新表保留原 `portfolio.runs` 外键；opening envelope 使用原 Genesis fact ID，不产生第二笔现金事实。原 T11 6 表、原 V0 DTO、原 JSON/哈希/保护触发器不改。

Run V0 的兼容读取返回原闭合 DTO，由真实 PC&R→Approval→Execution 生成新 Plan/Action/Envelope/Fill。路径在授权 action/commit/consumption 的原 `_resolve` 重验，经 PC&R 消费 Portfolio 端口；不同路径不得串 Run。共享上游 Research/Decision，首轮各自新 Plan，不改 `effect_identity`，不让同一 Action 换路径再成交。旧共享 Genesis/Fill 只审计，不能隐式登记/迁入或复制为双账。

BOOK_FILL 先在 Admission 和未发布的 commit 前经 Execution `FillFactReader.read_fill` exact 认证原事实/费用，冻结原 Fill 与 exact 日历；随后只写 Portfolio 的 LedgerEvent/Posting、StateVersion、全局唯一 Fill receipt、CurrentState CAS、publication/outbox。EXECUTION_FILL 与 EXECUTION_FEE 分组件保存，费用原始精度保留，ZERO_V1 不再扣现金。不同请求重复同 Fill 只增加请求对账回执，返回同一经济事件与原 State，不再次入账。Rollbacks 不留下局部 Ledger/State/receipt。

旧 `StateRef` 仍只接整数零；新 `PortfolioStateRef` 支持非负整数版本。历史 V0 不更新；State V1+ 是 Ledger+原 Accounting/Settlement 版本的确定性投影，可 exact 读取/完整 rebuild。资格端口持有 Run advisory lock/CurrentState row lock，先于 PC&R head/Approval decision，State 推进后拒绝 V0 继续发布新 Plan/Authorization/Fill。非零状态尚不进入下游新交易，不能将 T14 单 BUY 说成后续 SELL 全链。

CORRECT 只收原 Posting ID、reason、原 Run/Policy/expected version，没有任填金额/余额/新费用字段。Portfolio 按原 Fill+原政策计算 reversal/replacement，追加新事件/State，原 Ledger/Fill/V0 不 UPDATE；原 Fill receipt 始终唯一。已正确的原 Posting 拒绝无意义纠错。晚到经济事实完整按 effective time 重建，必要的旧成本分摊变化以追加 correction 表达；recorded time 独立保留。实际 PG 纠错测试通过真实 Owner 发布注入一个合成旧记账缺陷，再恢复正常实现追加纠错；未造 Fill/State、未直接改历史 SQL、未更换政策，旧错误版本保持可读。纯 SELL 向量只验证算法。

已发布 Ledger 是 Portfolio Authority：历史 status/rebuild/丢 completion 恢复检查冻结认证、哈希、序列、Ledger/Policy、唯一 receipt、State 与 T02 request/attempt/publication/outbox，不重新运行上游 Research，也不恢复新执行资格。未发布新入账必须重新认证 Execution 端口；源不可用时阻断。源端口不可用的已发布历史仍可对账/重建，不把上游当前重算能力混同为已确认账务事实是否存在。未声称旧 Research/PC&R 全链可跨任意会话时区重新计算。

8 个新表为 `portfolio.accounting_{inputs,runs,events,states,heads,publications,outbox,receipts}`，迁移 head/BOOTSTRAP_REVISION=`0020_portfolio_accounting`，总业务表数109。仅 heads 可 CAS 更新，其他新历史表均拒绝 UPDATE/DELETE。旧架构守卫仅为新 adapter 的一个确切只读 `execution.contracts.FillFactReader` 增加白名单；原 T11 下游屏障、执行/订单创建屏障和邻居 infrastructure 依赖屏障保留，新增正反例核验该例外没有普遍放宽。

## 集成失败、纠正与验证原回执

以下为真实独立批次，不能相加冒称一次完整通过；原失败文件保留原字节。原日志可能含 pytest 的 trailing whitespace，不改失败现场以满足文档空白检查。

| 批次 | 实际结果与范围 | 归属及处置 |
|---|---|---|
| [r0](evidence/t16-ledger-pg-r0.txt) | 1 failed/首项停止 | Sol 漏读 PC&R Run FK；改为复用原正式 Genesis，同 Run 显式登记，未削弱旧 FK |
| [r1](evidence/t16-ledger-pg-r1.txt) | 1 failed/首项停止 | Sol 可空 PG 查询参数缺显式整数 cast，补 cast；非业务规则变化 |
| [r2](evidence/t16-ledger-pg-r2.txt) | 6 passed/88.56s | 两路径正式链、并发重复/丢完成、三个事务边界回滚恢复 |
| [类型初轮](evidence/t16-types-r0.txt) | 5 类型错误 | Sol 测试误用 T02 不存在的方法/恢复签名，按真实端口修正 |
| [r3](evidence/t16-integrated-r3.txt) | 7 failed/106 passed | Sol 时区 fixture 参数插错 helper，以及新文件命名/port guard 未按架构归类；修正 harness 和新 infrastructure 目录，准确单 port 例外并加强反例 |
| [r4](evidence/t16-integrated-r4.txt) | 2 failed/117 passed/175.09s | UTC 写入→默认上海跨进程状态源重算失败；未报通过 |
| [r5](evidence/t16-ledger-time-r5.txt) | 2 failed/12 passed/133.61s | Sol 对 PC&R 时间的局部尝试没有解决首个 Research 冻结成员拒绝，未冒称关闭；该尝试及测试已撤掉，未修改旧票历史 |
| [r6](evidence/t16-boundaries-r6.txt) | 1 failed/2 passed/27.39s | Sol 新 OPEN harness 恢复无关失败请求时尚未接完源端口；新 OPEN 通过新 request 的 claim/publish/complete，其他 recovery 用真实接好端口 |
| [诊断r0](evidence/t16-read-diagnostic-r0.txt) / [r1](evidence/t16-read-diagnostic-r1.txt) | 原拒绝栈；修正后的同一已发布原记录 CLI 读取成功 | 仅重启本任务 r5 专用 TEST 库做只读诊断，随后停止；目录/失败事实保留；无凭据输出 |
| [r7](evidence/t16-integrated-r7.txt) | **122 passed in 208.40s** | 当前源码组合验证，详见下方范围；不是完整仓库/远端/Linux 通过 |

r7 包括 UTC/Asia-Shanghai 两种实际事务会话时区×HUMAN/AUTO，两种跨进程 CLI status/rebuild；真实费用非零入账/成本与 T+1；新源不可用时拒绝新入账，已发布状态与丢完成恢复不依赖上游重算；唯一 Fill/不同 key/并发/跨 Run/跨 path；CAS/损坏 head/旧 V0 新资格拒绝；3 个边界回滚再发布；原 Posting 确定性纠错/旧错误版本保留；缺日历覆盖 UNKNOWN；旧共享 Run/Fill 不隐式迁入；新 reference 严格兼容、纯费用/成本/结算/late/negative/重复/序列/Policy 拒绝；新迁移旧101表 columns/constraints/indexes/triggers/rowhash、历史正向 Fill/V0、health/re-entry，以及原 T15/T12 迁移屏障与架构守卫。

Ruff lint/format、mypy（213源文件）当前通过；[提交前检查r0](evidence/t16-precommit-r0.txt)四项曾通过，最终固定候选前再次检查。当前尚无最终候选两轴独审、push、PR 或 exact-SHA 完整 CI/Premerge 通过。T15 合并 CI40988019805 后续实查已 `completed/success`，绑定 `ec54cb1...`，live main 仍同 SHA；该结果仅关闭上游合并 CI 待核项，不移作 T16 证据。

## 当前实际能力、限制及下一步

已有能力是受控 TEST 的“全新 Owner Genesis→隔离路径的新 Plan/Approval/Fill→唯一 Ledger/State→原账本重建/恢复与受限纠错”。示例真实合成事实为8320股×12.005，gross=99881.6、fee=29.96448、tax=99.8816，入账现金=899988.55392、持仓总成本=100011.44608；这些不是用户资产或生产参数。账务忠实记录确认费用，不重估费用或倒改已成交的经济事实。

主要限制：①旧共享 Fill 仅审计，非零 State 后续新交易/完整 SELL/完整 Action Loop 未实现；②所有数据、政策、时钟场景均 SYNTHETIC TEST，真实身份/AUTO/来源许可/资金账户/Strict PIT/完整 OfflineReplay 与投资价值仍 UNKNOWN；③较早上游研究链任意跨 DB 时区重算未证明，本票保留 Ledger 历史独立恢复，未扩大修复旧票。下一最小业务链仅建议研究“非零 State 被 PC&R 新 Plan 消费并重新 Approval”的限定闭环，本轮不启动。

下一已授权动作是固定本候选，按 code-review 技能在实现外隔离开展完整 base→候选 Standards/Spec；修复发现后必要复审，审核通过再 push/创建并立即关联 PR，取得新候选完整 exact-SHA CI、Premerge 后停止等待用户 Merge。模型费用/Token/可靠总耗时 UNKNOWN。无 Merge、清理/归档或其他 Ticket 授权。

## R01 Standards 原发现与主执行修复

首候选=`8b75fbecdb325d7c0cacb569f3922d4f0d242024`；base=`ec54cb1d35ff98f4df3629a68c3a5a9a988b1f50`，完整45文件/3提交。独立 Standards 的原结论为 **FAIL，1项P2硬规范＋1项P3启发式**，不改写为通过。[原报告](evidence/t16-r01-standards-report.md)已按平台全文保存；实际会话 <t3-thread://v2/37ccf30f-321a-441e-b13c-5cb64d355e13/thread:delegated-task:command%3Amcp%3Ac60b8cdc-4937-4f99-bc64-f781f6e1fd83%3Adelegate-task%3At16-r01-standards-20261030-01>，Sol/medium/default，隔离t3-1c601463/branch t3/t16-standards-review，首尾clean，已亲读完整差异/规范/原回执，未重跑测试。

S-01/P2：新增 Accounting CLI 在受理后失败丢失已知Run/Request/Attempt及结构化trace/耗时，违反prebuild02§9日志关联。Sol接受并自行按原Portfolio CLI模式修复：保留单个Runtime和active_claim；命令开始即创建trace与计时；stdout错误回执和结构化stderr共用trace/可得Run/Request/Attempt，记录实际duration和安全异常类型；不输出原异常正文或秘密，最后释放engine。成功输出与账务算法/迁移/事务/Owner写入不变。

新增5阶段诊断测试（admission/before claim/publication/completion/status）：先复现[5 failed红证据](evidence/t16-cli-s01-red.txt)，再验证[41 passed in 1.16s](evidence/t16-cli-s01-green.txt)，含新5项、旧Genesis CLI3项及33架构项。测试检查身份可得性、跨调用trace唯一、stdout/stderr一致、实际耗时、driver/秘密canary不外泄和资源释放；这不是一次新的122项完整回归，也不移用旧SHA的独审结论。

H-01/P3：事件链与命令回执存在局部重复查询/身份检查。作为非阻塞维护建议保留；本轮不为此引入通用框架或扩大稳定账务模块重构。当前Spec R01仍等待原平台完成事件；未因Standards返回而轮询、预设另一轴或创建PR。下一次复核须包含本S-01修复和原报告，针对新固定SHA判定关闭，旧8b75fbe FAIL继续保留。

## R01 Spec 完成与统一新候选复核

原 Spec R01 已返回并亲核：**PASS_WITH_LIMITS，missing/partial=0、scope creep=0、实现逻辑错误=0，无P级发现**，绑定旧 `8b75fbecdb325d7c0cacb569f3922d4f0d242024` 的完整base→候选45文件/3提交。实际Sol/medium、隔离t3-6fd7c51e/branch t3/t16-spec-review、首尾clean；测试全部复用未重跑。全文[原报告](evidence/t16-r01-spec-report.md)与[原简报](evidence/t16-r01-spec-brief.md)保留，Standards[原简报](evidence/t16-r01-standards-brief.md)同时保存，不以摘要替代下一轮上下文。

实际会话：<t3-thread://v2/37ccf30f-321a-441e-b13c-5cb64d355e13/thread:delegated-task:command%3Amcp%3Ac60b8cdc-4937-4f99-bc64-f781f6e1fd83%3Adelegate-task%3At16-r01-spec-20261030-01>。

S-01修复已独立本地提交=`d9c18112d618858c4e43b1ccc1aa3b51671c762a`，仅CLI诊断/新测试/证据；[precommit-r2](evidence/t16-precommit-r2.txt)四项通过。随后仅增补本轮R01 Spec/简报/接续证据，源账务和原122项测试覆盖代码未变化。接下来在同一新固定SHA做R02：Standards亲核S-01关闭，Spec亲核增量无规格回归；明确复用R01完整覆盖与亲核增量的边界，不无故再跑/再审未变的整套账务。当前仍无PR/推送/候选完整Linux CI，不将局部复核或R01 Spec通过当作最终Premerge。
