# T05 合成市场参考链

版本：`t05.market-reference@1`；D&E 唯一 Owner。**当前只接受 TEST/SYNTHETIC，真实供应方待选，不能声称完整 T05 或真实市场可用。** 没有调度器、网络请求、付费服务、交易、账务写入或下游 consumer。

`de.market_contracts` 提供 Instrument、TradingRuleProfile、TradingCalendar/TradingCalendarPort、DailyBar/DailyMarketDataPort。证券固定为用户指定 `002594.SZ`，当前数据和规则仍全是合成。日历必须逐日声明完整覆盖，覆盖外拒绝，不看系统日期或周几。停牌须有显式来源原因，缺报价是 NO_DATA，休市由独立日历声明；未报告成交额允许 null，绝不补零。

DATE 发布时间保留日期精度，必须另有显式 `published_date_timezone` 和 CAS 时区依据；未知则阻断相依发布/资格。按该来源时区比较当前、观察与可得时刻的日期范围，不把日期转为虚构午夜；同一时刻的 UTC 与偏移表示得到相同结果。目前允许的 Asia/Shanghai 标签仅用于显式合成声明，不代表已验证真实供应方日期语义。

价格为 Decimal，货币与单价/成交量/成交额单位分别绑定；拒绝二进制 float。交易/账务快照只收 UNADJUSTED，分析复权另标 ADJUSTED_DERIVED 并绑定原始价格精确 Ref 与方法版本。此处只发布参考事实，不执行订单合法性或价格 tick 算法；规则事实与 schema 分离，所有规则 fixture 明确 SYNTHETIC，真实规则未导入。

现有 `SourceUsage` 保留 RECEIVE/STORE/METADATA/LOCAL_DISPLAY 四用途，再显式记录 LOCAL_MARKET_NORMALIZE 处理用途和 CAS 依据。来源字节、来源版本、定位、实际观察时间、publication 精度、available_at 和依据进入每一不可变记录；unknown 保持 null。日期精度的 published_at 不补造午夜。真实许可没有因这些声明字段而自动获准。

调用顺序：

1. Adapter 通过 `DailyMarketDataPort.daily(symbol, day)` 返回 `MarketRecord`；当前只有明确命名的 `SyntheticDailyMarketData`，没有网络 fallback。
2. `de.market.infrastructure.stage(cas, record)` 将规范化记录保存到既有 LocalCAS。原始来源与用途/可得证据也须先在 CAS。此步骤只准备输入，不发布 Authority。
3. 创建 ingest command：`{"action":"ingest","record_key":"sha256/...","expected_previous":null}`。修订使用实际上一版 `{object_id,version}`；不同输入必须对应新来源版本、更晚观察/可得证据。身份的证券/交易日期/单位/价格基准不能靠修订改变。重复相同字节返回原始精确 Ref，不覆盖历史。
4. Instrument 自身绑定实际 rule_ref。四类记录分别经 T02 `admit_operation`/Runtime 发布。生成 freeze command，包含 instrument_ref/rule_ref/calendar_ref/bar_ref、trade_date、requested_as_of、cutoff_at、pit_mode 和 purpose。无 latest 弱引用。
5. 用下面 CLI 提交，读取精确 snapshot_ref；命令返回的是持久发布结果，不是研究/交易授权。

```powershell
uv run --locked system market-submit --command-file <command.json> --key <唯一键> --max-attempts 3 --elapsed-seconds 600 --lease-seconds 30 --backoff-seconds 0 --limit 3
uv run --locked system market-status --run-id <run-id>
uv run --locked system market-resume --run-id <run-id> --limit 3
```

Snapshot 内容封闭保存实际输入命令、四个精确版本、对应 CAS key、系统可得时间、完整记录/来源/用途、cutoff、单位、时区和日历状态。MARKET_AVAILABLE 检查有依据的市场可得时间；SYSTEM_AVAILABLE 检查实际持久发布时间。二者与 Strict PIT 业务验收分列：合成反例通过不证明真实历史可得性。更晚修订只进入新 Workflow/快照，旧 Snapshot 不变。按相同精确输入重复冻结复用同一 Snapshot Ref，各 Workflow 的发布回执独立。

所有写入复用 T02 已有 run 锁、lease fence、事务、publication 和恢复；市场版本用单个业务身份 advisory lock 序列化修订。写表固定锁在时间戳之前取得，身份锁/原件验证后读取 PG 服务器时钟，避免锁等待期间提前记录 system_available_at。没有新增业务 TTL（有效期另由数据的 valid_from/valid_to 按交易日期判断），不复制 T04 核验候选 TTL。最终提交仍由 T02 独立重核 lease；失效整体回滚。Outbox 只持久发布，没有消费者。

修订的可得时间须晚于整条链中此前所有已知可得时间；中间 unknown 不重置下界。unknown 版本不能进入 MARKET_AVAILABLE。每次改事实使用未复用的来源版本，保留更晚真实观察/可得证据，不伪造时间获得资格。当前不支持只补充证明而不改变事实/有效日期的资格晋升，明确拒绝此类 provenance-only 版本；原 unknown 继续保留。未来若需该能力，应单独明确补证明的输入与资格语义，不能假称改价或填一个 available_at。

新增可选 DATE 证据字段不改写已有 CAS 记录：完整性比较使用实际原字节内容，Snapshot 保存实际持久成员内容，不向旧输入补字段。旧版本/旧 Snapshot 的原数据仍保持。

0005 是追加迁移，不改 0001–0004。迁移/CLI/health 用实际 revision，TEST 历史保留不可 UPDATE/DELETE。运行库、CAS、生成凭证和失败现场位于 checkout 外，不进入 Git。测试停止自己启动的 PG 进程，保留数据库文件和原始现场；不清理既有 worktree 或其他数据库。

复现本票工程验收：

```powershell
uv sync --locked
uv run --locked pytest tests/test_market_reference.py tests/test_market_reference_fixtures.py tests/test_market_integration.py tests/test_architecture.py -q -s
```

PG 集成测试调用既有 `scripts/provision_postgres.py` 创建全新隔离 TEST cluster；Windows 默认复用既有 PostgreSQL 18 二进制，可显式设置 `TS_T05_PG_BIN`。没有下载数据库或连接真实研究记录。S01 JSON 是独立测试形状，生产映射写在 Sol 的集成测试中；它不定型公共 Contract，未知规则占位没有被导入真实 Authority。
