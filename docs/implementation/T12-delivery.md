# T12 Candidate 到 PortfolioPlan

## 开工声明与边界

2026-10-29 用户直接授权 T12 编码、测试、修复、Commit、Push、PR、独立两轴审核及 Premerge；无关联 Issue。不授权 Merge、T13、真实资金、付费服务、清理或归档。唯一主执行 Sol；原总调度为用户指定会话。保护用户点名的两个 E: 路径、备份及历史 clone，不读取其私有修改，不写入、不复制、不关联其 .git。

实际 cwd/root `D:\TradingSystem_Development\T12-20261029-094000`；分支 `codex/t12-candidate-portfolio-plan`；首次 clean，HEAD/base/live main 均 `26924b28b398f33394c91f9861f56431fdab8cff`。独立 `.git` 目录，无 alternates，worktree list 仅本 clone。平台 project `mcp:0ad4083b-8bd6-4ad6-a779-14b04377b56c` root 相同；thread branch/worktreePath 空，按实际 shell Git 身份核实，不虚称绑定失败。

已读取本基线 AGENTS/README/invariants、ADR-005/006、Git Workflow、project coordination、实施入口/正式规格入口/开工门、IP6D §4.12–4.17/5.6、IP6E T12及DAG、prebuild 01/02 Owner/事务/PIT/原子DAG，以及T05/T07/T10/T11原交付和实际源码。T12正式直接依赖 T05/T07/T10/T11，实时 PR23/25/30/31 均 MERGED，合并提交分别 c40bb01/5583c6c/59414b0/9bb100e；当前代码包含对应接口，实际可用性仍须本票集成验证。

必要性：现有 Decision 只发布不可执行 Candidate，尚无唯一 PC&R Plan Owner；本票补足正式 Genesis 与候选之间的最小确定性约束和原子 Plan 发布。复用 PostgreSQL、T02 Runtime、Owner读端口、Governance已有表与生命周期，不增加优化器或工作流框架。

写入范围：pcr 新模块、Governance PortfolioConstraintPolicy扩展、必要上游公共读取端口、CLI装配、0013迁移及bootstrap/health/schema断言、对应测试、本交付和t12证据/开发说明。历史迁移及原始证据保留。

## 参数决定：等待，不默认为采用

投资政策声明单标的/主题上限与风险预算仍 null；SHADOW Genesis CNY100万元不授权阈值。已向总调度及用户提交待裁决方案：仅TEST、单BUY候选，无排序；演示参数单标的10%/总风险资产10%/最低现金90%，目标为约束允许金额并按合成买入单位向下取整。此为建议，尚未采用；相依目标计算和数值演示暂停，其余显式参数契约、输入、原子发布/恢复工程继续。真实阈值和投资价值 UNKNOWN。

## 自然开发包

A Sol：冻结接口与金融规则、主链/Owner端口、PIT、事务/并发/恢复、集成与交付。

B DeepSeek：PortfolioConstraintPolicy纯参数和给定目标约束检查模块，完整实现/测试/自修。接口与不涉及数值选择的检查公式由Sol冻结，见[委派简报](evidence/t12-b-brief.md)。不承担目标金额选择、正式State确认或事务Owner。独立审核与开发分离，后续对完整base→候选固定SHA进行。

平台 capabilities 已核 `magpie` / `auto/deepseek-v4.1-flash[1m]` 支持 `effort=high, thinking=true`；当前能力档案支持受控内聚局部模块，不证明复杂事务、真实金融研究、后端构建或Usage。实际派单与回执待追加；费用/Token UNKNOWN，不启用额外付费服务。

## 开工时成果（历史）

仅完成身份/条款核验、参数问题上报、接口拆包；尚无T12运行或验收通过声明。测试、CI、独审、PR与Premerge待实施后逐项留证。

## 参数决定前的独立工程交付

