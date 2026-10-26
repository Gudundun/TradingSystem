**T04 R2 独立只读审核结论：Standards=FAIL；Spec=FAIL。F1 部分修复，尚不能独立关闭。** 原来的“等待 RAW 锁跨过候选有效期仍晋升”路径已有对应修正和有效的红／绿灯历史证据；但“系统可得时间偏早”仍存在一个具体路径：**后续 Outbox 写入等待结束时尚未过期，事务成功提交，却保留等待前的 `system_available_at`，之后可进入早于实际发布的 SYSTEM_AVAILABLE 历史 Context。**

本轮保留 **1 项 P2：F1 的残留时间问题**，没有新增 P0/P1，也没有把同一问题在两个审核轴重复计数。真实 PDF、Gate A、真实 Strict PIT 和使用价值的 UNKNOWN，不是本次 FAIL 的原因。

**实际绑定、版本与只读状态**

本次平台会话为 [T04 R2 independent review after lock-wait expiry fix](t3-thread://v1/thread:delegated-task:command%3Amcp%3A155392a2-539b-4e52-b744-b1a8bfb29602%3Adelegate-task%3At04-independent-review-r2-ae432d8-20261026)。已实际读取平台配置及会话绑定，并与 Git 核对：

| 核对项 | 实际结果 |
|---|---|
| cwd / repository root | `C:\Users\tanghulu\.t3\worktrees\TradingSystem\t3-bff9f473` |
| 分支 | `t3/t04-r2-independent-review` |
| 固定 HEAD | `ae432d8261f693827ae68921a27285e5a0c85a46` |
| 固定 base | `1df1eebfe0ab27dfd3c784a0dea0bf23067a7ac3` |
| merge-base | 与指定 base 完全相同，two-dot / three-dot 变更集合等价 |
| base tree | `2c2cb433f45fb92b0123254efe6281cf1f14824d`，与要求一致 |
| provider / model | `codex / gpt-6.1-sol` |
| reasoningEffort / serviceTier | `medium / default` |
| 平台关系 | 独立 subagent，绑定上述平台 worktree |
| 开始 dirty | `git status --porcelain=v1` 为空 |
| 结束 dirty | `git status --porcelain=v1` 为空；HEAD 未变 |

已核对提交序列：

`6bbc774 → 0eb4ccb → cc51817 → bfa1e10 → 6fb0cba → 6e4714d → bbb608c → 1a5ac4d → ae432d8`。

没有自行创建或切换 checkout，没有读取旧主目录或主执行未提交资料。`git worktree list` 显示的其他路径仅用于隔离关系核对，没有进入其文件内容。

**F1 闭合判断：TTL 拒绝路径已修复，系统可得时间部分仍未关闭**

已确认的修正：

- `_verify()` 先取得 RAW advisory lock，再重新读取 candidate、核对 CAS、候选最新版本、终局决议及 Structured Evidence base。
- 输入核查完成后，在 `infrastructure.py:301` 重新读取 PostgreSQL `clock_timestamp()`，用当前时间检查候选有效期。
- Outbox 写入后，在第 194–200 行再次检查 TTL；若等待已跨过有效期，抛错并回滚核验、Structured Evidence、Result、Publication 和 Outbox。
- T02 的租约围栏仍保留；候选 TTL 与 Attempt lease 分别判断，没有用租约代替业务有效期。

已保存的针对性证据支持上述判断：

| 证据 | 实际记录 | 本轮采用范围 |
|---|---|---|
| `t04-r1-red-lock-wait.txt` | 在 `bbb608c` 生产代码上加入新反例，`DID NOT RAISE ValueError`；1 failed，exit 1 | 证明旧代码确实不能拒绝该 RAW 锁跨 TTL 场景 |
| `t04-r2-checks.txt`，RAW 锁 | expires `23:25:21.728043`；released `23:25:21.779632`；lease `23:25:46.748861`，均为 `+08:00` | 真实等待已跨 TTL、未跨 lease，拒绝且无部分发布 |
| 同回执，Outbox 锁 | expires `23:25:27.055596`；released `23:25:27.112032`；lease `23:25:52.080169`，均为 `+08:00` | 后续写入等待跨 TTL 时也能回滚 |
| 同 SHA 成功等待测试 | RAW 锁释放后成功，断言数据库列及 JSON 中的系统时间不早于释放时间 | 证明 RAW 锁之前的旧 dispatch 时间问题已修正 |

以上都是已保存的运行证据；**本审核者没有重新运行这些测试。**

**唯一残留发现：F1-R2 / P2——Outbox 等待未跨 TTL 时，成功发布仍保存等待前的系统可得时间**

准确位置：

- [verified/infrastructure.py:301](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-bff9f473/src/trading_system/de/verified/infrastructure.py:301)：在后续核验、Structured Evidence 及发布写入之前确定 `now`。
- 同文件第 **343、359、366** 行：把这个时间保存到 Structured Evidence 的 JSON 和 `system_available_at` 列。
- [verified/infrastructure.py:163](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-bff9f473/src/trading_system/de/verified/infrastructure.py:163)：Publication 使用的刷新时间也在 Outbox 写入之前。
- 同文件第 **187–200** 行：Outbox 等待后只判断是否过期；未过期时直接返回，不修正之前保存的可得时间。
- [verified/infrastructure.py:388](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-bff9f473/src/trading_system/de/verified/infrastructure.py:388)：SYSTEM_AVAILABLE Context 直接使用该列，并只检查其不晚于 cutoff。
- [test_extraction_integration.py:732](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-bff9f473/tests/test_extraction_integration.py:732)：现有成功等待测试只持 RAW advisory lock，没有覆盖后续 Outbox 等待成功的时间。

可行反例，**本轮仅由源码推导，没有执行**：

1. 创建一个 PASS candidate，例如 TTL 为 600 秒；通过正式 T02 入口领取核验 Attempt，lease 为 30 秒。
2. 独立事务先持有 `de.t04_outbox` 的 `ACCESS EXCLUSIVE` 表锁。
3. 正式 `store.publish()` 执行核验。在时间 `T1` 保存 Structured Evidence 的 `system_available_at`，随后在 Outbox INSERT 等待。
4. 等待约 2 秒，在 `T2` 释放表锁。此时候选及 lease 都仍有效，因此最后的 TTL 检查和 T02 围栏都通过，事务成功提交。
5. 提交后，以等待期间的时间 `C` 冻结 SYSTEM_AVAILABLE Context，满足 `T1 < C < T2`，并令 `requested_as_of = cutoff_at = C`。
6. 当前代码会接受该成员，因为保存的是 `system_available_at = T1 ≤ C`；但在 `C` 时，完整 Authority 仍卡在 Outbox 写入，尚未提交可见。

实际影响是：**后来成功发布的证据，被放进它实际尚不可用时的历史 Context。** 这不依赖 lease 过期，也不需要异常长事务；与本轮已经采用的 Outbox 持锁反例使用同一种数据库阻塞条件。这里指出的是可持续数秒的显式等待，不是要求数据库时间戳精确等于提交瞬间。

对应原条款：

- 原始直接简报：Context 冻结准确成员、版本、可得时间与 cutoff，不泄漏未来 available。
- IP-6D §4.6：历史 Context 只能使用对应 as-of 时点已经 available 的事实。
- `invariants.md` 第 4 条：区分实际取得、正式保存及本次 cutoff。
- prebuild 02 §3.2、§7：真实可得性，以及业务记录与 Outbox 的完整原子发布。
- 本票开发说明明确将 SYSTEM_AVAILABLE 定义为 Structured Evidence 本次服务器发布时间。

最小修正方向：

在现有 D&E／T02 事务内，让本次发布可能阻塞的写锁等待发生在确定系统可得时间之前；例如按固定顺序先取得本次发布所需的适当写锁，再读取服务器时间、检查 TTL 并保存一致的时间字段，或采用等效的事务内安排。**只刷新 Publication 时间，不能修正 Context 实际读取的 Structured Evidence 列及 JSON 时间。** 无需增加调度器、服务或新架构。

针对性验证应补一个“**Outbox 等待成功，未跨 TTL／lease**”场景，检查数据库列及 JSON 时间不早于该等待结束，并确认等待期间 cutoff 的 SYSTEM_AVAILABLE Context 被拒绝。原有 RAW／Outbox 跨 TTL 回滚反例继续保留。

因此，F1 的“过期仍晋升”部分已有闭合证据；**F1 整项因系统可得时间残留而保持 OPEN。**

**两轴独立判断**

| 审核轴 | 结果 | 依据 |
|---|---|---|
| Standards | **FAIL** | 上述 P2 仍违反既有时间真实性和完整发布边界。其余已读变更未发现新的阻断性 Owner、路径越界、秘密暴露或不必要复杂度问题。 |
| Spec | **FAIL** | SYSTEM_AVAILABLE 历史 Context 仍可接受实际发布前的成员，不满足准确可得时间及无未来泄漏要求。 |
| F1 | **部分修复，未关闭** | RAW／Outbox 跨 TTL 拒绝有代码与历史证据；Outbox 等待成功时的时间准确性仍有具体反例。 |

已按原始 brief 的 smell 基线检查命名、重复逻辑、跨对象取数、参数簇、领域原语、重复分支、散布修改、不相关职责、假设性抽象、长调用链、纯转发及继承误用。没有提出仅为风格而扩张架构的要求。单一 pypdf 适配入口、测试用 reportlab、七张增量表和复用 T02 capability，与已批准窄闭环基本相称。

**逐项验收映射**

下表的 PASS 指源码检查与所列历史回执支持对应工程范围，均不表示本轮重跑。

| 验收项 | 判断 | 对应实现／证据及边界 |
|---|---|---|
| T03 RAW 精确 ref → T04 正式 T02 控制链 | PASS | 核对 origin publication、lineage、CAS、用途依据；CLI 注册既有 capability，未另建控制链。 |
| 从 PDF 实际字节抽取六类信息，不使用 LLM | PASS，限窄格式 | `PdfReader` 实读文字层；数值随 PDF 字节变化；CLI 不接受手填财务值。 |
| 原名、两期、报告同比、单位、期间、文件页位 | PASS，限声明格式 | 保留原格文本、Decimal 字符串、页号和 start/end/quote；错误列序、单位、缺行与歧义进入 FAIL。 |
| 报告说明、未经审计状态 | PASS，限声明格式 | 保留明确标记的原文；true／false 与缺失分开，没有加入 Agent 解释。 |
| 失败／未披露／NULL／UNKNOWN／0／false 分开 | PASS | 每格状态独立；失败候选不能 APPROVE 晋升，明确空值保留缺口。 |
| SZSE PRIMARY／CNINFO VERIFICATION | PASS | 沿用并检查 T03 来源关系；镜像不增加独立性，计数为 1。 |
| 人工动作入口、candidate/hash/actor/时间/决议绑定 | PASS_WITH_LIMITS | 单独 verify 请求，合成 actor 明显标记；真实 HUMAN 是用户声明入口，非数字签名。 |
| 未核验、FAIL、hash/base/actor 冲突、替换候选拒绝 | PASS | 相应检查、终局决议及 expected base 约束存在，反例有历史覆盖。 |
| RAW／Outbox 等待跨 TTL 后拒绝 | PASS | 本轮修正及 `1a5ac4d` 的真实 PG 回执支持；未用 lease 替代 TTL。 |
| 系统可得时间准确、历史 Context 无未来泄漏 | **FAIL** | F1-R2：Outbox 等待成功时仍保留等待前的系统时间。 |
| 拒绝追溯、更正追加、旧 Context 保留 | PASS | 新 candidate／Structured version 追加，精确 supersedes；历史触发器拒绝更新／删除。 |
| 精确 Context、未知／未来可得时间、父引用 | PASS_WITH_LIMITS | 精确成员及版本、来源、核验、coverage、cutoff、请求与父引用冻结；系统时间准确性受 F1-R2 影响。 |
| MARKET_AVAILABLE／后补历史重建 | PASS，限工程语义 | 显式时间及依据，未知拒绝；后补标 backfilled，真实 Strict PIT 仍 UNKNOWN。 |
| 真实 PG 空库、增量、重复迁移、T02/T03 保留 | PASS，复用历史证据 | 0004 承接 0003；旧发布前后精确回执比较；空库证据按原 SHA 使用。 |
| 原子发布、响应丢失恢复、CAS 损坏／替换 | PASS，复用历史证据 | 同一 fenced 事务；三种动作的回滚与恢复有实现及断言，原件损坏阻断相依查询／恢复。 |
| D&E Outbox 下游消费 | 已知未实现 | 仅持久发布，无 consumer；未借 T02 合成消费者充当证明。 |
| 真实 BYD PDF、当前解析用途、真人业务 Verification、Gate A、真实 Strict PIT、实际价值 | UNKNOWN | 已批准的合成工程边界，本次没有据此无条件判全局 FAIL。 |

**原始证据与版本适用性**

已实际全文读取原始审核 brief、R1 报告及八份测试／静态回执，并核对修正前后差异：

| 受测版本 | 保存结果 | 本轮采用边界 |
|---|---|---|
| `cc51817` | 抽取／集成／架构 117 passed；空库／重复迁移／T02/T03 受影响组合 8 passed | 对应历史工程结果；空库回执中的环境包装简写不扩写成不存在的完整日志。 |
| `6fb0cba` | 集成 17 passed；Ruff／format／mypy／health exit 0 | 实际增量、CLI 及精确引用回执。 |
| `6e4714d` | 时间轴补充后的 CLI 1 passed | 仅该闭环的运行证明。 |
| `bbb608c` 生产代码＋新反例 | 1 failed，exit 1 | 保留旧代码红灯；不声称该测试原本就在旧提交中。 |
| `1a5ac4d` | 集成＋Architecture 38 passed / 36.27s，exit 0；Ruff／format／mypy exit 0 | 覆盖当前修正代码及已声明的 19 项集成、19 项架构检查；没有覆盖本次残留反例。 |
| `ae432d8` | 相对 `1a5ac4d` 仅六个文档／证据文件变化 | 没有代码、测试、迁移、contract、解析算法或依赖变化，可按对应范围复用 `1a5ac4d` 证据。 |

另已只读核对：

- `cc51817..6fb0cba` 的 `src / migrations / pyproject.toml / uv.lock` 无差异。
- `6fb0cba..6e4714d` 代码变化为 Structured Evidence 时间轴字段。
- `bbb608c..1a5ac4d` 仅本次时间修正、回归测试及开发说明。
- `1a5ac4d..ae432d8` 只有交付与证据文档。

没有把旧 SHA 的 117／8／17／1 passed 说成最终 HEAD 全库重测，也没有用 38 passed 替代独立源码判断。

**实际读取规则、来源与完整覆盖清单**

规则与规格均从本审核 worktree 的固定 HEAD 读取。已核对这些规则及源规范在 base→HEAD 中未修改：

- `AGENTS.md`、`README.md`、`invariants.md`。
- implementation README、final spec 入口；IP-6D §4.3–4.6、§4.10、§5.1–5.5、相关 Workflow／迁移／人工 Gate 条款。
- IP-6E 原文及任务图，重点 T03／T04，确认 T04 的直接依赖为 T03。
- ADR-005／006／007，Git 开发流程及自主执行流程。
- prebuild 01 的 D&E Owner／Context 边界；prebuild 02 的 Ref、Source Usage、时间、存储、事务、核验及恢复条款。
- `sources/会话规范摘录.md` 中 ResearchContextRef V1.1、不可变 lineage、Strict PIT 与 Backfill 区分。
- T03-delivery；实际 T03 contracts／infrastructure、CAS、Kernel Ref，以及 T02 application／infrastructure 的领取、租约、发布、恢复和最终围栏路径。

Main／Workflow 正式冻结全文的 **NOT RECOVERED** 保留，没有从摘要推定恢复。T04 无关联 Issue，Issue 专属项不适用，没有将 #1–#5 对应为 T04。

完整 base→HEAD 共 **30 个变更文件**，新增正文与修改 hunk、实现错误路径、测试断言及原始证据均已逐文件阅读：

```text
docs/development/verified-evidence.md
docs/implementation/T04-delivery.md
docs/implementation/evidence/t04-engineering-tests.txt
docs/implementation/evidence/t04-final-integration.txt
docs/implementation/evidence/t04-pg-empty-regression.txt
docs/implementation/evidence/t04-r1-red-lock-wait.txt
docs/implementation/evidence/t04-r1-report.md
docs/implementation/evidence/t04-r2-checks.txt
docs/implementation/evidence/t04-r2-static.txt
docs/implementation/evidence/t04-review-original-brief.md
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

**收尾与下一可见成果**

最多三个主要问题／限制：

1. **工程 P2：F1 的系统可得时间部分未关闭。** 下一成果应是现有事务内的最小修正、Outbox 等待成功的针对性时间／Context 反例，以及新固定 SHA 复审。
2. 真实 PDF、当前用途、真人业务核验、Gate A、真实 Strict PIT 和实际价值继续 UNKNOWN。
3. 已批准功能限域继续保留：单行文字表、无 OCR、原公告新字节接收未扩展，D&E Outbox 无下游消费。

本轮没有写任何文件、安装依赖、运行测试／迁移／服务／业务 CLI，没有 commit／push／PR 或 Issue 写入／merge／cleanup，没有启动其他模型或子 Agent，也没有 watch／poll CI。审核单列，不计入 Sol／DeepSeek 的开发包分母；各 1/2 的比例不表示 Token 或贡献率。Token、费用及可靠总耗时均为 UNKNOWN。

[PR #22](https://github.com/Gudundun/TradingSystem/pull/22) 仅作背景；受审本地 HEAD 为 `ae432d8261f693827ae68921a27285e5a0c85a46`，当前远端 head、checks 和 reviews 均未查询，不作新声明。本返回文本由主执行保存；审核 worktree 结束时保持 clean。
