# T06 — 可追踪 Model Gateway 交付记录

## 开工与授权（2026-10-27）

直接用户任务，无关联 Issue。允许本票编码、TEST 数据库/迁移、测试、Commit、push、PR、可见开发与独审窗口及范围内修复，推进至独审完成的 PR 等用户 Merge 决定。禁止 merge、清理/归档、其他 Ticket、冻结架构变更、真实模型/Key/额外费用/外送/部署。不访问旧 E: dirty 内容。

- base / 启动 HEAD / 实时 main：`c40bb01af5567b72b52bf8c2d63fbe6528dcf7e5`；branch `codex/t06-model-gateway`；启动 clean。实时开放 PR 空，T06 窗口仅主线。
- 主窗口：[T06｜Model Gateway 最小闭环｜Sol](t3-thread://v1/mcp:86bbe7ea-f6c0-4131-8440-a450f7775869)；cwd `C:\Users\tanghulu\.t3\worktrees\TradingSystem\codex-t06-model-gateway`；实际 codex/gpt-6.1-sol，reasoningEffort=medium，serviceTier=default。
- 总调度：[TradingSystem 长期总调度](t3-thread://v1/a4b4bd32-c462-4592-87e0-ff1b34adda3d)。本任务为普通顶层；原生 Codex 侧栏同步 UNKNOWN。
- 范围：`src/trading_system/model/**`、0006 迁移、`tests/test_model*`/`test_gateway*`、`tests/fixtures/t06*`、本文件及 `evidence/t06*`；必要 CLI 装配、revision/表数和精确架构适配。不改旧迁移/证据/规格/治理。
- 正式输入：base 内 README/AGENTS/invariants，implementation README、IP-6D §4.3/4.9/4.29/§5、IP-6E T06、prebuild 01/02、ADR005/006/007、Git/自主执行流程、2026-10-19 模型能力策略。T06 只直接依赖已满足的 T02；T04/T05 真实输入 UNKNOWN 不阻塞本票。

## 最小设计与验收

复用 stdlib、已有 PostgreSQL、CAS、Clock、StructuredLogger 和 T02 LocalCapability；不新增 SDK/通用编排/计费平台。Capability→alias→provider/model 的显式冻结配置；Prompt 版本/模板、规范化精确输入与 rendered prompt 在 admission 前冻结；CAS 校验与秘密拒绝分别处理。

主线定公开接口和关键持久化/归因/恢复；S01 仅 Fake adapter 与局部测试。仅注册确定性本地 Fake，不能将未知外部调用装进 T02 可安全重跑的本地 capability。Provider 调用 journal 与发布事务分离，调用先登记，结果/失败独立持久化；Workflow 丢响应先对账，Fake 中断可确定性重算，真实外部效果保持阻断。ModelResponse 只归 Model Services，无 research/decision 写权限。Outbox 仅持久发布，无 consumer。

验收：真实 PG18 TEST 空库/0005 增量/重复迁移与既有身份保留；CLI→T02→冻结 prompt/input→Fake→ModelResponse/usage/failure/Result/Publication；重复/冲突/版本阻断、缺实际身份/usage、UNKNOWN cost、错误/超时/格式/截断、Provider 与 Workflow retry、事务故障/丢响应/租约/恢复/秘密/环境隔离。固定受测 SHA、命令/退出和失败原始证据另存。

## 当前状态与 UNKNOWN

规划与接口定型中；实现/工程验收/独审/PR 尚未完成。真实 Provider、业务调用、底层型号、账单/额度、Token、成本、总耗时、实际业务使用价值均 UNKNOWN 或未授权。Fake 字符计数只标 DETERMINISTIC_FAKE，不冒充真实 tokenizer/账单；未知不填零。

## 窗口与开发包索引

| 包 | 写入者/窗口 | 输入与输出 | 验收 |
|---|---|---|---|
| 主线接口与持久化/Workflow/CLI | 上述 Sol 主窗口 | base → 待提交 | 待验证 |
| S01 Fake Provider与局部测试 | 接口 Commit 后创建 | 精确白名单 adapter/tests | 待创建 |
| R01 独审（不计开发包比例） | 候选 HEAD 后创建 | base→固定 HEAD 只读 | 待创建 |

自然开发包占比未完成，UNKNOWN；实际 token/费用/总耗时 UNKNOWN。模型表现与下一任务分配建议待实际验收后填写，不以包占比评价质量。
