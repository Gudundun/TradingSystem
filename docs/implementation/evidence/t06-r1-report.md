# R01 原始可见窗口最终回执

来源：[T06-R01｜独立审核｜Sol](t3-thread://v1/mcp:db0f4e45-ea9d-4f64-af4e-3cdb01ab336a)
固定审核 HEAD：0251d4caa0a989f05a6691f4fcf6f4e33a09d09f；以下为平台 read 的完整最终文本，主线保存，不改审查结论。

审核完成：**Standards＝PASS；Spec＝FAIL。共发现 1 项 P2 规格缺口，无 P1、P3。** 当前候选已具备可追踪的 Fake 调用与恢复工程能力，但尚不能声明完成 T06 的全部规格验收。

完整报告已通过 `t3_thread_send` 回传至 [T06｜Model Gateway 最小闭环｜Sol](t3-thread://v1/mcp:86bbe7ea-f6c0-4131-8440-a450f7775869)，工具确认消息已送达。修复由主线处理，本审核窗口到此停止。

**实际绑定与审核范围**

| 核对项 | 实际结果 |
|---|---|
| cwd／仓库根目录 | `C:\Users\tanghulu\.t3\worktrees\TradingSystem\codex-t06-r01-independent-review` |
| 分支 | `codex/t06-r01-independent-review` |
| 固定 HEAD | `0251d4caa0a989f05a6691f4fcf6f4e33a09d09f` |
| 固定 base | `c40bb01af5567b72b52bf8c2d63fbe6528dcf7e5`，与 merge-base 相同 |
| 工作区 | 起止均干净；Git worktree 与 T3 绑定一致 |
| T3 身份 | [T06-R01｜独立审核｜Sol](t3-thread://v1/mcp:db0f4e45-ea9d-4f64-af4e-3cdb01ab336a)，普通顶层；父会话及父子关系字段均为空 |
| 模型与配置 | T3 当前记录为 `codex/gpt-6.1-sol`；启动原始返回确认 `reasoningEffort=medium`、`serviceTier=default` |
| 执行边界 | 未安装、运行或重跑测试，未写文件／Git／GitHub，未委派、watch、清理、归档或合并 |

审核覆盖完整 base→HEAD 的五个提交和全部 **21 个变更文件**：

- `src/trading_system/model/`：`application.py`、`contracts.py`、`fake.py`、`infrastructure.py`。
- 其他源码：`cli.py`、`model_cli.py`、`platform/database.py`。
- 迁移：`migrations/versions/0006_model_gateway.py`。
- 测试：`test_model_contract.py`、`test_model_fake.py`、`test_model_gateway.py`、`test_market_integration.py`、`test_postgres.py`。
- 文档：`T06-delivery.md`，以及 `evidence/` 下本票全部七个回执／简报文件。

已核对实际代码、测试设计、迁移、原始失败及复验回执，并对照正式 IP-6D §4.9、相关 Runtime／恢复／测试条款、IP-6E T06、冻结架构及项目规则。`c12ac09` 与审核 HEAD 的 `src/tests/migrations` 三棵 Git 树逐一相等；`22dde5d`→HEAD 的源码及迁移也没有变化。

**Standards：PASS**

本轴 **P1＝0、P2＝0、P3＝0**。未发现独立的规范、Owner（唯一写入责任）、秘密输出或不必要复杂度违规。

实现复用了 T02、CAS（按内容哈希保存字节）、Clock、现有数据库和日志／秘密处理接缝，没有新增 SDK、网络调用、动态选择或通用计费框架。业务写入限于 `model`，没有越界形成 Research／Decision Authority。0006 只追加本票七张表及历史不可覆盖约束，没有修改旧迁移、源规格或治理规则以通过测试。

此结论限于已授权的 Fake 工程范围。

**Spec：FAIL**

本轴 **P1＝0、P2＝1、P3＝0**。

**F1 · P2：Capability 与 alias 目前只是标签，未实现配置路由或映射校验。**

位置：

- [application.py:14](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t06-r01-independent-review/src/trading_system/model/application.py:14)：`capability`、`alias` 仅校验非空及长度。
- [infrastructure.py:96](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t06-r01-independent-review/src/trading_system/model/infrastructure.py:96)：直接构造固定 `FakeProvider`。
- [infrastructure.py:137](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t06-r01-independent-review/src/trading_system/model/infrastructure.py:137)：能力及别名被保存至归因上下文。
- [infrastructure.py:231](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t06-r01-independent-review/src/trading_system/model/infrastructure.py:231)：调用请求直接采用 Command 中的 provider／model。

正式依据是 [IP-6D 原文:387](/C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t06-r01-independent-review/docs/implementation/sources/ip-6d-final-spec-user-20261021.md:387) 要求的 `Capability → configured model alias → concrete provider/model`。

**触发方式：**在其余字段合法、模式为 `success` 的 Command 中，把能力及别名改为未配置的 `unconfigured-capability`、`missing-alias`，使用新 key。静态代码路径显示，准入、冻结、恢复和执行均没有查找或校验这两个值的映射，仍会调用同一个 Fake 并发布结果。此反例未运行，符合本轮禁止重跑的要求。

**影响：**当前代码证明了固定 Fake 执行和遥测记录，却不能证明按配置约束能力与模型；所记录的 alias 不能被复核为有效配置。交付文档与 PR 对显式配置路由的声明因此过强。本项没有造成真实外送或费用风险，也不要求接入真实 Provider。

**最小修复：**在现有装配／准入接缝增加最小显式映射，仅支持获准的 Fake 即可；冻结前解析并校验能力、别名、provider／model 的关系，拒绝未知值、错误配对及与解析结果冲突的调用字段。将解析结果冻结入快照，执行与恢复核对该固定结果。补充成功映射及未知／冲突路径在调用前被拒绝的测试，再以新固定 SHA 复核即可；无需新增通用路由平台或扩大到 T07、SDK、真实 Provider。

**其他重点边界的核对结果**

| 边界 | 审核结果 |
|---|---|
| 调用日志与发布事务 | 调用前独立提交 ModelRun／call，调用后独立保存 outcome；Result／Publication／Outbox 在 T02 外层事务原子提交。未发现该路径新增的死锁或租约过期后提交缺陷。 |
| 租约与失败 | T02 持有 WorkflowRun 行锁并在发布前后校验资格。执行超时可以留下已发生的 Fake 调用日志，但发布受到服务器时间校验拦截。 |
| Request／Attempt／call 身份 | Request 保持稳定；Workflow 重试产生新 Attempt；每次 Provider 调用产生新 call_id。成功日志可复用，发布回滚不要求重新计算。 |
| 中断与外部未知 | 中断 Fake 保存原调用的 UNKNOWN，再以新身份确定性计算。未知 adapter 被拒绝，未将真实外部未知效果包装成本地可安全重试。 |
| Prompt／input | 调用前冻结规范化输入、模板及实际 rendered prompt；读取时验证 CAS、快照哈希和重建字节一致；Prompt 版本不能覆盖模板内容。 |
| 秘密边界 | 已知秘密及秘密字段在写 CAS 前被拒绝；没有用脱敏文本冒充原输入。日志／CLI 排除输入、响应及异常正文。 |
| 实际身份与费用 | requested 与 actual 区分；身份缺失／不匹配阻断发布；失败保存可得元数据。Fake 字符计数明确标为 `DETERMINISTIC_FAKE`，真实 token 和费用不填零。 |
| 输出与完成声明 | `response()` 从已发布 Model 结果读取；未写 Research／Decision 权威结果。Outbox 无 consumer 的限制明确披露。 |

**证据、UNKNOWN 与下一步**

固定 `c12ac09` 原始回执记录静态检查、231 项非集成测试、15 项 Gateway 真 PostgreSQL 测试及 pre-commit 全部退出码为 0；`22dde5d` 的 T06＋T05 组合回执记录 44 项通过。已检查相应测试内容及旧失败现场，未将开发期间的失败或复验冒充固定 SHA 验收。**这些绿灯不覆盖 F1 缺少的配置路由反例。**

[PR #24](https://github.com/Gudundun/TradingSystem/pull/24) 的一次只读查询确认处于 OPEN，head／base 与审核版本一致；查询时 quality 一项成功、一项仍在进行。本窗口未等待、轮询或 watch，最终 CI 状态保持 UNKNOWN。

真实 Provider、Key、真实 token、账单／额度、外部对账与恢复、真实研究输入、下游交付、实际使用价值及本轮总耗时／费用均为 UNKNOWN 或未授权。缺少真实材料不阻塞本票；当前需要处理的是 **F1 这个本地可修的规格缺口**。下一可见成果应由主线提供最小修复后的固定 SHA 与针对性证据。


