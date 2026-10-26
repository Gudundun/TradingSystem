# T04 窄财务抽取、人工核验与 Context

仅 DEV/TEST；合成材料只能 TEST。没有网络抓取、OCR、模型抽取、投资输出或新调度器。版本：Workflow `t04.verified-financial@1`，Operation `de.verified-financial@1`，抽取器 `byd-text-pdf@1`，输出 `de.structured-financial@1` / `de.research-context@1`。先按 Bootstrap 配置外部秘密及 PostgreSQL，再 `alembic upgrade head`。

## 输入范围与限制

成熟库 pypdf 只负责读取 PDF 文字层；其官方[文本抽取说明](https://pypdf.readthedocs.io/en/stable/user/extract-text.html)也明确扫描图像和复杂版式有局限。本票选用单个纯 Python 运行库，reportlab 仅用于 DEV 测试生成中文合成 PDF，均以 uv.lock 固定。`de/pdf_adapter.py` 是唯一 pypdf 适配入口，架构守卫只给这一准确路径依赖许可，不放开其他业务代码。

窄格式必须包含 `002594`、`2026-019`、`2026年第一季度报告`，列头按顺序明确为 `本报告期 上年同期 同比`；四个约定中文指标原名（或契约内短名）各自一行，紧随 `（元/万元/百万元/亿元）` 及三格。保留当前/上年同期数值、报告原同比（不重算覆盖）、原文名、单位、季度、从 1 起的文件页码与页文本中的精确 start/end/quote。页位是 PDF 文件页及文字跨度，不冒充印刷页码或像素坐标。当前仅支持本票明确的单行文字表，折行/歧义表拒绝，不声称已适配未知的真实 BYD 版式。

`报告说明：…` 后同一行仅保留报告明示文字，不加入 Agent 解释；`本报告未经审计` 得 true，`本报告已经审计` 得 false。数字使用 Decimal 字符串，不转换成浮点。每个财务格分别保留 VALUE / UNDISCLOSED（未披露）/ NULL / UNKNOWN（未知）/ NOT_APPLICABLE（不适用）/ FAILED。缺行、错单位、错期间、歧义、PDF 解析失败使整份 validation=FAIL；明确披露的空值不是解析失败，可经人工核验进入带明确缺口的 Context，永远不补零。行内字段完整且确定性校验通过仅表示可供核验，不证明数值真实或内容完整。

RAW 必须是 T03 已发布的精确 ref，保留 origin_request_id 对应的全部来源与用途依据。SZSE PRIMARY、CNINFO VERIFICATION 镜像保持同 independence_group，独立证据计数为 1。解析不修改 T03 的用途契约；另要求 `LOCAL_PARSE` 用途和精确依据字节。真实用途须是人工审阅的 REVIEWED_SOURCE_USAGE，软件只保存陈述/依据，不作许可判定。当前无真实材料/用途输入，不能运行真实业务放行。

## 操作入口

所有写入经 T02 Run→Request→Attempt→租约围栏→D&E Result/Publication/Outbox。三种 action 各为一次持久请求；抽取成功先结束候选 Run，由操作者阅读原 PDF/候选后另外发起 verify 请求，不会自动核验。没有另造工作流/队列。退出 0 表示该 action 已发布且查询完整；2 表示尚未完成或 INPUT_INTEGRITY 等阻断；1 表示入参/技术/业务前提不满足。错误仅返回类别与 run_id，不回显原始异常。失败请求及尝试保留，不能当作正式拒绝记录；明确 REJECT action 才产生核验拒绝记录。

```powershell
uv run --locked python scripts/with_local_env.py --root <external-runtime> --environment TEST -- uv run --locked system financial-submit --command-file <action.json> --key <stable-action-key> --usage-basis <local-parse-permission.txt> --max-attempts 3 --elapsed-seconds 600 --lease-seconds 30 --backoff-seconds 0 --limit 1
uv run --locked python scripts/with_local_env.py --root <external-runtime> --environment TEST -- uv run --locked system financial-status --run-id <run-id>
uv run --locked python scripts/with_local_env.py --root <external-runtime> --environment TEST -- uv run --locked system financial-resume --run-id <run-id> --limit 1
```

上述 budget 只是显式合成示例，不是生产政策。`--usage-basis` 仅用于 extract，CLI 将字节放入 CAS 并冻结 key；verify 如提供市场可得时间，另传 `--availability-basis <reviewed-proof>`。CLI 没有接收财务数值的字段；action JSON 只提供精确引用、用途、显式核验动作和边界。

首次抽取 action 示意（占位符须换为实际值/有时区时间，`basis_key` 会由 `--usage-basis` 填充）：

```json
{
  "action": "extract",
  "raw_ref": {"object_id": "raw:<actual-sha256>", "version": "1"},
  "expected_candidate": null,
  "verification_ttl_seconds": 600,
  "usage": {
    "basis_kind": "SYNTHETIC_FIXTURE",
    "actor": "TEST:fixture-author",
    "reviewed_at": "<actual-aware-time>",
    "purpose": "synthetic local parsing",
    "allowed_use": "LOCAL_PARSE"
  }
}
```

后续抽取须给出实际前一 candidate id；不接收 `latest`。原件由 CAS 实读并解析，候选保留完整抽取内容 hash、版本、产生时间和显式有效期。FAIL 候选也保存，供诊断/拒绝，不发布 Structured Evidence。更正是追加新 candidate，并经新的核验生成新 Structured Evidence version、supersedes 指向准确旧版本；旧 candidate、决定和 Context 不变。当前 T03 对同公告更换原始字节仍拒绝，本票更正覆盖同一 RAW 的抽取/核验重做，不擅自增加原公告更正接收机制。

核验 action 示意（不再传 `--usage-basis`）：

```json
{
  "action": "verify",
  "candidate_id": "<exact-candidate-id>",
  "candidate_hash": "<exact-content-sha256>",
  "actor": "TEST:simulated-human",
  "actor_kind": "SYNTHETIC_TEST",
  "decision": "APPROVE",
  "reason": "synthetic test action only",
  "decided_at": "<actual-aware-time-after-candidate>",
  "expected_evidence": null,
  "market_available_at": null,
  "availability_basis_key": null
}
```

真实输入必须由用户亲自读 PDF 与 candidate 并执行该 CLI，以实际 actor、`HUMAN`、APPROVE/REJECT、理由和时间记录；Agent 不得替用户运行真实 APPROVE。本地 CLI 是操作者声明入口，不是数字签名或身份认证系统，actor 字符串本身不证明真人身份。TEST 只接受明显 `TEST:` actor 与 SYNTHETIC_TEST，不能混成真实人工审核；合成 APPROVE 也不改变未经审计属性。hash 不符、已决定、过期/被替换、FAIL 或 expected_evidence 不符均拒绝晋升；更正时 expected_evidence 必须是当前精确版本。每个候选一次终局决议，拒绝后的重做建立新候选，不覆盖旧拒绝。

Context action 示意：

```json
{
  "action": "freeze",
  "request_ref": {"object_id": "TEST:research-request", "version": "1"},
  "trace_id": "TEST:trace",
  "members": [{"object_id": "<exact-structured-id>", "version": "1"}],
  "requested_as_of": "<aware-as-of>",
  "cutoff_at": "<aware-cutoff-not-later-than-as-of>",
  "pit_mode": "SYSTEM_AVAILABLE",
  "parent_context_ref": null
}
```

request_ref 是调用者给出的请求定位，本票不创建或声称已经存在 T08 Research Authority。Context 保存实际全部成员、来源/RAW/candidate/核验/版本/可得时间、cutoff、coverage/quality/conflicts、父 Context 和请求/trace。成员只查准确版本，不从最新值回填；parent 必须存在且属于同请求。没有实现的 claims/estimates、derived features、events 明示为空，不冒充研究结论。

SYSTEM_AVAILABLE 使用 Structured Evidence 本次服务器发布时间；MARKET_AVAILABLE 只使用人工决议显式绑定的可得时间与依据，否则保持 UNKNOWN 并拒绝冻结。两者不互相推断，RAW 的 unknown available_at 不被改写。cutoff≤as-of≤当前服务器时间，成员 available_at≤cutoff；后形成结构化记录的市场历史重建显式标 backfilled，不声称当年系统已知。真实 Strict PIT 字段始终 UNKNOWN；当前只有工程反例验证。

## 事务、恢复与证据

候选/核验/Structured Evidence/Context、Result、Publication、T04 Outbox 在同一个 T02 fenced 事务中一起提交；Outbox 前失败不能留下部分晋升。响应丢失后先核对同 completion_id 的已提交 publication，恢复原身份，不凭未收到响应重做；没有注册 T04 handler 时按 T02 的 HANDLER_UNAVAILABLE 阻断。原件、原始用途、解析用途和市场时间依据任一 CAS 缺件/损坏则阻断相依恢复或查询，准确恢复字节后可重新对账。T04 数据库触发器拒绝更新/删除这些历史记录。CAS 孤立字节、旧分支/worktree不自动清理。

核验在取得D&E锁并完成输入核查后，重新读取数据库服务器当前时间判断候选有效期，写入对应系统时间；不把等待前的dispatch时间当作晋升时间。Outbox写入后再次检查候选有效期，覆盖后续数据库写入等待，越过TTL则整个事务回滚。候选TTL独立于T02租约：租约仍有效不能允许已过期候选晋升。恢复已确认的历史发布只对账，不因后来过期而重写既有结果。

每次新发布先按固定顺序取得本次业务表以及Result/Publication/Outbox所需的普通 `ROW EXCLUSIVE` 写锁，再确定业务可得时间。因此Outbox等表的维护锁等待发生在记录系统时间之前，正常未跨TTL的等待也不能把证据放入等待期间的历史Context。这些锁与其他正常写入者兼容，不序列化所有发布、不增加调度机制；数据库仍保持同一原子事务，未覆盖历史时间。

D&E T04 Outbox 仅持久发布，没有下游投递器或 ConsumerReceipt；T02 合成消费者不消费它。T03 既有原公告版本能力保持不变。生产、扫描 OCR、通用财报适配、真实 Gate A/Strict PIT/人工业务审核/投资价值均未验收。

工程入口测试为 `tests/test_extraction_pdf.py`（独立副线）与 `tests/test_extraction_integration.py`（Sol 主线）。集成模块自行用既有 provisioner 创建独立 PostgreSQL TEST 实例：因为 T03 合成 envelope 与 T04 合成文字 PDF 不同，不能清除前者或伪造同一公告身份来复用同库。Windows 默认既有用户目录二进制，Linux 默认 `/usr/lib/postgresql/18/bin`，可用 `TS_T04_PG_BIN` 显式指定；runtime 保留于外部目录，不删历史。该模块实际执行 0003→T02/T03 原发布→0004→重复迁移并核对原回执，另由原 PostgreSQL 空库测试验证 empty→head。校验失败晋升反例使用明确标记的解析器故障注入；真实 malformed PDF 的解析失败由局部测试证明。完整原始命令/退出和受测 SHA 见 T04-delivery 的回执。
