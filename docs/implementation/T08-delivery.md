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

已完成开工核对；主线负责契约、Owner 适配、证据核验与恢复。接口冻结后委派一个独立 Fake 候选输出包，实际平台回执及测试后续追加。尚未宣称工程验收或业务完成。模型实际下游路由/Token/费用/可靠总耗时 UNKNOWN。
