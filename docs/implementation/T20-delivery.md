# T20｜监测触发到正式 NO_ACTION 的本地候选

日期：2026-11-25（Australia/Perth）。状态：实现候选，等待固定 SHA 的独立 Standards／Spec 审查和真实 PostgreSQL CI。未声称工程验收通过、Premerge、Ready 或真实投资可用。

## 授权、基线与实际读取

本轮由总调度转达直接用户授权：仅实现批准的 T20 最小 SYNTHETIC／TEST 路径、代码／测试／本地提交；不 Push／PR／Merge，不启动其他票，不创建 PostgreSQL 集群或修改账户／ACL，不运行真实或付费来源。执行方是本包唯一 T20 产品写入者，未委派子任务。无关联 Issue，Issue 状态与原生依赖查询不适用。

实际工作目录为 `D:/TradingSystem_Development/formal-engineering-t18-t24-20261125`，分支为 `codex/formal-engineering-t18-t24-20261125`；起始 HEAD `4f1ea722b2e7d786f621df7c9ef0b72122719dce`。只读核实 `origin/main` 与其 merge-base 均为 `aee7c272ca5a1419cebaca109e20e5d06724bb41`；本轮未更新远端。平台默认 cwd 的 E: 旧目录未被用作本任务写入位置，全部 shell 命令显式指定上述 D: workdir。协调者未跟踪文件 `formal-engineering-handoff-20261125.md` 未修改、暂存或提交。最终候选 HEAD 由本地 Git 交付回执给出，不能把起始契约 SHA 当成实现审查 SHA。

实际读取当前分支 AGENTS、README、invariants、实施入口／开工门／批准依赖图、Git 开发流程、ADR-005／006、[T20 候选契约](T20-monitoring-reevaluation.md)、IP-6D §4.23／4.30、IP-6E T20、A06 Monitoring 冻结接口，以及 T02、T15、Market、Portfolio、Decision 的实际代码、迁移和现有集成夹具。总调度提供的 R2 Standards=PASS、Spec=PASS 仅适用于契约 SHA，不冒充本实现独审。

## 新增能力与入口

之前只有 T15 执行拒绝事实驱动的重评；现在新增独立 `main.monitoring-reevaluation@1` 原因，保留 T15 原 DTO、执行拒绝与 PROPOSAL／NO_ACTION 路由。

1. Portfolio 操作员通过版本化 `portfolio.monitoring-producers@1` 显式注册 TEST／SHADOW 组合规则。`MonitoringSpec<MarketBehavior>` 绑定 Producer、规则 ID／版本／规范化摘要、精确组合、合成 BYD、CNY 未复权阈值、合成会话收盘边界、证据年龄与生效期。Observation 只能引用注册规则，不能临时提交阈值。同版本不同内容冲突拒绝。
2. Monitoring 经 Market 正式 `read_snapshot` 与 Portfolio 正式 `read`／current fence 读取权威事实。相邻、闭市、同标的／同规则／同日历版本且满足 SYSTEM_AVAILABLE/PIT 的两次收盘才参与 FALSE→TRUE；等于阈值为 FALSE。缺失、停牌、过期、缺 State 或不相邻为 UNKNOWN，不触发。错身份、混用价格口径／PIT、后补发布与矛盾时间拒绝。规则生效前会话保持 UNKNOWN。
3. PostgreSQL 原子保存 Observation／Condition 和唯一 MonitoringTrigger。语义键排除调用时刻、重取时间及技术 budget；同转换同证据返回原 Trigger，不同冻结证据冲突。Main 使用固定 intake 身份、T02 claim／completion／Outbox／恢复，发布独立正式请求。
4. 专用 `main.monitored-decision@1` 适配器在 T02 intake lock 后，同一事务内核对已发布 Main 完整原因与新 Decision 输入，获取 Portfolio 的既有 `hashtextextended(run,23)` 锁和现行 head，按数据库实际时钟检查 Trigger，再执行普通 Decision Owner freeze 并创建 run。失败整笔回滚。run 与输入已提交后，恢复只沿原资格继续普通 Decision 自身的 Policy／expiry／证据守卫。裸 Decision 的保留身份与保留 intake 被拒绝。

公共命令均要求 `--producer-registry <JSON>`；数据库连接与秘密仍沿既有 TEST 配置，不输出驱动错误或凭证。

