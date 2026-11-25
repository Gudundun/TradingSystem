# T22 合成行动复盘：本地候选交付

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
