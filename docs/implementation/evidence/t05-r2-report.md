**T05-R02 固定版本独立只读审核报告**

结论：**Standards=PASS_WITH_LIMITS；Spec=PASS_WITH_LIMITS。R01 的 F1/P2、F2/P2、F3/P3 均在本次批准的 TEST/SYNTHETIC 工程范围内 CLOSED。未发现新的 P0/P1/P2/P3。建议可以将当前 SHA 作为“合成市场参考链工程”候选提交用户决定是否合并；本报告不给予 Merge 授权，也不表示完整 T05、真实 Strict PIT 或业务价值通过。**

**身份、固定范围与实际读取**

审核窗口：[T05-R02｜修复后独立复核｜Sol](t3-thread://v1/mcp:93ae1f14-c143-4f45-99e5-c6c61058b29c)。平台 thread_read 与主线 launch 原始返回确认 providerInstanceId=codex、model=gpt-6.1-sol、reasoningEffort=medium、serviceTier=default。parentThreadId/relationshipToParent 均为空，属于普通顶层任务关联，没有声称原生父子或已验证 Codex 桌面侧栏同步。

启动和结束核对一致：
- cwd/root/worktree：C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t05-r02-independent-review。
- branch：codex/t05-r02-independent-review；HEAD：2e968692173cd8853b897b61a4a0de464217800a；工作区 clean。
- base：bc4457c76ac0d71997464eef1651db7ba2d15c7b；实际 merge-base 相同。没有创建或切换 worktree。

读取了整个 base→HEAD 的28个变更文件（3073新增、2删除），覆盖94e981c、9e69094、4616d28、2e96869四个提交；包含市场契约、Adapter、基础设施、CLI、0005迁移、全部三份市场测试、六个S01文件、开发/交付文档、R01原brief/完整报告及全部t05回执，未仅检查R02修复差异。S01原4e377ab与整合94e981c的六个交付文件内容差异为空。

规范实际读取包括AGENTS、README、invariants、implementation README/final-spec入口、IP-6D §4.6–4.8及适用§5、IP-6E T05、依赖图T05、ADR005/006/007、Git/自主执行Workflow和prebuild01/02有关Owner/Contract/时间/输入封闭的条款。按需核对SourceUsage、ExactRef、LocalCAS、T02发布/恢复/lease与T02–T04交付限制，没有重做旧票全面验收。直接依赖仅T02；无关联Issue，不新增Issue或把T04变成硬依赖。

本窗口自行完成Standards+Spec，未委派、安装、运行测试、编码、写文件或生成证据；未Git/GitHub写入、push、merge、清理、归档或访问旧E:目录dirty材料。内部报告发送属于本轮已授权协调。

**双轴判断**

| 审核轴 | 结论 | 依据与限制 |
|---|---|---|
| Standards／项目规范 | PASS_WITH_LIMITS | 允许路径、D&E唯一写入Owner、契约与基础设施分层、追加历史、精确Ref、正式Workflow、失败阻断和日志边界符合本次范围。F1/F2的原时间违规已关闭。原始证据存在已声明纯空白例外；真实业务和生产保证未验收。 |
| Spec／本次直接任务 | PASS_WITH_LIMITS | 批准继续的供应方无关Port与合成四对象→精确Snapshot最小链已具备对应实现和既有运行证据；F1/F2/F3关闭。首个实际Adapter、真实输入与许可仍暂停，整体T05未完整完成，不能升级为原IP-6E全部业务交付PASS。 |

**R01逐项闭合**

1. **F1/P2=CLOSED。** 当前src/trading_system/de/market/infrastructure.py:266–294在身份锁内对所有历史版本读取已知available_at，取max为下界；unknown不清空下界，新的known必须严格更晚，source_version也不能复用整条链中的任一版本。_eligible:380–393仍拒绝unknown进入MARKET_AVAILABLE。tests/test_market_integration.py:793验证known→unknown→earlier-known在正式publish抛WorkflowConflict、仅保留两版且旧Snapshot不变；:911验证只改provenance、数据和有效日期不变的资格晋升被拒绝。原始红灯明确DID NOT RAISE，修复后的目标/完整回执通过。

   对当前范围，这个“条件不足即拒绝”的最小方案可接受：它没有伪造available时间、没有把补证明冒充改价，也未额外引入资格晋升机制。在本次声明的同一identity修订链内，未发现原known/null时间重置或source_version复用的残留绕过。它不提供真实来源时间证据的自动真实性认证；未来需要availability-only晋升时须另行明确契约，不能把当前拒绝行为描述成已支持该能力。

2. **F2/P2=CLOSED。** market_contracts.py:145–165的可选日期时区和依据字段成对验证；infrastructure.py:77–91在DATE路径要求二者及有效CAS，按显式来源时区分别比较now、first_observed、available的日期范围，保留DATE精度，不制造午夜。tests/test_market_integration.py:853/:883/:937分别覆盖未来DATE+unknown availability、同一时刻UTC/+08表示一致以及未知日期时区阻断。所有新依据明确SYNTHETIC；Asia/Shanghai不是已验证供应方默认语义。

   :110、:296–309、:374使用实际CAS JSON/持久成员内容；:950验证旧形状缺新增可选字段仍可发布/冻结且保存原内容。最后CAS读取在system_available_at取时前完成。旧原件未被补默认字段或改写。红灯是在旧字段形状上执行；修复后F2测试新增显式时区证据，不能声称旧代码红灯已经使用该新字段。回执和交付说明对此区分准确。

3. **F3/P3=CLOSED。** tests/test_market_integration.py:549起在锁等待前执行h.chain()；:625起只替换目标Bar，使用等待期间cutoff拒绝，再以相同精确成员和足够晚cutoff成功作为正对照。其他成员不再构成cutoff干扰。直接时间戳断言、真实锁等待日志和lease过期零发布证据保持有效；最终4项回执再次覆盖两类等待、过期回滚和旧形状兼容。

**逐项验收**

下表PASS均限定合成工程，证据为已存在回执和代码审读，本独审没有重新运行。

| 验收项 | 结论 | 具体证据 |
|---|---|---|
| PG TEST空库、0004增量、重复迁移和旧身份保留 | PASS | test_market_integration.py:99/:294；t05-r2-checks.txt:1–9。0004上实际发布T02/T03/T04对象，升级和重复升级后比较身份/内容相等；0001–0004未改。 |
| 四对象经正式Workflow形成精确Snapshot | PASS | integration:268/:322；infrastructure:320–378；快照包含实际输入、四个精确Ref、CAS key、原记录、来源、cutoff、单位、时区和system_available。CLI回执有实际Run与Snapshot Ref。 |
| Decimal、货币、价格/量/额单位、交易时区 | PASS | market_contracts.py:73–131及test_market_reference.py值校验；行情拒绝float/非法单位/无时区及日期不匹配；未报告amount保留null。 |
| 日历、非交易日、停牌、缺数据 | PASS | 显式逐日覆盖，覆盖外拒绝，不按系统日期/周几推导；integration:428；休市不能带正常行情或停牌，停牌有原因，未知不补零。 |
| 未复权交易价与分析派生隔离 | PASS | integration:463；infrastructure:348–362；交易用途拒绝ADJUSTED_DERIVED，分析绑定精确原价Ref和method_version，并检查原价适用性/PIT。 |
| 重复、修订追加、旧Snapshot不变 | PASS | integration:322/:637/:793；相同CAS返回原Ref、expected_previous精确比较、整链时间下界和来源版本不复用、DB历史trigger。 |
| unknown/future availability、cutoff、DATE | PASS | integration:388/:793/:853/:883/:937；MARKET_AVAILABLE与SYSTEM_AVAILABLE分开；F1/F2闭合。此PASS不是现实Strict PIT。 |
| 来源用途、原件/依据损坏阻断 | PASS | 复用SourceUsage四用途，另记LOCAL_MARKET_NORMALIZE和CAS依据；integration:484分别破坏raw/usage/availability依据后恢复阻断且无新发布。 |
| 事务失败、响应丢失恢复、lease | PASS | integration:503；Outbox前失败使版本/快照/结果/发布回滚；已发布未complete通过T02对账；旧Claim拒绝。T02 infrastructure.py:531–546在事务内发布并最终重核lease。 |
| 锁等待后系统时间与cutoff反例 | PASS | infrastructure:151–159/:214–220/:296–309；integration:549；最终回执两例system_available均晚于锁释放，跨lease等待无发布，F3正反对照有效。没有新增候选TTL。 |
| 安全诊断 | PASS_WITH_LIMITS | market_cli.py:109起只输出异常类别/控制身份，integration:720坏输入sentinel不进入stdout/stderr；无新输入泄漏路径。日志器自身故障未注入，不声称生产保证。 |
| S01整合与生产契约映射 | PASS | 六文件与原提交相等；18项自足fixture测试，integration:648正式映射六案例，3发布/3PIT阻断、amount=null保持；候选fixture形状未被当成正式Contract。 |

**原始证据可信范围**

- t05-engineering-tests.txt：74 passed / 37.79s，属于R01候选的旧证据，不能用来单独关闭发现。
- t05-r1-red-time-boundaries.txt：3 failed / 14.52s，exit1；主线T3 activity position109为实际failed命令。
- t05-r2-targeted-tests.txt：8 passed / 11.71s，exit0；主线position116实际completed。
- t05-r2-checks.txt：80 passed / 51.36s，exit0；主线position124实际completed；完整命令覆盖market values/S01/PG integration/architecture。
- 最后仅将旧形状CAS读取前移到取时之前，t05-r2-final-time-checks.txt：4 passed / 10.54s，exit0；主线position136实际completed。其余未变部分复用80项证据，没有声称最终顺序调整后又完整重跑80项。
- t05-r2-static.txt：Ruff check/format/mypy各exit0，主线position134相符。审核只复核，未重跑工具。
- 本窗口只读git diff --check重现三处：red回执:109/:123尾空格，R01报告:121末尾空行。代码/迁移/测试/开发说明/交付说明的限定diff --check通过。三处是保留原始失败/报告字节的已披露例外，不作为代码错误，不宣称整体无例外通过。

**必要性、供应方、费用与完成声明**

最小新增能力是：002594.SZ合成Instrument/Rule/Calendar/DailyBar经既有正式Workflow持久发布，并冻结可追溯的精确市场Snapshot。现有PostgreSQL、CAS、SourceUsage、ExactRef、T02事务/恢复/lease被复用；仅五张本票表、窄市场模块和必要CLI/health/表数适配。未发现新增调度器、策略、研究/交易引擎、供应方SDK、网络调用或收费服务。TTL（业务有效期）与lease（执行租约）没有混用，本票无候选TTL，未照搬T04机制；未发现需要新增框架的复杂度问题。

Tushare只属于交付中的条件推荐，本独审未重新做供应方研究，不将其当作用户选择、当前免费资格或逐用途许可。首个实际Adapter、真实Instrument/Rule/Calendar/行情、真实许可、真实Strict PIT与实际业务价值继续UNKNOWN；整体T05仍未完整完成。T04真实PDF、真人Verification、Gate A等UNKNOWN不升级。缺这些真实输入本身不构成本次合成工程FAIL。

开发包仍按两个自然交付计算：Sol1/2、DeepSeek1/2，各50%；本审核单列不入分母。S01平台模型记录与原提交可定位，文件内容已独立比对；此比例不是Token、时间、费用或实际贡献率。真实后端、用量、费用及可靠总耗时UNKNOWN。

**主要限制、远端状态与建议**

最多三项主要限制：
1. 实际供应方、逐用途许可和真实规则/日历/行情未选择或证明，真实Strict PIT与业务价值UNKNOWN。
2. 目前仅单标的TEST/SYNTHETIC；availability-only/provenance-only资格晋升明确不支持。
3. Outbox只有持久发布，没有下游消费及交易/账务能力，生产恢复和运行保证未验收。

只读gh核验PR23为OPEN，base/head与固定范围一致，mergeStateStatus=CLEAN。两项quality检查均SUCCESS，runs为40440899085、40440894954；reviews=[]，没有GitHub正式review。本报告是聊天独立审核，不写入GitHub Review，也不把CI当业务验收。

建议：当前2e968692173cd8853b897b61a4a0de464217800a可建议仅合并合成工程；由用户另行决定Merge。没有范围内必须修复的新发现，无需为已披露原始证据空白再开循环审查。本窗口报告后停止，不启动其他票、不清理、不归档。

PR https://github.com/Gudundun/TradingSystem/pull/23, head 2e968692173cd8853b897b61a4a0de464217800a, checks and reviews checks SUCCESS (2/2), GitHub reviews NONE, R02 Standards PASS_WITH_LIMITS / Spec PASS_WITH_LIMITS
