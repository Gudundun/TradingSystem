# T17 Crash-safe Action Loop：限定交付与未闭合验收

本票为 PARTIAL/BLOCKED；不是整票 PASS、Premerge 或 Merge。范围与开工契约见 [T17-crash-safe.md](T17-crash-safe.md)。直接用户任务，无关联 Issue。以下原交付保留历史；2026-10-31 限定修复接续见末节。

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

原开 PR 前快照：完整 base `0f47bc67b60e7bff466b3e5c69a58ea8d6104a5e` → 固定候选 Standards/Spec 独审、exact-SHA 完整 CI、PR 当时待执行；当时无 PR、未 push、未 Premerge、未 Merge。该历史句不代表当前远端状态。独审不能将 A/C 改记通过；其余范围可分别判断质量。

T18 仅研究依赖：本票局部进程/事务恢复不证明 DB+CAS backup、clean-environment restore、Release Manifest、生产隔离及 Migration Maintenance Gate；上述仍须 T18 对应直接授权与实际验证，不在本票启动。

模型反馈：DeepSeek High 完成局部驱动与快照包及自修；真实跨模块集成由 Sol 完成，修正遗漏的 TEST 时钟并补关键表快照。主执行测试断言两类语义误判均保留红绿。路由设置经平台核实，实际后端/Token/费用 UNKNOWN；提交自动 Co-Authored 标记不当作后端证明。独审与开发分离，尚未完成。

## 2026-10-31：原失败与限定修复接续

用户直接授权仅修复共享 TEST Evidence 建链失败及 F3/P2 到期验证，允许必要定向真实进程复验、新 SHA 完整 Linux CI、独立 Standards/Spec 复核、commit/push 原 [Draft PR #40](https://github.com/Gudundun/TradingSystem/pull/40)。不 Ready、不 Merge、不启动 T18、不新建 Ticket/改依赖/清理资源。A/C 只读研究，不编码、不默认采用。

原候选 `6987980b53965d75e31ef56765940e6ffa6c32eb` 的证据不变：本地组合 87 PASS/3 SKIP；[push CI 41070207706](https://github.com/Gudundun/TradingSystem/actions/runs/41070207706) 和 [PR CI 41070218455](https://github.com/Gudundun/TradingSystem/actions/runs/41070218455) 均 COMPLETED/FAILURE、7 failed/1483 passed。七个新增场景在 Evidence 建链阶段遇到 `Document/source content conflict`，未到故障点。R01 Standards FAIL（F3 验证缺陷）、Spec FAIL（A/C 两项缺失，scope creep 0，验证错误 1）保留；修复不能追改旧 SHA 结论。

本轮独立复现采用同一最小顺序：在新 TEST 隔离子目录先经正式 Evidence Owner 发布 T03 信封 PDF，再构造原 Owner Chain。两者文档身份均为 `FIXTURE:002594.SZ:2026Q1:2026-019`，前者 SHA-256 `1038ca8c933f9a034efc60007cd4db864cb51804c4e3baf545042b6722bb2edc`，后者 `e8207c90ed004546ea1303e5a0254d01bdc4c9c30c8fcc2f9e696657880aebc2`；确实在故障点前触发原 WorkflowConflict。完整红日志和对照在 runtime `t17-evidence-repro-red.log`、`t17-evidence-repro-result.json`。这证明同身份不同内容的冲突机制；未取得 CI 实际旧/新字节，不把本地复现字节当作 CI 实物，也不宣称排除了所有 CI 环境差异。

最小修复仅涉及测试：T17 module 使用显式 RUNNER_TEMP 内独占 UUID 子目录的 TEST-only cluster，由既有 provisioner `--test-only` 创建、原迁移入口升级；每个父/子进程继承相同环境、数据库和 CAS。仅停止本 fixture 新建的进程，保留数据/回执，不清空共享库、不覆盖旧材料。CAS、哈希、完整性和固定文档身份语义均未改变，无生产 Owner/金融/权限/迁移改动。本地唯一 runtime 根仍为 `D:\TradingSystem_Development\T17-runtime-20261030`；旧主 cluster 本轮首查未运行，未接管其他历史实例。

F3 保持冻结审批窗口 09:30 至 exclusive 09:35 和原价格最大年龄 300 秒。在故障后精确 09:35:00 恢复，授权已到期而 opening age 恰为允许的 300 秒。两个独立恢复进程使用同一显式 TEST 时刻；原 BUDGET backoff=0，原 Runtime 允许 retry_at<=now，首次保存 RETRYABLE_FAILURE，第二次恢复才发布。PRECOMMIT 到期拒绝必须精确包含且仅包含 `AUTHORIZATION_CURRENT_CHECK_REJECTED` 与 `AUTHORIZATION_OUTSIDE_EXCLUSIVE_WINDOW`；撤销分支仅为前一个原因。继续核无 Fill/授权消费、冻结 Request 不变、经济表不重复；COMMITTED 合法历史仍只补 completion。不改变审批、价格或生产时钟语义。

本轮首修复复验原红 `t17-repair-r1.log` 为 4 failed/79 passed/3 skipped：主执行曾尝试用 TEST 参数将 cutoff 改为 09:34，现有冻结 Literal 契约正确拒绝。该方案已撤回，未修改或放宽契约，原 Chain helper 最终无差异；失败与主执行责任保留。此前通过的三项真实 B/D/State 场景已越过原 Evidence 冲突，仍不替代修正后完整定向结果。

本轮新增价值是使七个故障场景摆脱共享 RAW 身份污染，并使到期证据能区别于价格过旧拒绝；不新增投资或账务业务能力。实际定向终态、候选 SHA、CI 与独审回执在原 PR/runtime 追加，未完成项保持 UNKNOWN，不将上一 SHA 绿色结果套用新 SHA。

最终修复工作树组合 `pytest tests/test_t17_crash_integration.py tests/test_t17_process_support.py --basetemp <runtime>/pytest-t17-repair-r2 -q`：83 PASS/3 SKIP、215.38 秒、退出 0；包括七个真实 Owner 独立进程场景全部 PASS，三个 SKIP 为 Windows symlink 权限。该组合比旧 87/3 记录选择的文件范围不同，不用计数差推导退化或新增覆盖。日志 `t17-repair-r2.log` 与每次独立进程 packet/receipt 均保留。Ruff check/format、mypy、architecture 与 pre-commit 已通过；完整 Linux CI 和独立复核仍待新候选终态，不能仅凭本地绿色宣称最终关闭或可合并。

A/C 只读研究建议见 [最小方案研究](T17-ac-options.md)。研究不改变 A/C 未完成、T17 PARTIAL/BLOCKED 或 T18←T17 正式依赖。Sol 主导 Evidence 集成与权限到期修复；未为比例重派已合格驱动包。实际 Token/费用 UNKNOWN。
