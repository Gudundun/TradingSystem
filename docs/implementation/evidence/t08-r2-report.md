**T08 R02 固定 SHA 独立只读复审完成：Standards＝PASS；Spec＝PASS_WITH_LIMITS；原 F1／P2＝CLOSED。新增 P0／P1／P2／P3 均为 0。**

结论仅适用于本票已授权的 SYNTHETIC／Fake TEST 工程范围。修复使“发布已提交、完成回执丢失、随后 Policy 撤销”的任务能够对账原发布，同时保留未发布任务和实际新发布的当前资格检查。R01 的 Spec FAIL 和真实 PostgreSQL 红灯均保留，不被本次通过覆盖。本报告不构成 Merge 授权，也不替代合并前最终核对。

**实际身份、配置与起止状态**

本窗口为 [T08-R02｜恢复修正独立复审｜Sol](t3-thread://v1/thread:delegated-task:command%3Amcp%3A054a273a-321c-487e-bc8a-9183b66ea69a%3Adelegate-task%3Aaba0b074-4357-46b7-850b-c26a6a64251a)，平台实际确认父窗口为 [T08｜Research Assessment 主执行｜Sol](t3-thread://v1/mcp:c4ec0bd4-880c-4c96-875c-c59b14787737)，`relationshipToParent=subagent`。这是新 delegate 的第一个 run，两轴均由我完成，没有再次委派。

| 核对项 | 实际结果 |
|---|---|
| cwd／Git root／T3 worktree | `C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-42626faa` |
| 实际 Git 分支／平台分支 | 均为 `t3/t08-independent-review` |
| 固定 base | `7a40b964c71214d5e6683abec3295189f6ca76d1` |
| 固定受审 HEAD | `0019658bfb5ef745dbd88aa82733631bdfbd005e` |
| 开始／结束 HEAD | 均与固定受审 HEAD 一致 |
| 开始／结束 dirty | `git status --porcelain=v1` 均为空 |
| merge-base | 等于指定 base |
| 实际 provider／model | `codex / gpt-6.1-sol` |
| 平台配置 | `reasoningEffort=medium`、`serviceTier=default` |
| 权限模式／实际操作 | `full-access`；本轮仅只读 |

身份、父子关系和绑定来自平台 `t3_thread_read`／list；模型选项来自省略写入参数的 `t3_thread_configure` 读取。平台记录证明所选配置，不额外声称鉴定了后端内部实现。

**原件、依赖与完整覆盖**

已全文读取 `t08-r2-brief.md`、`t08-review-original-brief.md`、`t08-r1-report.md`，并通过平台读取主窗口首条原始任务。无关联 Issue，Issue 专属项不适用。

规范核对包括本 checkout 的 AGENTS、README、invariants、ADR-005／006／007、Git Workflow、Issue 自主执行流程及 project coordination。规格从 implementation README／final spec 展开至 IP-6D 原文 §4.10、T08 批准依赖图、code-start-gate、prebuild 01 §5.2、prebuild 02 的 Owner／精确引用／输入与时间／恢复边界，以及 Research V1.1 原来源相关条款。早期 ThesisFormationRequest 按后到接口取消关系理解，没有据此扩展本票。

已读取 T04／T06／T07 交付中的相关依赖能力和限制、T04 R3、T06 R1／R2、T07 R1／R2 原审查及相关固定检查回执；同时检查当前实际复用代码。Git 祖先关系确认下列提交均已包含于固定 base：

- T04：`bc4457c76ac0d71997464eef1651db7ba2d15c7b`
- T06：`fdc93a1bc108b209b51e5d445e84e08ec1760a95`
- T07：`5583c6cb54d329f428b51a3107e5b1ecef6956a5`

完整 base→HEAD 为 **7 个提交、28 个文件，2429 行新增、3 行删除**。提交序列为：

`179db36 → 3738120 → 68a9140 → 2cd0b99 → 80e329b → 4351b71 → 0019658`

实际覆盖全部变更正文及修改 hunk：

| 分组 | 全部覆盖文件 |
|---|---|
| Research 实现与入口 | `research/application.py`、`research/contracts.py`、`research/infrastructure.py`、`research_cli.py`、`cli.py` |
| 上游 Owner 端口与 Fake | `de/verified/infrastructure.py`、`governance/infrastructure.py`、`model/contracts.py`、`model/fake.py`、`model/infrastructure.py` |
| 数据库 | `platform/database.py`、`0008_research.py` |
| 六份测试 | `test_research.py`、`test_research_fake.py`、`test_research_integration.py`、`test_model_fake.py`、`test_market_integration.py`、`test_postgres.py` |
| 十份文档／证据 | `research-assessment.md`、`T08-delivery.md`，以及 `t08-fixed-checks.txt`、`t08-recovery-fixed-checks.txt`、`t08-s01-report.md`、`t08-review-original-brief.md`、`t08-r1-report.md`、`t08-r1-red-revoked-recovery.txt`、`t08-r2-brief.md`、`t08-r2-fixed-checks.txt` |

**F1 关闭的具体依据**

原问题是 `validate()` 无条件按当前 Policy 资格校验，使 T02 在查询既有 Publication 之前因撤销而阻断。修正后的边界由以下实际控制流共同支持：

1. **历史资格限定于精确 snapshot 的既有正式发布。**  
   [ResearchStore.validate():182](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-42626faa/src/trading_system/research/infrastructure.py:182) 使用当前冻结输入的 `input_snapshot_ref.object_id` 查询 Assessment，要求存在关联 Publication，且 `p.completion_id=a.completion_id`。只有查到该记录才传入 `historical=True`。另一份 snapshot 即使使用同一 Context 或 Policy，也不能借用这个查询结果。

2. **查到发布后仍完整核验输入。**  
   [ResearchStore._load():161](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-42626faa/src/trading_system/research/infrastructure.py:161) 继续要求精确字段和 `version="1"`，读取 snapshot 的 CAS 字节，验证内容哈希，并与重新解析的冻结输入逐字节比较。  
   [ResearchStore._resolve():113](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-42626faa/src/trading_system/research/infrastructure.py:113) 仍读取正式 ModelRun、Context 和 Policy evaluation，检查权威对象与实际模型输入一致、主体／as_of／PASS、实际模型身份及时间先后。历史模式没有绕过这些检查。Policy 的历史读取仍验证快照、参数、evaluation Context、精确 evaluator 和原判定；改变的是对既有发布不再要求“当前未撤销”。

3. **T02 仍按自己的 completion 身份对账。**  
   T02 在持有 Run 行锁的同一事务内执行上述校验；之后通过当前 Request 的 `completion_id` 查询 Publication，再完成原 Request／Attempt。修复没有让 Research 查询直接选择或完成其他任务。正式 admission 会冻结自己的 snapshot，同一 ModelRun 的唯一约束阻止另建重复 snapshot；没有发现可经正式入口把别的任务或 snapshot 的发布冒用为本次完成的路径。

4. **实际新发布仍检查当前资格。**  
   [ResearchStore.publish():204](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-42626faa/src/trading_system/research/infrastructure.py:204) 仍调用默认 `historical=False` 的 `_load()`。即使此前的 `validate()` 因已有发布采用历史核验，也不会将这一资格传给新的发布。T02 原来的发布前后租约、Request／Attempt／completion 身份和 deadline 围栏均未修改。

5. **组合测试对应原反例，并保留未发布反例。**  
   [新增组合测试:331](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-42626faa/tests/test_research_integration.py:331) 执行 `publish → 不 complete → revoke → 新实例 recover`，断言恢复为 `SUCCEEDED`、清除 block、返回原 Assessment，且 Assessment／Publication／Outbox／模型调用数量不增加。同一 Policy 下另一未发布 snapshot 仍为 `INPUT_INTEGRITY`，没有结果。

已发布输入损坏的历史分支没有新增专门组合运行回执；但源码明确仍经过上述 CAS、权威成员及冻结内容比较，损坏会在 T02 对账前被拒绝。我没有把“查到 Publication”视为足以跳过完整性核验。

据此，**原 F1 的触发链已被最小修复截断，未发现误放宽新发布、跨 snapshot 或 completion 身份的可行路径，F1＝CLOSED。**

**两轴结论**

| 审核轴 | 结论 | 依据 |
|---|---|---|
| Standards | **PASS** | Owner、依赖方向、只读端口注入、TEST 隔离、历史保护及授权边界保持；修复仅增加一次既有发布查询，未引入新框架或恢复机制 |
| Spec | **PASS_WITH_LIMITS** | 已授权的精确证据投影、正式 Assessment、Unknown／Contradiction、冻结版本与时间、原子发布及恢复闭环满足本票范围；F1 已关闭 |
| 新增发现 | **P0=0／P1=0／P2=0／P3=0** | 没有需要主线修复的新发现，因此无新增反例或最小修法条目 |

对 R01 未变部分，我自行核对原代码和树后复用有效结论：合法引用不能洗入任意自由断言；零／false 与未知分开；矛盾在候选晋升前扫描；重复候选不增加 Claim 数；实际模型输入必须与正式 Context／Policy 一致；补充问题只形成正式请求，未自动补来源或启动 T09。

复杂度与本票目标相称。Research 复用 T02／T04／T06／T07，正式事实由确定性字段投影生成，没有新增通用 Agent、调度器、规则平台或外部调用。两个旧表数断言均精确从 44 改为 48，对应新增四张 Research 表，没有删除或放松断言；旧迁移、T02、依赖和锁文件未改。

**原始证据复用与版本边界**

本轮是源码、测试定义、Git 差异和原始回执的只读核查，**没有重跑任何测试或检查**。

| 证据版本 | 原始结果 | 本轮采用方式 |
|---|---|---|
| `68a9140` | 全套 **465 passed／1 failed，exit1** | 保留恢复测试提前期待成功的失败；仅复用未变范围 |
| `2cd0b99` | **166 passed，exit0**；Ruff／format／mypy／pre-commit exit0 | 已核对恢复测试仅补显式 `recover()` 和 `RETRYABLE_FAILURE` 中间态断言，最终结果及调用次数断言保留 |
| `80e329b` 生产代码＋新组合测试 | **1 failed／12.72s，exit1**，实际 `INPUT_INTEGRITY` | F1 红灯实证；不声称旧 HEAD 本来包含该测试 |
| `4351b71` | **67 passed／39.34s，exit0**：18 真 PG＋30 纯核验＋19 架构；全部静态和 pre-commit exit0 | 与修正控制流及组合测试断言一致 |
| `0019658` | 相对 `4351b71` 仅三份文档／回执变化 | 核对代码／测试／迁移树相同后采用对应证据；不声称两者 SHA 相同或最终 HEAD 全套重跑 |

`4351b71` 与受审 HEAD 的树逐一相等：

- `src`：`e753367ea3cc6a38e63338b6770387221383d6bb`
- `tests`：`cefe6ea197e41cacbf2f804dd5a9f88346359c2e`
- `migrations`：`e1b17cd3ad771095c0cffb73ffd556482e069e45`

原始绿灯记录恢复 Run 为 `5c39790e-2ec1-4e09-a9e4-febe6e523a83`，原 Assessment 为 `69e6d9cf-473c-4699-ba6f-e99d00956e3b`，四项数量 `[9,9,9,12]` 前后相同。这是既有运行证据，未冒充本审核者运行。

**保留三项限制与收尾**

1. 本轮未执行测试、静态检查、迁移、服务或业务 CLI，也未实时核验远端最终 HEAD／checks／reviews；新 SHA CI 与合并条件由主线另行核对。
2. 通过范围仅为 SYNTHETIC／Fake 工程链。真实 BYD、Provider、真实 Policy 参数与签认、Gate A、真实 Strict PIT 和投资价值继续 **UNKNOWN**，没有将这些批准的未知项当作工程失败。
3. 当前仅覆盖 T04 窄财务字段投影；Research Outbox 和补充请求无 consumer，未证明下游送达、通用研究能力或实际用户价值。

本轮未编辑或保存文件，未安装、运行测试、迁移或服务，未执行 Git／GitHub 写入、关联／watch PR、Merge、清理、归档或再委派，未读取 E: 旧 dirty 内容。结束时固定 HEAD、分支、平台绑定和 clean 状态均再次核对一致。报告全文由主线保存；下一步是主线接收复审并按既有授权核对最终远端状态，本窗口到此停止。

PR https://github.com/Gudundun/TradingSystem/pull/27, head 0019658bfb5ef745dbd88aa82733631bdfbd005e, checks UNKNOWN, reviews 本地独审 Standards=PASS / Spec=PASS_WITH_LIMITS（F1 P2 CLOSED，新增P0-P3均0）；GitHub reviews UNKNOWN。
