# 非零 PortfolioState 再规划直接用户任务

以下保存本阶段直接任务原文，供实现外审查定位；无关联 Issue，不创建 Ticket，不以模型摘要代替该任务。后续运行目录授权单列，不反写原限制。

用户正式采用方案B并授权独立非零PortfolioState再规划兼容阶段，完成契约/限定实现测试/独立Standards+Spec/PR/Premerge后等待Merge。不新增Ticket/改T01-T24依赖编号，不冒称T17完成，不启动T17。你唯一主执行，总调度000ff54b-eb7b-483d-82ec-22d819dcd53a。新独立clone D:\TradingSystem_Development\nonzero-state-planning-20261030，branch codex/nonzero-state-replanning，首次clean/base/live main=94cc8aa63b131d7880de3b375974eaeace06e6a2；独立.git无alternates仅本clone。亲核cwd/root/branch/HEAD/dirty/平台project root实际绑定，thread空字段不冒充绑定。T16 PR38已MERGED，合并CI41022545324总调度本轮实核completed/success且head一致。

亲读现行AGENTS/README/invariants、ADR007/IP6D(PC&R/Accounting/Approval/Execution)、冻结Planning/OperationalContext/事务PITOwner、当前GitWorkflow协调/能力策略、T16实际公开接口与交付。不以研究摘要代源码。先冻结六项最小契约：Portfolio exact非零State/PlanningSnapshot；合法可得市值与权益；确认vs可用现金/费用预算/在途；PC&R已有持仓的增量BUY；State/Plan/Approval/Authorization/Execution版本因果；旧V0 DTO JSON hash历史兼容。金融新政策/授权语义或正式架构实质缺口只暂停受影响项，具体最小决策上报，普通工程自行推进。

本阶段最小正式链：首次BUY→真实Owner Fill→Ledger→V1→合法估值与PlanningSnapshot→新独立业务意图DecisionProposal→PC&R新Plan→重新Approval/Authorization→第二次TEST Execution→第二Fill入账→V2→全Ledger rebuild等于在线。不能手改State/直写Ledger/复制Fill/复用第一次批准，不能伪造T15 stale。仅单标的BUY-only SYNTHETIC TEST SHADOW，不自动生成意图/不SELL多资产再平衡/不T17硬化/Replay/真实资金收费。

约束：已有持仓按合法当前市值非成本；权益=确认现金+持仓市值，市值须带exact价格/available_at/PIT；可用现金必须明确占用和费用预算，UNKNOWN/在途非zero。交易后既有10%风险资产上限和90%现金不变且含费用，按真实lot/tick精度向下取整，余量不足一手拒绝。正向合成场景可选择合法余量，不为二买放宽阈值；首单近上限不能照抄，费用降低权益需统一闭包，必要TEST政策缺口上报。State/Plan head变化后旧规划在事务发布/授权/执行均阻断重算；保留原Fill全局去重/Portfolio CAS、HUMAN-AUTO RunLedger路径和SHADOW-REAL隔离。

已知须亲核：Portfolio ledger current拒非零；pcr解析PortfolioStateV0/拒持仓/用现金当权益/SQL base_state=0；Approval presentation要求0、命令与Governance auto binding可能用旧StateRef；Execution ExpectedRef、T15原State和Owner公开引用需最小版本化。不简单放宽所有@1！新增opt-in版本，旧哈希/冻结JSON/DTO/历史重放不隐式改；历史恢复不重新赋予当前资格。PlanningSnapshot由正式Portfolio Owner提供，估值引用D&E，约束/预算Policy由Governance，禁止平行系统。数据库只必要追加，shared迁移/发布单Sol写。

分工：Sol正式契约/跨模块/事务/PIT/兼容/最终验收；冻结接口后优先DeepSeek V4 Flash High纯计算/合同验证+源码测试自修内聚包，平台隔离与白名单、exact输入SHA，capabilities核实际路由high/thinking并返回真实可访问会话。无合适包具体说明不强凑。保留失败、自修和返工归属，token费用耗时无遥测UNKNOWN，不静默改模型/付费。

最低验证：真Owner V0→V1→V2和新授权链；V2完整rebuild；费用现金估值暴露正确；无余量/不足lot/未知暴露拒绝；并发State更新/旧规划/重复/回滚completion恢复无额外effect；旧V0/模式隔离不破坏。按必要性定向+迁移历史schema rowhash/health/bootstrap/tablecount盾+新SHA全CI(已有job30min合理预算不随意改变)。独审实现外两轴完整新base→固定候选，修复按影响复核，复用有效证据不重复无关测试。创建PR和每次push下一调用立即link；完成事件不轮询。开发阶段先做好可复核接口/验收再实施，不能测试数量代业务闭环。

保护旧E两目录/备份及所有T09-T16历史clone/worktree/session/evidence，不写不清理不关联旧.git。本clone+平台隔离是唯一写范围。关键节点主动回报总调度：开工/冻结契约及确切待决/真实分包/交付测试/PR审核发现/CI最终Premerge。最终报告正式链和接口兼容、拒绝并发恢复、模型返工、真实UNKNOWN、T17可复用稳定接口/故障点(仅研究)。不自动Merge/T17/其他任务。立即执行到授权终点或真实阻塞，不止计划。

## 后续任务专用运行目录授权

针对现有 `scripts/provision_postgres.py` 禁止源码 checkout 内运行目录与本轮唯一写范围的冲突，已向用户说明并提出唯一额外路径：`D:\TradingSystem_Development\nonzero-state-runtime-20261030`，用于本阶段独立 TEST 数据库、凭据和运行证据，保留不清理。

用户实际选择：“授权该专用运行目录（推荐）”。主执行亲核目录此前不存在后创建，后续 PG 命令显式固定 `RUNNER_TEMP` 为此路径。此选择不授权其他目录、真实数据、费用、Merge、清理或 T17。
