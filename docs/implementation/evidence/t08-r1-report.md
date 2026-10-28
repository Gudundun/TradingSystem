**T08 固定 SHA 独立只读审核完成：Standards = PASS；Spec = FAIL。发现 1 项 P2，P0/P1/P3 均为 0。**

问题发生在“Research 发布已提交、Workflow 完成回执丢失、随后 Policy 撤销”的组合场景：恢复校验把既有发布的对账当成了新的发布资格检查，导致已有正式结果的 Workflow 无法完成。该问题属于本票批准的 Fake 工程恢复范围；真实 BYD、Provider、Policy 签认、Gate A、Strict PIT 和投资价值的 UNKNOWN 未被当作缺陷。本报告不构成 Merge 授权。

**固定身份、配置与起止状态**

本审核窗口为 [T08-R01｜固定SHA独立审核｜Sol](t3-thread://v1/thread:delegated-task:command%3Amcp%3A054a273a-321c-487e-bc8a-9183b66ea69a%3Adelegate-task%3Ae291dbc2-a003-4572-a396-58375d0cd73b)，平台确认其父窗口为 [T08｜Research Assessment 主执行｜Sol](t3-thread://v1/mcp:c4ec0bd4-880c-4c96-875c-c59b14787737)，`relationshipToParent=subagent`。两个审核轴均由我完成，没有再次委派，也没有调用 code-review 技能的并行机制。

| 核对项 | 实际结果 |
|---|---|
| cwd / repository root / 平台 worktree | `C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-6d370910` |
| 实际 Git 分支 / 平台分支 | 均为 `t3/t08-readonly-review` |
| 固定 base | `7a40b964c71214d5e6683abec3295189f6ca76d1` |
| 固定受审 HEAD | `80e329bf7da1da296986ab34012dbfc146937824` |
| 开始与结束 HEAD | 均与固定受审 HEAD 一致 |
| 开始与结束 dirty | `git status --porcelain=v1` 均为空 |
| merge-base | 等于固定 base |
| 实际 provider / model | `codex / gpt-6.1-sol` |
| 平台配置读取 | `reasoningEffort=medium`、`serviceTier=default` |
| 权限模式 | `full-access`；本轮实际仅执行只读操作 |

模型和选项由平台 `t3_thread_read`、`t3_thread_configure` 的只读返回核对，不以提示词中的要求代替配置证据，也不据此声称鉴定了后端内部实现。

**审核原件与实际覆盖**

已全文读取 [原始审核简报](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-6d370910/docs/implementation/evidence/t08-review-original-brief.md)，并读取主执行窗口首条原始任务。无关联 Issue，Issue 专属项不适用。

Standards 原件包括本 checkout 的 `AGENTS.md`、`README.md`、`invariants.md`、ADR-005/006/007，以及 Git、Issue 自主执行和 project coordination 三份工作流。

Spec 从 implementation README、final spec 入口展开至：

- IP-6D 原文 §4.10 Research，以及相关 Owner、版本、恢复和测试条款。
- 批准依赖图 T08：直接依赖 T04/T06/T07，正式交付为 Assessment、Claims、EvidenceRefs、Unknowns/Contradictions。
- code-start-gate：规划开工门与实际验收分别理解。
- prebuild 01 §5.2、prebuild 02 的 Owner、精确引用、输入封闭、时间、发布及恢复边界。
- `sources/会话规范摘录.md` A02 Research V1.1；其中早期 ThesisFormationRequest 表达按后到接口取消关系理解，没有据其扩展本票。

另外读取了 T04/T06/T07 原交付、T04 R3、T06 R1/R2、T07 R1/R2 原审核及相关固定检查回执，并核对当前复用的 T04 Context、T06 Gateway、T07 Policy 和 T02 恢复/发布实际代码。旧报告的通过没有直接转移为 T08 的通过。

完整检查范围为 **base→HEAD 五个提交、24 个变更文件，2111 行新增、3 行删除**：

| 分组 | 实际覆盖文件 |
|---|---|
| Research 实现与入口 | `research/application.py`、`research/contracts.py`、`research/infrastructure.py`、`research_cli.py`、`cli.py` |
| 上游只读接口与 Fake | `de/verified/infrastructure.py`、`governance/infrastructure.py`、`model/contracts.py`、`model/fake.py`、`model/infrastructure.py` |
| 数据库 | `platform/database.py`、`0008_research.py` |
| 六份测试 | `test_research.py`、`test_research_fake.py`、`test_research_integration.py`、`test_model_fake.py`、`test_market_integration.py`、`test_postgres.py` |
| 六份文档/回执 | `research-assessment.md`、`T08-delivery.md`、`t08-fixed-checks.txt`、`t08-recovery-fixed-checks.txt`、`t08-review-original-brief.md`、`t08-s01-report.md` |

提交序列为 `179db36 → 3738120 → 68a9140 → 2cd0b99 → 80e329b`。审核覆盖完整范围，没有只检查最后三行测试修正或依赖主线自述。

**F1 / P2：Policy 撤销会阻断已经提交发布、但丢失完成回执的恢复对账**

主定位为 [research/infrastructure.py:182](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-6d370910/src/trading_system/research/infrastructure.py:182)：`ResearchStore.validate()` 无条件调用默认 `historical=False` 的 `_load()`。

实际调用链为：

1. `_load()` 经 `_resolve()`，在 [research/infrastructure.py:125](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-6d370910/src/trading_system/research/infrastructure.py:125) 将 `historical=False` 传给 Policy 读取接口。
2. [governance/infrastructure.py:494](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-6d370910/src/trading_system/governance/infrastructure.py:494) 继续传入原 Governance `_load()`；其 [第 340 行](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-6d370910/src/trading_system/governance/infrastructure.py:340) 对 REVOKED Policy 抛出 `ValueError`。
3. T02 在 [workflow/infrastructure.py:364](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-6d370910/src/trading_system/workflow/infrastructure.py:364) 先调用 capability 的 `validate()`；异常会设置 `blocked_reason=INPUT_INTEGRITY` 并跳过该 Run。
4. 因而到不了 [workflow/infrastructure.py:398](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-6d370910/src/trading_system/workflow/infrastructure.py:398) 开始的既有 publication 查询和 `_finish()` 对账分支。

**可复现反例步骤——本轮仅由源码推导，未运行：**

1. 按现有 `ResearchHarness` 创建合法 Context、PASS Policy evaluation 和已发布 Fake ModelRun。
2. `run = h.admit(model)`，领取 `claim`。
3. 调用 `h.store.publish(claim, now)`，使 Assessment、Publication、Outbox 成功提交；保留返回的 Assessment ID。
4. 模拟进程在 `complete()` 前丢失，不调用 `complete()`。
5. 通过现有 `revoke_test()` 撤销所用 Policy。
6. 新建 `ResearchHarness`，调用 `restored.store.recover(now)` 或正式 Runtime tick。

依据上述控制流，恢复会得到 `INPUT_INTEGRITY`，无法将 Request/Run 对账为已成功发布。与此同时，`research.result(assessment_id)` 使用 `historical=True`，仍能读取原 Assessment。于是出现“正式结果已存在且可读，控制面却长期停在未完成并阻塞”的分裂状态。重复 resume 也不会消除该阻塞。

**影响与依据：**撤销应阻止尚未发生的新发布；它不应使此前已经提交的结果失去完成对账能力。本票直接简报明确要求发布已成但 completion 丢失的恢复，并区分撤销阻断未发布任务与历史读取。开发说明同样声明“撤销阻断未发布任务”。这还对应 prebuild 02 的先对账、再判断当前执行资格的恢复顺序。该问题不需要真实 Provider 或真实政策即可触发。

**最小修复方向：**在 Research 的恢复输入校验中区分“核验已提交发布”与“允许新发布”。只有在同一事务内确认该精确输入快照已有匹配的正式 Assessment/Publication 后，才允许按历史模式完成完整性核验，供 T02 对账；没有既有发布时继续执行当前撤销检查。新发布入口仍须检查当前资格，不能把全部 `validate()` 简单改成 `historical=True`。

补充一个组合集成反例即可：`publish 成功 → 不 complete → revoke → 新实例 recover`，断言返回原结果身份、完成对账且无新增 Assessment/Publication/Outbox/模型调用；同时保留“revoke 后未发布任务仍阻断”的现有测试。

现有 [test_research_integration.py:291](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-6d370910/tests/test_research_integration.py:291) 附近的撤销场景和后续丢完成回执场景分别覆盖了两个部分，未覆盖上述组合。因此已有绿灯不能排除 F1。

**两轴结论与其他重点核对**

| 审核轴 | 结论 | 依据 |
|---|---|---|
| Standards | **PASS** | 未发现独立的 Owner、依赖方向、写入范围、秘密、历史保护或不必要复杂度违规。F1 作为本票恢复功能缺陷列入 Spec，不重复计数。 |
| Spec | **FAIL** | F1 使“发布已提交但完成回执丢失”的恢复在 Policy 撤销后失效，未完整满足本票恢复边界。 |
| 发现数量 | **P0=0 / P1=0 / P2=1 / P3=0** | F1 保持 OPEN，需修复后以新固定 SHA 复核。 |

其余重点核对结果如下，均指源码阅读及既有证据支持，**不是本轮重跑**：

- **合法引用不能洗入任意断言。** Candidate 禁止额外字段；正式 Claim 文本由 Context 中选定字段、期间、单位和精确值生成。Context 外对象、错版本、错值、错误类型及自由 `assertion` 均有拒绝路径。
- **零、false 与未知分开。** 非 VALUE 状态或 `None` 不晋升；值同时比较 Python 类型与内容。重复候选去重；没有按候选或来源数量增加 Confidence 的计算。
- **矛盾不被单侧候选洗掉。** 在处理候选前扫描 Context 的同字段/slot/期间值与单位差异，并保留上游冲突；受冲突影响的候选不能成为正式 Claim。
- **实际模型输入须与权威对象一致。** Research 重新读取精确 Context 和 Policy evaluation，并与实际 ModelRun 输入逐项比较；只伪造模型输入里的 Context 无法通过。Policy 主体/as_of、实际 Fake 身份、Prompt 版本和冻结路由均有核对路径。
- **版本与时间保持冻结。** 不用今日 ActiveHead 或新 Context 替换旧输入；检查 Context/Policy 与 ModelRun 的时间先后。Research 在取得维护写锁、对账及计算后取数据库时间；T02 提交末端租约围栏仍保留。
- **原子发布与历史保护存在。** Assessment、Publication、Outbox 在同一事务；四张新表禁止 UPDATE/DELETE。CAS 损坏、发布回滚、未发布 Attempt 重启、普通丢完成回执和历史只读重算有实现及测试覆盖；F1 是这些路径交叉后遗漏的边界。
- **实现规模与任务相称。** 复用 T02/T04/T06/T07，通过 Owner 只读端口注入；没有新增通用 Agent、调度器、来源访问或真实模型服务。正式补充请求随 Assessment 持久保存，consumer 未实现的限制有明确披露。

**原始证据、树一致性与复用范围**

已独立核对下列 Git 树：

| 目录 | `68a9140` | `2cd0b99` / 受审 `80e329b` |
|---|---|---|
| `src` | `f963d08fe56c05840bb2413f62309041374fb329` | 相同 |
| `migrations` | `e1b17cd3ad771095c0cffb73ffd556482e069e45` | 相同 |
| `tests` | 修正前版本 | 后两者均为 `438a536d868ebc4429e85bd62908a24f9575df10` |

`68a9140 → 2cd0b99` 的唯一测试变化确实是三行：增加说明、显式 `recover()`、断言 `RETRYABLE_FAILURE`。最终结果、新 Attempt、正式请求和模型调用次数断言均保留，没有修改 T02、Research 实现或预算。`2cd0b99 → 80e329b` 仅改交付文档并增加复验回执。

- [原全套回执](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-6d370910/docs/implementation/evidence/t08-fixed-checks.txt) 绑定 `68a914031ab67e3655c1659c5f4a15ec7272ad91`：**465 passed / 1 failed，exit 1**；唯一失败为新增恢复测试提前期待 SUCCEEDED。红灯被完整保留。
- [修正后回执](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-6d370910/docs/implementation/evidence/t08-recovery-fixed-checks.txt) 绑定 `2cd0b99455c4faa6046acef4cb5bef9f8bbc138d`：**166 passed，exit 0**；命令包含全部 Research 集成测试，按测试定义及参数化共 17 项，另含纯核验、Fake 新旧模式、Model contract 和 Architecture。Ruff、format、mypy、pre-commit 均记录 exit 0。
- 0008 实际增加四张表；两个旧精确表数断言均由 44 改为 48，没有删除或放松断言。增量迁移测试保存并比较迁移前后 T02 历史；旧迁移未修改。

这些证据支持测试修正及未变范围的复用，**不能支持“本轮全套重跑通过”，也不能关闭 F1**。本轮没有执行测试、静态检查、迁移、服务或业务 CLI。

**限制与下一可见成果**

1. F1 为静态控制流确认的组合反例，尚无本轮运行回执；本窗口按要求不重跑。远端当前 checks/reviews 未实时核验，保持 UNKNOWN。
2. 结论仅针对 SYNTHETIC/Fake TEST 工程范围；真实 BYD、Provider、Policy 签认、Gate A、Strict PIT 和投资价值均为 UNKNOWN。
3. 当前仅覆盖 T04 窄财务字段投影；Research Outbox 与补充请求没有 consumer，不证明下游送达或完整研究业务已完成。

主线下一可见成果应为 **F1 最小修复、组合反例回执及新的固定 SHA 复审**。无须为已批准的真实业务 UNKNOWN 扩大本票范围。

本窗口未写文件或 Git/GitHub，未安装、重跑、启动服务、关联/watch PR、merge、清理、归档或再委派；未读取 E: 旧 dirty 内容。完整报告由主线保存，审核工作区结束仍为 clean。

PR https://github.com/Gudundun/TradingSystem/pull/27, head 80e329bf7da1da296986ab34012dbfc146937824, checks UNKNOWN, reviews 本地独审 Standards=PASS / Spec=FAIL（F1 P2 OPEN）；GitHub reviews UNKNOWN。
