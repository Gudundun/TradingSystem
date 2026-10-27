# T05｜BYD 最小市场参考链交付

## 开工声明（2026-10-27）

本票是本轮直接用户授权任务，无关联 Issue，不创建 Issue。授权编码、TEST、Commit、push、PR、范围内修复及可见独立审核，终点为独立审核后的 PR 等待 Merge 决定。禁止 merge、清理、归档、T06/其他票、生产、交易、冻结架构变更和新增费用服务。

实际 cwd/root/worktree：`C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t05-market-reference`；branch `codex/t05-market-reference`；初始 HEAD/base 与只读 `git ls-remote origin refs/heads/main` 均为 `bc4457c76ac0d71997464eef1651db7ba2d15c7b`。初始 `git status --porcelain=v2 --branch` clean，开放 PR 空。未读取/复制旧主目录 dirty 材料。T3 已核验相同 branch/worktree；主 thread `mcp:93e56fe8-90ab-4b6f-ac85-26dc29d2900e`，codex/gpt-6.1-sol Medium/default；普通顶层任务关联，原生父子不适用，Codex 侧栏同步 UNKNOWN。

直接依赖仅 T02，固定 base 已包含其正式 Workflow；T03/T04 只复用已有 CAS、来源用途和接口，不新增硬依赖。已读取本 base AGENTS、README、invariants、implementation README/final-spec、IP-6D §4.6–4.8/§5.1–5.3、IP-6E/T05/任务图、开工门、ADR-005/006/007、Git 与自主执行 Workflow、prebuild 01/02 对应 Owner/Contract/time/SourceUsage，以及 T02–T04 实际接口与交付限制。历史文档中的进度快照不替代 live main。

允许路径：`src/trading_system/de/market*` 或窄子目录、migration 0005、`tests/test_market*`、`tests/fixtures/t05_market_reference/**`、本票开发说明、本交付与 `evidence/t05*`；必要 CLI 装配、health revision、表数/architecture 最小适配。0001–0004、Owner、历史原文和旧证据不改。

最小闭环：D&E 版本化 Instrument/Rule/Calendar/DailyBar，经 T02 正式事务发布精确 PIT MarketSnapshot；仅显式来源与可得证据，Decimal/货币/量单位/时区分离，修订追加、不变更旧输入；无调度器、策略或交易引擎。复用现有 PostgreSQL/LocalCAS/SourceUsage/精确 Ref/Workflow/lease；不新增服务和供应方 SDK。

验收：真实 PG TEST 空库、0004 增量、重复迁移及旧身份保留；合成正式 Workflow 全链；日历/停牌/缺失区别；Decimal/单位/未复权；重复/修订/旧 snapshot；未知与未来可得/cutoff/来源用途/CAS 拒绝；事务失败、恢复、lease 和实际锁等待时间边界。独立审核针对完整 base→固定候选 HEAD，只读，不安装/重跑/写入/委派。

## 供应方前置与 UNKNOWN

本 base 未找到已批准的行情供应方。只读官方调研后有条件推荐 Tushare daily；实际账号免费权限、逐用途许可及用户选择尚待确认，接入相依暂停，先完成供应方无关的 Port/合成工程。没有注册、购买、行情抓取或模型外送；不将 synthetic adapter 称为首个实际 Adapter 或完整 T05。

2026-10-27 官方资料：

