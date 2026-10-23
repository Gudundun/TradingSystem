# T01｜可运行项目 Bootstrap（工程启动骨架）

当前状态（2026-10-23）：**T01 已完成限定工程验收，20/20 PASS；[PR #14](https://github.com/Gudundun/TradingSystem/pull/14) 已合并至 main，提交 `5a28044408ad16f0ba30b28961accb1897d11d2d`。** [最终 PR CI](https://github.com/Gudundun/TradingSystem/actions/runs/39878199097) 与 [push CI](https://github.com/Gudundun/TradingSystem/actions/runs/39878193113) 均为 SUCCESS；[T01 交付记录](T01-delivery.md)保留早期交付与失败现场，最终验收及合并结果见 PR #14。唯一初始 Ready Ticket、Blocked by: None 是规划时点的事实；本入口继续保留原任务包和验收范围供核对，不表示需要重新执行 T01。

## 受控上下文

1. [当前实施入口](README.md)、[正式规格原文与约束](final-implementation-spec-v1.md)、[开工门](code-start-gate-v1.md)。
2. [完整 T01 Dispatch Packet](../prebuild/03_实施规格与开工路线.md#5-完整-t01-dispatch-packet)：22 节完整保存，§20 为 20 项验收，§21 为完成定义，§18 为非目标，§19 为停止条件。
3. [冻结总架构](../prebuild/01_项目定位与总架构.md)、[契约与物理架构](../prebuild/02_契约与物理架构.md)的 Bootstrap 相关章节、[正式不变量](../../invariants.md)、[AGENTS](../../AGENTS.md)。
4. [Git/直接任务流程](../workflows/git-issue-development-v1.md)，有 Issue 时加读实时 Issue 与原生依赖；没有 Issue 时直接用户任务为授权来源。

## 已有仓库上的 Bootstrap

TradingSystem 已有 Git 仓库、项目管理文档和未提交成果。T01 在现有项目基础上，按 [Git/直接任务流程](../workflows/git-issue-development-v1.md)选择并核对本票隔离工作区，增量补齐工程能力。**不得重新执行 `git init` 初始化仓库，不得另建替代仓库、整体覆盖已有目录或丢弃现有成果，也不得绕过当前 Git/Issue 流程。** 原任务包“从没有仓库开始”的文字保留历史来源，不能据此覆盖当前事实。新 worktree 不自动带入未提交资料，开工前核对实施基线实际可读版本；缺件按既有流程处理，保护来源。

## 交付与验收范围

交付能安装、加载类型配置、隔离 DEV/TEST（开发/测试）PostgreSQL、运行 Alembic 迁移、使用 CAS 内容存储、注入 Clock 时钟、产生遮盖秘密的结构化日志、执行真实 health 健康检查、通过架构测试及相应质量检查的最小工程骨架。技术基线与实际稳定补丁锁定方式以完整 T01 原包为准；本同步未核验软件最新版本或兼容性。

按原包 §20–21 验收实际安装、故障失败、迁移、存储、隔离、静态检查、PostgreSQL 集成测试和 CI。仅建目录和配置不算完成，文档检查不算这些验收证据。

T01 不实现 WorkflowRun 业务运行（属于 T02）、BYD intake（原件接收）、投资业务逻辑、模型/行情 Provider、Scheduler（调度器）或网页前端。冻结 Owner/契约冲突、以 SQLite 替代 PostgreSQL 集成语义、业务 Domain 依赖 ORM、秘密泄露或测试接触生产库时停止相依实施并上报。普通内部细节在本票授权内自主处理。

历史原包的“创建仓库”按当前已有仓库事实处理，保留现有文件与历史；IP-6D 全文已从[规格入口](final-implementation-spec-v1.md)可读。规格入口中的 VAL-ALIGN-01 属于估值业务契约差异，不属于 T01 的业务范围；实现者不得顺手裁决。T01 已完成并实际验收，已满足 T02 的工程前置依赖；T02 尚未获得本轮实施授权，仍需新的直接任务及本票详细验收上下文。
