按照 `to-tickets` 的要求，我把 IP-6D 从“横向工程任务”重新压缩成 **24 个 tracer-bullet tickets**。每张票都应能在一个新的 Codex 上下文里完成，并产生独立可验证结果。

**IP-6E 当前状态：DRAFT — 等你确认 ticket 粒度和 blocking edges，尚未发布。**

1. **T01 — 可运行的项目 Bootstrap**  
   **Blocked by：** 无。  
   **交付：** 从空仓库得到可安装项目、DEV/TEST PostgreSQL、Alembic、Typed Config/Secret、Clock、结构化日志、基础 CI/Architecture Test，以及可执行的 `system health`。完成后仓库第一次“可运行且可验证”。

2. **T02 — Durable Workflow 最小闭环**  
   **Blocked by：** T01。  
   **交付：** 一个 CLI 发起的测试 Operation 能完整经过 `WorkflowRun → Request → Attempt → Result → Publication/Outbox`；具备 lease、retry、幂等和启动恢复扫描。以后所有正式业务 Slice 都通过这套 Runtime，而不是临时脚本。

3. **T03 — BYD 原始公告进入 Evidence Authority**  
   **Blocked by：** T02。  
   **交付：** 人工提交 BYD 2026Q1 PDF 后完成 Source、SHA-256 CAS、RawArtifact、Evidence metadata、Lineage 和 publication；重复提交不会制造第二份 Authority。

4. **T04 — BYD 财务字段形成经过核验的 PIT Evidence**  
   **Blocked by：** T03。  
   **交付：** Narrow Financial Evidence Extractor 提取约定六类信息，确定性校验后经人工 Verification 晋升为 Structured Evidence；深交所/巨潮来源关系正确表达，并能冻结准确 `ResearchContextRef`。抽取失败、未披露和 NULL 不混淆。

5. **T05 — BYD 最小市场参考链**  
   **Blocked by：** T02。  
   **交付：** 002594.SZ 的 Instrument Master、TradingRuleProfile、TradingCalendar、DailyMarketDataPort 和 PIT MarketSnapshot 可以完整运行。首个实际 Adapter 在实施该票时选择，但业务 Contract 不绑定供应商。

6. **T06 — 可追踪的 Model Gateway 调用**  
   **Blocked by：** T02。  
   **交付：** 业务可以通过唯一 Model Gateway 发起一次版本化 Prompt 调用，获得 ModelResponse，同时记录 input snapshot/hash、Provider/Model、Token、成本、延迟和失败信息。Fake Provider 支持 CI；首个真实 Provider 作为部署选择接入。

7. **T07 — Minimal Governance 可执行 Policy**  
   **Blocked by：** T02。  
   **交付：** PolicyFamily/Version/Snapshot/Evaluation/ActiveHead 能运行，并首先证明 `InvestmentScopePolicy` 可确定性地区分允许与禁止标的；Policy Snapshot 能被 Workflow 冻结和重放。

8. **T08 — Evidence 到 Research Assessment**  
   **Blocked by：** T04、T06、T07。  
   **交付：** BYD Frozen ResearchContext 经正式 Research Application 形成 Assessment、Claims、EvidenceRefs、Unknowns/Contradictions；模型不能把 Context 外事实直接写成正式结论。

9. **T09 — Thesis 与 Valuation Variant A**  
   **Blocked by：** T08。  
   **交付：** Research Assessment 可形成 Thesis，并走完整 `ValuationRequirement` 分支；`REQUIRED / NOT_REQUIRED / BUSINESS_NOT_ESTIMABLE` 的业务语义及 FORMED Result 规则均得到验证。

10. **T10 — DecisionProposal / NO_ACTION**  
    **Blocked by：** T09、T06、T07。  
    **交付：** Thesis/Valuation 能产生正式 `NO_ACTION` 或 `DecisionProposal + PortfolioCandidateHandoff`；Candidate 携带完整候选投资语义，但 Architecture Test 明确证明 Decision 不能创建 PortfolioPlan。

11. **T11 — 正式 Genesis Portfolio State**  
    **Blocked by：** T02。  
    **交付：** Portfolio Owner 创建 SHADOW PortfolioRun，以 **100 万元人民币** Genesis 事实形成最小 Ledger 与 `PortfolioState V0`，并可以通过 reducer 重建。正式业务不再使用 Fixture 冒充 State。

12. **T12 — Candidate 到 PortfolioPlan**  
    **Blocked by：** T05、T07、T10、T11。  
    **交付：** Governance 扩展 PortfolioConstraintPolicy；PC&R 消费 Candidate、Market、Genesis State 和 Policy，通过确定性约束闭包发布原子的 PortfolioPlan/Actions，并执行 ExpectedBaseVersion 检查。PC&R 是唯一 Plan Owner。

13. **T13 — Human/Auto Approval 到 Authorization**  
    **Blocked by：** T12。  
    **交付：** CLI 可显示并处理 APPROVE/REJECT/DEFER/REQUEST_REEVALUATION；Auto Gate 同时存在但路径独立。APPROVE 产生精确 AuthorizationEnvelope，其他决定不产生授权；Operator、expiry、revoke、Policy 和 Action binding 均可审计。

14. **T14 — 合法 Shadow Execution Fact**  
    **Blocked by：** T05、T13。  
    **交付：** Authorization 可通过版本化 ShadowExecutionModel 在“下一个合法交易日开盘价”形成 Shadow Fill/Execution Fact；费用模型、ZERO_V1 滑点、无价格不成交、Action expiry、Market Price Ref 和 Freshness Rule 全部得到验证。

