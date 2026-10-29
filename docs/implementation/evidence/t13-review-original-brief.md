# T13 完整候选独审原简报

本票直接用户授权，无关联Issue；不建tracker、不安装工具、不修改历史资源。原base固定为 `1204aa40868dd0230da9b21fc09792a2eae9d957`，最终候选由委派实参给出，完整base→候选不得只审恢复后的增量或B文件。原分支codex/t13-approval-authorization，PR34。审查者只读，不能修改、Commit/Push/PR/Merge/清理/再委派。读取实际cwd/HEAD/dirty并核候选，报告完整差异、commit范围和实际读取；测试/CI引用与本轮重跑分开，不把聊天自述当证据。

任务：最小TEST/SYNTHETIC SHADOW Human/Auto Approval→Authorization；CLI可读摘要实际展示，HUMAN四正式APPROVE/REJECT/DEFER/REQUEST_REEVALUATION独立可追溯；AUTO路径独立，不伪造human动作；仅合法APPROVE原子生成exact AuthorizationEnvelope。绑定Operator、Policy、精确PlanVersion/ActionRef/PortfolioBaseState/Mode/issued_at/valid_from/expires_at并有撤销审计，不改Plan经济目标。非法权限、过期、撤销、版本冲突、重复提交、原子发布/恢复/历史重放必须核验。复用T02/Governance/Owner，不扩架构/框架。真实业务仍UNKNOWN；不启动T14、不生成Fill/成交/账本，不做Merge、付费/真实数据接入或资源清理归档。

用户明确采用且再次Continue：『采用上述测试权限方案及5分钟上限』。测试Policy绑定单用户本机OS principal；HUMAN四处置；AUTO仅明确登记exact合成PlanVersion+ActionRef+StateRef白名单，无金额/风险自动阈值；issued_at为实际签发数据库时间，valid_from=issued_at，expires_at=min(issued_at+5分钟,Plan expiry)，绝对UTC。仅工程测试，不构成真实身份签认/真实AUTO规则/生产默认期限。parent_not_active发送失败不否定决定；原pending历史保留，不能据其否定本轮授权。

必读：现行AGENTS.md/README.md/invariants.md；docs/workflows/git-issue-development-v1.md（含独审和Premerge）、project-coordination-v1.md；ADR005/006；实施README、final-implementation-spec-v1.md、code-start-gate-v1.md、DAG中T13；IP6D §4.18/4.19/5.7和相关Owner/PIT/事务条款；IP6E T13；prebuild01/02冻结Owner/完整DAG/显示→动作→授权和三时点权限检查；T12实际PlanStore/正式StateRef代码；T13-delivery及所有t13证据/B原简报/原回复；新旧迁移/bootstrap/health/schema断言。

Standards轴：按仓库规则检查架构/Owner/依赖边界、权限与时间、错误/恢复/测试、最小复杂度和目标一致性；技能smell baseline仅启发式，不把工具已检查项目或偏好写成硬违规。Spec轴：原要求中缺失/部分/错误、额外范围分别说明；T14执行/双账本等下游不可假称在T13实现。两个轴分别给结论和发现，不相互掩盖。每条发现给严重级别、具体file:line、场景、依据和最小修复建议；无发现也列未核验范围。测试适用性与原始失败/修复证据完整性须核对。不扩大金融/实盘结论。

历史证据：B原字节整合核验后因Sol简报错误将StateRef校为正式int0；B自修与Sol集成修正分别归因。bd5e771旧双CI923pass仅旧部分工程，不能套到新候选；新候选CI另核。主线首轮时间时区重放、测试错误异常预期、撤销重试时间序列化失败均保留；审查不能把修复前失败当最终通过，也不能忽略仍未关闭发现。
