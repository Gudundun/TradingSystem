**T04 R3 独立只读审核结论：Standards＝PASS；Spec＝PASS_WITH_LIMITS。F1 已闭合，未发现新的范围内 P0／P1／P2 工程缺陷。**

这里的 Spec＝PASS_WITH_LIMITS 表示：**本轮批准的合成 PDF 工程闭环通过审核**，真实 BYD PDF、当前解析用途、真人业务核验、Gate A、真实 Strict PIT 和实际使用价值继续为 UNKNOWN。上述已批准限制没有被当作代码缺陷，也没有因工程通过而被消除。本报告不构成合并授权。

**实际绑定、版本与开始／结束状态**

审核会话为 [T04 R3 independent review of publication availability](t3-thread://v1/thread:delegated-task:command%3Amcp%3A155392a2-539b-4e52-b744-b1a8bfb29602%3Adelegate-task%3At04-independent-review-r3-284163f-20261026)。已实际读取 T3 会话信息、模型配置，并与 Git 核对。

| 核对项 | 实际结果 |
|---|---|
| cwd／repository root | `C:\Users\tanghulu\.t3\worktrees\TradingSystem\t3-a3efc137` |
| 开始实际 Git 分支 | `t3/a3efc137` |
| T3 记录分支 | `t3/t04-r3-independent-review` |
| 结束实际 Git 分支 | `t3/t04-r3-independent-review`，已与 T3 记录一致 |
| 开始／结束 HEAD | 均为 `284163fa33f2ef92f1304735f71cc31ee7aaa288` |
| 开始／结束 dirty | `git status --porcelain=v1` 均为空 |
| 固定 base | `1df1eebfe0ab27dfd3c784a0dea0bf23067a7ac3` |
| 实际 base tree | `2c2cb433f45fb92b0123254efe6281cf1f14824d`，与要求一致 |
| merge-base | 与固定 base 完全相同，指定 two-dot／three-dot 比较等价 |
| 平台关系 | 独立 subagent，绑定上述平台 worktree |
| provider／model | `codex / gpt-6.1-sol` |
| reasoningEffort／serviceTier | `medium / default` |

开始时存在平台分支名称与实际 Git 临时分支名称不同的现象；结束时两者已一致。**我未执行分支重命名、切换或 checkout 操作**，目录与 HEAD 在审核期间未变。该现象没有改变固定 SHA 的审核对象。

未进入主执行工作区的未提交资料，未读取 `E:/ChatGPT/_Projects/TradingSystem` 的文件内容。worktree 清单显示其他路径，仅用于核对隔离关系。

提交序列核对为：

`6bbc774 → 0eb4ccb → cc51817 → bfa1e10 → 6fb0cba → 6e4714d → bbb608c → 1a5ac4d → ae432d8 → 712f70c → 284163f`。

**F1 闭合判断及依据**

已全文读取原始审核简报、R1 报告及 R2 报告，包括两轮原始发现、反例、影响和最小修正建议；没有假定前轮 FAIL 自动关闭。

本轮闭合判断依据是实际控制流、锁顺序、测试断言与原始红／绿回执共同一致，而非主执行的说明或测试总数。

1. **Outbox 等表的显式写锁等待，现在发生在记录业务可得时间之前。**

   [verified/infrastructure.py:155](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-a3efc137/src/trading_system/de/verified/infrastructure.py:155) 根据本动作列出实际写入表，并包括 `t04_results`、`t04_publications`、`t04_outbox`；第 168 行按固定排序取得 `ROW EXCLUSIVE` 表锁，第 169 行才读取服务器时间。

   Extract、Verify、Freeze 的业务表均纳入对应动作的锁集合。SQL 标识符来自固定 Owner 字面量，没有从命令输入拼接表名。取得锁之后保持在同一事务内，后续 INSERT 无须再等待先前导致 R2 的 Outbox 表级冲突锁。

2. **RAW 锁等待与输入核验之后仍重新取时，候选有效期没有退回旧 dispatch 时间。**

   [verified/infrastructure.py:283](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-a3efc137/src/trading_system/de/verified/infrastructure.py:283) 的 `_verify()` 先取得 RAW advisory lock，再重新读取并核验 candidate、CAS、最新 candidate、终局决议及 Structured Evidence 的 expected base；第 316 行重新读取 PostgreSQL `clock_timestamp()`，随后检查候选有效期及核验时间。

   Structured Evidence 的数据库列、JSON 内 `system_available_at` 和 `created_at` 使用这次时间，未仅修改 Publication 元数据。

3. **最终 TTL 检查与 T02 租约围栏均保留。**

   [verified/infrastructure.py:207](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-a3efc137/src/trading_system/de/verified/infrastructure.py:207) 在 Outbox 写入后再次检查 candidate TTL；过期则抛错，核验、Structured Evidence、Result、Publication、Outbox 同事务回滚。

   T02 仍在 capability 返回后执行最终 `_fence()`，重新检查租约及运行 deadline。候选有效期与 Attempt 租约分别判断，没有用“租约尚有效”替代“候选尚有效”。

4. **并发与恢复边界未因修正改变。**

   普通 `ROW EXCLUSIVE` 锁彼此兼容，没有将正常发布改成全局串行执行；同一 RAW 的更正／核验仍由原 advisory lock 协调。所有 T04 动作使用固定表排序，没有在所读正常发布路径中发现新增的反向锁序或可行死锁环。

   已提交 publication 的恢复仍先核对输入完整性与既有发布身份，不重新核验并改写旧结果；没有因候选后来过期而删除或重做历史。未修改 T02、公共 contract、migration、解析算法或依赖来完成本次修正。

本轮没有要求时间戳等于数据库提交的精确瞬间；判断针对 R1／R2 已指出的、可持续发生的 RAW／Outbox 显式锁等待路径。**这两条已知路径均已有具体修正及对应证据，F1 可关闭。**

**原始反例与修正后证据**

| 场景 | 原始记录 | 本轮判断 |
|---|---|---|
| R1 旧代码等待 RAW 锁跨 TTL | `bbb608c` 生产代码＋新反例，`DID NOT RAISE ValueError`；1 failed，exit 1 | 真实红灯保留，没有冒称旧提交原本包含该测试 |
| R2 残留：Outbox 等待成功后历史 Context 误收 | `ae432d8` 生产代码＋新反例，saved `23:35:42.859106` ＜ cutoff `23:35:42.866336` ＜ release `23:35:42.967973`；1 failed，exit 1 | 红灯直接落在 Context 应拒绝但未拒绝的断言，确实复现 R2 残留 |
| R3 RAW／Outbox 等待跨 TTL、未跨 lease | `712f70c` 回执两种场景均拒绝，并检查无核验、Structured Evidence、Result／Publication 部分发布 | 对应 R1 有效期问题闭合 |
| R3 RAW 等待成功 | saved `23:38:07.214690` ＞ release `23:38:07.206570` ＞ cutoff `23:38:07.091295` | 时间列、JSON 时间及历史 cutoff 拒绝断言对应 |
| R3 Outbox 等待成功 | saved `23:38:08.034902` ＞ release `23:38:08.026992` ＞ cutoff `23:38:07.914700` | 对应 R2 残留闭合 |

成功等待测试还分别断言释放时 candidate 与 lease 仍有效，避免用过期失败冒充正常等待成功。实际断言位于 [test_extraction_integration.py:735](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-a3efc137/tests/test_extraction_integration.py:735)，包括数据库列、JSON 时间、恢复原 Result 身份，以及等待期间 cutoff 的 Context 拒绝。

以上均为已提交的历史运行回执；**本审核者没有运行复现或重跑测试。**

**Standards 与 Spec 分别判断**

| 审核轴 | 结果 | 依据 |
|---|---|---|
| Standards | **PASS** | D&E 保留唯一写入责任；沿用 T02 事务及恢复接缝；改动路径符合本票白名单和必要适配；历史、秘密与环境边界未见范围内违规；F1 已闭合 |
| Spec | **PASS_WITH_LIMITS** | 批准的合成 PDF 工程链及关键反例有实现与适用证据；真实材料、真实核验和业务效果仍按已批准限域保持 UNKNOWN |
| F1 | **CLOSED** | 有效期拒绝与 Outbox 成功等待后的系统时间／历史 Context 两部分均闭合 |
| 新增发现 | **0** | 未发现新的范围内 P0／P1／P2；没有新增需要修正的工程发现 |

已按原始 brief 检查目标一致性及全部 smell 线索：命名、重复逻辑、跨对象取数、参数簇、领域原语、重复分支、修改散布、无关职责、假设性抽象、长调用链、纯转发及继承误用。没有发现需要为风格扩建架构的事项。

单一 pypdf 适配入口、reportlab 合成测试、七张增量表及复用 T02 capability，与当前窄闭环相称。必要跨路径修改分别是 CLI 装配、health revision、新增表数预期、精确 adapter 依赖许可和依赖锁定，没有新增调度架构。

**逐项最小验收映射**

下表 PASS 指独立源码阅读与所列历史证据支持对应工程范围，不表示本轮重跑。

| 最小验收项 | 判断 | 实现／证据与边界 |
|---|---|---|
| T04 仅直接依赖 T03；无关联 Issue | PASS | IP-6E 原文及任务图一致；使用直接任务范围，没有建立 tracker／Issue，未将 #1–#5 对应为 T04 |
| T03 RAW 精确 Ref → T04 正式控制链 | PASS | 核对 RAW origin publication、lineage、CAS 及用途依据；CLI 经既有 T02 Run／Request／Attempt／租约围栏发布 |
| PDF 实际字节 → 六类抽取，不使用 LLM | PASS，限窄格式 | `PdfReader` 实读文字层；数值随 PDF 字节变化；CLI 不接受手填财务值 |
| 原名、两期、报告同比、单位、期间、页位 | PASS，限声明格式 | 原格文本、Decimal 字符串、文件页及文字 start／end／quote 保留；错单位、列序、缺行和歧义失败 |
| 报告说明与未经审计状态 | PASS，限声明格式 | 保存明示原文；true／false 与缺失分开，不附加 Agent 解释 |
| 失败／缺失／未披露／NULL／UNKNOWN／0／false | PASS | 每格状态明确；明确空值不补零；解析 FAIL 不能 APPROVE 晋升 |
| SZSE PRIMARY／CNINFO VERIFICATION | PASS | 沿用并验证 T03 来源关系；镜像同 independence group，独立证据数为 1 |
| Human Verification 独立动作及精确绑定 | PASS_WITH_LIMITS | candidate／内容 hash／actor／时间／决议绑定；TEST actor 明显标记；本地 HUMAN 声明入口非数字签名，真实动作须用户执行 |
| 未核验、FAIL、过期、替换、hash／base／actor 冲突不能晋升 | PASS | 对应检查与反例存在；RAW／Outbox 跨 TTL 路径在 R3 仍拒绝 |
| 拒绝可追溯、更正追加、旧历史不改 | PASS | 独立 REJECT 记录；新 candidate／Structured version 追加；supersedes 精确；历史触发器拒绝更新／删除 |
| 精确 ResearchContextRef | PASS | 精确版本查询，冻结实际成员、来源、核验、可得时间、coverage、cutoff、请求／trace 和父引用；不解析 latest |
| 系统时间及历史 cutoff 无已知未来泄漏 | PASS，限工程语义 | F1 闭合；未知／未来 available_at 拒绝；成功等待期间 cutoff 反例拒绝 |
| MARKET_AVAILABLE／后补历史重建 | PASS，限工程语义 | 显式时间绑定依据；未知拒绝；后形成记录标 backfilled，`real_strict_pit` 保持 UNKNOWN |
| PostgreSQL 空库／增量／重复迁移及旧身份保留 | PASS，复用适用证据 | 0004 承接 0003；迁移前真实 T02／T03 发布，迁移后精确比较回执；空库按历史 SHA 使用 |
| 原子发布、响应丢失、恢复、CAS 损坏／替换 | PASS | 三种动作 Outbox 前失败回滚；已提交 publication 恢复原身份；CAS 损坏阻断相依查询／恢复 |
| D&E Outbox 消费 | 已知未实现 | 仅持久发布，无 consumer；没有借 T02 合成消费者充当证明 |
| 真实 BYD PDF／用途／真人核验／Gate A／真实 Strict PIT／实际价值 | **UNKNOWN** | 没有扩大合成工程证据的适用范围 |

**证据 SHA 适用性与完整差异核对**

已实际核对：

- `ae432d8..712f70c` **只有 3 个文件**：D&E 实现、受影响集成测试、开发说明。没有 T02、contract、migration、解析算法或依赖变化。
- `712f70c..284163f` **只有 5 个文档／证据文件**：`T04-delivery.md`、R2 完整报告、R2 Outbox 红灯、R3 测试回执、R3 静态回执。没有代码或测试变化。
- `cc51817..6fb0cba` 的 `src／migrations／pyproject.toml／uv.lock` 无差异；`6fb0cba..6e4714d` 的实现变化为 Structured Evidence 时间轴字段。
- base→HEAD 未修改本轮读取的规则、源规格、prebuild 来源、旧 T03 证据及 T02／T03／CAS 实现。

| 受测版本 | 保存结果 | 本轮采用范围 |
|---|---|---|
| `cc51817` | 抽取／集成／架构 117 passed；空库／重复迁移／T02／T03 受影响组合 8 passed，均 exit 0 | 未变解析、迁移及早期工程边界；空库命令包装简写不扩写为不存在的完整日志 |
| `6fb0cba` | 集成 17 passed；Ruff／format／mypy／health exit 0 | 增量迁移、CLI 和精确引用的历史回执 |
| `6e4714d` | 时间轴补充后的 CLI 1 passed，exit 0 | 该闭环对应版本的运行证明 |
| `bbb608c` 生产代码＋新反例 | 1 failed，exit 1 | R1 原始红灯 |
| `1a5ac4d` | 集成＋架构 38 passed／36.27s；静态检查 exit 0 | R1 修正阶段；不能排除 R2 已发现的残留 |
| `ae432d8` 生产代码＋新反例 | 1 failed／12.36s，exit 1 | R2 Outbox 成功等待／历史 Context 原始红灯 |
| `712f70c` | **39 passed／36.41s，exit 0**；20 项集成＋19 项架构；Ruff／format／mypy exit 0 | 当前实现、迁移保留、CLI、错误路径、原子恢复及四种锁等待场景 |
| `284163f` | 相对 `712f70c` 仅 5 个文档／证据文件变化 | 可按上述对应范围采用 `712f70c` 证据；**没有声称最终 HEAD 全库重测** |

**实际读取资料与全部 34 个覆盖文件**

规则与规格从本审核 checkout 读取，包括：AGENTS／README／invariants、implementation README／final spec、IP-6D §4.3–4.6／4.10／5.1–5.5、IP-6E T03／T04 及任务图、ADR-005／006／007、Git 开发与自主执行 workflow、prebuild 01 的 D&E Owner／Context、prebuild 02 的 Ref／时间／用途／存储／事务／核验／恢复、`sources/会话规范摘录.md` 的 ResearchContextRef V1.1，以及 T03-delivery。

还阅读了实际 T03 contracts／infrastructure、CAS、Kernel Ref，以及 T02 application／infrastructure 的注册、领取、服务器时间、租约、发布、最终围栏和恢复路径。**Main／Workflow 正式冻结全文继续为 NOT RECOVERED，没有从摘要恢复。**

完整 base→HEAD 的新增正文、修改 hunk、实际错误路径、测试断言及原始回执覆盖如下：

```text
docs/development/verified-evidence.md
docs/implementation/T04-delivery.md
docs/implementation/evidence/t04-engineering-tests.txt
docs/implementation/evidence/t04-final-integration.txt
docs/implementation/evidence/t04-pg-empty-regression.txt
docs/implementation/evidence/t04-r1-red-lock-wait.txt
docs/implementation/evidence/t04-r1-report.md
docs/implementation/evidence/t04-r2-checks.txt
docs/implementation/evidence/t04-r2-red-outbox-time.txt
docs/implementation/evidence/t04-r2-report.md
docs/implementation/evidence/t04-r2-static.txt
docs/implementation/evidence/t04-r3-checks.txt
docs/implementation/evidence/t04-r3-static.txt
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

**遗留限制与收尾**

没有待修复的范围内工程发现。保留的三个主要限制是：

1. 真实 PDF、当前解析用途、真人业务 Verification、Gate A、真实 Strict PIT 和实际价值仍 UNKNOWN。
2. 仅支持声明的窄单行文字表，无 OCR；真实版式未知；更正限同 RAW 的追加抽取／核验版本，T03 同公告新字节接收未扩展。
3. T04 Outbox 仅持久发布，没有下游消费证明。

本轮只完成审核：没有写文件、安装、测试、迁移、服务或业务 CLI，没有 Git／PR／Issue 写入、cleanup、merge，没有其他模型或子 Agent，也没有 watch／poll CI。报告全文由主执行保存，我未生成报告文件。

审核不计入开发工作包分母；既有 Sol 1 包、DeepSeek 1 包的 50%／50% 是工作包数量口径，不表示 Token、耗时或贡献率。本轮费用、用量及可靠总耗时 UNKNOWN。私人记忆仅用于资料导航，结论以本 checkout 固定版本和实际读取证据为准。

下一可见成果由主执行保存本报告、整合验收结论，并在其授权内处理 PR 收尾；合并、清理及 T05 均不由本审核启动。[PR #22](https://github.com/Gudundun/TradingSystem/pull/22) 仅作背景，本轮未查询其远端 head、checks、reviews，不作新的远端状态声明。