B包实际completed，主执行亲读[子会话](t3-thread://v2/37ccf30f-321a-441e-b13c-5cb64d355e13/thread:delegated-task:command%3Amcp%3Af270a5b1-acb0-4374-89a1-939fb093e911%3Adelegate-task%3At12-b-policy-20261029-01)，核实其实际worktree `C:\Users\tanghulu\.t3\worktrees\T12-20261029-094000\t3-be71d309` / branch `t3/portfolio-constraint-policy` / HEAD `a13b098f4559928dfa83d52164c454e2fe55bdcf`。仅两个新增白名单文件。主执行原字节整合，SHA256分别为 `dc16af782c2527819f96ce5e6979cea19e1cf35a9e03ea99b84d7a8f5eee471c` / `2ff65b557128af4524731e30b1c91e15f12e68c27e9f0bdd962ff9683dcae13a`，与[原交付报告](evidence/t12-b-report.md)一致。

主执行独立运行 `uv run --locked pytest tests/test_portfolio_policy.py tests/test_governance.py tests/test_policy_evaluator.py tests/test_architecture.py -q`：166 passed / 34.56s；随后两文件mypy成功。此为平台工具回执摘要，非另造原始测试日志。B首轮3 failed/89 passed及Ruff/mypy失败后自主修复；Sol未改写B两文件，不写成零返工。

A包当前新增：PortfolioPolicyStore复用T07原有Governance表、CAS与注册/批准/激活/撤销/历史读取，原有生命周期在原文件提取为带参数类型的PolicyLifecycle供两个具体家族共用；仅允许两个家族，不新增Policy DSL、策略框架或服务。T07原公开构造器和Scope消费者保留，snapshot读取额外拒绝跨family引用，注册重验绕过模型构造器的数据。Portfolio政策没有默认限额，只有显式SYNTHETIC参数；TEST批准是原有工程生命周期，不是人的真实投资政策签认。

D&E新增公开 `MarketCapability.read_snapshot(transaction, exact_ref)`，重新核验原成员/CAS、完整快照哈希和Publication/Outbox；不由PC&R跨域读表、不把调用者DTO当正式行情。既有PortfolioStore.read与DecisionStore.read已核存在，尚未宣称完整T12集成通过。

迁移 `0013_portfolio_constraint_policy` 仅扩展Governance既有family CHECK，保留71张业务表及全部历史；bootstrap/health目标revision同步。尚未增加PC&R业务表。原始[独立工程检查](evidence/t12-independent-engineering-r0.txt) 26 passed / 60.22s（含新家族5项、市场端口2项、原治理18项和空库/重复迁移/health检查1项）；首次有一条故意篡改模型的Pydantic序列化warning，测试改用Decimal NaN后[五项复验](evidence/t12-governance-corrected.txt)以 `-W error` 全通过。两轮均保留，不将首次warning写成失败。

全库Ruff check/format通过；strict mypy 139源文件通过。主线首轮静态检查曾有两处长行、Any返回类型和一次机械替换缩进错误，已在A包内修复，不涉及B重写。尚未运行完整本票验收，尚无独立审核、CI通过或Premerge结论。

随后[pre-commit首轮](evidence/t12-stage-precommit.txt)发现主线新适配器文件名 `portfolio_infrastructure.py` 不符合仓库仅允许 `infrastructure.py`/infrastructure目录导入SQLAlchemy的规则（1 failed/29 passed）；将本票新文件移至 `governance/portfolio/infrastructure.py` 并修正引用，没有放宽守卫。[复验](evidence/t12-stage-precommit-corrected.txt)四项全通过。该失败归A包主线，不归B。副线首轮失败与最终检查另保存[平台原始命令输出](evidence/t12-b-original-checks.txt)，来自子会话原命令，不是主执行重跑。

参数问题仍pending：没有用户明确采用单候选分配法及10/10/90，PC&R目标金额/数量构建与实际Plan数值演示暂停；不存在默认目标或把SHADOW本金当风险预算。准备以Draft PR保存已实现的独立工程并验证CI；Draft不构成T12完成或合并申请。收到决定后在本分支继续主链，最终独审仍覆盖原始base到最终候选的完整差异。

开发分工：B DeepSeek纯参数/给定目标检查完整交付并主线接收；A Sol生命周期/Owner端口部分完成，金融主链未完成。副线自主修复、主线自己的集成修正与接管分别记录；无比例指标。下一分配建议仅支持相近固定契约模块，不推广到复杂事务恢复或真实金融研究；Token/费用/总耗时UNKNOWN。
