# T22 合成行动复盘：持久化候选与阶段证据

## 初始正式 Main 发布实现及其本地验证

2026-11-25，总调度明确要求沿 IP-6D §4.2–4.3 补齐正式运行与发布。以下是当前候选状态；下方原 artifact 交付完整保留为阶段一记录，不用阶段一缺口描述冒充当前实现。

恢复亲核：同一 worktree/分支，HEAD=`9f716c82142150ba6a50d9efff6026264e7958c8`，clean。历史链为 `aee7c272` → 阶段一 `5fab072f0e221ec82fdf6461168a462fd8a2e991` → 保全实现 `caa18e4` → 总调度兼容补丁 `75f3a6bae69d94a790b0984220f0fcbf00e15f1e` → 迁移保全测试 `9f716c8`。本轮仅继续 Learning、适用测试与交付；新 SHA 见本次本地提交和交付消息。

`LearningStore` 位于 `src/trading_system/learning/publication/infrastructure.py`，复用 Main Operation、AdmissionFreeze、Request/Attempt、lease、恢复与 completion。DECLARE/REVIEW/PROPOSE 均经 `learning.operation@1` / `learning.operation` 受理：

- 准入冻结明确命令、实际 Owner 输入、观察期、三类基线及求值时间到 Learning 输入记录与 CAS；声明还要求在观察开始之前实际发布。同 intake 内容必须一致，不同 intake 不得重复占用同一业务身份。
- 同一 DB 事务形成 Result、Publication、Outbox 与必要的 Horizon Registry；Main 独立复核 lease。重复同 claim 发布返回原权威结果。CAS 残留字节不能证明数据库已发布。
- 权威回读核对冻结输入哈希、重算结果、原声明、Main Run/Request/Operation、Attempt、completion 和 Outbox。发布后恢复读取自己的冻结权威，不重新要求上游当前行动资格；丢 completion 按原 publication 对账。
- Learning 只写自己的结果、Finding、ChangeProposal。Proposal 为 PROPOSED_UNVALIDATED，无 Prompt、路由、Policy、决策/研究方法或成交模型的激活权。

实查修复：阶段 fixture 曾虚构 Fill.mode.execution_mode，真实 Owner Fill 没有该字段；现在核对原 Fill 契约、已知 Shadow 成交模型和 TEST/SHADOW/审批路径，未改变经济行为。另补重复 publish 返回原结果，并强化 readback 的 Main 和时序绑定。五个既有迁移测试仅修正导入排版，不改断言。

迁移保持 `0024_t22_learning_candidate`，父版本 `0023_fill_delivery`，仅新增 Learning 的 inputs/results/publications/outbox/horizons 五表及不可更新/删除触发器。实查只有一个 Alembic head。候选不引用尚未验收的 T20；正式合并顺序由总调度统一线性化。旧结构/表数断言保留，明确增加五表。

总调度兼容补丁已在基线中，**没有重复 cherry-pick**：`75f3a6b` 原样来自 `1a73acb7e87b1c95bbdc7ebe958bbdcb8b61b9de`，仅把 T18-A provision 迁移目标从 head 固定到原支持的 SCHEMA_REVISION=0023_fill_delivery，没有扩大恢复边界。总调度报告旧 Windows contract suite 为 20 passed / 1 skipped / 1 failed，授权 runtime path 的单项失败在同基线复现；这是已报告历史，不计作本轮新回归或动态通过。

### 本轮验证与接续

最终输出见 [持久化候选检查回执](evidence/t22-durable-checks.txt)。实际完成：

- 安全定向回归 **163 passed / 19 deselected**；覆盖正式命令拒绝、稳定业务身份，以及阶段计算、CAS、CLI、架构和受影响规则回归。
- 全库 Ruff、format 检查通过；全库 strict mypy **275 source files** 通过。CLI help 与单一迁移 head 实查通过。
- [标准 CI Owner 集成](../../tests/test_learning_workflow_integration.py) **9 项已收集、动态 NOTRUN**。无需外供预建案例，直接复用标准 CI with_local_env 已 provision/migrate 的 TEST PG，由原 Owner 工作流生成 PDF/Evidence、Fake Model、Research、Thesis、Decision、Plan、Approval、Fill 和 Ledger，再驱动正式 Learning。该文件自身没有 provision、迁移或新资源代码。
- [旧库迁移保全](../../tests/test_learning_migration.py) **1 项已收集、动态 NOTRUN**。它复用既有 CI fixture，本地未运行。