15. **T15 — Stale Action 正式返回 Reevaluation**  
    **Blocked by：** T10、T12、T13、T14。  
    **交付：** 价格/BaseState 等导致 `STALE_REQUIRES_REEVALUATION` 时，Execution 只发布事实，Main 创建 Reevaluation；Decision/PC&R 可以形成新的 Plan，原交易历史不修改，也不会自动反向交易。

16. **T16 — Fill 到权威 PortfolioState**  
    **Blocked by：** T11、T14。  
    **交付：** FillFact 进入 Ledger，采用移动加权平均成本、费用入账、T+1 sellability、Adjustment 和 CurrentState CAS；duplicate Fill 不重复入账，State 可完全 rebuild。HUMAN/AUTO 从 Authorization 后进入隔离 Shadow Ledger/PortfolioRun。

17. **T17 — Crash-safe Action Loop**  
    **Blocked by：** T15、T16。  
    **交付：** 在 Approval wait、Execution timeout、Outbox 重复、Fill publication 和进程崩溃等关键位置进行 failure injection；重启后能恢复且不产生重复经济事实。该票是 B0–B5 从“能跑”升级为“敢保存长期数据”的关键硬化票。

18. **T18 — Production 数据保护与 Release Gate**  
    **Blocked by：** T17。  
    **交付：** DB + CAS backup、clean-environment restore、完整性验证、Portfolio State rebuild、Release Manifest、DEV/TEST/PROD 隔离、Migration Maintenance Gate 和 Production Safety Conditions 全部跑通。恢复记录成为正式可审计事实。

19. **T19 — BYD Manual Production Shadow Golden Run**  
    **Blocked by：** T18。  
    **交付：** 在正式 `PROD + SHADOW + SHADOW` 环境由 CLI 启动 BYD 全链，依次完成 Evidence、Research、Decision/Plan、Action/Ledger 四个人工 Verification Gate。通过后系统达到 **PROD_SHADOW_MANUAL**。

20. **T20 — Monitoring Trigger 自动进入 Reevaluation**  
    **Blocked by：** T05、T15、T16。  
    **交付：** Observation → TRUE/FALSE/UNKNOWN Condition → Trigger QC/dedupe → Main Admission → Reevaluation 的整条链可运行；Monitoring 不能直接调用 Decision 或 Execution。

21. **T21 — Scheduler、Trading Calendar 与 Catch-up**  
    **Blocked by：** T02、T05、T20。  
    **交付：** ScheduleDefinition、`scheduler-tick`、交易日历调度、startup catch-up 和 SKIP/RUN_LATEST/RUN_ALL/RECONCILE 能处理电脑长期关机后重新开机的场景；历史 as-of 不被伪造。

22. **T22 — 首个 Review & Learning 闭环**  
    **Blocked by：** T05、T06、T15、T16。  
    **交付：** BYD 行动形成 ReviewCase、ActionDelta、EvaluationHorizon、NO_ACTION/HOLD、Original Plan 和简单 Market Benchmark；Research/Decision/Action/Token 效率分别评价，Finding 可以形成 ChangeProposal，但 Learning 无权自行修改生产系统。

23. **T23 — Automated Production Shadow Cutover**  
    **Blocked by：** T19、T21。  
    **交付：** 在已经通过 Manual Production Shadow 的同一安全边界内启用正式 Scheduler/Catch-up 与运行健康检查，使部署成熟度由 `PROD_SHADOW_MANUAL` 升级到 **PROD_SHADOW_AUTOMATED**；仍不启用 PAPER/LIVE。

24. **T24 — V1 Hardening & Acceptance**  
    **Blocked by：** T22、T23。  
    **交付：** 完成历史 PIT Replay、修正数据 Replay、migration upgrade、provider failure、Secret leakage、mode isolation、Corporate Action 未支持时的 fail-closed、恢复矩阵以及完整 BYD V1 Acceptance Matrix。通过后才进入 IP-7/IP-8 的最终 Code/Release Readiness 判定。

这张图有几个重要结果。**最初 ready frontier 只有 T01**；完成 T02 后会首次打开并行空间，例如 T03、T05、T06、T07、T11 可以并行，但考虑你是第一次用 Codex 建这种系统，我仍建议实际同时只运行 **1 条主 Critical Path + 最多 1～2 条辅助票**，不要因为 DAG 允许并发就全部并行。

新的主 Critical Path 大致变为：

**T01 → T02 → T03 → T04 → T08 → T09 → T10 → T12 → T13 → T14 → T16 → T17 → T18 → T19 → T20/T21 → T23 → T24**

其中 T05、T06、T07、T11 等是在对应汇合点前必须完成的支线；T15 和 T22 也是最终 Acceptance 的必要支线。相比 IP-6B，这张图已经解决了 Governance/Main/Portfolio Genesis/Restore 被安排过晚的问题。

我的推荐是**保持这个 24-ticket 粒度，不再继续拆小**。再拆回“Repository 一票、Domain 一票、Migration 一票、测试一票”会破坏 tracer-bullet 思路；再合并则会使单张 Codex ticket 跨越过多业务边界。

按照 `to-tickets` 流程，现在需要你确认这版拆分。若你回复 **“按这个拆分”**，我就将其视为 IP-6E ticket breakdown 获批，下一步整理成最终 Dependency Graph / Ready Frontier / Batch 对照并完成 IP-6E；由于仓库和 tracker 尚未建立，此时仍不会虚构创建 GitHub issues。