- [daily](https://tushare.pro/document/2?doc_id=27)：未复权，停牌无数据，vol 为手、amount 为千元；有免费试用积分门槛。入库时间窗口不是逐条历史可得性证据。
- [权限费用表](https://tushare.pro/document/2?doc_id=290)：120 积分对应非复权日线 0 元；不证明用户账号已满足权限，不承诺未来费用不变。
- [用户协议](https://tushare.pro/document/1?doc_id=409)：账号与使用限制仍需按实际接入方式核实；免费不等于任意保存、加工或分发许可。
- [Baostock 官方 API](https://www.baostock.com/baostock/index.php/Python_API文档)：本次仅返回 `×`，接口稳定性/当前许可未核实，不采信第三方摘要定型。

真实 Instrument/Rule/Calendar/行情、许可、实际供应方、历史 Strict PIT、生产与实际使用价值 UNKNOWN。T04 真实 PDF/用途/真人 Verification/Gate A/Strict PIT/价值 UNKNOWN 原样继承，不从其工程 PASS 推导本票真实业务 PASS。规则 fixture 明确 SYNTHETIC，绝不作为官方事实；不硬编码现实涨跌幅、手数或周末休市。

停止条件：冻结边界冲突、来源/时间证据不足、费用或真实服务权限不明时只停相依部分；完成本票工程 PR/独立审核后停止，不 merge 或启动下一票。

## 分工与可见窗口

| 自然可验收开发包 | 主责与实际平台配置 | 状态/整合 | Commit/证据 |
|---|---|---|---|
| 市场对象/Port/Workflow 快照及 PG 边界 | 主窗口 codex/gpt-6.1-sol Medium/default | 已实现/验证，R01修复仍属此包 | 9e69094；后续修复见下 |
| 自足合成 fixtures 与载入一致性测试 | S01 magpie/auto/deepseek-v4.1-flash[1m] high/thinking=true | 完整diff核验、18项复跑、无重写 | 原4e377ab→精确整合94e981c |

[主窗口](t3-thread://v1/mcp:93e56fe8-90ab-4b6f-ac85-26dc29d2900e)；[S01](t3-thread://v1/mcp:8e730842-3b2e-43e5-ac14-7faebdd13b0c)；[总调度](t3-thread://v1/a4b4bd32-c462-4592-87e0-ff1b34adda3d)。均可用 T3 定位；原生 Codex 侧栏可见性 UNKNOWN。审核待候选 HEAD 后新开窗口，另列不入开发包分母。未完成时已完成包占比 UNKNOWN，不代表 Token/耗时/实际贡献；真实后端、用量、费用和可靠总耗时 UNKNOWN。

## 候选工程交付与证据

新增可用能力：合成 Instrument/Rule/Calendar/Bar 经既有正式 Workflow 持久形成精确 MarketSnapshot；相比 T04 新增版本化市场事实、显式日历和行情 Port、未复权/分析派生隔离、供应方修订追加、市场与系统两类 PIT 工程检查。入口/契约/复现见[开发说明](../development/market-reference.md)。五张 D&E 表采用 0005 追加迁移；没有改 0001–0004、T02/T03/T04 Owner/Contract 或依赖锁。必要装配仅 CLI、health revision 和表数断言。

最终相关检查（候选代码，待独立审核）：[完整原始回执](evidence/t05-engineering-tests.txt)，`uv run --locked pytest tests/test_market_reference.py tests/test_market_reference_fixtures.py tests/test_market_integration.py tests/test_architecture.py -q -s`：**74 passed / 37.79s，exit 0**（14 value/Port、18 S01、23 PG/CLI、19 architecture）。Ruff check/format、mypy 与 diff --check 通过，静态回执另存。没有无关全量重验 T01–T04。

PG 证据包括：新 TEST 空库→head、0004 上实际形成 T02/T03/T04 发布→0005→重复迁移后的身份/内容保持；合成四类对象→正式 Snapshot；重复输入/精确修订和旧 Snapshot 不变；修订后数据不能进入旧 MARKET_AVAILABLE cutoff；unknown/future available、system cutoff、kind/rule/validity 拒绝；停牌/缺失/休市区分；分析复权拒绝交易用途；原件/用途/可得依据损坏阻断；ingest/freeze Outbox 前事务失败无部分 Authority；发布响应丢失由 T02 对账恢复；真实 Outbox/identity 锁等待后保存的 system_available_at 不早于释放、等待时 cutoff 拒绝；跨 lease 等待整体回滚。无新增核验候选 TTL，故没有照搬 T04 的 TTL 机制。

S01 的原 Commit `4e377ab2a43b2f89757899ea5205e6be386cf08a` 经完整 diff/路径核验，cherry-pick 为 `94e981c`。未修改其六文件，主线复跑 18 项通过；六案例另由 Sol 在正式 PG 链映射，3 发布/3 因 unknown/late availability 阻断，NULL turnover 保持 null。S01 原运行和主线复跑分别记录，不将自足 fixture 测试当生产 PIT 验收。

开发中失败如实保留：初次 PG 装配读取了错误的 T03 `results` 字段（正确为 evidence），遗漏 T02 definition 注册导致旧运行 PENDING；修正测试装配后暴露主线 inspect 使用不存在的 q.ordinal，改为实际 q.id。三轮失败在本主窗口 T3 原始工具记录；未写成原始失败文件，不假称有独立红灯证据。最终 74 项覆盖相同路径并通过。无供应方/模型/路由回退，无历史文件覆盖。

当前两个开发包均完成主执行核验：Sol 1/2（50%），DeepSeek 1/2（50%）；所有主链编码、S01 生产映射和普通修复属原 Sol 包，不拆微操作刷数量。DeepSeek 包无整合重写；S01 Commit 的协作署名不作为实际模型证据，实际配置以平台返回为准。独立审核另列。比例不代表 Token、耗时或实际贡献，真实后端/用量/费用/可靠总耗时 UNKNOWN。

质量：合成工程候选测试通过，独立审核待进行。人工反馈/实际价值未验证。授权：已覆盖 Commit/push/PR/范围内修复；未授权 merge、真实服务注册/费用、清理、归档、下一票。供应方选择问题尚待用户决定；当前真实接入仍暂停，本票完整业务完成不宣称。最多三个主要限制：真实供应方/许可/规则/日历/数据及 Strict PIT 未证明；当前只支持单标的 SYNTHETIC TEST；Outbox 无下游消费，不能形成交易/账务或投资能力。

## R01 FAIL、实际红灯与最小修复

候选 `9e690946f3000d3cc96611b2b2b98a145249bab5` 已 push 并立即 link [PR #23](https://github.com/Gudundun/TradingSystem/pull/23)。[R01 可见窗口](t3-thread://v1/mcp:d9cb6386-34f9-4958-af9b-55a26069b444)，runId `run:thread:mcp%3Ad9cb6386-34f9-4958-af9b-55a26069b444:ordinal:1`；平台返回 codex/gpt-6.1-sol、reasoningEffort=medium、serviceTier=default；实际 worktree `C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t05-r01-independent-review`、同名分支，开始/结束 clean、固定 HEAD。普通顶层关联，不是原生子节点。[原始简报](evidence/t05-review-original-brief.md)与[完整原报告](evidence/t05-r1-report.md)保存；主执行已读取平台完整最终报告，不用聊天状态替代验收。

Standards=FAIL、Spec=FAIL：F1/P2 是 known→unknown→earlier-known 可以绕过相邻版可得时间检查；F2/P2 是 future DATE+availability=null 未拒绝，且日期直接 `.date()` 受时区表示影响；F3/P3 是锁等待反例的其他成员在 cutoff 后创建，不能单独证明目标 Bar。主执行接受三项，原先 74 passed 和两项 CI SUCCESS 不能关闭发现。R01未重跑测试/安装/写入/委派，真实供应方缺口本身不作为工程FAIL。

先在未修正的 9e69094 代码上增加三个正式 Workflow 反例，实际 **3 failed / 14.52s，exit1**：[完整红灯](evidence/t05-r1-red-time-boundaries.txt)。F1预期改价倒入旧边界被拒却未拒；F2未来DATE未被恢复阻断、等价UTC表示被错误阻断。没有把静态推导冒充运行反例。

Sol 最小修复仍在原包：F1 对整链已知可得时间取下界、禁止来源版本复用；unknown 不清空历史下界且仍无 MARKET_AVAILABLE 资格。证明补充与改事实分开，当前明确拒绝 provenance-only 资格晋升，原 unknown 不变；不伪造可得/观察时间。F2 保留 DATE，新增可选显式来源日期时区及 CAS 依据，未知阻断；在有据时区按日期范围比较当前/观察/available，不补午夜。同一时刻用 UTC/+08:00 一致。新依据全为 SYNTHETIC 声明，未加入真实金融规则默认值或新官方事实。F3 在等待前准备其他成员，等待反例只替换目标 Bar，并用相同输入的晚 cutoff 成功作正对照。

新字段读取保留原 CAS 实际 JSON，不向旧原始成员补 optional 字段；新增兼容用例验证旧形状成员可发布/冻结且原内容保持。0001–0005、T02 runtime、真实服务/费用/模型路由无改变。上述修正后先跑 [8项目标复验](evidence/t05-r2-targeted-tests.txt)：8 passed / 11.71s、exit0；完整受影响集与新固定 SHA/R02结果继续在下方追加。R02必须新可见窗口，完整base差异+R01原报告/回复/未决项，不续用R01。当前不宣称F1/F2已独立关闭。

完整受影响复验：[t05-r2-checks.txt](evidence/t05-r2-checks.txt)，同一正式命令 **80 passed / 51.36s、exit0**（新增6项真实PG边界，其他成员与S01路径仍覆盖）；[t05-r2-static.txt](evidence/t05-r2-static.txt)的Ruff check/format、mypy均exit0，diff --check通过。没有因文档收尾重复全量测试。F2两项修复后测试增加显式SYNTHETIC日期时区依据，红灯原代码尚无该字段；原始红灯与修复后证据分别保留，不伪称原代码已经支持此新证据字段。F1/F3相同触发/正反对照在新代码上复验。

最后自检将兼容原 payload 的 CAS 读取明确放到 system_available_at 取时之前，避免新兼容读取晚于记录时间；仅这一步顺序调整，再复验锁等待/旧形状兼容四项，见 [t05-r2-final-time-checks.txt](evidence/t05-r2-final-time-checks.txt)。其余有效 80 项证据复用，无关全量未重复。

修复 Commit `4616d28ada9dc0bcf23fa2d636e5c471e2ed4966` 已 push/重新 link PR23。暂存新增原始回执后，`git diff --cached --check` 实际报告 red 回执两行 pytest 原始尾空格、R01原报告末尾空行；此前未跟踪文件没有进入普通 `git diff --check` 的检查范围。这里更正“整体 diff --check 无例外通过”的含义：代码/测试/说明通过；两份原始证据保留原样，存在这三处纯空白例外，不静默修剪或改写历史。Ruff/mypy/实际测试结论不受影响。独审应核对原始证据并保留此限制。

## 最终独立工程结论与停止点

[R02可见窗口](t3-thread://v1/mcp:93ae1f14-c143-4f45-99e5-c6c61058b29c)针对完整 `bc4457c76ac0d71997464eef1651db7ba2d15c7b → 2e968692173cd8853b897b61a4a0de464217800a` 28文件差异独立只读复核；[完整原报告](evidence/t05-r2-report.md)、[R02原简报](evidence/t05-r2-review-brief.md)保存。平台返回 codex/gpt-6.1-sol、reasoningEffort=medium、serviceTier=default；runId `run:thread:mcp%3A93ae1f14-c143-4f45-99e5-c6c61058b29c:ordinal:1`，实际 worktree `C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t05-r02-independent-review`、branch `codex/t05-r02-independent-review`。主执行已回读完整报告，并独立核验其结束 HEAD=2e96869、clean；普通顶层关联，不是原生父子，Codex桌面侧栏同步仍UNKNOWN。审核没有安装/重跑/写入/再委派。

**Standards=PASS_WITH_LIMITS、Spec=PASS_WITH_LIMITS；F1/P2、F2/P2、F3/P3全部CLOSED，无新增P0/P1/P2/P3。** 主执行对照实际整链下界、DATE显式证据与日期范围比较、F3唯一目标成员正反对照及原始红/绿回执后接收。R01 FAIL与旧74项证据保留，不能改写成一次通过。R02结论仅为已批准TEST/SYNTHETIC工程范围，不是原IP-6E整体T05业务完成。

受审2e96869上两项quality CI SUCCESS（runs `40440899085`、`40440894954`）；PR23 OPEN，GitHub reviews为空。本聊天独审未写GitHub Review。最终收尾只保存R02报告/brief、更新本交付/PR说明，不改src/tests/migrations/依赖，不重跑有效测试或新开文案审核。最终Commit后核对 `2e96869..HEAD` 仅文档，并主动报告总调度；新文档push的首次CI状态另按实际交接，不主动轮询。

最终开发包：Sol 1/2=50%，DeepSeek 1/2=50%，S01六文件精确整合无重写；修复/生产映射均在原Sol包内。R01/R02独立审核另列不入分母，Commit/合并/微操作不刷数量。实际配置与真实后端、Token、费用、可靠总耗时及贡献率是不同证据，后者全部UNKNOWN。

新增工程能力和入口见开发说明与 `system market-submit / market-status / market-resume`。最多三项主要限制：①实际供应方/逐用途许可/真实Instrument、规则、日历、行情和Strict PIT/价值未证明，整体T05未完整完成；②仅单标的TEST/SYNTHETIC，availability-only/provenance-only资格晋升明确不支持；③Outbox只有持久发布，无consumer、交易/账务或生产运行能力。T04真实PDF/真人Verification/GateA等UNKNOWN不变。

建议：可以仅作为合成市场参考链工程候选提交用户决定Merge。无Merge授权，不执行merge；不清理/归档/删除窗口、branch、worktree或旧证据，不启动T06/其他票。当前任务达到“通过独立审核的PR等待Merge决定”的授权终点，文档收尾完成后停止。

## R02之后的直接供应方决定（当前状态）

用户随后明确“有条件选择 Tushare；仅现有免费权限并先核实许可”，并要求继续。此后当前状态为 **Tushare daily已条件选择；实际账号免费权限与逐用途准入未满足**，上文“供应方未定”是此前历史状态，不再作为当前结论。[逐用途官方只读核对](evidence/t05-tushare-usage-check.md)已完成：公开免费权限表和本地入库教程提供部分依据，但服务协议的个人非商业查看/账号限制与本项目版本保留、确定性规范化、代理执行的完整用途之间尚有未证项目，账号当前免费资格也UNKNOWN。

没有把缺口推定为禁止全部个人研究，也没有当成许可通过；未请求token、注册/付费、安装SDK或调用真实行情。只暂停实际供应方绑定/接入；本次仍以受审合成工程的文档收尾和PR等待Merge决定为终点，不扩展R02审核结论。最终限制第①项相应更新为“供应方已条件选择但许可/权限/真实输入仍未证明”；availability-only不支持、Outbox无consumer、整体T05未完整完成及所有真实业务UNKNOWN继续保留。
