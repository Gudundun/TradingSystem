# T03 原始 Evidence 接收入口

本票接收本地人工提交的原始 PDF、提交 metadata（JSON）和 Source Usage 依据文件。CLI 安装一项显式本地 capability，沿用 T02 Run → Request → Attempt → D&E Result → Publication/Outbox；没有独立调度器，也没有网络下载、模型调用或投资输出。仅 DEV/TEST；合成 fixture 仅 TEST。版本：Workflow `t03.byd-raw@1`、Operation `de.receive-byd-raw@1`、入参 `t03.raw-intake@1`、输出 `de.raw-evidence@1`。

## 输入与命令

先按 [Bootstrap](bootstrap.md) 使用外部秘密文件及独立 PostgreSQL，执行 `alembic upgrade head`。本轮专用 runtime 为 `C:/Users/tanghulu/.local/share/tradingsystem-t03/runtime-v1`，端口 57303，不复制其秘密到仓库。

```powershell
uv run --locked python scripts/with_local_env.py --root <external-runtime> --environment TEST -- uv run --locked system evidence-submit --key <stable-submission-key> --pdf <local.pdf> --manifest <submission.json> --usage-basis <reviewed-usage-evidence> --max-attempts 3 --elapsed-seconds 600 --lease-seconds 30 --backoff-seconds 1 --limit 1
uv run --locked python scripts/with_local_env.py --root <external-runtime> --environment TEST -- uv run --locked system evidence-status --run-id <run-id>
uv run --locked python scripts/with_local_env.py --root <external-runtime> --environment TEST -- uv run --locked system evidence-resume --run-id <run-id> --limit 1
```

上述预算仅为合成示例，调用者显式选择，不能推断为生产政策。退出 0 表示 Workflow 已完成且查询时引用文件完整；2 表示未完成/阻断；1 表示技术或入参失败。错误只输出类别和已知控制身份，不打印原文或驱动异常。成功返回精确 Run/Request/completion/result/publication、`ref.object_id/version`，以及 Source/RawArtifact/Lineage 定位信息。源码的冻结入参见 [contracts.py](../../src/trading_system/de/contracts.py)，完整合成范例由 [测试 manifest()](../../tests/test_evidence.py) 构造，含明显 SYNTHETIC 标记，URL 也明确是虚构测试路径，不是可用业务来源。

提交 JSON 必填证券 `002594.SZ`、报告 `2026Q1`、公告 `2026-019`、fixture 标记和身份陈述人。Source 为深交所 PRIMARY（官方 szse.cn HTTPS 域名）及可选巨潮 VERIFICATION（官方 cninfo.com.cn HTTPS 域名），每站最多一个 URL。校验域名不能证明页面内容或真实原件身份；原件身份仍依赖人工提交及后续独立业务验收。

Source Usage 必须逐次携带本地接收、保存、metadata、展示四用途的明确记录，及依据文件、reviewed_by/at、主体、目的、地域、LOCAL_ONLY 接收方、保留和删除说明。真实输入必须使用 REVIEWED_SOURCE_USAGE，不能使用 SYNTHETIC_FIXTURE。这些字段保存已提供的核验依据，代码不作法律判断，非空依据文件也不自动证明真实用途许可合格；正式业务放行仍须核查证据内容。本轮没有真实依据，不运行真实输入。未授权备份/外送/模型/再分发/解析不会由本入口自动获得许可；原件和依据文件仅保存到本地 CAS，不向模型外送。

发布时间为空配 UNKNOWN，日期配 DATE（保留原日期，不补午夜），分钟配 MINUTE，秒配 SECOND；published_at 原样保留来源字符串（T 或空格分隔均可），时刻必须显式给出 published_timezone_known。来源没有时区时设 false 并保留无时区字符串；有真实偏移/Z 时设 true，不补秒或时区。first_observed_at 和 cutoff 可空，非空须有时区，首次观察不得晚于 DB 服务器时间；ingested_at 来自受限事务时钟。available_at 保持空，unit 空（RAW PDF 无财务数值单位），不推断 Strict PIT/研究消费资格。首次观察的人工陈述与本次实际保存分开；重交的观察/cutoff/用途依据保存在各自 Lineage 中，不覆盖最初 Authority metadata。

## 权威、事务与恢复

CAS 使用 T01 SHA-256 原子无覆盖写入。接收前验证用途/环境和 PDF envelope（文件头/EOF），不声称解析完整性或内容真实性；PDF 对象结构/财务内容核验尚未实现，属于后续输入核验/抽取工作。CAS 写入后、DB 事务前中断可留下无 Authority 的字节；不自动删除或重新抓取。DB 只存 storage_key，不存机器绝对路径。

一份字节形成一个 RawArtifact SHA、一个 immutable RAW Evidence `raw:<sha256>@1`。Source 使用固定站点身份，站点角色不能互换；Lineage 记录真实提交 URL、同原件镜像关系、同一 independence_group、Source Usage 依据 key 和 Run/Request/Attempt。不同 key 的重复提交可有各自接收结果及 completion publication，但返回相同 EvidenceRef，不形成第二份 Authority、不增加独立证据数量。相同 key 异输入拒绝。相同公告不同字节或冲突 publication metadata 拒绝，不自动生成更正版本；未来更正须显式新版本范围，不覆盖当前记录。

业务记录、Lineage、Result、Publication、Outbox 在 T02 fenced 事务中一起提交。事务失败无部分发布，CAS 保留；响应丢失后先核对已提交 Publication 再补控制完成，不新增 Attempt。租约到期、没有 Publication 时，先检查 PDF/用途依据 CAS，确认无 DB Authority effect 后才按原预算重试。缺件/哈希损坏设置 INPUT_INTEGRITY，保留原 Request/Attempt，阻止领取；准确恢复原件后可重新对账。已完成的历史 Workflow 不因后来文件丢失而重写成功记录；evidence-status 会重新校验并报错，不能将旧成功当作当前完整性证明。每次查询的 lineage 只包含本 Request 的输入成员；authority_lineage 由 Evidence 不可变的 origin_request_id 精确定位最初 Authority 依据，仍是必需依赖。后来的独立重复提交不改变先前回执的成员，也不因其独有用途文件丢失而破坏先前查询。接收/恢复重复提交时同样校验最初 Authority 依据，不绕过原始依赖。

T02 原 workflow-* CLI 未安装 D&E capability 时会 HANDLER_UNAVAILABLE 阻断本业务的未完成 Run；使用 evidence-resume 安装对应版本恢复。没有静默换定义，也没有扩大到交易/网络/模型未知外部效果。D&E outbox 目前只提供持久事件出口；没有下游消费者，T02 合成 workflow-deliver 不消费 D&E 事件。T04 消费者须经其独立任务接入，不在本票冒充已投递。

## 验证与限制

真实 PostgreSQL TEST 执行增量迁移、重复迁移、CLI、并发重复提交、缺件/损坏、事务回滚、发布响应丢失恢复及时间/用途/环境反例。迁移由 Alembic 管理，拒绝自动 downgrade 删除历史。为使 CI 测试不依赖文件名顺序，tests/conftest.py 显式将既有空库迁移测试置首；T01 health 的当前 revision 常量及表数预期随增量迁移更新，不改其隔离和验收语义。

当前只有合成 fixture 工程证明。真实 PDF、当前用途证据、原件身份、实际 Source 页面核验、Gate A 及真实用户使用价值 UNKNOWN。T04 财务抽取/Human Verification/Structured Evidence/Context freeze 未实现，不得据 RAW 发布结果宣称完成。