九项 Owner 集成覆盖 HUMAN/AUTO；准入后改变求值时钟仍保留原冻结结果；三基线/四评价与实际费用；重复 intake/publish；已有其他 Run 的 Plan/Fill/booking 错绑无输入/结果；NO_ACTION 不误称 Run 无 Fill；准入后过观察期发布被拒；Outbox 故障整笔回滚后重试；丢 completion、重建适配器且上游暂不可用时恢复；过期 lease 无结果；五表实际触发器拒绝 UPDATE/DELETE。这是已编写且通过收集/类型检查的验收设计，**不是本地动态 PASS**。

中间检查曾发现测试误导入 helper 名、单文件 mypy 缺源码根导致 import-untyped，以及测试尝试使用正式 Ref 禁止的 version=2。已改为实际 helper、项目默认全库 mypy、另一合法 exact object id，最终检查通过；保留会话失败回执，不抹成从未发生。

### 最多三项剩余边界

1. 本地未正向识别授权 TEST PG，未开数据库、未调用 provision、未运行上述 10 项动态测试。正式原子性与恢复结果等待标准 CI 或既有合法环境回执，不能因收集/类型通过解除 T22/T24 依赖。
2. 独立 Standards/Spec、精确 HEAD CI、Premerge 尚未运行；总调度负责后续集成与远端。本轮只做本地候选，不 Push/PR/Merge、不启动下一票。
3. 经济范围仍为一笔同初始 State 的 BYD BUY 或 Decision-only NO_ACTION；原 Plan 净收益、真实策略效果、宽基指数比较、多笔/SELL/正式重评因果归因仍 UNKNOWN 或未实现。

下一成果：总调度读取固定提交及完整 aee7c272→候选差异，执行标准 CI 与独立审核。历史提交和失败/未运行记录保留。本次接续精确总耗时、模型 Token 和费用 UNKNOWN；业务外部 provider/付费调用未发生。

## 阶段一：5fab072 本地 artifact 交付（保留原记录）

日期：2026-11-25，Australia/Perth。状态：**有限本地实现候选；独立 Standards/Spec 未运行，正式 T22 整票验收未声明**。

## 授权、绑定与正式依据

