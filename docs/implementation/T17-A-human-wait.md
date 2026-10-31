# T17-A：持久 HUMAN 等待（独立限定阶段）

2026-10-31 直接用户授权：契约核对、实现、真实 PostgreSQL 跨进程测试、独审、独立 PR、Premerge；不 Merge，不实施 C/T18，不新建 Ticket 或改依赖。T17 整票仍 PARTIAL；B/D/E 历史证据不充当 A 验收。本文件是本阶段原交付与接续入口。

## 开工与契约冻结

主执行 Sol；独立 clone `D:\TradingSystem_Development\T17-A-human-wait-20261031`，分支 `codex/t17-a-persistent-human-wait`，初始 clean，base/首次 live main `306e7d9e546de67af68db8415948202ea6895c80`。独立 `.git` 目录，无 alternates。T3 project root 已由 worktree_status 和 project_read 交叉核对；thread 的空 branch/worktree 字段没有用于推断错误绑定。当前主会话 ID `mcp:launch:8dc67c0dbcc40b6b577351bd1387c2afb0b0dfbf3e3de03cdd83f237147a37ee`；总调度 `000ff54b-eb7b-483d-82ec-22d819dcd53a`。

已读 AGENTS/README/invariants、ADR005/006/007、Git Workflow、实施基线/开工门/DAG T17、IP6D4.18/4.19、prebuild02 Owner/PIT/不可变事务/恢复、原 T17 A 研究及实际 Approval/Workflow/Portfolio/@2/@3 接口。必要性：现有一次性明确处置无法保存尚未作出的选择；最小新增只由 Approval Owner 保存等待及唯一关闭事实，复用原审批执行与恢复。

- 仅 SYNTHETIC/TEST/SHADOW、HUMAN、现有单用户 Local Operator Identity。原 OS principal 与精确 ApprovalPolicy 的 local_principal 必须一致；展示必须真实由现有 DisplayStore 验证。进程账号不证明人已看见或真实投资授权。
- 等待保存明确 `expires_at`，来源为现有 PC&R `approval_input.expires_at`（冻结 Candidate→Plan/Action 的期限）。等待不延长任何输入、不套授权签发后五分钟。Policy 无额外 TTL 字段，按原撤销与当前资格规则重验；以后如输入不提供明确期限则拒绝提交并报告缺口，不创造默认期限。处置受理及 Authorization commit 继续核原时间与资格。
- 一个精确 Run/Plan/Action/原审批账号只有一个等待身份；完全重复返回原 wait/request，不允许改 Policy/display/State 后悄悄替换。不同内容冲突。稳定 wait UUID 同时预留为后续 decision UUID，不在等待时创建 Approval action/Decision/Envelope/Workflow Attempt。
- pending cancel 是等待生命周期关闭，非 IP6D 四种投资 disposition 的新增第五种。只允许原绑定 OS 账号，以原已核验 HUMAN 身份取消自己的 pending 请求；如原 Policy 已撤销，取消仍可缩减未决能力，与原 revoke 允许历史安全缩权一致。账号变更拒绝；不引入多审批人或 Owner 代签。已提交 disposition 不可 cancel，即使尚未发布；已签授权只能走原 revoke，历史不可抹除。
- 明确 disposition 复用原四选项。仅 APPROVE 可进入原 Authorization 形成路径。本入口所有新处置先重验精确 Plan/Action/State/Policy 当前资格，旧直接审批非批准历史查询语义不变。有效等待到提交处置与原审批 action 冻结在同一事务原子提交；cancel 与其互斥。以原 Workflow intake 保存原 ApprovalCommand，不改旧 DTO、哈希或 Workflow 通用状态机。
- 唯一关闭事实为 SUBMITTED/CANCELLED/INVALIDATED，追加不可变；SUBMITTED 后使用原 approval-status/resume 与 publication 对账，重启不自动选择、不重新签发/续期。合法原 publication 不因后来的过期/撤销/cancel 请求而消失。等待查询可在核资格后追加明确失效事实；完整性或基础设施错误仍报错，不能伪装普通失效。
- 锁序复用 intake → Portfolio Run → Policy/Plan → wait；cancel 仅锁 wait，不反向获得上游锁。没有等待中的长期 lease。稳定审批 intake `approval-wait:<wait_id>`，重复处置不能换动作或技术预算。

## 运行与验证边界

必要 TEST 运行仅新 `D:\TradingSystem_Development\T17-A-runtime-20261031`，创建前已核不存在；固定 RUNNER_TEMP，沿现有 --test-only guard。各集成模块使用独立 TEST cluster，ts_test，保留数据/回执，不触碰历史实例、源码 DB/CAS、E 路径及备份。共享 migration/bootstrap/health 与兼容断言由 Sol 唯一写入。旧 110 表 schema/rowhash、新增表、重入、健康与原恢复分别验收。旧失败记录保留。

规划/实现/本地运行/独审/候选 exact-SHA CI/Premerge 分别记录；当前仅完成契约核对，尚未声称实现或验收 PASS。费用、Token、底层 thinking UNKNOWN；capabilities 提供 magpie-codex/auto/deepseek-v4.1-flash 的 reasoningEffort=high，未暴露独立 thinking 开关。

## 首轮开发记录（保留原红）

Sol 初稿架构检查 FAIL：Approval 根文件错误引入 SQLAlchemy 与 Workflow 具体存储；已将持久代码移入 wait/infrastructure，并将 Workflow 装配移回 CLI，通过回调复用原审批原子受理，不放宽架构 guard。首轮 mypy PASS；Ruff 初红为长行，随后格式修复。

