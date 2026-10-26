# T03 — BYD 原始公告进入 Evidence Authority

## 开工声明（2026-10-25）

- 来源：本轮直接用户任务 T03，无关联 GitHub Issue；Issue 专属项不适用。
- 唯一主写入者：当前 T3 会话 `mcp:89293112-be0b-4111-b728-6b34460b700f`；总调度 `a4b4bd32-c462-4592-87e0-ff1b34adda3d`。
- 实际 cwd / T3 worktree：`C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t03-evidence-authority`；branch `codex/t03-evidence-authority`。
- 固定 base / 初始 HEAD / 实时 origin main：`27514b763f7d9c933a9751aa122182c4dce34835`（T02 PR #20 基线）；初始 porcelain 为空。只读取 worktree inventory 中的路径信息，未访问旧主目录 dirty 材料。
- 授权：核对、实施、必要测试、独立只读审核、修复、精确 Commit、push 任务分支、创建 PR 到 main；允许内部协调消息。禁止 merge、force/reset/clean、清理、付费/新增额度、生产、真实交易及顶层架构变更。
- 允许路径：`src/trading_system/de/**`、本票 migration、`tests/test_evidence*` 及必要相关测试、`docs/development/evidence.md`、本文件与本票 evidence 回执；必要的 CLI/既有 Workflow 公共适配及 architecture 检查最小修改并解释。
- 输入：IP-6E T03（依赖 T02）/ T04 边界；IP-6D §4.3–4.6、§5.1–5.5/5.9–5.11；prebuild 01 §5.1，02 公共 Ref、时间、存储、事务与 Source Usage；AGENTS、README、invariants、implementation 入口、ADR-005/006/007、Git Workflow、T02-delivery 及实际 T02 源码。正式来源均为 base 内版本。
- 首业务身份：`002594.SZ` / BYD `2026Q1` / 公告 `2026-019`；深交所 Primary、巨潮 Verification；镜像不增加独立性。原始 metadata 不等于 T04 Structured Evidence，不解析六项财务字段、不冻结 ResearchContext、不声明 Strict PIT。
- 真实输入核对：`git ls-files '*.pdf' '*usage*' '*Usage*'` 和当前 worktree 文件检索无已提交真实 PDF / 本票 Source Usage 证据。不从旧主目录复制。真实业务输入/用途许可最终验收暂为 UNKNOWN；继续合成 fixture 工程链，不伪造原件身份、时间或用途许可。

## 最小实现与验收边界

复用 T01 CAS/config/clock/secrets/TEST PostgreSQL 与 T02 持久 Run/Request/Attempt/Result/Publication/Outbox 控制链。仅增加一项本地证据接收能力与必要的公开 capability 接缝，不自建调度/队列或扩展外部效果恢复。

原件先写 CAS 并校验，再在 fenced（租约与运行锁约束）事务内提交 Source、RawArtifact、版本化 RAW Evidence、Lineage、Publication/Outbox；事务失败可留下无 Authority 的 CAS 原件，不自动删除。恢复先查询已提交 publication 并核验 CAS，只有确认本地 Authority 未提交且已核对输入原件才重试；缺件/损坏阻断相依运行。

验收：真实 PostgreSQL TEST 增量及重复 migration；CLI 到正式 Workflow 可追溯；同字节/重复提交幂等、镜像独立性；缺件/损坏/来源冲突/事务失败与恢复；未知时间保持空、真实精度与环境隔离；测试、固定版本独立审查与真实业务可用分别记录。

## 当前状态

R3独立只读审核完成：Standards=PASS、Spec=PASS，限T03合成工程闭环；受审固定HEAD为001dc0e11e57fca496b3e034d3b9493d3e907a94，R2两项P2关闭，无新的P2及以上工程阻断。后续收尾只保存审核文档，不改代码/迁移/测试。push/PR为本轮已授权发布动作，实际URL/远端HEAD以关联PR及本轮T3通知为准。真实业务输入与用途证据 UNKNOWN。人工反馈、实际省时价值、可靠总耗时/费用 UNKNOWN。不自动启动 T04。

## 已实现能力与入口

