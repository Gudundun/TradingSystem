# T11 正式 Genesis Portfolio State

## 直接授权与开工

2026-10-28 用户直接授权：先合并T10 PR30，再启动T11；T11允许开发、测试、Commit/Push/PR、独立审核及Pre-merge，不允许自动Merge T11或启动T12。无Issue，不建Issue。禁止历史清理、归档、真实账户/资金/服务、额外费用和无必要流程/文档。

T10已按精确HEAD `b1b4870e4b96606a2da7861f532bcea1ad707004` 授权squash合并：[PR30](https://github.com/Gudundun/TradingSystem/pull/30)，Merge SHA `59414b045a5fdfe2d50caa4b7ca95748f974fccc`，实时origin/main已确认包含；整个合并树与最终HEAD完全相同，合并前HEAD/main/CI/冲突/独审有效性均未实质变化，未重复测试或审核。T10记录为 **SYNTHETIC/TEST 限定工程验收通过**。合并后main CI [40686273544](https://github.com/Gudundun/TradingSystem/actions/runs/40686273544)启动时IN_PROGRESS，最终状态另核；不把排队/运行中说成成功。

本T11工程base是该Merge SHA。原T10分支、两个子任务worktree、runtime和历史资源全部保留；主会话在本clone新建 `codex/t11-coordination` 仅准备派单，项目root及实际目录仍 `D:\TradingSystem_Development\T10-20261028-163908`。T11实现须使用平台delegate准备的独立worktree，实际绑定由执行者回报，不假定thread空字段或目录名表明失败。

## 正式范围与最小实现

依据IP-6E T11及DAG（唯一直接依赖T02）、IP-6D §4.15/4.24/4.25、冻结Portfolio Owner与账本→状态事实链，使用现有Python/PostgreSQL/Alembic/T02工作流，不新增服务或新治理机制。

Portfolio Owner正式创建SHADOW PortfolioRun，记录人民币1000000元Genesis事实，由账本事实形成State V0；提供确定性reducer重建与一致性核验。验证幂等、可追溯、原子发布/失败恢复，拒绝测试Fixture直接冒充State。真实资金/账户无输入。T11不实现Fill记账、T12 Plan、审批、交易或泛化多事件会计框架。

工程执行与证明分开：DEV可经正式Owner入口创建本地SHADOW Genesis事实并重启读取/重建；TEST隔离环境验证同一Owner路径及负例，不把Fixture直接当State，不把TEST/DEV等同PROD。不放开T01的PROD禁用，生产部署和Restore门仍保留。正式Genesis指由Owner经事务账本产生且可追溯，不是以测试夹具绕过Owner，也不表示存在真实资金。

Sol负责Owner契约、主链、事务/恢复与集成；优先评估冻结后可独立验收的DeepSeek V4 Flash High窄包，如纯结构校验/有限确定性reducer及负例。金融账本关键边界由Sol定型并独立核验，不为比例拆包。正式独审与开发分开。后续在本记录追加实际包、路由、返工、证据与限制，不另建台账。

当前仅完成授权/规格恢复和隔离派单准备，尚未实现、测试、PR或审核；不宣称T11工程或业务验收。

## 2026-10-28 主执行实现与验证

上文“仅准备”保留为开工时状态；本节记录本轮实际进展。直接授权范围为开发、测试、Commit、Push、PR；本执行会话不发起正式独审或 Pre-merge，由父主线收到交付后安排，不 Merge、不启动 T12。

### 身份、依赖与必要性

- 平台主执行会话：<t3-thread://v2/37ccf30f-321a-441e-b13c-5cb64d355e13/thread:delegated-task:command%3Amcp%3A1e9f8ea3-c11f-4d68-ab76-1ef3ee7f0afb%3Adelegate-task%3At11-sol-main-20261028-01>；实际 `codex / gpt-6.1-sol / reasoningEffort=medium`，父子关系为 subagent。
- cwd/worktree：`C:\Users\tanghulu\.t3\worktrees\T10-20261028-163908\t3-b1a5e5a3`；branch：`t3/portfolio-genesis-reducer`；开工 HEAD：`88ad0b303354c9e7d3b6d6304cb33469f0787ecd`，开工 status 干净。
- 平台 project root：`D:\TradingSystem_Development\T10-20261028-163908`；公共 `.git`：该 root 的 `.git`。平台 project、thread 与 Git worktree 绑定一致。未写原 E: 项目、旧 TradingSystem worktree、T09 或父线工作区。
- **完整审核 base：`59414b045a5fdfe2d50caa4b7ca95748f974fccc`**。准备提交 `88ad0b3` 仅新增本交付文档，必须包含在全文差异内。开工时 `git ls-remote origin refs/heads/main` 为该 base。
- 无关联 Issue；Issue 状态和原生依赖不适用。读取 IP-6E T11、DAG T11，唯一直接依赖为 T02；本 base 已包含其 application/contracts/infrastructure/migration 与交付/最终独审证据。本轮实际复验 T02 相关回归，不把 README 历史“未推送”快照当实时状态。
- 读取 AGENTS、README、invariants、实施基线/正式规格入口、IP-6D §4.15/4.24/4.25/4.29/4.38、prebuild 01 §5.9 与 02 Owner/存储/模式/账本/恢复、开工门、Git Workflow、ADR-005/006、当前模型能力策略及本开工记录；只读 `git show 30ac17e:docs/workflows/project-coordination-v1.md` 采用的模型分工，不合并 PR29。
- 必要性：现有 Portfolio 只有包边界，缺 Owner 正式 Genesis；T12 后续需要正式 State。最小计划为：冻结封闭 Genesis 契约 → Owner/T02 原子事实与 reducer → TEST 故障/负例 → DEV 正式 CLI 创建与重启读取 → 精确提交/PR。复用现有设施，无新服务、通用会计框架或治理流程。

### 实现与权威边界

1. `portfolio-genesis` 经 T02 AdmissionFreeze 冻结唯一 PortfolioRun 初始化命令，重复 intake 保持原 WorkflowRun，冲突内容或不同 intake 复用 PortfolioRun 身份被拒。命令只含 contract、PortfolioRun ID、DEV/TEST environment 和 SHADOW mode；不接收本金覆盖、State、持仓、Fixture、账户、Plan 或 Approval。本金由 Owner 按采用规格固定为 CNY `1000000.00`。
2. T02 租约事务内生成 `portfolio.runs → ledger → states → publications/outbox`，Ledger 使用封闭 `OPENING_CASH`、`OWNER_GENESIS` 来源、Portfolio Owner、精确 WorkflowRun/Request/Attempt/Completion 关联及实际数据库时间。六张表（含 admission commands）由 `0012_portfolio_genesis` 创建，FK/unique/check 与 append-only trigger 保护持久化；未修改既有迁移。
3. `rebuild_genesis` 只处理一条 Genesis 事实，得到现金/空持仓 State V0；多条、缺失、错误金额/币种/Owner/source/环境/PortfolioRun、无时区时间均拒。`StateRef.version` 为严格整数 `0`，拒绝 `"0"`、false、浮点及正版本；不借用 Thesis VersionRef，不改 Kernel。
4. `PortfolioStore.read/result` 是正式读取入口：按精确 StateRef 查询 Owner 账本重建，再核对持久化 State、Run/命令、实际 T02 请求/Attempt、Publication/Outbox 完整一致性。纯 DTO/reducer 可以在测试中构造，但不能作为 Owner 的权威输入；只有通过完整持久事实链的读取才是已发布 State。
5. 发布失败全部回滚；提交已成功但响应/进程丢失时由 T02 reconcile 原 Request，不重复 Ledger。发布前后均保留 T02 lease/deadline fence，读取历史不产生新副作用。`portfolio-status` / `portfolio-rebuild` 都从账本重建并校验；`portfolio-rebuild` 不修写历史、不创建新 State 版本。
6. 架构守卫及非法合成代码验证 Portfolio 不能创建 Plan/Approval/Execution authority 或依赖这些模块；本轮 Portfolio SQL 只写自有 schema。该静态防线不宣称是恶意代码沙箱；现有 DEV/TEST 应用数据库身份也不是每个 Python 模块独立的数据库账号。

### 实际验证与原失败

本地外置自有 runtime：`C:\Users\tanghulu\.local\share\tradingsystem-t11\runtime-20261028-01`，loopback port `55511`。使用独立 DEV/TEST 数据库、角色和 Storage namespace；[provision 回执](evidence/t11-provision.txt)证实双向跨库连接被拒。凭据仅存外置受限目录，未输出或提交。uv cache、pytest basetemp/cache 均为 T11 自有外置路径，没有修旧目录权限或清理历史。

| 证据 | 实际结果与范围 |
|---|---|
| [首轮静态检查](evidence/t11-static-initial.txt) | 2 个 E501 格式问题和 1 个 B017 过宽异常断言；已修，原回执保留 |
| [首轮类型检查](evidence/t11-mypy-initial.txt)、[首轮单元/架构](evidence/t11-unit-initial.txt) | mypy 成功；55 passed |
| [首轮集成](evidence/t11-integration-initial.txt) | 21 passed、1 failed；空 TEST 库迁移/重复升级、71 表及健康通过。失败测试错误地以调用者未来时间当作实际租约过期，生产路径按设计使用 DB wall clock，因此未抛 LeaseLost |
| [修正后限定集](evidence/t11-targeted-final.txt) | 75 passed；测试改用 T02 明确 TEST-only fixed clock 验证时间边界，并新增实际 DB `pg_sleep` 耗尽租约后的最终 fence 回滚验证；未放宽实现 |
| [实际进程退出](evidence/t11-process-crash.txt) | 1 passed；独立 Python 进程提交 Genesis 后 `os._exit(71)`，新 Runtime 对账成功且保持一套事实 |
| [最终验收集](evidence/t11-acceptance-final.txt) | **101 passed / exit 0**：25 项 T11 契约/reducer、21 项 T11 集成、30 项架构、4 项 PostgreSQL 迁移/健康/隔离、21 项 T02 回归。中间错误、并发重复、重启读取、逐表回滚、append-only、伪造输入、损坏/不完整链拒绝、原 Request 恢复、真实/固定时间租约均覆盖 |
| [市场空库迁移适配](evidence/t11-market-migration-final.txt) | 1 passed / exit 0；只验证改动的精确表数断言和重复升级，未跑行情全套 |
| [Ruff](evidence/t11-ruff-final.txt)、[format](evidence/t11-format-final.txt)、[mypy](evidence/t11-mypy-final.txt) | 全仓静态检查 exit 0；未为数量运行全库本地业务回归，远端 CI 按现有工作流运行全库 |

### DEV 正式运行与使用入口

本轮通过 `system portfolio-genesis` 正式命令创建，不是测试注入 State：

- WorkflowRun `4caceba9-af1c-4223-8826-c412f152742a`；PortfolioRun / State object ID `5e6cbfc9-09d6-4c7e-a193-b6addfd8f2db`，state version **0**。
- Ledger event `ab3ac027-958c-4a09-887f-9472284a3d48`；source `OWNER_GENESIS`；owner `PORTFOLIO`；DEV + SHADOW；CNY `1000000.00`，positions `[]`。
- [创建输出](evidence/t11-dev-genesis.json) → [实际停止/启动 DB](evidence/t11-dev-db-restart.txt) → [新 CLI 进程重建读取](evidence/t11-dev-rebuild-after-restart.json)。重启前后输出完全相同。
- [完整 Owner 事实链](evidence/t11-dev-owner-chain.json)含实际 DEV database/role/storage、schema revision、命令、Run、Ledger、Publication/Outbox、重建 State 及精确引用；[DEV health](evidence/t11-dev-health.json)成功。该本金是采用的标准 SHADOW 资本，不是真实存款。

新初始化命令 JSON（必须自行使用一个新 PortfolioRun UUID，同一命令重试复用原 key）：

```json
{"contract_version":"portfolio.genesis@1","portfolio_run_id":"<new-lowercase-uuid>","environment":"DEV","portfolio_mode":"SHADOW"}
```

在已按 bootstrap 说明建立并迁移到 `0012_portfolio_genesis` 的独立 DEV/TEST 环境，经现有 `scripts/with_local_env.py` 注入配置，执行：

```text
uv run --locked system portfolio-genesis --command-file <external-json-path> --key <stable-intake-key> --max-attempts 3 --elapsed-seconds 600 --lease-seconds 30 --backoff-seconds 0 --limit 2
uv run --locked system portfolio-status --run-id <workflow-run-id>
uv run --locked system portfolio-rebuild --run-id <workflow-run-id>
uv run --locked system portfolio-resume --run-id <workflow-run-id> --limit 2
```

`--run-id` 是 WorkflowRun，不是 PortfolioRun。状态/重建只读；未完成返回 2、失败返回 1、SUCCEEDED 返回 0。PortfolioRun ID 一旦被一个 intake 保留，不允许通过新 key 再初始化；重试遵循同一 T02 请求与显式预算。命令与环境不一致会拒绝，不自动切换 DEV/TEST。

### 模型开发包与待父线验收

能力目录实际确认 `acpRegistry_deepseek_harness / ["deepseek-official","deepseek-v4-flash"]` 可调用，真实目录选项支持 `reasoning_effort=high`；本轮未调用。最小 Genesis 中 reducer 校验、账本精确引用、事务恢复与负例均涉及关键金融边界；仅拆少量结构代码/测试的交接成本高于独立收益，因此不为比例拆包。

| 自然开发包 | 实际模型/会话 | 本执行方验证 | 返工/接管 |
|---|---|---|---|
| Owner 契约、封闭 reducer、账本/State | 同上主执行会话，Sol Medium | 契约/负例及 DB 重建通过 | 无他模型接管；普通实现自检 |
| T02 事务/恢复、迁移、CLI 集成 | 同上，Sol Medium | 并发、故障、租约、实际进程退出及迁移通过 | 修正 1 个错误的测试时间假设，增加真实 DB 时钟验证；未放宽生产路径 |
| DEV 运行/重启/证据与 PR | 同上，Sol Medium | 非 Fixture Owner 事实链已保存 | 静态检查 3 项普通修正；无 DeepSeek 调用/返工 |

正式独审和 Pre-merge：**待父主线新 Sol 执行，不能用本实现自检代替**。本地有限工程验证已完成，T11 独立工程验收尚未签定；DEV 运行只证明本地正式 Owner Genesis 可用。没有 T12 Plan、投资审批、交易、Fill/费用/T+1/CurrentState 演进、PROD、生产 Restore Drill、真实账户/资金或用户投资价值证据。Outbox 只证明原子持久化，没有 Portfolio 事件消费者/外部投递证明。总 Token、总耗时及总费用 **UNKNOWN**。

模型表现与下一任务分配建议（不授权下一任务）：
1. Sol 完成关键账本、恢复与集成；本地有效验证已通过，独审仍待父线。
2. 1 项测试假设修正与 3 项静态问题保留原失败，未发生模型升级或接管。
3. DeepSeek 未调用；本次不提供新的 DeepSeek 能力证据。
4. 后续若有冻结接口后的独立结构/确定性逻辑包，可再评估 DeepSeek High；不降低 Sol 对金融关键边界的责任。

## 父主线接收、T10收口与R01

主实现提交 `4dfb361e0726eae9900498cbc1d9e536b13bcfba` 已Push并创建 [PR31](https://github.com/Gudundun/TradingSystem/pull/31)，父主线立即link并读取完整子会话结果、实际代码、DEV Owner事实链及验收原回执，再将协调分支仅fast-forward到该提交。实现者会话已completed，无并发写入；实现worktree及全部runtime保留。完整审核base仍 `59414b045a5fdfe2d50caa4b7ca95748f974fccc`。

T10合并后main CI [40686273544](https://github.com/Gudundun/TradingSystem/actions/runs/40686273544) 已SUCCESS；PR30的[Post-merge回执](https://github.com/Gudundun/TradingSystem/pull/30#issuecomment-6469029503)记录精确HEAD、Merge SHA、main整树一致及自身CI。T10收口为 **SYNTHETIC/TEST 限定工程验收通过**，不清理/归档，不从T10结论推断T11通过。

新独立Sol R01 <t3-thread://v2/37ccf30f-321a-441e-b13c-5cb64d355e13/thread:delegated-task:command%3Amcp%3A1e9f8ea3-c11f-4d68-ab76-1ef3ee7f0afb%3Adelegate-task%3At11-r01-sol-full-20261028-01> 实际 `codex/gpt-6.1-sol/medium`，固定base→4dfb361完整2提交34文件，Standards **FAIL（S-01/P2）**、Spec **PASS_WITH_LIMITS（0 finding）**。独立55项纯/架构和静态通过，PG/DEV复用原证据；在无数据库复现中确认新CLI受理后tick失败丢已知Run/Request/Attempt、trace固定及duration为0。原[简报](evidence/t11-r01-brief.md)与[完整报告](evidence/t11-r01-report.md)保留，不把该轮报为通过。审核中的离线空cache失败及首次工具检查范围误入历史目录分别保留报告，不归因本实现。

4dfb361的 [PR CI40688150565](https://github.com/Gudundun/TradingSystem/actions/runs/40688150565) 与 [push CI40688138876](https://github.com/Gudundun/TradingSystem/actions/runs/40688138876) 已SUCCESS；[PR回执](evidence/t11-ci-4dfb361-pr.json)、[push回执](evidence/t11-ci-4dfb361-push.json)、[原日志](evidence/t11-ci-4dfb361-log.txt)封存。CI不抵消S-01，当前不申请合并。

## S-01 最小修正与待复核

父Sol在原T11授权范围直接修复小发现，未新派开发包：复用现有日志器，入口记录唯一trace、实际起始时间和run；保留一个Runtime实例，在异常分支取可得active_claim，日志记录实际run/request/attempt、耗时及安全异常类型，stdout返回同一trace/可得身份。未打印异常正文或驱动payload；尚未受理/领取的身份保持null，不伪造。Owner、账本、reducer、数据库迁移及成功响应结构均未改变。

新增三种无数据库失败负例（受理失败、已受理但未Claim、发布阶段已Claim），每种重复两次检查trace唯一、stdout/stderr关联、已知/未知身份、实际耗时、安全类型、秘密及异常正文不外泄、连接释放。先对原实现运行[red回执](evidence/t11-s01-red.txt)：3 failed；修正后[green回执](evidence/t11-s01-green.txt)：58 passed（3诊断+25契约/reducer+30架构），exit0；[pre-commit](evidence/t11-s01-precommit.txt)四项通过。red日志包含明确标记的synthetic canary字面值，不是真实凭据；未输出或提交实际运行密码。此验证为CLI控制流/诊断测试，不声称新PG故障复演；未重跑不受影响的101项PG/DEV验收，原有效证据继续复用。

S-01当前仅主线修正并复验，须新独立Sol在新固定SHA复核后决定关闭。开发模型仍全Sol，无DeepSeek调用或其他模型接管；此次是原主链包的审核返工，不新增自然开发包。R01一轮另列，R02及最终CI/Pre-merge待完成。无T11 Merge/T12授权，保持停止边界。

## R02完成与最终文档封存

新独立Sol R02 <t3-thread://v2/37ccf30f-321a-441e-b13c-5cb64d355e13/thread:delegated-task:command%3Amcp%3A1e9f8ea3-c11f-4d68-ab76-1ef3ee7f0afb%3Adelegate-task%3At11-r02-s01-recheck-20261028-01> 实际 `codex/gpt-6.1-sol/medium`，隔离 `C:\Users\tanghulu\.t3\worktrees\T10-20261028-163908\t3-ff791c1a`，开始/结束clean，固定完整base→`9a277235665e947f9f3c4b207032aa4dff13f0ac`。读取R01完整简报/报告，复用未变Owner/账本/PG/DEV全文结论，逐一全文核对其后11个变化文件及必要相邻Runtime/日志器；没有其他未审实质变化。原[简报](evidence/t11-r02-brief.md)、[完整报告](evidence/t11-r02-report.md)封存。

R02结论：Standards **PASS**、Spec **PASS_WITH_LIMITS**；**S-01/P2在9a27723关闭，0项未关闭/新发现**。R01对4dfb361的FAIL保留，不回改历史。独立重跑58项测试及Ruff/format/strict mypy成功；另以实际Runtime+替身存储验证发布失败、完成失败、第二tick恢复失败、两tick正常完成4种控制流，确认active_claim不串到后次失败、成功输出结构保持；没有连接PG，不说成PG故障复演。空离线cache缺mypy wheel的失败及同HEAD环境副本恢复路径保留原报告，未循环重试或改路由。模型Token/总耗时/费用仍UNKNOWN。

受审9a27723自身 [PR CI40689923550](https://github.com/Gudundun/TradingSystem/actions/runs/40689923550) 与 [push CI40689914442](https://github.com/Gudundun/TradingSystem/actions/runs/40689914442) 均SUCCESS；全套结果见[PR日志](evidence/t11-ci-9a27723-log.txt)，[PR回执](evidence/t11-ci-9a27723-pr.json)与[push回执](evidence/t11-ci-9a27723-push.json)保留。主线查询时PR OPEN、MERGEABLE/CLEAN，live main仍 `59414b045a5fdfe2d50caa4b7ca95748f974fccc`，与审核base相同；GitHub reviews=[]，平台独审与GitHub正式approval分开记录。

此次仅封存R02原报告/简报、受审版本CI及本段交付记录，不改代码、测试、迁移、依赖、规格或授权。按Git Workflow §6.1核对文档保留原限制，无扩大完成/权限声明；审核适用于封存后相同实现范围，不说成SHA相同。9a27723的src树 `8165bf39cc78a9a5edf9b6c71cba43c7c0b4f038`、tests树 `a48bac5f2b5e1eb2376c74c173453a2bb9fa596a`、migrations树 `eefa753f7788a3685c27b2ec8d3d59b102846eaa`，封存后再次核对。

本段将形成新HEAD，须核对其自身CI，不能借用9a27723绿灯。最终完整HEAD、main、CI和Pre-merge结果写PR说明及主线回复，避免递归生成封存提交。当前质量为修正实现已独审通过且受审版本CI成功；最终新HEAD Pre-merge待核。通过后止于可申请合并，等待用户Merge T11；不启动T12、不清理/归档。开发3个自然逻辑包均Sol（3/3，100%），DeepSeek未调用（0/3）；父Sol S-01返工属原包，审核R01/R02两轮另列，不代表Token/成本/贡献比例。

完成能力仍限定Genesis、DEV/TEST：正式Owner链可用、StateV0可重建，不代表PROD、生产恢复验收、Fill/费用/T+1/CurrentState、Plan/审批/交易、真实资金账户、Outbox外部投递或投资价值成立；不因工程质量通过消除UNKNOWN。
