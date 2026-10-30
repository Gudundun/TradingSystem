# T17 Crash-safe Action Loop：限定交付与未闭合验收

本票仍执行中；不是整票 PASS、Premerge 或 Merge。范围与开工契约见 [T17-crash-safe.md](T17-crash-safe.md)。直接用户任务，无关联 Issue。

## 已实现的新增能力

沿用 PostgreSQL、既有 Runtime、原 Approval/Execution/Portfolio Owner，增加仅 TEST 使用的独立进程驱动和持久快照。生产 Owner、交易政策、授权语义、Ledger 架构和核心恢复实现没有修改；没有迁移。`scripts/provision_postgres.py --test-only` 在新 runtime 中仅创建 TEST 库/用户，默认 DEV/TEST 调用行为及拒绝既存目录/源码内目录守卫保留。

测试入口：`tests/test_t17_crash_integration.py`。进程入口：`python -m tests.t17_crash_worker --packet <absolute-json>`。packet 与回执限定显式 RUNNER_TEMP，数据库和 CAS 使用现有配置/秘密入口。PRECOMMIT 在真实 Owner outbox INSERT 执行后、事务提交前 `os._exit(17)`；COMMITTED 在正式 publish 返回后、complete 前退出。父进程亲核退出码，重启由全新 Python 进程重建正式 Owner 组合、对账持久 publication。

快照对账覆盖 workflow、Authorization、Fill/消费唯一性、Portfolio accounting runs/events/receipts、Ledger、State/head/publication/outbox 的静态表白名单；Request/operation/completion/specification 单独哈希检查，保证恢复不换输入与精确 refs。事务内快照与新连接已提交读取明确区分。无通用消息平台或外部交易。

## 已有证据与 T17 新增证据

|切面|有效复用|本票新增/当前状态|
|---|---|---|
|B Execution 未知结果|T02 publication reconciliation、T14 Fill 幂等与截止、nonzero 原链|HUMAN/AUTO 各两轮真实 Owner BUY；首轮 Fill PRECOMMIT、次轮 Fill COMMITTED；未提交无 Fill，已提交不重 Fill，保持 Request 与 completion；真实硬退出|
|D 账务事务|T16 原子账务、CAS、防重、Ledger rebuild|首轮 accounting COMMITTED、次轮 PRECOMMIT；未提交关键表全回滚、已提交只补完成；V2 原 Ledger 重建一致，V0 历史可读；真实硬退出|
|E 到期/撤销|原权限与历史查询接口|到期/撤销 × 未提交/已提交四个新进程场景；前者正式发布拒绝结果且无 Fill/消费，后者合法历史只补 completion|
|E State 变化|nonzero 原 Owner State 晋升/旧权限拒绝|Fill 已提交未 completion，原 Accounting Owner 晋升 V1 后，新进程仍可对账旧 Fill；旧权限 authorize 拒绝，新请求只能发布无 Fill 拒绝结果|
|A 实际 Approval wait|原 T13 明确 disposition 与非批准处置、expiry/revoke|**未覆盖**：HUMAN 必须明确 disposition，未实现持久人工等待及恢复入口；不以 PENDING、DEFER、未提交冒充|
|C 正式 delivery/ack|原 T02 通用测试消费者及正式 Owner 发布完整性|**未覆盖**：正式 Fill/accounting outbox 没有实际 delivery/ack 消费者；不将发布回执/通用 test_operation 算作业务投递|

A/C 缺口已上报总调度并经其只读核对确认。当前没有新增两项生命周期实现授权，也没有缩减整票验收的决定。两项阻断整票无条件验收及 Premerge 声明。普通 B/D/E 实施继续，不自行建等待/消费者求 PASS。

## 本地原始红绿与测试边界

指定 runtime `D:\TradingSystem_Development\T17-runtime-20261030` 创建前核不存在；实际 provision 参数为 `--root` 此路径、`--port 62958`、`--test-only`，bin 为 `C:\Users\tanghulu\.local\share\tradingsystem-t01\binaries\pgsql\bin`。仅本轮新 TEST 实例；DEV 库/role 缺席已实核。health PASS，revision `0021_nonzero_planning`。RUNNER_TEMP 固定此根，本轮全部 DB/CAS/packet/receipt/定向测试临时文件置其下；历史实例不操作。凭据不入 Git。

原子包输入 `019d993164175397f6ed887fbd54aa7bdaf7afdd`，隔离提交 `97478def11cb3b2bfb9348b2160fdcfc1f767ae2`，整合提交 `79ffcff`。子包仅本地契约单测 76 PASS/3 Windows symlink SKIP；不是数据库故障证据。主执行随后同结果复核。合成 Fake 上游与既有 TEST 时间属于测试输入，Recovery 不声明 Replay。

本地工作树阶段，新增真实集成分组：两轮链 2 PASS（120.43s）；到期/撤销四场景 4 PASS（65.24s）；State 变化 1 PASS（21.57s）。最终固定候选的组合运行及 CI 另记，以上不是 exact-HEAD CI。

必须保留的原红：

- 首个真实 PRECOMMIT worker 未到退出点：重建时遗漏 Market/Plan TEST 时钟，拒绝未来合成日历；主执行只在测试组合中补齐原 Chain 显式时钟。
- 下一红：断言误设一次 RESUME 立即成功；原 Runtime 首轮先保存 `CONFIRMED_NO_LOCAL_PUBLICATION`/RETRYABLE，下一次有界启动才 READY。测试明确分别验证，不改核心恢复。
- E 初红：误将 Workflow SUCCEEDED 等同成交；实际成功发布拒绝，测试改为核验 `execution_success=false / authorization_consumed=false / fill_count=0`。
- State 初红：误设 admission 必须拒绝；现有 Execution 可受理后发布正式拒绝。已改为直接核旧 authorize 拒绝及新请求结果无 Fill。
- 初次 Git commit 缺作者身份失败，核现有作者及登录身份后仅配置本 clone；初次定向 mypy 未指定源码路径导致 installed-package 提示，正式 `uv run --locked mypy` 修正唯一新类型问题后 PASS。没有重写原红证据。

本地原始进程包与回执在 runtime `t17-process-evidence/`；每次 UUID 新文件，不覆盖旧失败。E/State 红绿日志在 runtime `t17-e-r0.log`、`t17-e-r1.log`、`t17-state-r0.log`、`t17-state-r1.log`。可发布证据摘要在本目录 evidence 后续固定，秘密日志不上传。

## 独审、远端与停止条件

完整 base `0f47bc67b60e7bff466b3e5c69a58ea8d6104a5e` → 固定候选 Standards/Spec 独审、exact-SHA 完整 CI、PR：待执行。当前无 PR、未 push、未 Premerge、未 Merge。独审不能将 A/C 改记通过；其余范围可分别判断质量。

T18 仅研究依赖：本票局部进程/事务恢复不证明 DB+CAS backup、clean-environment restore、Release Manifest、生产隔离及 Migration Maintenance Gate；上述仍须 T18 对应直接授权与实际验证，不在本票启动。

模型反馈：DeepSeek High 完成局部驱动与快照包及自修；真实跨模块集成由 Sol 完成，修正遗漏的 TEST 时钟并补关键表快照。主执行测试断言两类语义误判均保留红绿。路由设置经平台核实，实际后端/Token/费用 UNKNOWN；提交自动 Co-Authored 标记不当作后端证明。独审与开发分离，尚未完成。
