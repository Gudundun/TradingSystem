# T14 合法 Shadow Execution Fact

## 开工与当前边界（2026-10-29）

直接用户授权开发、TEST、Commit/Push/PR、独立 Standards/Spec 审查和 Premerge，终点等待 Merge；无关联 Issue。不授权 Merge、T15/T16、真实账户资金、收费服务、清理或归档。

实际 cwd/root `D:\TradingSystem_Development\T14-20261029-153300`，branch `codex/t14-shadow-execution-fact`，首次 clean，base/HEAD/live main=`d1dd0fecb0bbc0b8e2a93008030b5977a54309b9`；独立 `.git`，无 alternates，仅本 clone。平台项目 `mcp:704be11b-fec9-4fb8-8a3d-d8fffdea3222` 的 root 相同、autoPull=false；主线程 branch/worktreePath=null，实际 Git 绑定另核。

已读现行 AGENTS、README、invariants、Git Workflow、ADR-006、coordination、模型能力策略、实施基线/开工门、IP-6D §4.20–4.22、IP-6E T14、冻结 Owner/PIT/事务/DAG 条款及 T05/T13 原交付和当前端口。必要性：T13 只检查授权，没有 Execution Owner 的模拟成交事实；复用 T02、Governance 与各 Owner 端口，新增最小 Execution 闭环，不引入新工作流框架，不更新 Portfolio。

T13 PR34 已核实 MERGED，merge=`d1dd0fecb0bbc0b8e2a93008030b5977a54309b9`，head=`fc76cfb20fc1234a5b90bd6cefee4c7012d9c0a9`。本轮读取合并 SHA CI40836125844 仍 IN_PROGRESS，不声称通过。

## 必须裁决的契约与参数

IP-6D 原文 §4.20 明确“合法执行资格形成后的下一个可用交易日开盘价”；§4.22 明确 Fill 前重验 Authorization validity。T13 已采用 `expires_at=min(issued_at+5分钟,Plan expiry)`，源码 `approval/application.py:envelope` 与交付一致。正常逐日交易日历中，同一授权到下一交易日开盘已过期。不得替换成当日下一开盘，不自延 TTL、回填签发时间或用历史恢复资格创建新成交。

已向总调度报告，等待用户裁决。建议（尚未采用）：保留原授权与下一交易日语义，先验证该场景必定零成交；正向 Fill 若须实现，需明确采用权限生命周期变更。费用税费、freshness、price movement tolerance 尚无本票采用数值；仅建议 TEST 显式版本化参数、无生产默认，不视为已采用。ZERO_V1 已明确。相依合法成交路径暂停，其余独立工程继续。

## 分工与接续

Sol 负责契约、安全/金融关键规则、跨模块/PIT/事务与集成。capabilities 已核实 magpie 的 `auto/deepseek-v4.1-flash[1m]` 提供 effort=high、thinking=true；配置不证明后端能力、用量或费用。当前没有新增成交、迁移、测试验收、独审或 CI 通过声明。旧目录、历史 clone/worktree/证据保持原样。

## B 包接收与 Sol 接口适配

[B 原报告](evidence/t14-b-report.md)与平台完整结果已读取。实际子会话：<t3-thread://v2/37ccf30f-321a-441e-b13c-5cb64d355e13/thread:delegated-task:command%3Amcp%3A37c28a7c-e698-4c62-9b53-4f24cec6d8f5%3Adelegate-task%3At14-b-calendar-20261029-01>；平台 worktree `C:\Users\tanghulu\.t3\worktrees\T14-20261029-153300\t3-1d9d79a9`，最终 branch `t3/opening-candidate-parser`、HEAD=`77aa91d4f37f621a99ae7deea1b4a8e8e4f519db`、clean。仅 `execution/opening.py` 与 `test_execution_opening.py` 两白名单文件，原提交整合为 `f439db14874635a48bbef376d225599a7a0a1a7f`；两文件 Git 对象完全相同，主执行独立复跑105passed。首次 cherry-pick 因本clone缺提交者身份停止；只配置本仓库使用既有提交者身份后 continue，没有更改全局配置或重写历史。

B 自修3次：fixture引用别名、导入排序、格式；没有环境失败。它发现公共门面不导出 `MarketRecord/ExactRef`，选择手写外层校验，并将缺口交主线处理；其交付不能直接视为完整契约满足。Sol 增加 `de.application` 两项正式模型重导出，删除重复手写校验，复用完整来源契约；tick检查改精确整数比，避免Decimal全局精度影响。此为Sol接口/集成修改，不能写成B整合后始终原字节不变或零返工。

[主线适配红灯](evidence/t14-public-contract-red.txt)：72passed/1failed，拒绝已生效但错误文案预期仍匹配旧手写校验。改为匹配正式契约错误，另补Provenance组合非法与Decimal低精度用例；[相关复验](evidence/t14-opening-integrated.txt)107passed。四个源码/测试文件目标 Ruff、format、strict mypy 通过；不代替新SHA完整CI。

## Owner 端口接入与限制

新增 `test_execution_opening_integration.py`，经既有T02正式受理/发布和D&E实际 `read_snapshot` 验证精确Snapshot/Bar引用进入候选解析。使用普通周五→周一日期、显式周末休市；没有构造缩短交易日以兼容五分钟授权。仅候选解析，不形成Fill、不声称已验证授权消费。

[首轮PG原失败](evidence/t14-opening-owner-integration.txt)：1failed/2passed；新测试把Bar日期移至周一，却沿用T05 helper周六的来源可得时间，Owner正确阻断“行情早于市场事件可得”，工作流PENDING而非成功。Sol将本测试周一行情的发布/可得/观察时间一并显式移至市场事件之后；未修改Owner检查。两项既有Snapshot读取用例已通过，不因本测试fixture修正无故重跑。

[定向PG复验](evidence/t14-opening-owner-green.txt)：1passed/9.46s，`-W error`；新建本票TEST集群、迁移至head并重入、验证已有T02/T03/T04结果保存与health，正式Owner快照进入解析并精确绑定成功。只停止测试进程，外部集群/凭据/失败证据保留；没有打印秘密。当前没有新增迁移，不更改bootstrap/health/table-count。

当前代码入口为 `trading_system.execution.opening.next_opening_day` 和 `opening_candidate`，模型 `execution.next-trading-day-open@1`。调用者须先通过 D&E Owner `read_snapshot` 取得完整回执；纯函数不认证caller传入字典，不代替Owner真实性校验。候选保留Bar自己的market_at，不将日线时间冒充正式开盘时刻；返回引用不构成Authorization、Fill或Ledger写入。

当前没有Execution持久化、Fill、费用税费、freshness/tolerance、权限消费幂等/恢复的验收。完整固定base→候选独审延至裁决与主链完成后；局部测试不能替代T14完整交付，Draft PR也不申请Merge。相依路径继续等待用户裁决。

[本阶段pre-commit](evidence/t14-partial-precommit.txt)四项全部通过。`git diff --check`发现PG原失败日志两处pytest原始行尾空格，保留原件；排除该日志后其余差异无空白错误。发布前只读刷新T13合并SHA CI40836125844已COMPLETED/SUCCESS，绑定d1dd0fe；此前IN_PROGRESS陈述保留为当时状态，不倒填早期核验。