```powershell
system monitoring-run --producer-registry <producer.json> --command-file <observation-and-decision.json> --max-attempts 3 --elapsed-seconds 600 --lease-seconds 30 --backoff-seconds 0 --limit 2
system monitoring-observe --producer-registry <producer.json> --command-file <observation.json>
system monitoring-submit --producer-registry <producer.json> --command-file <exact-main-command.json> --max-attempts 3 --elapsed-seconds 600 --lease-seconds 30 --backoff-seconds 0 --limit 2
system monitoring-resume --producer-registry <producer.json> --run-id <Main-run> --max-attempts 3 --elapsed-seconds 600 --lease-seconds 30 --backoff-seconds 0 --limit 2
system monitoring-status --producer-registry <producer.json> --run-id <Main-run>
```

`monitoring-run` 文件恰含 `observation` 与 `decision`：前者是 `ObservationCommand`，后者是既有完整 `DecisionCommand` 去掉 `decision_id`。Main 仅按正式 Trigger 生成技术因果身份，业务声明、Thesis、Policy、期限和 NO_ACTION 必须由输入明确提供。FALSE/UNKNOWN 返回 `NO_TRIGGER`；不能由价格推断投资声明。Trigger 已提交而 Main 未受理时，`monitoring-submit` 接受 `{contract_version: main.monitoring-reevaluation@1, trigger_ref: 精确引用, decision: 完整新输入}`，Decision ID 必须为 `monitoring-decision:<Trigger object_id>`。完成输出 `business_completed=true`／`NO_ACTION`；当前入口拒绝 PROPOSAL，不产生 Plan、Approval、Authorization、Execution 或账本经济事实。

具体可运行合成输入与真实 Owner 组装见 [集成 Harness](../../tests/test_monitoring_integration.py)；字段定义见 [Monitoring contracts](../../src/trading_system/monitoring/contracts.py)。示例中的阈值、会话和年龄只是 TEST 声明，不是交易所规则或投资建议。

## 迁移与兼容

`0024_monitoring_reevaluation` 接在 `0023_fill_delivery` 后，仅新增六张 append-only 表：Monitoring rules／observations／triggers，以及 Main inputs／requests／outbox。既有表、历史行与 T15 schema 不修改；整体 bootstrap 当前版本变为 0024，业务表数由 114 变为 120。原迁移到 head 的验证只增加明确的 T20 表集合和计数，保留原 schema／row hash／Owner 历史断言。

总调度指定的兼容补丁来源为 `1a73acb7e87b1c95bbdc7ebe958bbdcb8b61b9de`：仅把 `recovery.provision_owner` 的 Alembic 目标从动态 head 固定到入口原已支持的 `SCHEMA_REVISION=0023_fill_delivery`。按总调度指令在 T20 scoped commit 后原样 cherry-pick，是否实际纳入以最终 Git 回执为准；独审必须覆盖整个最终候选。该补丁不使 T18-A 支持 0024 RecoverySet／restore，不修改旧历史证据；T20 数据库的备份恢复资格仍未获得。未自行修改 T18-A 其他逻辑或 T22 产品文件。

## 验证、保留失败与限制

本地使用已经安装的 `.venv/Scripts/python.exe`，未安装依赖或创建环境。

| 项目 | 实际证据与结论 |
|---|---|
| Ruff check／format | 全库执行并修复本任务产生的格式问题；最终结果见 [本地检查回执](evidence/t20-local-checks-20261125.txt)。 |
| mypy | 全库 strict type check 通过，271 source files。 |
| 相关纯测试 | `test_monitoring`、architecture、T15 contracts／values、Decision、workflow policy 合计 156 passed。Monitoring 本身 19 项；架构守卫 33 项。 |
| PostgreSQL 用例准备 | 11 项真实 PostgreSQL 集成／迁移用例收集成功，实际运行 NOTRUN。包含自动入口、并发 Trigger／Main 去重、提交前后 State／expiry、响应丢失、精确因果错绑、Owner freeze 后 run 创建前原子回滚、真实 Portfolio 锁等待、时区重读、append-only 与 0023→0024 旧行保留。 |
| 本地数据库 | 没有注入 TEST 配置／秘密或获准的 RUNNER_TEMP 证据；现有 fixture 会 provision 新集群，本轮禁止，因此没有启动它们或迁移本地数据库。收集成功不表示动态通过。 |
| 一次广义非集成回归 | `pytest -m "not integration" -q`：1252 passed、5 skipped、2 failed、424 deselected。失败为 `test_t17a_wait_support::test_authorized_runtime_root_exists_real_and_empty` 的 `RUNNER_TEMP is required`，以及 `test_t18a_contracts::test_provision_owner_requires_new_owner_and_pg18` 的 Windows 固定授权路径 `RECOVERY_PATH_REJECTED`。保留此红证据；未改旧测试或边界让它们变绿。总调度另报后一失败已在基线单项复现，这不是执行方本轮 fresh 基线复验。 |
| 初始修复记录 | 新阈值 before-validator 与严格 Decimal 字符串兼容问题曾使 18 项新纯测试失败；已修复为精确 Decimal 转换，19 项监测测试复验通过。初始邻接模块存储依赖触发架构守卫，已改为公开 typed read／freeze 端口，33 项守卫复验通过。 |
| 独立验收／CI | 本实现固定候选尚未独审；没有 Push／PR，exact-head CI、Premerge、Ready、Merge 均未建立。T15 PostgreSQL 回归、T18-A 联合备份恢复需标准 CI 实跑。 |