- `system evidence-submit / evidence-status / evidence-resume`，复现及限制见 [evidence.md](../development/evidence.md)。T03 只发布 `de.raw-evidence@1` RAW metadata，精确 EvidenceRef 使用既有 Kernel `Ref[T]`，没有 Structured Evidence 或研究消费资格。
- Source（站点/角色/官方 URL）、RawArtifact（SHA/storage_key/byte length）、Evidence metadata（不可变版本/Owner/原始时间精度）、Lineage（提交/用途依据/控制身份）、Result/Publication/Outbox 可由同一 Run 查询。已保留 CLI 回执中的示例 Run `0b36eaa1-fcfa-4907-bdd9-161865e93747`，仅合成。
- 一个 SHA 对应一个 RawArtifact/RAW Evidence；同公告不同 SHA 或冲突 metadata 拒绝自动晋升。每次独立接收可有 Result/Publication 接收回执，但 EvidenceRef 不变；双站 Lineage 同 independence_group，不增加独立性。
- CAS 先完成；业务 DB 记录及 Outbox 同事务。缺件/损坏阻断领取，响应丢失先查 publication，事务确认回滚后才重试，旧租约不能发布。CAS 孤立字节保留，不自动清理。

## 必要跨路径适配说明

`workflow/application.py` 新增本地 capability 公共 Protocol（适配接口），`workflow/infrastructure.py` 在既有 Runtime 注入 D&E adapter，不 import D&E 私有模块；环境和定义版本须与运行绑定，不能冒用 T02 定义或替换合成操作。控制表/迁移/原 T02 测试定义均保留，恢复依然只判断已注册本地事务效果。

`cli.py` 作为装配入口注册两个模块的基础设施；`platform/database.py` 只更新 health 所需当前迁移版本为 `0003_evidence`；`tests/test_postgres.py` 只更新新增七张表后的预期总表数（9→16）；`tests/conftest.py` 显式保证原空库迁移测试先执行，避免新增 evidence 测试破坏 CI 的空库前置条件。这些是本票增量迁移/正式 CLI 所必需的最小相关适配，不改隔离或治理文件。

## 验证回执

锁定环境 `uv sync --locked`；Python 3.14.7、PostgreSQL 18.6，依赖版本由基线 uv.lock 固定，未新增依赖。命令/输出/退出详见 [t03-checks.txt](evidence/t03-checks.txt)。早期 Ruff 行宽/格式提示已修正；无被掩盖的失败测试。

1. 新外部 runtime-v1（57303）执行 `provision_postgres.py`，退出 0，真实 PostgreSQL 验证 DEV→TEST / TEST→DEV 均拒绝。无系统服务、付费或真实交易。
2. `with_local_env.py --root <runtime-v1> --environment TEST -- uv run --locked alembic upgrade 0002_workflow` 退出 0；在旧 schema 运行 `system workflow-test --key t03-migration-preservation --value 7 --max-attempts 3 --elapsed-seconds 600 --lease-seconds 30 --backoff-seconds 1 --limit 3`，退出 0。旧 Run `5be99045-a08e-4820-a741-9627f21fd79b`，第二 Result `529c0a75-e97a-40f1-bad3-73812599e0ae`。
3. 相同 TEST `alembic upgrade head` 连续两次退出 0；迁移后旧 Run/Request/ResultRef 均保留，`workflow-status` 退出 0，见命令回执。未重做 T02 全面验收。
4. `pytest -q tests/test_evidence.py tests/test_architecture.py tests/test_workflow.py tests/test_workflow_policy.py tests/test_postgres.py`：68 passed / 21.13s。覆盖 CLI、并发重复、同字节镜像、缺 PDF/usage、CAS 损坏、publication 响应丢失、DB Outbox 前事务中断、旧 lease、官方域名/角色、权限/fixture/时间未知及精度。
5. 最后增加 capability 环境/定义绑定反例后，`pytest -q tests/test_evidence.py tests/test_architecture.py`：36 passed / 3.79s；T02 full_chain / missing_old_handler / unsupported_operation 三个受影响回归：3 passed / 0.79s。不是重新跑全量验收。最终另加 evidence CLI 拒绝非 T03 Run 的边界测试：1 passed / 1.40s；Ruff/mypy 通过。
6. 另建从未使用的 runtime-empty（57304，退出 0），`TS_EXPECT_EMPTY_DB=1 ... pytest -q tests/test_postgres.py::test_migration_from_empty_and_reentrant`：1 passed / 2.63s，真实 TEST 空库→head→重复 upgrade。随后仅运行首份新 Authority 的事务中断/恢复反例：1 passed / 0.71s；失败后 RawArtifact/Evidence/Lineage/Result/Publication 均未部分提交，恢复后成功。
7. Ruff check / format、mypy、architecture、`git diff --check` 通过，`system health` 退出 0 且 revision=0003_evidence。实际 CLI 完成接收，返回 Source/RawArtifact/Evidence/Lineage/publication，原件 hash 可查。详细命令固定在本票回执，测试时间只证明相应一次运行。

