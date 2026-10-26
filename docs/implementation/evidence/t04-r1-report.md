**R1 独立只读审核结论：Standards=FAIL；Spec=FAIL。发现 1 项 P2 代码缺陷，无 P0/P1。** 核验发布在等待 D&E 锁后仍使用旧时间检查有效期，存在“候选已经过期、T02 租约仍有效时继续晋升”的路径。该问题属于已批准工程范围内的实现缺陷，与真实 PDF、Gate A、真实 Strict PIT 等已声明 UNKNOWN 无关。建议主执行完成最小修正及针对性验证后，对新 SHA 复审。

**实际绑定与审核版本**

本次审核会话为 [T04 fixed-SHA independent Standards and Spec review](t3-thread://v1/thread:delegated-task:command%3Amcp%3A155392a2-539b-4e52-b744-b1a8bfb29602%3Adelegate-task%3At04-independent-review-r1-bbb608c-20261026)。平台返回其为独立 subagent，实际绑定与 Git 核对一致：

| 项目 | 实际结果 |
|---|---|
| cwd / repository root | `C:\Users\tanghulu\.t3\worktrees\TradingSystem\t3-1f99be45` |
| 分支 | `t3/review-t04-pit-evidence` |
| HEAD | `bbb608c0212c0ebb847ddb4d24f29b73750df43c` |
| dirty | 开始及结束时 `git status --porcelain=v1` 均为空 |
| provider / model | `codex / gpt-6.1-sol` |
| reasoning / service tier | `medium / default` |
| base / merge-base | 均为 `1df1eebfe0ab27dfd3c784a0dea0bf23067a7ac3` |

实际审阅范围为 `git diff 1df1eeb..bbb608c`；merge-base 核验表明本次 three-dot 与指定 two-dot 的变更集合等价。提交序列完整包含：

`6bbc774 → 0eb4ccb → cc51817 → bfa1e10 → 6fb0cba → 6e4714d → bbb608c`。

没有进入主执行工作区的未提交资料，没有访问 `E:/ChatGPT/_Projects/TradingSystem` 的文件内容；worktree 清单中显示该路径仅用于核对隔离关系。

**唯一代码发现：F1 / P2——等待锁后未刷新时间，过期候选仍可能晋升**

定位：

- [verified/infrastructure.py:251](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-1f99be45/src/trading_system/de/verified/infrastructure.py:251)：`_verify()` 在第 253 行取得 D&E advisory lock，随后第 261–266 行使用传入的 `now` 判断候选过期。
- 同文件第 320、326、343 行继续使用该旧时间保存 `system_available_at`、`created_at`。
- [workflow/infrastructure.py:531](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-1f99be45/src/trading_system/workflow/infrastructure.py:531)：T02 在调用 capability 前取得 `now`。发布后的 `_fence()` 会重新核验租约和运行 deadline，但不会重新核验 T04 candidate 的 `expires_at`。

**可复现反例设计，未在本轮执行：**

1. 创建一个有效期较短、校验 PASS、未被替换或决定的合成 candidate。
2. 一个独立 PostgreSQL 事务持有该 RAW 对应的 `pg_advisory_xact_lock(hashtextextended(raw_id,0))`，不修改业务记录。
3. 在候选到期前，通过正常 T02 `store.publish()` 发起合法的模拟核验；其 `now` 在等待 D&E 锁之前取得。
4. 持锁事务在候选到期后释放锁；等待时间保持短于核验 Attempt 的租约及 Run deadline。
5. `_verify()` 用到期前的旧 `now`，`now >= expires_at` 为 false，其余条件合法时仍会写入核验及 Structured Evidence。T02 最后租约检查仍可通过。

**实际影响：**“过期候选不能晋升”的业务门不能覆盖真实等待场景；同时，结构化证据保存的系统可得时间可能早于锁释放及实际晋升时间，后续 SYSTEM_AVAILABLE Context 会按这个偏早时间判断成员资格。

**对应原条款：**

- 本轮原始直接简报：“未核验/校验失败/过期或不匹配 Candidate 不能晋升。”
- IP-6D §4.6：历史 Context 只能使用对应 as-of 时点已经 available 的事实。
- `invariants.md` 第 4 条时间边界。
- prebuild 02 §3.2、§7：真实可得性、有效性和正确原子发布边界。

**现有证据为何不能排除：**[test_extraction_integration.py:399](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-1f99be45/tests/test_extraction_integration.py:399) 的 expired 分支在真实 PG 事务中把显式未来测试时间传给 `cap.publish()`。它有效证明“传入时间已经过期时拒绝”，但没有覆盖“传入时间尚未过期，后续等待跨过有效期”。这是测试覆盖边界，不否定其原有测试结果。

**最小修正：**在 D&E 锁及可能耗时的输入核验之后，重新取得服务器当前时间，用于候选有效期检查和本次晋升时间；在晋升写入边界保证该有效性检查仍成立。补一个经正式 T02 发布入口、使用真实 PG 锁等待跨过 candidate TTL、但未跨过租约的反例，确认核验/Structured Evidence/Publication 均未部分发布。无需增加调度器、服务或新架构。

本发现由源码控制流独立推导，**没有声称已运行复现**。

**两轴判断**

| 审核轴 | 结论 | 判断依据 |
|---|---|---|
| Standards | **FAIL** | F1 违反项目已有时间真实性与有效发布边界。其余已读变更未发现需要阻断的 Owner、路径越界、秘密暴露或不必要复杂度问题。 |
| Spec | **FAIL** | F1 不满足原始直接简报的“过期 Candidate 不能晋升”，并影响系统可得时间的准确性。其余最小工程链有对应实现及历史运行证据。 |

两个轴引用同一项缺陷，**不是两项独立缺陷**。命名、重复、参数簇、转发层等 smell 线索已结合当前规模判断，没有提出仅为风格扩张架构的阻断要求。复用 T02 capability、单一 pypdf 适配入口、reportlab 合成测试及七张增量表，与本轮窄闭环目标基本一致。

**逐项验收映射**

下表 PASS 表示本轮源码检查与所列历史回执支持对应范围，不表示我重新运行过测试。

| 验收项 | 审核结果 | 代码与证据判断 |
|---|---|---|
| 正式 T02 控制链与 T03 RAW 精确引用 | PASS | CLI 注册既有 capability；核对 RAW origin publication、lineage、CAS hash 和用途依据；未另建调度链。 |
| 从 PDF 字节真实抽取六类信息，不调用 LLM | PASS，限窄格式 | `PdfReader` 实读文字层；财务值由文本解析产生。CLI 不接受手填财务数值。局部测试验证数值随 PDF 字节改变。 |
| 原文名、两期值、报告同比、单位、期间、文件页位 | PASS，限声明格式 | 保留 raw cell、Decimal 字符串、页号及文字 start/end/quote；列序错误、错单位、缺行、歧义进入 FAIL。 |
| 报告说明及未经审计状态 | PASS，限声明格式 | 抽取明确标记的原文，true/false 与缺失状态分开；未加入 Agent 财务解释。 |
| 失败、未披露、NULL、UNKNOWN、0、false 分离 | PASS | cell 状态独立；解析失败不会晋升；零和 false 有明确局部及 CLI 证据。 |
| SZSE Primary / CNINFO Verification | PASS | 沿用并校验 T03 来源关系；镜像同 independence group，独立证据数为 1。 |
| 核验入口及 candidate/hash/actor/时间/决议绑定 | PASS_WITH_LIMITS | 单独 verify 动作；合成 actor 与真实 HUMAN 分开；本地声明入口不是数字签名，符合已声明限制。 |
| 未核验、FAIL、hash/base/actor 冲突、被替换候选拒绝 | PASS | 对应查询、校验、终局决议和 expected base 检查存在，历史反例有覆盖。 |
| **过期候选拒绝** | **FAIL** | F1：缺少等待后的当前时间检查。 |
| 拒绝追溯、更正追加、旧 Context 保留 | PASS | 拒绝记录独立保存；新 candidate / Structured version 追加，supersedes 指向旧精确版本；历史触发器拒绝更新/删除。 |
| 精确 Context、未知/未来 available_at、父 Context | PASS_WITH_LIMITS | 精确成员版本、请求/trace、来源、核验、coverage、cutoff 与父引用冻结；未知/未来可得时间拒绝。系统时间准确性受 F1 影响。 |
| MARKET_AVAILABLE 与后补历史重建 | PASS，限工程语义 | 显式时间及依据、backfilled 标记；`real_strict_pit` 保持 UNKNOWN，没有把后补当成当年系统已知。 |
| 真实 PG 空库、增量、重复迁移及 T02/T03 保留 | PASS，复用历史证据 | 0004 承接 0003；空库组合 8 passed；增量 fixture 在迁移前发布真实 T02/T03 回执，迁移后精确比较保留结果。 |
| 三类动作原子发布、响应丢失恢复、CAS 损坏/替换 | PASS，复用历史证据 | 同一 T02 fenced 事务；候选、核验晋升、Context 的 Outbox 前失败回滚及恢复有实现和测试。 |
| D&E Outbox 下游消费 | 已知未实现 | 仅持久发布，无 consumer；未把 T02 合成消费者当成 T04 消费证明。 |
| 真实 PDF、解析用途、人工业务确认、Gate A、真实 Strict PIT、实际价值 | UNKNOWN | 属已批准的合成工程边界，本次未无条件升级为全局阻断。 |

**原始证据与 SHA 适用性**

已实际读取五份 `t04-*.txt` 原始回执，核对命令、退出状态及精确 Run/Result/Publication/Candidate/Structured/Context 引用：

| 回执 | 受测版本与记录 | 本次采用边界 |
|---|---|---|
| `t04-engineering-tests.txt` | `cc51817`，117 passed，exit 0 | 抽取、集成、架构组合的历史结果。 |
| `t04-pg-empty-regression.txt` | `cc51817`，8 passed，exit 0 | 空库/重复迁移、T02/T03 受影响回归。该文件命令使用运行环境包装简写，细节不扩写为不存在的完整日志。 |
| `t04-final-integration.txt` | `6fb0cba`，17 passed，exit 0 | 有增量迁移、实际 CLI 命令及精确引用回执。 |
| `t04-static-checks.txt` | `6fb0cba`，Ruff/format/mypy/health，exit 0 | 仅据其实际受测版本采用。 |
| `t04-time-axis-cli.txt` | `6e4714d`，CLI 闭环 1 passed，exit 0 | 补时间字段后的 CLI 运行证明；不是新 SHA 全量反例复测。 |

另外实际核对：

- `cc51817..6fb0cba` 的 `src / migrations / pyproject.toml / uv.lock` 无差异。
- `6fb0cba..6e4714d` 的代码变化仅为 Structured Evidence 增加时间轴字段。
- `6e4714d..bbb608c` 仅交付文档及证据文件变化，代码、迁移、测试与依赖未变。

因此没有把 117 passed、17 passed 或旧静态检查冒称为最终 HEAD 全量重跑。现有证据也没有覆盖 F1。

**实际读取资料及完整变更覆盖**

规则与规格均从本 checkout 的固定 HEAD 读取，已核对这些规则/源规范在本次 base→HEAD 中未改动：

- `AGENTS.md`、`README.md`、`invariants.md`。
- implementation README、final spec 入口、IP-6D §4.3–4.6、§4.10、§5.1–5.5、§5.9 及相关 Context/测试要求。
- 任务依赖图，重点 T03/T04；ADR-005/006/007；两个 Git/自主执行 workflow。
- prebuild 01 的 D&E Owner、证据及 Context 边界；prebuild 02 的 Ref、时间、Source Usage、物理存储、事务与核验要求。
- `sources/会话规范摘录.md` 的 ResearchContextRef V1.1 及 Context lineage 条款。
- `T03-delivery.md`；实际 T03 contracts/infrastructure、CAS、Kernel Ref，以及 T02 application/infrastructure 的时间、恢复、租约围栏和发布路径。Main 正式全文缺失未推断恢复。

完整 25 文件变更已逐文件阅读，包括实际错误路径和测试断言：

```text
docs/development/verified-evidence.md
docs/implementation/T04-delivery.md
docs/implementation/evidence/t04-engineering-tests.txt
docs/implementation/evidence/t04-final-integration.txt
docs/implementation/evidence/t04-pg-empty-regression.txt
docs/implementation/evidence/t04-static-checks.txt
docs/implementation/evidence/t04-time-axis-cli.txt
migrations/versions/0004_verified_evidence.py
pyproject.toml
src/trading_system/cli.py
src/trading_system/de/extraction.py
src/trading_system/de/pdf_adapter.py
src/trading_system/de/verified/__init__.py
src/trading_system/de/verified/infrastructure.py
src/trading_system/de/verified_contracts.py
src/trading_system/financial_cli.py
src/trading_system/platform/database.py
tests/architecture_guard.py
tests/fixtures/__init__.py
tests/fixtures/t04/__init__.py
tests/fixtures/t04/pdf_factory.py
tests/test_extraction_integration.py
tests/test_extraction_pdf.py
tests/test_postgres.py
uv.lock
```

**收尾边界与下一可见成果**

本轮没有写文件、安装依赖、运行测试/迁移/服务/业务 CLI，没有 commit/push/merge、cleanup、PR/Issue 评论或更新，没有启动其他模型/子 Agent，也没有 watch CI/PR。PR #22 仅作背景，未查询其当前远端状态，不对检查或审阅状态作新声明。审核不计开发工作包分母；费用、Token 和可靠总耗时为 UNKNOWN。

下一可见成果应由主执行交付：**F1 的最小时间校验修正、真实 PG 等待跨 TTL 的针对性证据及新固定 SHA 复审**。真实业务未知和窄格式/无 consumer 限制继续按现有边界保留，不需要因此扩大开发范围。本审核文本由主执行保存，我未生成报告文件。


