**T09-R01 固定版本独立只读审核完成：Standards＝PASS；Spec＝PASS_WITH_LIMITS。两轴新增 P0／P1／P2／P3 均为 0，没有需修复的阻塞发现。**

结论仅覆盖已确认的 **PARTIAL 只读输入诊断切片**，不表示完整 T09 通过。完整 T09 仍为 PARTIAL；`VAL-ALIGN-01` 仍 OPEN，估值相依部分仍 BLOCKED。此次审核不替代 Pre-merge Check，也不构成 Merge 授权。

**实际身份、模型和隔离状态**

本窗口为 [T09-R01｜PARTIAL固定范围独审｜Sol](t3-thread://v1/thread:delegated-task:command%3Amcp%3A2a0cc11b-9ac1-4717-9f5f-32b629f4516c%3Adelegate-task%3At09-r01-feef4ab-20261028)，平台确认父窗口为 [T09｜Thesis与估值 主执行｜Sol](t3-thread://v1/mcp:60659259-ba03-4102-96f2-09644d093d51)，`relationshipToParent=subagent`。本轮两个审核轴均由我完成，没有启动子 Agent。

| 核验项 | 实际结果 |
|---|---|
| 平台 project | `mcp:e6754aac-1a28-4051-838d-34b81975d10a`，TradingSystem T09 隔离克隆 |
| project workspaceRoot | `D:\TradingSystem_Development\T09-20261028-102616` |
| cwd／Git root／平台 worktreePath | 均为 `C:\Users\tanghulu\.t3\worktrees\T09-20261028-102616\t3-c7307f42` |
| 实际／平台分支 | 均为 `t3/t09-partial-slice-review` |
| 固定 base | `edc101f171eb66063ca9b2564146c9f85b7826fd` |
| 固定 HEAD | `feef4abed5f931442f216610a0531312adaf6830` |
| merge-base | 等于指定 base |
| 起始／结束 HEAD | 均等于固定 HEAD |
| 起始／结束工作区 | `git status --porcelain=v1` 均为空，clean |
| provider／model | `codex / gpt-6.1-sol` |
| 实际选项 | `reasoningEffort=medium`、`serviceTier=default` |
| 权限模式／实际使用 | `full-access`；本轮仅只读 |

身份与绑定来自平台 thread/project 查询，模型选项来自省略修改参数的 `t3_thread_configure` 读取。project 当前 `repositoryIdentity` 返回 null；实际 Git origin 为 `https://github.com/Gudundun/TradingSystem.git`。审核 checkout 的 `.git` 指向新克隆的 worktree 管理目录，与上述项目归属一致，没有连接三个保护目录。

本轮未写文件、运行测试、安装依赖、启动服务、执行 Git 修改或远端写入；未评论、关联或监控 PR，未清理、归档或另建 checkout。

**读取版本与完整差异**

已执行并检查：

```text
git diff edc101f171eb66063ca9b2564146c9f85b7826fd...feef4abed5f931442f216610a0531312adaf6830
git log edc101f171eb66063ca9b2564146c9f85b7826fd..feef4abed5f931442f216610a0531312adaf6830
```

全部差异为 **2 个提交、9 个文件，494 行新增、29 行删除**，已完整读取正文，没有只依赖执行者摘要：

| 分组 | 全部差异文件 |
|---|---|
| Research | `src/trading_system/research/infrastructure.py` |
| Thesis | `src/trading_system/thesis/application.py`、`contracts.py` |
| 测试 | `tests/test_thesis_input.py`、`tests/test_thesis_input_integration.py` |
| 操作与交付 | `docs/development/thesis-input-inspection.md`、`docs/implementation/T09-delivery.md` |
| 回执 | `docs/implementation/evidence/t09-fixed-checks.txt`、`t09-precommit.txt` |

提交顺序为：

- `dc75e44bc50cb714d784d0b7e3d20afdc383453b`：只读输入诊断实现。
- `feef4abed5f931442f216610a0531312adaf6830`：操作说明、验证回执和交付记录补充。

规范及规格均从本 checkout 读取：AGENTS、README、invariants、ADR-005／006／007、project-coordination-v1、git-issue-development-v1（含 §5、§6.1）、implementation README、final spec 入口、code-start-gate-v1、批准依赖图 T09、IP-6E 原文 T09、IP-6D §4.11、prebuild 02 §3.3／3.4，以及会话规范摘录约 3517–3555 行和约 14827 行的 Variant A。

另已读取 T08 交付、R01／R02 原报告、相关红绿回执，并检查当前实际复用的 Research、D&E Context、Governance Policy、Model Gateway 端口和 T02 恢复控制流。上述未变规范按固定 HEAD 中的版本解释；历史材料中的旧状态没有被当作当前状态。

**Standards：PASS**

未发现需登记的硬规则违规或有实际修复收益的设计异味。阻塞发现 0，非阻塞 finding 0。

- **Owner 与依赖方向保持。** Thesis Application 只依赖自己的公共端口与 Ref 类型，不直接读 Research 表或引用其私有实现。Research Owner 负责查询、历史重放和来源核验。
- **改动与必要性相称。** 原来源明确要求 Assessment 的九维输入检查。当前实现补上可调用的实际消费诊断，复用现有存储和验证链；没有新增数据库、迁移、调度器、Agent、通用规则平台或估值抽象。
- **重构有明确用途。** `result()` 委托同一精确读取实现，使旧入口与新端口复用核验路径；该转发承担兼容入口职责，不属于无意义 Middle Man。
- **启发式检查独立判断。** 已检查命名、重复逻辑、数据组合、原始类型、重复分支、职责分散、职责混杂、假设抽象、长导航、转发层和继承使用。没有将这些启发式当作硬要求，也没有要求为少量时间解析或只读字典增加通用框架。

**Spec：PASS_WITH_LIMITS**

已确认的 PARTIAL 切片满足本轮范围。阻塞发现 0，非阻塞 finding 0；以下是关键核验依据。

1. **精确读取确实经过 Research Owner，并沿用调用方事务。**  
   [ResearchStore 的读取入口](/C:/Users/tanghulu/.t3/worktrees/T09-20261028-102616/t3-c7307f42/src/trading_system/research/infrastructure.py:281)要求 Ref 字段精确为 `object_id/version`，只支持版本 `"1"`。查询要求 Assessment 与 Publication 的对象和 completion 匹配；不存在或未发布对象不能作为结果返回，没有 `latest` 查询或当前最新版本替换。

2. **完整性核验保留，并新增顶层来源身份核对。**  
   `_assessment()` 经 `_load()` 重放原 Snapshot/CAS，再经原 Owner 端口核对 Context、Policy 与 Gateway 实际输入。新增比较覆盖 AssessmentRef、SnapshotRef、ContextRef、Policy、模型请求与调用、Prompt、as-of、cutoff、生成时间、trace、run/request/attempt。原业务结果重算比较继续保留，没有把“查到发布记录”当作完整性通过。

3. **Research `result()` 重构没有改变恢复或新发布资格。**  
   T09 没有修改 Research `validate()`／`publish()`、T02 或 Governance 撤销规则。既有精确发布可以按历史完整性对账；未发布任务和实际新发布仍走当前资格检查。新增端口本身没有发布路径。

4. **“发布已提交＋completion 丢失＋Policy 撤销”组合仍受覆盖。**  
   [现有组合测试](/C:/Users/tanghulu/.t3/worktrees/T09-20261028-102616/t3-c7307f42/tests/test_research_integration.py:331)保留原 Assessment 身份、恢复成功、未发布任务继续阻断及发布／Outbox／模型调用数量不增加的断言。T09 的固定测试命令包含整个 Research 集成文件，因此该组合包含在所核对的 88 项回执中。本轮没有重跑。

5. **实际消费内容与九维诊断成立。**  
   [inspect_assessment()](/C:/Users/tanghulu/.t3/worktrees/T09-20261028-102616/t3-c7307f42/src/trading_system/thesis/application.py:17)对本次端口返回做 `deepcopy`，先检查精确身份、Owner、契约、合成适用范围、scope 和原冻结时间，再返回实际消费拷贝及九维诊断。它保留上游 validity、unknowns、contradictions；零和 false 没有被替换为 UNKNOWN。Subject／Instrument 映射、新鲜度、真实适用性和下游接受资格均没有被无据推导。

6. **PIT 与权威边界没有被扩大。**  
   本接口只接受原冻结 as-of/cutoff；上游继续核验 Context 成员的精确内容与可得时间。输出明确 `authority=false`、`consumer_acceptance=UNKNOWN`，没有声称真实 Strict PIT，也没有形成持久化 ThesisInputSnapshot 或正式 ThesisVersion。

7. **估值阻塞仍被保留。**  
   差异没有新增 ValuationRequirement 枚举、公式、数值 Method／Parameter／Scenario、Result 或 Branch。IP-6D 与冻结分轴之间的建议仍只是建议，没有冒充用户采用决定。该切片不依赖对估值争议作出裁决，能够独立审核。

**原始证据与失败保留**

本轮仅审阅源码、测试定义、Git 对象、原始文件和平台 activity，**没有重跑测试、静态检查或业务命令**。

| 证据 | 核对结果及适用边界 |
|---|---|
| T09 初轮失败 | 主窗口 activity position 38 完整保留：mypy 报 `GovernanceStore` 无 `revoke`；测试同处 `AttributeError`，**1 failed、19 passed／54.79s** |
| T09 固定候选 | activity position 48 的实际命令与提交回执一致：固定 `dc75e44`，相关五个测试文件 **88 passed／50.88s／pytest_exit=0**；Ruff、format、mypy 成功 |
| pre-commit | activity position 53 与提交回执一致，四项 Passed，`precommit_exit=0` |
| T08 历史失败 | R01 Spec FAIL、原组合红灯 **1 failed／12.72s**，以及早期全套 **465 passed／1 failed** 均仍保留 |
| T08 修正证据 | R02 原报告及 **67 passed／39.34s** 回执支持原 F1 关闭；本轮另核对当前控制流，没有只转述旧结论 |

受测 `dc75e44` 与受审 `feef4ab` 的树已独立比较：

- `src` 均为 `69bfec5a6518ced3a4472d9248c9c01b3890b39c`。
- `tests` 均为 `613f582ce7b063b2558e2913788335f36fc8d784`。
- 两提交之间仅四份文档／回执变化，已纳入本次完整审核。

这支持复用固定候选的对应测试证据；不声称两个提交 SHA 相同，也不声称本审核者重新运行了 88 项。

**远端状态、限制与交接**

对 [PR #28](https://github.com/Gudundun/TradingSystem/pull/28)的一次只读查询确认：OPEN、未合并、非 draft、`mergeable=true`，远端 HEAD 与本次固定 HEAD 一致，返回的 base SHA 与审核基线一致。当前 HEAD 对应的 [PR CI 40621813060](https://github.com/Gudundun/TradingSystem/actions/runs/40621813060)为 completed／success；GitHub 正式 review 列表为空。本轮没有读取该 CI 的完整运行日志，不能据此增加具体测试数量或覆盖声明；push CI 未在本轮另查。

保留三项主要限制：

1. **完整 T09 未完成，估值仍 BLOCKED。** 本报告只通过已确认的只读诊断范围，不能据此启动 T10 或宣称 Research→正式 Thesis→Valuation 闭环完成。
2. **消费证据是本次调用的内存拷贝。** 没有持久化快照、正式 Thesis、当前下游消费资格或正式业务交付证明。
3. **真实业务未知项继续 UNKNOWN。** 真实 BYD、真实 Provider、真实政策签认、真实 Strict PIT、投资价值及用户省时均未被证明。

下一可见成果应由主执行接收本报告，并按 Git Workflow §6.1 完成当前对象的 Pre-merge Check。本窗口审核结束，固定 HEAD 与起止 clean 已核对；没有待修复 finding，也没有执行 Merge、清理、监控或新任务。

PR https://github.com/Gudundun/TradingSystem/pull/28, head feef4abed5f931442f216610a0531312adaf6830, checks and reviews PR CI 40621813060 SUCCESS；GitHub reviews=[]；本地独审 Standards=PASS / Spec=PASS_WITH_LIMITS，仅PARTIAL切片，新增P0-P3均0。