## 未验证与下一依赖

1. 真实 BYD PDF 和当前 Source Usage 依据缺失，真实业务 Gate A=UNKNOWN；用户转交的 PW-02 v0.1/2026-09-30 只作历史线索，不放行业务、不转录未核页码或财务事实。没有访问旧主目录、下载真实公告或向模型外送材料。
2. PDF 目前只验 envelope/哈希，不声称完整 PDF 对象结构或内容身份已核；用途字段/依据保存不能自动证明法律合格。available_at/Strict PIT/完整 Gate A 未获证明。T04 六类抽取、Human Verification、Structured Evidence/Context freeze 未实现，且不得 LLM 抽取。
3. D&E Outbox 是持久发布出口，尚无下游消费者/投递器；不把 T02 合成消费者当成真实业务消费者。生产/备份恢复/长期使用价值未验收。

下一可见成果为固定 base/HEAD 的独立只读 Standards+Spec 审核，范围内修复后精确 Commit/push/PR；T04 仍需独立授权和必要真实输入，不自动启动。

## R2 审核与修正

完整只读报告保存于 [t03-r2-report.md](evidence/t03-r2-report.md)，审核过程及R1额度失败见 [独立回执](evidence/t03-independent-review-20261025.md)。受审4090b46的Standards/Spec均FAIL，两项P2，无P0/P1；不是因真实输入缺失而FAIL。

- S1：时间入参增加MINUTE及published_timezone_known，原始字符串/空格或T分隔/真实秒精度保留，未知时区不补偏移，不给PIT可得性；原date/null语义保留。
- F1：Evidence显式保存origin_request_id；当前Run查询只返回本Request的lineage，另返回最初Authority的authority_lineage。查询、重复提交/恢复均校验原始必需依据；其他独立提交的独有用途文件缺件不污染当前回执。
- 本票0003迁移尚未远端发布，直接细化该候选迁移并用新隔离实例验证；旧runtime及历史原样保留，不对已用旧schema伪装升级成功。

修正后真实TEST空库迁移及相关Evidence/Architecture：44 passed / 8.91s。补上原始依据损坏阻断恢复反例后最终Evidence/Architecture：43 passed / 5.19s。修正后另一个新TEST实例runtime-r3-incremental（57306）执行0002→旧T02成功链→0003→重复升级→原key原身份查询，全部退出0；精确命令/结果在 [t03-r3-checks.txt](evidence/t03-r3-checks.txt)。Ruff check/format、mypy、diff-check通过。未重新跑不受影响的T02全面测试。

修正范围仅上述两项；无T04、无真实输入放行、无新增服务框架。待新的固定SHA独立复核，未预先宣布PASS。

## 最终独立工程验收

[R3完整报告](evidence/t03-r3-report.md)已接收并由主执行对照实际修复与测试核验；R3 taskId为 `node:delegated-task:command%3Amcp%3A99709772-9724-4db4-b648-3705c5ef789a%3Adelegate-task%3At03-independent-review-r3-001dc0e`。实际codex/gpt-6.1-sol/medium/default；审核未写入、安装或重跑测试，覆盖base至001dc0e的完整16文件及R2修复差异。

- Standards=PASS，Spec=PASS，S1/F1关闭；未发现P2及以上范围内遗留项。该PASS不扩展到真实Gate A、Strict PIT、生产或投资业务。
- 修正后的最终Evidence/Architecture 43 passed有完整命令/退出；此前44 passed空库组合为摘要证据，不提升为完整原始日志。所有仍适用的早期回执按其版本及范围复用。
- 本地基线/真实分支和T3绑定已重查；收尾前remote main仍为27514b7，无既有任务PR；不改main、不merge、不清理，不启动T04。
- 本轮授权的下一动作：精确文档收尾提交、push本任务分支、创建并关联PR；不等待人工使用反馈。PR CI初始pending可交接，不轮询监控。

真实业务仍因PDF/当前用途证据缺失为UNKNOWN；PDF仅envelope/hash、D&E Outbox无下游consumer，两项功能限制保留。用户实际反馈、可靠总耗时/费用UNKNOWN。工程代码、测试、独立审核、真实业务和实际价值分别判断。
