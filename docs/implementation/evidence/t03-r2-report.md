本轮 R2 独立只读审核完成：**Standards＝FAIL；Spec＝FAIL，共 2 项 P2（应在本票交付前修正），未发现 P0／P1。** 正式 Workflow、CAS 去重、业务记录与 Outbox 原子提交、恢复对账等主要实现方向符合 T03；目前不能给该固定版本独立审核 PASS，原因是下述两项工程问题，**不是因为真实 PDF 或用途证据缺失**。

本报告为重新独立完成的 R2 结论，不继承 R1 的未完成审查。没有运行或重跑测试、安装依赖、写文件、创建证据、修改 Git 或启动其他代理。

**受审身份与来源版本**

- 实际 cwd：`C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t03-evidence-authority`
- 实际 branch：`codex/t03-evidence-authority`
- 固定 base：`27514b763f7d9c933a9751aa122182c4dce34835`
- 受审完整 HEAD：`4090b461d057179dd1a9443787c3676c658dfb31`
- 审核范围：上述 `base..HEAD` 的全部 13 个文件，单个提交 `4090b46 feat(de): publish raw BYD evidence through durable workflow`。
- T3 实际绑定：[T03 fixed-SHA independent review R2](t3-thread://v1/thread:delegated-task:command%3Amcp%3A99709772-9724-4db4-b648-3705c5ef789a%3Adelegate-task%3At03-independent-review-r2-4090b46)，工具确认其为主执行会话的 subagent，worktree、branch 均与上述一致；配置为现有 `codex / gpt-6.1-sol / medium / default`。
- 开始时工作区干净。结束时 HEAD 未变，出现未跟踪文件 `docs/implementation/evidence/t03-independent-review-20261025.md`；该文件不是本审核者创建，未读取、未纳入固定提交审查。

实际读取了 AGENTS、README、invariants、实施基线入口和最终规格入口、IP-6D §4.3–4.6 与适用 §5、依赖图 T03／T04、prebuild 01 的 D&E Owner 及 02 的公共 Ref／时间／存储／事务／权限边界、ADR-005／006／007、Git Workflow、T02-delivery 和实际 Runtime／CAS／Ref 接口。上述未变更规则来自固定 base 与受审 HEAD 共有的版本；本票代码、文档、测试及回执读取的是受审 HEAD 版本。未访问旧主目录的 dirty 材料。

**Standards 轴：FAIL**

**S1 — P2／FAIL：发布时间契约无法保留分钟精度和未知时区的原始时间。**

位置：[src/trading_system/de/contracts.py:77](C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t03-evidence-authority/src/trading_system/de/contracts.py:77)，相关校验为第 92–109 行。

规范依据：`docs/prebuild/02_契约与物理架构.md:83–89` 明确要求“date-only、分钟、秒、未知时区与 UNKNOWN 保留真实精度”；本轮简报也要求保留原始时间边界。

当前 `published_precision` 只有 `UNKNOWN / DATE / SECOND`；`SECOND` 又强制带时区且必须包含秒。因而以下合法的原始来源陈述均无法原样进入 metadata：

- 来源只给出 `2026-04-30 18:30`，没有秒。
- 来源给出 `2026-04-30 18:30:12`，但时区未知。

调用者只能拒收、丢掉已知时间信息，或人为补秒／时区；后两者都改变来源证据。现有测试专门拒绝分钟字符串，但没有证明该信息能通过其他字段无损保留。保存 PDF 原件不能替代该 metadata 契约本身的时间表达能力。

建议在 T03 的原始时间 metadata 中保留原文、真实精度及“时区是否已知”，并继续将不可比较的可得性保持未证。**这不要求实现 T04、Strict PIT 或历史 Context。**

其余规范项：

| 检查项 | 状态 | 判断 |
|---|---|---|
| D&E／Workflow Owner 与跨模块依赖 | PASS | Workflow 依赖公开 `LocalCapability` 接口，不导入 D&E 私有持久化；D&E 写自己的七张表，Workflow 保留控制职责。 |
| 最小实现与目标一致性 | PASS | 复用 T01 CAS、配置、秘密入口及 T02 Runtime；未另建调度器、服务、模型接入或通用抽取平台。 |
| 精确 Ref、不可变版本与历史保护 | PASS | 使用既有 `Ref`，Evidence 固定版本；同公告冲突内容拒绝，不覆盖历史；迁移拒绝直接删除历史。 |
| 环境、定义及操作绑定 | PASS | 数据库环境身份、capability 环境、definition 绑定与禁止替换 T02 操作均有明确检查；PROD 被拒绝。 |
| 秘密及异常输出 | PASS | 本次新增失败路径输出异常类别与可得控制身份，没有直接输出驱动异常正文；未发现新增网络或模型外送路径。 |
| 原始时间表达 | **FAIL** | S1。 |
| 测试与独立审查区分 | PASS | 本轮复用执行方回执，不把测试绿灯作为独立审核结论。 |

**Spec 轴：FAIL**

**F1 — P2／FAIL：按 Run 查询时，完整性检查扩展到了其他独立提交，造成跨提交失败。**

位置：[src/trading_system/de/infrastructure.py:212](C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t03-evidence-authority/src/trading_system/de/infrastructure.py:212)，关键为第 214、219–220 行；CLI 在 `src/trading_system/cli.py:171` 调用该查询。

外层查询按 `run_id` 找到本次 Result／Publication，但随后使用：

```sql
SELECT * FROM de.lineage WHERE evidence_id=:id
```

取得同一 Evidence 的**全部提交血缘**，并强制校验这些提交的所有 `usage_basis_key`。它没有限定当前 Run／Request 的实际输入成员，也没有把 Evidence 全局历史与当前接收回执的完整性分开。

具体反例，依据代码路径静态推导，未运行：

1. A 提交 PDF X 与用途依据 U-A，成功形成 Authority。
2. B 使用另一 intake key，重复提交相同 PDF X，但携带不同用途依据 U-B；按本票设计，B 应有独立接收结果并返回同一 EvidenceRef。
3. 后来仅 U-B 丢失或损坏，X 与 U-A 仍完整。
4. 查询 `evidence-status --run-id A` 也会读取 B 的 Lineage 并校验 U-B，最终抛错；A 自己的输入、Result 和 Publication 均未损坏。

因此，后来独立提交的文件缺失会让较早提交的状态查询失败；查询 A 返回的血缘集合也会随着以后提交增加。该行为偏离了本票“独立接收结果＋相同 EvidenceRef”的区分，以及实际输入成员应可精确追溯的要求。现有并发重复测试使用相同依据字节，不能覆盖这个反例。

建议将当前 Run／Request 的输入完整性按精确成员检查；如仍需展示 Evidence 全局血缘，可单独表达全局历史及其缺件状态，避免将另一提交独有的缺件合并成当前提交失败。保留原始 Authority 必需依赖的校验。

其余规格项：

| 验收项 | 状态 | 判断 |
|---|---|---|
| 正式业务入口经过 T02 Run／Request／Attempt | PASS | CLI 经 `admit_operation` 与 `Runtime.tick` 执行，不是脚本直接伪装业务链。 |
| Source、SHA-256 CAS、RawArtifact、RAW Evidence | PASS | 固定业务身份、官方域名／角色、字节哈希和逻辑 storage key 可查。PDF envelope 校验的限制已明示。 |
| 同字节不形成第二 Authority | PASS | 同公告串行锁、SHA／document identity 唯一约束及 metadata 冲突检查形成防线；独立接收结果复用 EvidenceRef。 |
| 镜像不增加独立性 | PASS | SZSE Primary、CNINFO Verification 映射明确，共用 independence group。 |
| 业务记录／Lineage／Result／Publication／Outbox 同事务 | PASS | 业务写入使用 Runtime 提供的同一连接；提交前再次检查租约，异常导致事务回滚。 |
| 未知提交先对账、缺件阻断、旧租约隔离 | PASS | 恢复先核验 CAS，再查询 publication；已提交 publication 可补控制完成；缺件不会被直接认作可安全重做。 |
| 按 Run 精确查询与输入完整性 | **FAIL** | F1。 |
| 原始时间 metadata | **FAIL** | 同 S1，亦影响本票保留原始时间的要求；不另计一项发现。 |
| 增量／重复迁移及 T02 历史保留证据 | PASS | 迁移为增量七表；现有回执记录旧 T02 Run／Result 查询成功，以及空库与重复升级检查。此处是回执审阅，未独立执行。 |
| 真实 PDF、当前用途证据、真实 Gate A／Strict PIT／使用价值 | UNKNOWN | 本轮没有这些业务输入与验收证据；不据此阻断合成工程闭环。 |
| T04 抽取、人工核验、Structured Evidence／Context freeze | PASS（范围控制） | 未实现且未冒称完成，没有将这些后续能力作为 T03 必需修复。 |

**13 文件逐一覆盖结果**

| 文件 | 审查结果 |
|---|---|
| `docs/development/evidence.md` | 已审。入口、权限断言、PDF 校验及 Outbox 限制说明清楚；时间说明需随 S1 修正。 |
| `docs/implementation/T03-delivery.md` | 已审。授权、最小跨路径适配、真实业务 UNKNOWN 与 T04 排除边界明确。 |
| `docs/implementation/evidence/t03-checks.txt` | 已审。区分 68 项早期运行、最终相关专项和补充摘要，未将它们相加成一次全量运行。 |
| `migrations/versions/0003_evidence.py` | 已审。七表、FK、唯一约束及保留历史方向符合本票；未发现另项阻断。 |
| `src/trading_system/cli.py` | 已审。正式装配、入参、定义拒绝、退出码及失败身份路径；受 F1 查询行为影响。 |
| `src/trading_system/de/contracts.py` | 已审。发现 S1；其余来源角色、用途字段与 fixture 一致性校验可追溯。 |
| `src/trading_system/de/infrastructure.py` | 已审。发现 F1；已检查 CAS、冲突、锁、业务事务及查询路径。 |
| `src/trading_system/platform/database.py` | 已审。仅更新 health 所要求的迁移版本。 |
| `src/trading_system/workflow/application.py` | 已审。新增公开本地 capability 接口，未改变 Runtime 的主要调度顺序。 |
| `src/trading_system/workflow/infrastructure.py` | 已审全部变更。核对 admission、定义／环境绑定、publication 分派、依赖刷新、恢复和二次 fence。 |
| `tests/conftest.py` | 已审。仅将既有空库迁移测试置首，属于当前共享集成库的必要前置处理。 |
| `tests/test_evidence.py` | 已审全部 364 行。覆盖正式 CLI、并发去重、损坏／缺件、回滚、响应丢失及边界反例；未覆盖 F1，时间测试未满足 S1 的保真要求。 |
| `tests/test_postgres.py` | 已审。仅将预期业务表数由 9 更新为 16。 |

现有 PostgreSQL、CLI 和静态检查回执支持主要合成工程链，不能覆盖上述两个反例；补充运行中有摘要形式的回执，本审核没有把它提升为重新独立执行证明。远端分支、PR 和 CI 本轮未查询、未修改，当前远端状态保持 UNKNOWN；T02 PR #20 合并作为本轮给定基线事实使用，没有重做 T02 全面验收。

**主执行下一步只需处理 S1、F1，增加对应的窄范围反例并复验，再对新的准确 SHA 独立复核。** 无需为本轮发现启动 T04、等待真实 PDF，或增加新的治理机制。受审结论仅适用于 `4090b461d057179dd1a9443787c3676c658dfb31`。


