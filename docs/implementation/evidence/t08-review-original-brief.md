# T08 独立只读审核原始简报

任务来源：主窗口首条直接用户任务，平台 thread `mcp:c4ec0bd4-880c-4c96-875c-c59b14787737`。本简报是该任务的审核上下文包，原任务可用 T3 read 阅读，不以主线总结替代正式 Spec。

用户授权：基线核对→最小拆分→实施→集成测试→Commit/Push/PR→独立审核→修复/复审，最终等待用户 Merge。禁止自动 Merge、真实服务/业务外送/额外费用、改冻结架构、历史清理与 T09。无关联 Issue，不自建 Issue。

原目标：Frozen ResearchContext 指定精确版本经正式 Research Application，复用 T06 Model Gateway、T02 Workflow 和 T07 Policy snapshot，发布 Research Authority Assessment、Claims、EvidenceRefs、Unknowns、Contradictions。每项正式事实 Claim 精确追溯 Context 内合法 EvidenceRef；阻断外部事实、无据断言、缺失引用和冲突直接晋升。保持 Context/模型调用/Policy/结果版本与时间一致，不静默改历史。IP6D 需要额外信息时只允许正式 FollowUpResearchRequest 或 ContextExpansionRequest，按本票必要性最小落地，不扩大通用 Agent。SYNTHETIC/Fake-only 工程结论，真实 BYD、真实 Provider、真实政策/签认、Gate A/Strict PIT/投资价值等保持 UNKNOWN，不能把模型自由文本贴合法引用就声称证据验证。

审核方法：由实际 `codex / gpt-6.1-sol / reasoningEffort=medium / serviceTier=default` 独立窗口完成，不再委派。固定 base=`7a40b964c71214d5e6683abec3295189f6ca76d1`，HEAD 由本轮委派提供完整 SHA，必须核对实际 cwd/root/branch/HEAD/dirty、平台工作区/模型/关系，起止状态及 merge-base。完整读取 `git diff base..HEAD` 与提交/文件清单，不只读主线摘要、worker 或 CI 自述。只读，不编辑文件、不安装/测试/迁移/服务/远端写入、不 push/PR/merge/watch/清理，不进入 E: 旧 dirty 工作区。主线将保存完整原报告；没有必要为报告本身重跑测试。

Standards 原件：AGENTS、README、invariants、ADR005/006/007、Git Workflow、issue autonomous workflow、project coordination。Spec 原件：implementation README→final-implementation-spec-v1→sources/ip-6d-final-spec-user-20261021 §4.10，批准依赖图 T08、code-start-gate、prebuild01 §5.2、prebuild02 Owner/Contract/时间/输入边界、sources/会话规范摘录 A02 Research V1.1（早期 ThesisFormationRequest 由后到接口取消）。T04/T06/T07 原交付与最终审查/历史回执是必要能力和已知限制来源，live 状态不从旧 README 取。

重点反例：

- Context 外事实、相似/错对象/错版本引用、错值、合法引用附任意自由文本、缺引用；候选/问题不能转成正式事实。
- UNKNOWN/NULL/未披露/缺字段与零/false，重复与相关来源不得增加证据强度；同指标期间的不同值/单位或上游冲突不被单侧候选洗掉。
- 实际模型输入中伪造 Context、Policy 主体/as_of/版本不匹配、T06 实际身份/Prompt/Route/调用时间与输入先后；历史精确快照不得用今天的 latest/ActiveHead 替换。
- T02 原子 Result/Publication/Outbox、租约与晚期 fence；崩溃无发布/事务回滚/发布已成但 completion 丢失的恢复；Policy revoke 阻断未发布与只读历史重放分开。
- 最小实现是否满足本票目标，是否有未授权通用 Agent/调度/来源/业务调用；Owner 只读端口注入、旧 migration/两个表数断言及集成覆盖。

输出：Standards 与 Spec 分轴结论，按 P0–P3 给出文件/行/可复现反例/影响/最小修复，不把批准的真实业务 UNKNOWN 当工程缺陷。明确原始证据是阅读复用还是本轮重跑，列实际覆盖、未核验和最多三项限制。若出现修复，新 SHA 重新委派审核；不通过旧窗口 send 续审。无发现也须给版本、规则来源、证据和反例核对依据。不要替主线决定 Merge。
