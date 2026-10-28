# T08｜Evidence 到 Research Assessment

## 直接授权与开工范围

2026-10-28 用户直接授权本窗口完成 T08：基线核对、最小拆分、实施、集成测试、Commit/Push/PR、独立审核及修复复审，最终等待用户 Merge。无关联 Issue，不建 Issue。禁止自动 Merge、真实服务/业务外送/额外费用、改冻结架构、清理历史和启动 T09。

主窗口 [T08｜Research Assessment 主执行｜Sol](t3-thread://v1/mcp:c4ec0bd4-880c-4c96-875c-c59b14787737)，总调度 [TradingSystem总调度窗口](t3-thread://v1/000ff54b-eb7b-483d-82ec-22d819dcd53a)。平台实际绑定 `C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t08-research-assessment`、branch `codex/t08-research-assessment`，开始 clean。实际 provider `codex`、model `gpt-6.1-sol`、reasoningEffort `medium`、serviceTier `default`；普通顶层任务关联，无原生父子关系。

基线 HEAD / origin/main / live main 均 `7a40b964c71214d5e6683abec3295189f6ca76d1`。T04 merge `bc4457c76ac0d71997464eef1651db7ba2d15c7b`、T06 merge `fdc93a1bc108b209b51e5d445e84e08ec1760a95`、T07 merge `5583c6cb54d329f428b51a3107e5b1ecef6956a5`。旧 E: main 工作区不作写入。

实际读取 AGENTS、README、invariants、ADR-005/006/007、project-coordination、Git/Issue 自主工作流、implementation README、正式 IP-6D §4.10、依赖图 T08、code-start-gate、prebuild 01 §5.2 / 02 Owner 与 Contract、T04/T06/T07 交付及最终原审查。规划 PASS 不作业务验收；原 Detailed acceptance checklist 仍待细化，本票最小验收来自直接任务与上述正式边界。

## 必要性与最小闭环

现有 research 仅预留目录；T04 已提供 Frozen Context，T06 已提供 Fake Gateway，T07 已提供精确 Policy 评估。新增 Research Application 将这些正式输出绑定并发布自己的 Authority；不另建 Agent、调度器或事实源。

最小路径：精确合成 Context 与 T07 Policy 评估 → 冻结 T06 模型输入 → 本地 Fake 候选输出 → Research 冻结实际 InputSnapshot → 逐字段确定性证据核验 → 原子 Assessment/Claims/EvidenceRefs/Unknowns/Contradictions/补充请求发布。模型候选永远不具 Authority，事实陈述由合法字段和值生成，不接受自由文本附引用晋升。解释缺口和事实缺口仅形成正式请求记录，T08 不执行补充来源或下一任务。

最小验收包括 Context 外/错版本/错值/自由断言拒绝、空值与零/false 区分、矛盾不晋升、时间与 Policy/模型/Context 精确绑定、失败恢复及重复发布防护、旧历史可读重放、空库/增量迁移和旧表数集成、静态及架构检查、固定 base→HEAD 独审。运行仅 SYNTHETIC/Fake TEST；真实 BYD、Provider、政策签认、Gate A、Strict PIT、投资价值均 UNKNOWN。

## 当前接续

已完成开工核对、实现与初轮验证；主线负责契约、Owner 适配、证据核验与恢复。实际入口和边界见 [操作说明](../development/research-assessment.md)。尚未宣称独立工程验收或业务完成。模型实际下游路由/Token/费用/可靠总耗时 UNKNOWN。

## S01 委派、接收与集成

[T08-S01｜Fake 候选响应｜DeepSeek](t3-thread://v1/thread:delegated-task:command%3Amcp%3A054a273a-321c-487e-bc8a-9183b66ea69a%3Adelegate-task%3Abb271e82-4337-4f45-bc35-7eb7de412497) 是平台实际原生 subagent；与主窗口和总调度之间的普通顶层关联分别记录。`delegate_task` 输入 `179db363f53b51a5964f6c30410604ccac7d1bb8`，isolation=worktree。工具实际回执 provider=`magpie`、model=`workbuddy/deepseek-v4.1-flash[1m]`、effort=low、thinking=true；下游实际路由/参数/费用仍 UNKNOWN。

实际 worktree `C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-af525669`，branch 初始 `t3/af525669` 后平台显示 `t3/t08-research-fake-adapter`，HEAD 输入一致，起止 clean。委派限定 `model/fake.py` 和 `tests/test_research_fake.py`。产物 `b56e49421557e15c300d7c34ba7b7ce450acb00b`，主线逐项核对后 cherry-pick 为 `3738120`；Fake 实现原样接收，无接管重写。[原始完整报告](evidence/t08-s01-report.md)保留 37 新测试通过、组合 96 pass/4 fail、两处测试自身断言修正及白名单边界。

四个旧测试失败由主线新增 FakeMode 后旧 helper 默认输入/集合未适配引起；Sol 最小修正 helper 为该模式提供合法研究 envelope，并补精确模式集合，继续遍历所有模式，没有删/跳过断言。主线复跑三文件 100 passed / 0.63s。S01 源实现无纠正，集成适配计主线原开发包。

## 实现及阶段验证

新增 Research Application 的确定性字段/值核验、精确事实模板、Unknown/矛盾与正式补充请求；Owner 端口位于 D&E/Model/Governance 各自 infrastructure，由 composition root 注入，业务模块不读取其他模块内部实现。实际模型输入和结果都与原 Context/Policy 对账，拒绝只在模型输入里伪造的合法外观；ResearchInputSnapshot 独立不可变。正式 Claim 保存 EvidenceRef、期间、单位、精确值及源页/文本片段。

迁移 `0008_research` 只新增 snapshots/assessments/publications/outbox 四表与 append-only 触发器；旧两个总表数断言均由44更新48。没有改旧 migration、T02 Workflow 或冻结 Owner。补充请求内嵌于 Assessment、绑定精确 refs，Outbox 原子发布但未实现 consumer。

初轮实际结果：16 真 PG 集成通过（33.48s）、331 非集成通过（4.96s），Ruff/format/strict mypy 通过。后续补齐 CLI submit/resume 与真实租约过期前无发布的重启恢复，最终固定版本证据另附，初轮结果不冒充最终 SHA。

开发期失败保留在本主窗口 T3 activity：首轮架构守卫拒绝 Research 引用 D&E 私有 verified_contracts，已改为 Research 公共 EvidenceRef DTO；初轮静态行宽/导入与测试 logger/revoke API 适配已修；真 PG 第一轮 `_safe(model)` 因合法 usage 的 input_tokens 字段名被通用脱敏器误判，改检查序列化回执中的秘密值，模型原输入仍作完整检查。不是放宽秘密/证据边界或真实服务故障。

下一步完成最终固定版本的集成/静态回执、Push/PR、独立 Sol 完整 base→HEAD 审核及必要修复复审，最终等待用户 Merge。未触碰旧主目录、未真实业务调用、未清理/归档、未启动 T09。

## 固定候选全套检查与测试修正

固定 `68a914031ab67e3655c1659c5f4a15ec7272ad91` 的 [完整原始回执](evidence/t08-fixed-checks.txt)：Ruff/format/mypy exit0；真实独立 TEST 空库全套 **465 passed / 1 failed / 191.53s，exit1**。旧票及两个48表断言通过，唯一失败为新增重启恢复测试提前断言 SUCCEEDED。T02 recovery 第一次把过期且确认无发布的 Attempt 记 RETRYABLE_FAILURE，下一 tick 才进入 READY；测试原来省略首轮对账。主线只补显式 recover 并断言中间 RETRYABLE_FAILURE，不改 T02/Research 实现、预算或降低最终结果断言。失败证据和保留的 TEST runtime 不清理。后续固定新 SHA 做受影响 Research 集成与静态/precommit，未变的其余465项按68a9140证据复用；PR CI 另绑定自己的完整 SHA。

修正固定 `2cd0b99455c4faa6046acef4cb5bef9f8bbc138d` 的 [复验回执](evidence/t08-recovery-fixed-checks.txt)：**166 passed / 49.93s，exit0**，包含 Research 全部17项真 PG、30项纯核验、Fake新旧模式及Architecture。Ruff/format/strict mypy 和全部 precommit 均 exit0。该修正与68a9140的 src/migrations 树完全相同；tests仅上述三行恢复测试适配。后续封存只增加文档/原始回执，不冒称受测 SHA 等于封存 SHA。远端 PR 与独审状态后续单列。

## PR 与 R01 原始发现

已按授权 Push 并创建、立即关联 [PR #27](https://github.com/Gudundun/TradingSystem/pull/27)。R01候选 `80e329bf7da1da296986ab34012dbfc146937824` 的 PR CI `40607726266` 和 push CI `40607717913` 均实时核实 SUCCESS；独审仍发现组合恢复缺口，CI 不替代独审。

[T08-R01｜固定SHA独立审核｜Sol](t3-thread://v1/thread:delegated-task:command%3Amcp%3A054a273a-321c-487e-bc8a-9183b66ea69a%3Adelegate-task%3Ae291dbc2-a003-4572-a396-58375d0cd73b) 原生subagent，实际 codex/gpt-6.1-sol、medium/default，worktree `t3-6d370910` / branch `t3/t08-readonly-review`，起止clean、固定80e329b，完整base差异5提交/24文件；未重跑、未写入、未再委派。[完整原报告](evidence/t08-r1-report.md)已由主线全文读取和核对，Standards PASS / Spec FAIL，仅F1/P2 OPEN。

F1：发布已提交、completion丢失后Policy撤销，Research.validate先按当前撤销资格拒绝，T02到不了已提交Publication对账分支。主线认可并在80e329b生产代码加组合测试，真实PG红灯 **1 failed / 12.72s / exit1**；[原始红灯](evidence/t08-r1-red-revoked-recovery.txt)保留，新增测试不冒称旧HEAD本来含测试。

最小修复仅Research.validate：同事务查到该精确输入snapshot已有匹配Assessment/Publication（含相同completion）后，才用historical模式完整核验Context/模型/Policy/CAS，供T02恢复原发布；无既有发布仍当前资格，新publish路径仍默认当前资格。不改T02、Governance撤销规则、迁移或历史。组合测试同时断言原结果身份、Workflow成功、未发布任务仍阻断、Assessment/Publication/Outbox/模型调用数不增加。下一步固定SHA验证及新R02审核；本段不预先宣布F1关闭。

固定修正 `4351b71a842c7bed79664aff28b8eae6e6807076` 的 [完整复验](evidence/t08-r2-fixed-checks.txt)：**67 passed / 39.34s / exit0**（18 Research 真PG、30纯核验、19 Architecture），Ruff/format/strict mypy/precommit全部exit0。组合恢复实际 run=`5c39790e-2ec1-4e09-a9e4-febe6e523a83`，原Assessment=`69e6d9cf-473c-4699-ba6f-e99d00956e3b`，恢复SUCCEEDED；四项数量 `[9,9,9,12]` 前后相同。原Fixture/模型相关167项不被宣称本轮重跑；未变Fake及旧票复用原证据，最终全套CI按新SHA核实。