用户在 [正式工程总调度](t3-thread://v2/37ccf30f-321a-441e-b13c-5cb64d355e13/31bae53c-d4d2-46db-8353-d3afeb2f9a2c) 直接批准 T22 的 SYNTHETIC/TEST 实现、测试、本地提交与独立审核。本执行委派仅交本地固定提交，远端及独立审核由主线程处理；不 Push/PR/Merge、不启动 PostgreSQL 集群、不访问私有原件或调用外部模型。

实际主写入子会话：[TradingSystem T22 合成行动复盘](t3-thread://v2/37ccf30f-321a-441e-b13c-5cb64d355e13/thread:delegated-task:command%3Amcp%3Ab6819c1e-a767-4931-893b-80d0eb448ef4%3Adelegate-task%3Ats-formal-20261125-t22-v1)。平台核实 provider=codex、configured model=gpt-6.1-sol，executedModel 元数据为空；harness 自身报告 medium。平台 branch/worktree 与实查一致：

- 目录：`C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-4554c114-7ef590d0e90546f1`。
- 分支：`t3/t22-synthetic-review-learning`，首次干净。
- 平台初始提交意外为 `ba3856753e96d9f878e5bdfa0a29d9144ad733ee`；本任务分支已 `git merge --ff-only` 到指定 base `aee7c272ca5a1419cebaca109e20e5d06724bb41`，未改 main 或其他工作树。提交前 HEAD 仍为该 base；候选 SHA 由交付消息及 Git 提供，避免文档自引用。

开工已核：AGENTS/README/invariants、ADR-005/006、实施入口和开工门、[IP-6E T22](ticket-dependency-graph-v1.md#t22--首个-review--learning-闭环)、[IP-6D §4.32–33](sources/ip-6d-final-spec-user-20261021.md#432-review--learning)、prebuild 01 §5.13 和 02 Owner/契约边界、冻结规范摘录 LA-04 的 Discovery/Validation/Holdout/Shadow 血缘要求，以及 T05/T06/T15/T16 交付和直接端口。前置既有成果以 base 源码为准，本轮未重新声明这些票的正式验收。

## 新增可用能力与最小选择

原 `learning` 只有占位文件。现在可以预先保存版本化 `EvaluationHorizon`，读取同一 TEST/SHADOW Run 的精确 Plan、Decision、Thesis、Research、Model、Fill 与 BOOK_FILL 回执，形成可回读重算的 ReviewCase/ActionDelta，保存 Finding 和不具激活权的 ChangeProposal。复用标准库 Fraction、Pydantic、已有 LocalCAS 和既有历史 Owner 端口；不复制 Fill、不写 Ledger、不新建实验平台、数据库表或迁移。

入口为 `python -m trading_system.learning_cli`，用法及限制见 [操作说明](../development/review-learning.md)。新增 CLI 复用现有 `build_plan_store` 组合根，在显式 TEST 身份下调用历史读取；既有 Owner 读取会获取共享生命周期锁，因此使用一致的普通事务，未设置会拒绝这些锁的 PG READ ONLY。不调用 Owner 的受理、发布、授权、执行或政策激活方法。唯一上游接线是 `AccountingStore.review_receipt`：复用原回执及 Ledger 重建核验后，返回 BOOK_FILL 的原 exact Fill ref。无历史更新。

三类基线分别是：

1. NO_ACTION/HOLD：保持初始持仓和现金，计算这一笔已入账 BUY 相对保持不动的含实际费用增量。
2. Original Plan：原 exact Plan 的计划数量与价格对应的假设毛收益；没有真实原计划执行与费用证据，净增益保持 UNKNOWN。
3. Simple Market Benchmark：原 Plan 引用的、声明时实际可得的 BYD 未复权价格到观察终点的简单买入持有毛收益。仅是单证券市场代理，不冒充宽基指数，不和净收益混成同口径总分。

ResearchQuality、DecisionQuality、ActionQuality、ResourceEfficiency 分开。前两者保留原合成事实及 UNKNOWN，不因上涨变 PASS；Action 只给描述性增量，不宣称因果改善；Resource 保存该次实际 Model call 的 usage，缺 Token/费用不补零，重试全链总成本 UNKNOWN，无未经验证的综合评分。

观察期修订追加新 CAS 字节和前版引用，且前版观察开始后拒绝修订；冻结 Dataset/Snapshot、Experiment、Protocol 与样本用途。声明回执只提供本地 TEST 时钟证据，不是可信时间戳或生产前瞻证明。读取旧结果重算自己的冻结输入，仍不授予当前行动资格。NO_ACTION 必须来自正式 Decision 的明确业务结果；它只评价该 Decision，不以缺 Fill 证明整个 Run 没有其他经济效果。

## 实际验证

最终输出见 [检查回执](evidence/t22-local-checks.txt)。命令为 `uv run --locked ruff check <本轮9个Python文件>`、`ruff format --check`、`mypy`；回归命令为 `uv run --locked pytest tests/test_learning_review.py tests/test_learning_cli.py tests/test_architecture.py tests/test_portfolio_projection.py tests/test_reevaluation_contracts.py tests/test_market_reference.py tests/test_model_gateway.py tests/test_pcr_boundaries.py -m 'not integration' -q`。本轮专属 24 项、架构 33 项通过；连同相关回归共 **154 passed，19 deselected**。ruff、strict mypy（9 个受影响源/测试文件）、format 与 diff whitespace 检查通过。另 `pytest tests/test_learning_owner_integration.py -q` 为 **1 skipped / NOTRUN**，未打开 DB。CLI help 实际运行；CLI PROD 拒绝在读取秘密或开数据库前有测试。

负向覆盖：错 State/Run、Candidate、Action、Fill 及 Model call；错误现金/费用；未来模型/Fill/市场成员；未知行情/可得性/Token；错价格基准/证券/观察终点；事后改 horizon；不完整效果链；将缺 Fill 当 NO_ACTION；禁止激活字段和 ChangeProposal ACTIVATE；失败前不保存 ReviewCase。真实 LocalCAS 的不可变内容、重复同输入同求值时间的相同 key、回读重算与追加修订通过。

实施中首轮静态检查发现新引用缺 import、长行，以及测试字典类型推断不够明确；均已补正后通过。早期检查输出保存在本子会话工具回执，不将其冒充最终绿灯。

## 三项主要限制与下一验收点

1. **正式 PG Owner 全链动态 NOTRUN。** 当前子会话未取得正向识别的现有授权 TEST 连接/原件根；未执行会自动 provision 新集群的既有 integration fixture。上面的 154 项不证明新 `review_receipt` 在真实 PG 发布链上的动态表现。主线程取得既有合法环境后应验证 declare→原 Owner Fill/BOOK_FILL→review→回读，核对无 upstream 经济事实变化。
2. **仅 LOCAL_CAS_ARTIFACT_ONLY。** 没有 Learning 的 T02 Request/Attempt/Publication/Outbox 与数据库唯一权威记录；CAS key 不证明唯一业务发布或可信声明时间。该候选不能被作为正式 T22 已完成或 T24 依赖解除。需要主线程对照完整冻结学习发布/Storage 契约决定并补齐正式发布接线，再独审，不借本次最小 artifact 降低架构要求。
3. **限定一笔同初始 State 的 BYD BUY 或 Decision-only NO_ACTION。** 不实现 SELL、多笔窗口经济重建、正式 Reevaluation 因果归因、真实行情或策略有效性。原 Plan 是预先选择的比较基线，另一个 Plan 与它相比较不证明由原计划重评产生；该因果结论保持 UNKNOWN。

下一可见成果：主线程读取固定提交及完整 base→HEAD 差异后，开展独立 Standards/Spec，明确上述正式发布缺口与真实 PG 验证的处置。质量、人工反馈、授权分开；本候选无独立 PASS、CI、Premerge、Ready 或 Merge 声明。

实际时间：平台开始运行 2026-11-25 06:24:47 UTC，首次收尾实查 06:39 UTC，约 15 分钟，此后仍有检查/交付工作，最终总耗时以平台完成回执为准。模型 Token 和计费 UNKNOWN；没有业务外部 provider/付费调用，不将此误写为 agent 推理零费用。用户实际使用价值未验证。

## R1 时间边界返修

固定 `dd5df85ee3635951066db63323397349a3c7dfd7` 的独立 Standards／Spec 均 FAIL，同一 P1：旧观察已开始时，已提前受理的修订仍可能通过新版延后后的截止。受理快照重建现从权威前版推导原版和新版开始时间的较早者，发布和权威回读共用该截止。集成用例同时覆盖原开始时间和推迟后的新版开始时间，拒绝后确认没有 Result、Publication、Outbox 或新 Horizon 登记，且旧版完整回读。全库 Ruff／mypy 通过，11 项 PostgreSQL 用例仅收集，动态 NOTRUN；原双轴 FAIL 保留。

## 首轮标准 CI 与测试夹具隔离

固定候选 `42dc449b6ce5bab0b2b6daa872e4f92cc21a4133` 的 [quality](https://github.com/Gudundun/TradingSystem/actions/runs/45611242556/job/139195011849) 在首个 T22 HUMAN 用例初始化时报错并提前退出，共 530 passed、1 failed、1 skipped。此前的 T03 用例已在共享 TEST 库为同一文档身份登记另一套合成 PDF。估值测试链试图提交不同字节，证据 Owner 按契约拒绝。该次运行未执行后续 T22 集成用例。

T22 改用估值测试已有的模块级隔离 TEST 夹具及其迁移流程，继续通过原 Owner 生成证据并验证精确迁移版本。返修的真实 PostgreSQL 验证以新提交的标准 CI 为准。

提交 `4a416664f856d882616a5c8013e66e9c105ec5b1` 的 [quality](https://github.com/Gudundun/TradingSystem/actions/runs/45613011374/job/139201126570) 记录 1699 项通过、3 项跳过，10 项正式 T22 集成和 1 项迁移均已执行。独立 Standards 复核随后发现，估值夹具在缺少 `RUNNER_TEMP` 时会落到用户目录并建立 DEV、TEST 两库，记录 FAIL（P2）。

修订改用项目已有的 TEST-only 资源入口，引入同一个 T22 CI 入口供正式集成和迁移保全测试使用。只在标准 Linux GitHub Actions 启用，建库前校验外置 `RUNNER_TEMP`，保留证据隔离与 Owner 正式链。新候选的实际 PostgreSQL 验证待标准 CI。

## T20 与 T22 的合流迁移

T20 候选 `585bd217623e6e712339d56797df5965c8c6656d` 和 T22 候选 `574b05592192e8c8566bdd68d05cbb2bc6bb0883` 的独审及单票 CI 均已通过。两支各自从 `0023_fill_delivery` 起步。合流候选保留已审过的 T20 迁移为 `0024_monitoring_reevaluation`，将 T22 尚未进入 main 的候选迁移定为 `0025_learning_review`，以 T20 为父。T22 独立分支曾使用的迁移身份只出现在隔离候选证据中。启动和 Learning 的版本检查同步到 0025。

两次升级各自核对原表、列、行与已完成 T02 工作流，分别覆盖 114→120 和 120→125，并检查各自的精确新增表集合和重复升级。旧迁移检查继续核对原覆盖范围，排除集合只并入两票明确新增的表。最终健康检查随 T22 升级到 0025 运行。T18-A 的受支持恢复目标仍是 0023。合流版本须以实际 CI 和增量独审另行验收。
