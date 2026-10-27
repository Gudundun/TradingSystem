**T07-R01 首次独立只读审核完成：Standards = PASS；Spec = PASS_WITH_LIMITS。两轴均未发现需要修复的范围内问题，P0/P1/P2/P3 发现均为 0。**

结论适用于指定版本的 **TEST + 显式 `SYNTHETIC_TEST` 最小工程闭环**。它不代表真实投资政策已签认、生产激活获准、下游已收到结果或投资价值已验证。

完整可封存回执已通过 `t3_thread_send` 发送至 [T07｜Minimal Governance 最小闭环｜Sol](t3-thread://v1/mcp:8e457375-0cdf-4297-bb0d-b9b76b1c79fa)，工具返回 `delivery=steered`、`isError=false`。以下是本窗口完整报告。

**审核身份、版本与起止状态**

本窗口为 [T07-R01｜独立审核｜Sol](t3-thread://v1/mcp:8953c000-31d4-44ea-a69b-4a789ad5f73a)。平台读取确认它是普通顶层关联窗口：`parentThreadId=null`、`relationshipToParent=null`，没有原生父子关系。平台配置核验结果为 `codex / gpt-6.1-sol / reasoningEffort=medium / serviceTier=default`；没有再委派。

| 核对项 | 实际结果 |
|---|---|
| cwd / Git root / T3 worktree 绑定 | `C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t07-r01-independent-review` |
| 分支 | `codex/t07-r01-independent-review` |
| 固定 base | `fdc93a1bc108b209b51e5d445e84e08ec1760a95` |
| 固定受审 HEAD | `0a5e62a7d761a5cca7fe30604040769b34e4e90d` |
| 起始与结束 HEAD | 均与固定受审 HEAD 一致 |
| 起始与结束 dirty 状态 | 均为空，工作区干净 |
| merge-base | 等于指定 base |
| 完整差异 | 7 个提交、17 个变更文件，1905 行新增、6 行删除 |

已独立核对受测提交 `0237c23e7e9973afdb0a825748c0b5484eb00458` 与受审 HEAD：`src/tests/migrations` 无差异，三个目录的 Git tree ID 也分别一致：

- `src`：`ff62fce41f3684859ef48cb61263262a28c57f31`
- `tests`：`18f6c7dec2f625eccb011fb64393ced505ca4564`
- `migrations`：`e11198e1b902dc228c485592f25f110adecb24c3`

旧 `0001–0006` 迁移、源规格及 prebuild 在本票范围内没有修改。

**实际读取与审核范围**

以受审 HEAD 中的文件为依据，读取了审核简报并展开：

- `AGENTS.md`、README、不变量、实施基线与最终规格入口；IP-6D 原文 §4.16–17、版本恢复 §4.28–29、§4.33–34 及 §5 相关测试条款；IP-6E 原文 T07、任务依赖图和开工门。
- ADR-005/006/007、Git 开发流程、自主执行流程；prebuild 01/02 的 Owner、Contract、Admission、Publication、恢复约束，以及 Governance 原来源的相关段落。
- T07-delivery、全部新增 `t07` 回执与 PR 正文；完整 base→HEAD 实际差异，包括 Governance 全部实现、两份新测试、迁移和必要的 T02 接缝。
- T02 当前 Admission、恢复、领取任务、发布、租约检查及完成处理的实际调用链，以及复用的 CAS、SecretRedactor、Ref 实现。

历史来源中的旧 `Decision owns Plan` 已按后到的 **PC&R 唯一 Owner** 规则理解。未从原 Main 缺失全文推断语义，也未用交付摘要、模型自评或绿色 CI 代替代码审核。

**Standards 独立结论：PASS**

未发现有具体反例支持的项目规则违反或需要整改的不必要复杂度。

- **写入责任保持清楚。** Governance 的写入在自身 schema 内；Workflow 的 Run、Request、Attempt 与状态仍由 Main 写入。
- **依赖方向符合规则。** 契约和应用接口没有引入数据库、文件或网络实现；确定性 evaluator 没有 I/O。基础设施复用现有 CAS、秘密检查和 T02 `LocalCapability`。
- **公共改动与本票需要相称。** `AdmissionFreeze` 用于在 Main 的接收事务内冻结 Owner 输入，未演变成另一套调度器或通用规则平台。
- **历史以追加方式保留。** 新迁移对历史表增加 UPDATE/DELETE 拒绝触发器，head 保持为可变的当前投影；没有重写旧迁移。
- **范围保持最小。** 实现限定 InvestmentScope、TEST 和显式合成参数，未加入 DSL、通用规则引擎、完整 Replay、生产晋升平台或投资执行。

**Spec 独立结论：PASS_WITH_LIMITS**

以下代码路径与原始测试断言共同支持当前最小闭环；本窗口没有重跑测试。

| 核验点 | 代码与证据 | 判断 |
|---|---|---|
| 精确版本、方法与显式参数 | `governance/contracts.py:21–66`、`evaluator.py:15–35` | 参数要求 `SYNTHETIC_TEST`，对象与版本精确匹配；允许、禁止、未列和缺主体分别处理，无默认 ALLOW，缺失与未知不 PASS。符合 IP-6D §4.16、IP-6E T07。 |
| 追加历史与 ActiveHead 并发切换 | `governance/infrastructure.py:162–307` | 同版本内容冲突被拒绝；生命周期和审计追加。激活、撤销在 head 锁内比较 `expected_generation`，避免覆盖并发切换。恢复 SUPERSEDED 版本创建新快照和新 generation；REVOKED 不可重新激活。 |
| Admission 原子冻结 | `workflow/infrastructure.py:99–153`、`governance/infrastructure.py:344–368` | 注册 Owner 自动执行 freeze，调用者不能省略或替换它。先锁 intake，再锁 head，在同一事务保存 Context、Run、Request；重复 intake 比较原始输入并返回原 Run。符合 IP-6D §4.17 和双世界冻结要求。 |
| 后激活不改变旧 Run | 同上，以及 `tests/test_governance.py` 的旧 Run 恢复和两种锁等待顺序测试 | 新 Run 解析当前 head；旧 Run 保留原快照与输入引用。测试断言验证两种竞争顺序得到对应的完整规则世界。 |
| 旧规则恢复与精确再计算 | `governance/infrastructure.py:309–395、480–505` | 从冻结引用读取精确 method 和参数，校验 CAS 字节、记录 hash 和快照成员；不使用今天的新规则兜底。历史再计算比对原判定，不写新权威结果，也不授予当前执行资格。 |
| 缺 handler、损坏、REVOKED 阻断 | 同上及对应恢复测试 | 缺精确 handler、参数/快照/Context 字节损坏和撤销政策均有明确拒绝路径；历史读取与当前执行资格分开。 |
| 原子发布、丢响应和租约 | `governance/infrastructure.py:397–478` 及 T02 publish/fence/recover | Evaluation、Publication、Outbox 同事务保存，以 completion/request 唯一约束防重复。T02 在发布末端重新读取服务器时间检查租约和 deadline；测试覆盖 Outbox 失败回滚、丢响应对账及实际租约耗尽。 |
| 结果可追溯、判定分轴 | 结果读取接口与集成测试 | 保存精确政策/快照/Context 引用、输入和参数 hash、方法、判定理由、Run/Request 与时间。运行 `SUCCEEDED` 可以对应业务 `FAIL` 或 `INDETERMINATE`，未把运行成功当作政策允许。 |

本轮没有缺陷条目，因此没有需要填写的 severity、可执行反例或最小修复项。表中路径是支持结论的证据位置，不是发现项。

**原始测试证据及其效力**

已读取 `t07-fixed-sha-checks.txt`，它明确绑定受测代码 SHA `0237c23…`，记录：

- Ruff check、format、strict mypy：通过，mypy 为 93 个源文件。
- 非集成测试：`262 passed, 118 deselected`。
- T07 PostgreSQL 测试：`18 passed`。
- pre-commit：通过，以上命令均记录 `EXIT=0`。

测试源中，第 18 项在专用 PostgreSQL 环境用子进程运行既有 `tests/test_workflow.py`，并断言 `21 passed`。迁移 fixture 还检查空库全链、从 `0006` 增量及重复升级，并比较旧表列与历史行指纹。

失败历史也已核对：`t07-r0-static.txt` 保留 `4d8cd2b…` 的导入排序 `I001 / EXIT=1`；随后 `0237c23…` 修正排序。`t07-r0-pg.txt` 的 17 项通过属于较早预检，没有把它当作最终 18 项回执。

这些是**已读取、与受审代码一致的既有运行证据**。本窗口未重跑上述命令，也未审核远端 CI 或实时 GitHub 状态。

**三项主要限制与实际影响**

1. **真实政策仍为 UNKNOWN。** 当前仅证明显式合成参数的 TEST 能力。真实参数、签认和真实业务激活未获验证；它们不阻断本票工程 TEST，也不能由工程通过反推已确认。
2. **Outbox 只证明持久发布。** 本票没有 consumer，未证明下游接收或实际使用。
3. **精确再计算的范围有限。** 它是冻结输入、参数和精确 handler 的确定性再计算；完整历史 PIT Replay、修正事实 Replay、T03–T06 全面复验和投资价值均不属于本次通过声明。

**无需为本次审核补充决定。** 是否合并仍由用户决定，本回执不构成 Merge 授权。本窗口已完成只读审核及主线回传，现停止；工作区和全部证据保持原样。

全程未编辑或写文件、安装、重跑测试、Commit/push、执行 Git/GitHub 写入、关联或监控 PR、再委派、归档或清理，也未读取 `E:/ChatGPT/_Projects/TradingSystem` 的旧 dirty 内容。


