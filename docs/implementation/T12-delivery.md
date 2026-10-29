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

## 当前成果

仅完成身份/条款核验、参数问题上报、接口拆包；尚无T12运行或验收通过声明。测试、CI、独审、PR与Premerge待实施后逐项留证。