实际耗时、Token 和费用没有完整可靠计量，均为 UNKNOWN；未调用付费 provider 或使用真实输入。最多三个主要限制：真实 PostgreSQL 动态证明仍缺；固定候选两轴独审和 exact-head CI 仍缺；T18-A 恢复仍只支持 0023，不能将其历史通过外推为 T20 0024 恢复通过。下一个可见成果应是最终 SHA 的独立审查及标准 CI 回执，本写入任务到此收尾，不自动启动下游票或远端操作。

## R1 实现审核与最小修订

固定 `2066ef6807c56a03ad7d89e52d4e81437885b7d9` 的独立 Standards／Spec 均 FAIL，指向同一 P2。Market Owner 将 PostgreSQL 的原件可得时刻直接按会话时区序列化，历史快照在换时区后因此误判为完整性错误。修订只在正式重读时核对同一时刻并保留原发布时的字符串，继续核对完整内容、摘要、object ID 与发布记录。冻结、落库与原有历史无需重写。既有失败保持历史记录。

本地全库 Ruff／格式／mypy 通过，定向 170 项测试通过。15 项 Market/T20 PostgreSQL 读取、并发恢复与迁移用例收集完成，包括 UTC→Asia/Shanghai 与反向两项新增 Market 读取回归；真实 PG 未运行。新候选以 Git 实际 HEAD 为准，继续独审与精确 CI。

## R2 实现审核与整链时区修订

固定 `4f029b6981c45b2da5a9e5e5270c844c139931cc` 的 R2 Standards／Spec 均 FAIL。原 Market P2 静态关闭；整条重读链仍可能因 Decision/Thesis 等上游发布记录的 offset 字面差异失败。此次继续由每个 Owner 从原事实重建，按具体时间字段验证同一 UTC 瞬间并保留历史表示；其余字段、身份、CAS/JSON 摘要、发布和既有权限判定继续严格比较。对 T20 可选的正式 Valuation Branch 路径同样覆盖其执行与终态的已发布时间。没有重写历史或改数据库时区。两轮原 FAIL 保留。

全库 Ruff／格式／mypy 通过，298 项定向纯测试通过。17 项相关 PostgreSQL 用例已收集，包含显式 UTC→Asia/Shanghai（无估值）与 Asia/Shanghai→UTC（有估值）两条完整 status/续接验证；不同真实时刻、缺失时区和非法时间另有实际纯负例。PG 用例未执行；最终实现审查与 CI 仍待当前 Git HEAD。

## Draft PR #45 首次 PostgreSQL CI

固定 `8a8f5f1` 的 R3 实现静态独审 Standards PASS／Spec PASS_WITH_LIMITS，两个历史 P2 静态关闭。GitHub PR CI [45567258828](https://github.com/Gudundun/TradingSystem/actions/runs/45567258828) 为 FAIL，484 passed／1 error，停在 tests/test_governance.py 的旧迁移保全夹具。该夹具比较旧表全集，未排除刚新增的三张 workflow.monitoring 表；同形 Model Gateway 夹具亦补上相同精确集合。两套仍逐表逐列及逐原表行摘要比较，六张新表另由 T20 的目标迁移测试完整检查。产品代码不变，旧失败日志保留；新固定版本需完整 CI。