Sol 误运行 `test_approval_time_representation.py`（已有 PG 集成 fixture），未先设置 RUNNER_TEMP，旧 helper 在 `C:\Users\tanghulu\.local\share\tradingsystem-t05\integration-965ea65f-907d-4be1-a19e-655c05ade64d` 新建了临时 DEV/TEST cluster，超出本轮指定运行安排。fixture 已自行停止本次新建进程，保留原目录与数据；未接管旧实例或更改历史目录。本次结果 1 architecture FAIL/34 PASS 不是 A 验收。责任为主执行命令选择错误。后续先实核并创建授权新 runtime 根，所有 PG 命令固定 RUNNER_TEMP，新增 helper 强制显式根与 --test-only，不使用旧 helper 默认。该失误不追改为授权内运行。

## B 包接收与主线核验

原执行包输入 `32cc0c6ddc643984252f2b2832bc0e8d4589d9eb`，隔离提交 `4f658a6225049dd8037014175acac3dc9e10fed4`，主线整合 `cca86c96d629e9b174b40e1ca1ddc69575323731`；五文件白名单未修改源码/迁移。其原12集成/1迁移/10支持结果按原范围保留，见 [B原报告](evidence/t17a-b-test-report.md)，不充当独审。

主执行接收 fresh 检查发现：Linux cluster 无条件比较 Windows 硬编码根，完整LinuxCI将失败；State 场景因另行激活 Policy 提前拒绝，未单独证明 State 保护；原类型检查采用 `--follow-imports=skip --ignore-missing-imports`，标准全项目 `uv run --locked mypy` 实为 24 errors/2 files，不接受泛称静态 PASS。原执行者继续在相同白名单修复实现与测试，未由 Sol 重写包；要求独立 State 原因、实际拒绝 APPROVE、竞争后原发布最多一个授权、恢复身份/哈希不变，以及标准全项目静态检查。原失败与旧证据均保留。

主线专用runtime fresh命令 `pytest tests/test_approval_wait_migration.py tests/test_architecture.py -q --basetemp <runtime>/pytest-sol-migration-r01`：34 PASS/24.71s；日志 `<runtime>/sol-migration-r01.log`。真实 0021→0022 迁移保持旧110表完整 columns/constraints/indexes/triggers/rowhash（含既有审批历史），仅新增2表，总112；重入两次、历史Owner读取及health通过。此结果对应整合树和随后仅增加的action锁后deadline再验，不冒充候选完整CI。

Sol 补充原action锁后再次核wait deadline，防止锁等待越界后仍保存处置，回滚原action与Workflow admission；真实PG边界测试位于 `test_approval_wait_boundaries.py`。后续按实际结果追加，不预设PASS。

该边界命令 `pytest tests/test_approval_wait_boundaries.py -q --basetemp <runtime>/pytest-sol-boundary-r01` fresh **1 PASS/17.85s**；日志 `<runtime>/sol-boundary-r01.log`。测试在真实原审批action INSERT后推进显式TEST时刻至原wait截止，亲核原Action/Decision/Envelope/Workflow Run全部回滚、只追加INVALIDATED，无新授权。不是修改生产时钟或等待TTL。

## 整合候选与新增 A 证据

B修复提交 `a43ca16b8d7c816fe7012d6c5359aba7a8a7b66e` 精确五白名单已核并整合为 `d8dae39`。标准全项目mypy现为243源文件PASS；Ruff/format及pre-commit四hook通过。原执行者补齐独立State拒权、四种失效后实际DISPOSE拒绝、两种关闭先后顺序与原publication恢复身份/哈希不变。主执行只补两处接收问题：支持单测残留的Windows绝对路径断言；单独增加同时启动两个真实进程竞争同一未决请求的场景，竞争后原runtime发布并核最多一个Envelope。原B包其余合格实现没有重写。

整合工作树fresh命令（RUNNER_TEMP固定获准根）：`uv run --locked pytest tests/test_t17a_wait_integration.py tests/test_t17a_wait_support.py tests/test_approval_wait_migration.py tests/test_approval_wait_boundaries.py tests/test_architecture.py -q --basetemp <runtime>/pytest-sol-integrated-r01`，**59 PASS / 342.56s / exit 0**；原始日志 `<runtime>/sol-integrated-r01.log`，专用cluster和packet/receipt保留。该树随后只追加本证据及审查原简报，代码/测试不变；候选完整SHA以Git和PR派单回执固定，不自引用文件内未知SHA。

新增可用能力是：实际展示后可以提交尚未选择的HUMAN请求，退出后新进程读取同一WAITING、零审批授权；明确合法处置接续原审批，取消与提交原子互斥，expiry/revoke/Plan/State变化无新权，合法已发布审批故障恢复不重新签发。上述证据均为SYNTHETIC TEST SHADOW，不证明真人阅读、真实投资权限、生产部署或投资价值。

授权远端动作仍为独立PR与Premerge，不Merge。完整base→候选Standards/Spec独审和精确候选LinuxCI另以PR/调度回执记录；此提交时尚未完成，不将本地59PASS写成独审或Premerge PASS。独审基准见 [原简报](evidence/t17a-review-brief.md)。后续不为写入当前SHA而循环提交文档；最终精确HEAD、CI、独审适用性及Premerge记录在原PR和总调度回复，遵循GitWorkflow§6.1。
