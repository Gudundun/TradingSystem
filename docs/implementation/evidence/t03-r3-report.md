**R3 独立只读复核完成：Standards＝PASS；Spec＝PASS，结论限于本票已授权的 T03 合成工程闭环。R2 的 S1、F1 两项 P2 均已关闭；未发现修复引入的 P2 及以上问题，也未发现新的范围内工程阻断。**

本次结论只适用于 **`001dc0e11e57fca496b3e034d3b9493d3e907a94`**。真实 PDF、当前用途依据、真实 Gate A、Strict PIT（严格按当时可得信息取数）及实际使用价值仍为 **UNKNOWN**，不由工程审核 PASS 自动转为通过。

**受审身份与来源版本**

- 实际 cwd／仓库根目录：`C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t03-evidence-authority`
- 实际 branch：`codex/t03-evidence-authority`
- 固定 base：`27514b763f7d9c933a9751aa122182c4dce34835`
- 受审完整 HEAD：`001dc0e11e57fca496b3e034d3b9493d3e907a94`
- T3 实际绑定：[T03 corrected-SHA independent review R3](t3-thread://v1/thread:delegated-task:command%3Amcp%3A99709772-9724-4db4-b648-3705c5ef789a%3Adelegate-task%3At03-independent-review-r3-001dc0e)。工具确认其为主执行会话的 subagent，worktree、branch 与上述一致；配置为 `codex / gpt-6.1-sol / medium / default`。
- 开始及结束时工作区均干净，结束时 HEAD 未变。
- 实际范围为完整 `base..HEAD` 的 **16 个文件**：原 13 文件，加三份审核／复验记录；同时核对了 `4090b46..HEAD` 的修复差异。提交为原实现 `4090b46`、修复 `bd64a2c`、回执格式整理 `001dc0e`。

已读取当前工作区的 AGENTS、README、invariants、实施基线与最终规格入口、IP-6D §4.3–4.6 和适用 §5、依赖图 T03／T04、prebuild 01／02 相关 Owner、Ref、时间、存储、权限、事务及 Lineage 条款、ADR-005／006／007、Git Workflow、T02-delivery，以及实际 Runtime、CAS、Ref 接口。未变更规则使用 base 与 HEAD 共有版本；代码、测试、迁移和本票交付记录使用本次 HEAD 版本。R2 报告作为前轮发现与未改变内容的有效审核来源，没有把执行者修复说明直接当作结论。

本审核没有写文件、安装依赖、运行或重跑测试、创建证据、修改 Git、启动其他代理，也没有访问旧主目录的 dirty 材料。

**Standards 轴：PASS**

| 检查项 | 状态 | 复核判断 |
|---|---|---|
| S1：来源时间精度与未知时区 | **PASS，原 P2 关闭** | 支持 MINUTE／SECOND，原始字符串保留；时区声明与字符串一致性检查明确，不补秒、不补偏移。 |
| Owner 与模块边界 | PASS | D&E 写自己的业务表；Workflow 通过公开 `LocalCapability` 接口适配，未导入 D&E 私有持久化模块。 |
| 精确 Ref、不可变身份及历史 | PASS | 沿用既有 Ref；Evidence 版本与起源身份显式保存，重复提交不覆盖 Authority metadata。 |
| 环境、定义及权限边界 | PASS | capability 环境和 Workflow definition 绑定仍在；禁止替换 T02 操作，PROD 被拒绝。用途字段被明确限定为已提供的断言与依据。 |
| 目标一致性及必要复杂度 | PASS | 修复只增加真实时间表达及精确起源关联，未引入调度器、服务、模型、治理机制或 T04 能力。 |
| 测试、审核、业务验收分开 | PASS | 文档保留 R2 FAIL、修复与待复核状态，没有预先冒称独立 PASS 或真实业务完成。 |

S1 的关闭依据位于 [contracts.py:78](C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t03-evidence-authority/src/trading_system/de/contracts.py:78)，校验在第 93–110 行：

- `2026-04-30 18:30` 可以按 `MINUTE / published_timezone_known=false` 原样保存。
- `2026-04-30 18:30:12` 可以按 `SECOND / false` 原样保存。
- 带偏移或 `Z` 的分钟／秒字符串要求 `true`；声明冲突会拒绝。
- UNKNOWN 仍要求空值；DATE 仍保留日期精度，不补午夜。
- `available_at` 仍为空，未知时区没有被提升为可比较的 PIT 可得性。

新增 [test_evidence.py:366](C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t03-evidence-authority/tests/test_evidence.py:366) 的四组反例覆盖分钟／秒、有／未知时区的 stage 与契约往返，以及时区声明冲突。持久化路径直接将该字符串放入 JSON metadata，没有再次转成 datetime 后补齐精度。**R2 的两个具体时间反例均已得到处理。**

**Spec 轴：PASS**

| 验收项 | 状态 | 复核判断 |
|---|---|---|
| F1：按 Run 精确查询及完整性 | **PASS，原 P2 关闭** | 本次 Lineage 限定当前 Request；Authority 必需依据由显式 origin 定位，后续独立提交不再污染当前回执。 |
| 正式 Workflow 业务入口 | PASS | `evidence-submit/status/resume` 经正式 admission、Runtime、Request／Attempt 与发布链；没有用脚本冒充正式业务链。 |
| Source／CAS／RawArtifact／RAW Evidence | PASS | 固定业务身份、来源角色、SHA-256、storage key、版本及控制身份均可追溯。 |
| 同字节不形成第二 Authority | PASS | 公告锁、SHA／文档身份唯一约束及 metadata 冲突拒绝仍有效；独立接收可产生自己的 Result，但复用 EvidenceRef。 |
| 镜像独立性 | PASS | SZSE Primary、CNINFO Verification 及同一 independence group 保持明确。 |
| 原子发布与并发租约 | PASS | 业务、Lineage、Result、Publication、Outbox 使用同一事务连接；提交前再次检查租约，失败回滚。 |
| 恢复与原始必需依据 | PASS | 当前输入及已存在 Authority 的原始用途依据先校验，再对账；缺件阻止领取，未扩大到未知外部副作用自动重做。 |
| 修订迁移及 T02 历史保留 | PASS | 新列位于尚未发布的 0003 候选迁移；使用新隔离实例验证，不冒称旧 0003 实例已自动升级。 |
| 真实 PDF／用途／Gate A／Strict PIT／使用价值 | **UNKNOWN** | 没有相应真实输入及业务验收证据；不构成本次合成工程闭环的阻断。 |
| T04 与下游消费边界 | PASS（范围控制） | 六类抽取、Human Verification、Structured Evidence、Context freeze 未实现；D&E Outbox 无下游 consumer，未冒称已消费或投递完成。 |

F1 的关闭依据如下：

- [0003_evidence.py:24](C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t03-evidence-authority/migrations/versions/0003_evidence.py:24) 增加非空 `origin_request_id`，引用真实 Workflow Request。
- [infrastructure.py:144](C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t03-evidence-authority/src/trading_system/de/infrastructure.py:144) 在首次创建 Authority 的同一事务中写入 `claim.request_id`；重复接收不更新该起源，没有按时间、UUID 或 latest 猜测。
- [infrastructure.py:209](C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t03-evidence-authority/src/trading_system/de/infrastructure.py:209) 查询分别按 `evidence_id + 当前 request_id` 和 `evidence_id + origin_request_id` 取得 `lineage`、`authority_lineage`，两者缺失均拒绝。
- [infrastructure.py:51](C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t03-evidence-authority/src/trading_system/de/infrastructure.py:51) 的 `validate` 还会核验已有 Authority 的原始用途依据；该检查同时进入发布与恢复路径。恢复捕获完整性失败后设置 `INPUT_INTEGRITY`，claim 会拒绝领取。

因此，R2 的反例现在得到正确区分：**B 独有用途依据缺失或损坏不影响 A；A 自身依据或最初 Authority 必需依据损坏仍会拒绝。** 新增 [test_evidence.py:398](C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t03-evidence-authority/tests/test_evidence.py:398) 覆盖 missing／corrupt、A 查询成员不变、相同 EvidenceRef、自身与 origin 损坏，以及 origin 损坏阻断新 Run 恢复领取。未发现修复绕过原始依赖或削弱恢复边界。

**完整文件覆盖**

| 文件 | 本轮结果 |
|---|---|
| `docs/development/evidence.md` | PASS：时间、精确血缘、权限断言及消费限制与代码一致。 |
| `docs/implementation/T03-delivery.md` | PASS：修复、迁移实例、验证及真实业务 UNKNOWN 分开记录。 |
| `docs/implementation/evidence/t03-checks.txt` | PASS：作为早期版本证据使用，未当作修正后的完整输出。 |
| `docs/implementation/evidence/t03-independent-review-20261025.md` | PASS：R1 无结论、R2 FAIL 与主执行处置分开。 |
| `docs/implementation/evidence/t03-r2-report.md` | PASS：保留原固定版本结论及两个具体反例。 |
| `docs/implementation/evidence/t03-r3-checks.txt` | PASS：修正后专项、增量迁移与静态检查有对应记录。 |
| `migrations/versions/0003_evidence.py` | PASS：七表与显式 origin；未加入历史删除或改写路径。 |
| `src/trading_system/cli.py` | PASS：正式装配、准确 definition 拒绝及错误身份路径。 |
| `src/trading_system/de/contracts.py` | PASS：S1 关闭，来源／用途／fixture 边界保留。 |
| `src/trading_system/de/infrastructure.py` | PASS：F1 关闭；CAS、锁、冲突、事务及恢复依赖已复核。 |
| `src/trading_system/platform/database.py` | PASS：仅更新 health 所需 revision。 |
| `src/trading_system/workflow/application.py` | PASS：最小公开 capability 接口，Runtime 顺序保留。 |
| `src/trading_system/workflow/infrastructure.py` | PASS：完整变更已审，含 admission、恢复、发布分派和二次租约检查。 |
| `tests/conftest.py` | PASS：原空库迁移测试置首，未增加业务行为。 |
| `tests/test_evidence.py` | PASS：完整 444 行已审，新增反例与两项修复对应。 |
| `tests/test_postgres.py` | PASS：仅将表数预期由 9 更新为 16。 |

**证据强度与交付边界**

[修正后回执](C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t03-evidence-authority/docs/implementation/evidence/t03-r3-checks.txt) 中，最终 Evidence＋Architecture **43 passed / 5.19s** 有完整命令、结果及退出码；新版 `0002→T02 成功链→0003→重复升级→同 key 原身份保留` 也有命令和前后身份输出。此前空库迁移组合 **44 passed / 8.91s** 在该文件中是摘要记录，本审核没有将其提升为完整原始运行回执。未改变的其他 T02 证据按原范围复用，没有要求或执行全面重验。

现有证据足以支持本次两项 P2 关闭及限定工程 PASS。仍需保留三项实际边界：

1. 真实原件身份、当前 Source Usage 内容与许可、真实 Gate A／Strict PIT／使用价值未验收。
2. PDF 仅做 envelope 与哈希检查；用途依据保存不等于自动法律核验。
3. D&E Outbox 只有持久出口，尚无下游消费者；T04 和生产能力未完成。

本轮未查询远端分支、PR 或 CI，实时远端状态为 **UNKNOWN**；T02 PR #20 合并仅作为给定基线事实使用。主执行可保存本报告，并按既有授权继续精确版本的 push／PR 收尾；本审核不产生 merge、清理或下一票授权。**本次没有需要用户新增决定的工程阻断，审核者工作到此完成。**
