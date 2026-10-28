# T10 DecisionProposal / NO_ACTION 交付与接续

## 授权与身份

2026-10-28 直接用户任务，无 Issue。授权 T10 实施、SYNTHETIC/Fake 测试、Commit/Push/PR、新独立 Sol 全文两轴只读审核及 Pre-merge；最终等待用户 Merge。不含 Merge、清理、归档、下票、真实服务或额外费用。

主执行：[T10｜Decision 主执行｜Sol](t3-thread://v1/mcp:83729f21-d72f-4dbb-90d1-d52546e82742)。平台 project `mcp:dc0ac811-d046-43a4-8751-de4959c20672` root 与实际 cwd 均为 `D:\TradingSystem_Development\T10-20261028-163908`，branch `codex/t10-decision-proposal`。初始 clean，独立 `.git` 目录，worktree list 仅本 clone。初始 HEAD / live main `0e4d9929e62406be731ff614ff6dbf8973ddca10`。thread branch/worktreePath 空不作为绑定失败证据。历史保护目录不写入、不测试、不修改 .git。

## 输入与范围

基线内 AGENTS、README、invariants、implementation README、IP-6D §4.12–4.13、T10 DAG（T09/T06/T07）、开工门、冻结 prebuild 01 §5.5 / 02 Owner 表、Git Workflow、ADR-005/006、模型能力策略已读取。PR29 `30ac17e:docs/workflows/project-coordination-v1.md` 只读采用用户确认的新调度原则；不合并该分支。T09 仍保留真实适用性、Strict PIT、投资价值及消费者准入 UNKNOWN；不因上游发布而消除。复用 T02 Runtime、T07 Policy 与 T09 Owner，T06 Fake 记录经上游原样保留，不再调用外部模型。

2026-10-28 用户明确采用：显式 SYNTHETIC 操作者声明 readiness / 支持反证检查 / outcome 依据；不自行决定真实阈值。Portfolio context 明确为非 PortfolioState 的测试引用。声明与上游 UNKNOWN 分开保存。该采用解锁本票 TEST 主链，不授权真实投资规则或下游 Authority。

## 自然开发包与冻结候选接口

两包：A Sol 主链（输入与 Owner 端口、工作流、持久化、恢复、CLI/集成）；B DeepSeek 结构校验与负例单测。审核另列，不纳入开发包分母。最终按实际完成包报告占比，失败或接管另记。

B 白名单 `src/trading_system/decision/candidate.py` 与 `tests/test_decision_candidate.py`；不可改其他文件。候选为纯 Pydantic 严格 frozen / extra forbid 结构，复用 `thesis.contracts.VersionRef`。对外 `PortfolioCandidateHandoff`，字段固定：`contract_version: Literal['decision.candidate@1']`、`applicability: Literal['SYNTHETIC_TEST_ONLY']`、`instrument: str`、`direction: Literal['BUY','SELL','HOLD']`、`thesis_ref: VersionRef`、`valuation_refs: list[VersionRef]`（可空，仅当 NOT_REQUIRED；主链负责语义核对）、`conviction: Literal['LOW','MEDIUM','HIGH']`、`confidence: Literal['LOW','MEDIUM','HIGH']`、`expires_at: datetime`（须有时区）、`key_unknowns: list[str]`、`invalidation_conditions: list[str]`（至少一项）、`rationale: str`、`portfolio_context_ref: VersionRef`、`policy_context_ref: VersionRef`。字符串及列表成员拒绝纯空白，引用列表拒绝重复；无需强制 unknowns 非空；期限与实际发布时间比较由主链处理。没有目标权重、数量、金额、Plan、权限或执行字段；extra forbid 拒绝这些输入。测试真实验证必填、枚举、时区、空白、重复及额外权限字段。

## 当前证据与未完成

以下逐阶段追加，保留早期未实现状态作为历史，不从工程证据推断真实投资或用户价值。

## 实现与实际新增能力

新增 Decision Owner 的 TEST 输入快照、Result、不可执行 Proposal/Candidate、Publication/Outbox 五表，迁移 `0011_decision`。复用 T02 原子提交/幂等/恢复；T09 提供公开精确 Branch 读取端口，原 Owner 重放实际 Result 与上游链；T07 读取精确冻结 Policy，新发布受撤销限制。CLI 复用现有 composition root，入口和限制见 [Decision 使用说明](../development/decision.md)。不创建 PortfolioPlan、最终仓位、权限、执行或真实 PortfolioState，不新增外部模型调用。

NO_ACTION 与 Proposal 均要求明确 TEST 操作者、READY、支持/反证检查、精确 Evidence basis 和业务理由。上游 validity/readiness/consumer_acceptance/Strict PIT/投资价值保持 UNKNOWN；声明另存，不倒推真实 Thesis 准入。REQUIRED 消费实际完成 Branch（FORMED 同时包含实际 ResultRef；BNE 不造数值 Result），NOT_REQUIRED 允许无估值，失败/NOT_RUN/未知必要性拒绝完成。候选完整保留语义与上下文 refs；不把结构完整说成组合适配性已证明。

## B 包接收与模型反馈

[T10-B｜候选结构与负例｜DeepSeek High](t3-thread://v1/thread:delegated-task:command%3Amcp%3A1159d2db-204b-425b-bb5b-8a27b166cca3%3Adelegate-task%3At10-candidate-b-20261028-01) 已 completed。实际隔离 `C:\Users\tanghulu\.t3\worktrees\T10-20261028-163908\t3-77e3ed31`、branch `t3/portfolio-candidate-handoff`、base `6f334d938294aa7c4d3d08f308dbf8bb327c7f6a`；平台 project root 是本 clone，非历史保护位置。实际 Provider `acpRegistry_deepseek_harness` / model `["deepseek-official","deepseek-v4-flash"]` / `reasoning_effort=high`，原报告见 [B 完整回执](evidence/t10-b-report.md)。配置不是后端/计费证明，Token/费用 UNKNOWN，没有购买额度或启用真实业务服务。

主线独立检查两文件范围、内容及原哈希：candidate `722caab02d9b12d317cac110f2cbcf5eda0637295d232d9e373cde8da7d3d2ab`；tests `675c36fc2323e0b0bcb0cea28c46f6eb849c8bbd8ae87010a0e853c27e5f67ea`。仅取回这两文件，未改写 B 实现；主线复跑目标测试/架构通过。B 自测43项通过，沙箱 tmp_path 权限导致其 pytest 架构测试失败，直接守卫检查通过；不能把直接守卫等价为原 pytest 成功。主 clone 实际架构测试已补验通过。B 环境缓存/7个ACL拒绝临时目录保留，不清理。

开发自然包实际 A=Sol 主链1包、B=DeepSeek 候选结构1包；目前两包均已实现并有主线运行验证，按包计 Sol 1/2（50%）、DeepSeek 1/2（50%）。这不是 Token/成本/贡献占比。B 返工0、Sol重写/接管0；Sol 主链首轮引用比较与 CLI 测试入口错误由 Sol 在原包修正，不算接管 B。后续建议仅支持扩大相近局部结构任务样本，不据一次成功推断复杂恢复能力。正式独审另列，不计开发分母。耗时只保留实际回执的局部测试时长；总开发耗时/费用 UNKNOWN。

## 实际验证与原始失败

- [首轮 PostgreSQL](evidence/t10-r0-pg.txt)：3 passed / 6 failed / 38.51s / exit1。主链把 VersionRef 与 AssessmentRef 的类差异误判为引用不相等，修正为精确字段比较；CLI 测试误用不调用 main 的 python -m 路径，改用已安装 system 入口。候选时间按规范化 JSON 比较，不放宽语义。
- [修正 PostgreSQL](evidence/t10-r0-corrected-pg.txt)：9 passed / 38.82s / exit0。实际 PDF→T04→T07→Fake T06→T08→T09→T10；数值/BNE/NOT_REQUIRED、完整候选、NO_ACTION、错引用/UNKNOWN/过期拒绝、无新增模型调用、同键复用、原子回滚重试、已发布+丢完成+撤销恢复、未发布撤销阻断、CAS损坏、CLI重启、append-only。
- [准入后过期](evidence/t10-expiry-pg.txt)：1 passed / 8.59s / exit0。显式注入过期观察时间；不睡眠、不修改冻结输入，已发布补完成，未发布阻断。不是实际等待到未来日期。
- [纯逻辑及架构](evidence/t10-unit-architecture.txt)：82 passed / 0.69s / exit0。包括 B 43项、Decision业务负例、仓库架构与故意非法夹具。Decision 禁止定义 Plan/Action/Authorization 或依赖下游 Authority 模块。
- [迁移初轮](evidence/t10-migration-checks.txt)：测试节点名写错，0项执行 / exit4；[正确节点复验](evidence/t10-migration-corrected.txt)：5 passed / 18.12s / exit0，空库两次upgrade、65表、精确0011版本、健康检查/隔离/事务。只停止本票自有 PostgreSQL 服务，runtime/凭据/原始材料保留仓库外。
- [pre-commit](evidence/t10-precommit.txt)：Ruff lint/format、strict mypy、architecture四项通过。日志副本统一UTF-8/LF并去行尾空白，已核查不含本票TEST密码值；原始失败和限制保留。

上述是提交前相同代码树运行；最终固定 SHA 的检查/独审/CI 另列，不写成尚未发生的验收。当前尚未 Push/PR/独审/Pre-merge；真实投资规则、PortfolioState、真实Strict PIT、业务准入与实际价值仍未验证。

## 首次远端发布与独审对象

实现提交 `cee7eca061c033e429a0e406f492c474e9bd4fb2` 已 Push，已创建并立即通过平台 link 登记 [PR30](https://github.com/Gudundun/TradingSystem/pull/30)。此前“尚未Push/PR”是实现提交前状态。当前 live main 仍 `0e4d9929e62406be731ff614ff6dbf8973ddca10`；实时只读确认 PR28/T09、PR24/T06、PR25/T07 均 MERGED，实际依赖代码及限定验收在该基线中。无关联 Issue，不创建 Issue。

准备新独立 Sol 审核完整 `0e4d9929e62406be731ff614ff6dbf8973ddca10..HEAD`，包括两次提交及本段封存，不复用旧票审核。以实际最终委派 SHA 为准；Standards 与 Spec 分轴报告，核对完整代码、迁移、测试、原失败和授权/UNKNOWN。仅本段文档变化不改变已测试代码；未把相同树说成相同 SHA。PR CI、独审及 Pre-merge 此时待完成，尚不可宣称可申请合并。

## R01 独立审核与受审版本 CI

新的独立 Sol 会话 <t3-thread://v2/37ccf30f-321a-441e-b13c-5cb64d355e13/thread:delegated-task:command%3Amcp%3A1e9f8ea3-c11f-4d68-ab76-1ef3ee7f0afb%3Adelegate-task%3At10-r01-sol-full-20261028-01> 已完成并由主线读取最终完整报告。实际 Provider `codex` / `gpt-6.1-sol` / `reasoningEffort=medium`，隔离 `C:\Users\tanghulu\.t3\worktrees\T10-20261028-163908\t3-da5d4a35`，属于本 T10 clone，开始/结束clean。无 capacity/usage 失败、未切换模型。审核1轮，Standards **PASS**、Spec **PASS_WITH_LIMITS**，0项范围内 finding，无需实现修正；[原简报](evidence/t10-r01-brief.md)与[完整原报告](evidence/t10-r01-report.md)封存。

审核精确覆盖 base `0e4d9929e62406be731ff614ff6dbf8973ddca10` → HEAD `e5c3f7b6c22812d15441fb2e161cfceecb53472b` 的3提交、26变化文件全文及相关T02/T07/T09实现。审核者独立重跑82项纯逻辑/候选/架构（1.45s）、全库Ruff/format、strict mypy（125 source files）及diff检查，组合exit0；未重跑PostgreSQL，明确复用本票已提交原始集成/迁移回执。该独立报告不充当GitHub正式approval，不替代Pre-merge。

主线实时核对：受审e5c3f7b的 [PR CI40683112910](https://github.com/Gudundun/TradingSystem/actions/runs/40683112910) 与 [push CI40683105018](https://github.com/Gudundun/TradingSystem/actions/runs/40683105018) 均SUCCESS；PR全套 **630 passed / 209.24s**，静态、DEV迁移/健康及pre-commit全部通过。[PR回执](evidence/t10-ci-e5c3f7b-pr.json)、[push回执](evidence/t10-ci-e5c3f7b-push.json)、[PR原日志](evidence/t10-ci-e5c3f7b-log.txt)保留。此处全套是远端e5c3f7b CI，不是审核者本地重跑。PR OPEN、MERGEABLE/CLEAN，live main仍原base，GitHub reviews=[]；无未处理阻塞finding。

## 文档封存与最终 Pre-merge 接续

本次仅新增原独审简报/报告、受审版本CI回执，以及本段交付记录；不改代码、测试、迁移、依赖或业务规格/授权。主线按Git Workflow §6.1检查这些新增文档：保留原限制及真实UNKNOWN，无扩大完成或权限声明，R01结论可适用于封存后的相同实现范围；不是声称新HEAD等于e5c3f7b。受审src树 `9a22e0ee46d385bdb66b6727d0f83b71395cfa12`、tests树 `eae999501a8519e1736d154e46a3c9705901823b`、migrations树 `9898a27ea07d8daaa647835a0126b3ce5a91b69f`，提交后再核对未变。

封存将形成新HEAD，该新SHA自身CI及最终只读Pre-merge仍待完成，不能借用e5c3f7b绿灯。最终完整HEAD、live main、CI与审核适用性写入PR说明/主线回复，避免为同一结果递归新增封存提交。质量通过后止于可申请合并，等待用户Merge，不清理、归档或启动下票。开发包最终仍Sol1/2、DeepSeek1/2；正式审核1轮另列。真实阈值、PortfolioState、真实Strict PIT、投资资格、投资价值及用户省时效果UNKNOWN；Outbox未证明交付PC&R，Token/总耗时/费用UNKNOWN。
