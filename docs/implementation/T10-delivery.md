# T10 DecisionProposal / NO_ACTION 交付与接续

## 授权与身份

2026-10-28 直接用户任务，无 Issue。授权 T10 实施、SYNTHETIC/Fake 测试、Commit/Push/PR、新独立 Sol 全文两轴只读审核及 Pre-merge；最终等待用户 Merge。不含 Merge、清理、归档、下票、真实服务或额外费用。

主执行：[T10｜Decision 主执行｜Sol](t3-thread://v1/mcp:83729f21-d72f-4dbb-90d1-d52546e82742)。平台 project `mcp:dc0ac811-d046-43a4-8751-de4959c20672` root 与实际 cwd 均为 `D:\TradingSystem_Development\T10-20261028-163908`，branch `codex/t10-decision-proposal`。初始 clean，独立 `.git` 目录，worktree list 仅本 clone。初始 HEAD / live main `0e4d9929e62406be731ff614ff6dbf8973ddca10`。thread branch/worktreePath 空不作为绑定失败证据。历史保护目录不写入、不测试、不修改 .git。

## 输入与范围

基线内 AGENTS、README、invariants、implementation README、IP-6D §4.12–4.13、T10 DAG（T09/T06/T07）、开工门、冻结 prebuild 01 §5.5 / 02 Owner 表、Git Workflow、ADR-005/006、模型能力策略已读取。PR29 `30ac17e:docs/workflows/project-coordination-v1.md` 只读采用用户确认的新调度原则；不合并该分支。T09 仍保留真实适用性、Strict PIT、投资价值及消费者准入 UNKNOWN；不因上游发布而消除。复用 T02 Runtime、T07 Policy 与 T09 Owner，T06 Fake 记录经上游原样保留，不再调用外部模型。

当前业务决定待用户回答：建议用显式 SYNTHETIC 操作者声明 readiness / 支持反证检查 / outcome 依据；不自行决定真实阈值。不依赖该回答的候选契约可先实施。

## 自然开发包与冻结候选接口

两包：A Sol 主链（输入与 Owner 端口、工作流、持久化、恢复、CLI/集成）；B DeepSeek 结构校验与负例单测。审核另列，不纳入开发包分母。最终按实际完成包报告占比，失败或接管另记。

B 白名单 `src/trading_system/decision/candidate.py` 与 `tests/test_decision_candidate.py`；不可改其他文件。候选为纯 Pydantic 严格 frozen / extra forbid 结构，复用 `thesis.contracts.VersionRef`。对外 `PortfolioCandidateHandoff`，字段固定：`contract_version: Literal['decision.candidate@1']`、`applicability: Literal['SYNTHETIC_TEST_ONLY']`、`instrument: str`、`direction: Literal['BUY','SELL','HOLD']`、`thesis_ref: VersionRef`、`valuation_refs: list[VersionRef]`（可空，仅当 NOT_REQUIRED；主链负责语义核对）、`conviction: Literal['LOW','MEDIUM','HIGH']`、`confidence: Literal['LOW','MEDIUM','HIGH']`、`expires_at: datetime`（须有时区）、`key_unknowns: list[str]`、`invalidation_conditions: list[str]`（至少一项）、`rationale: str`、`portfolio_context_ref: VersionRef`、`policy_context_ref: VersionRef`。字符串及列表成员拒绝纯空白，引用列表拒绝重复；无需强制 unknowns 非空；期限与实际发布时间比较由主链处理。没有目标权重、数量、金额、Plan、权限或执行字段；extra forbid 拒绝这些输入。测试真实验证必填、枚举、时区、空白、重复及额外权限字段。

## 当前证据与未完成

尚未实现主链，尚未测试/独审/PR/Pre-merge。工程完成、真实业务完成和实际价值分别判断。模型目录/选项不是实际后端或费用证据；Token、耗时、费用无关联遥测时 UNKNOWN。
