# V1 开工门｜规划通过与实现验收分开

历史规划状态：2026-10-21；当轮直接用户任务确认以下状态。可核对的历史原件为[实施规划快照](../prebuild/sources/conversations/implementation_all.json)。

| 项目 | 正式状态 | 含义 |
|---|---|---|
| IP-6C Pre-Dispatch Review | COMPLETE | 修正已确认，无须重开冻结架构的 blocker |
| IP-6D Final Implementation Specification | COMPLETE | 当前完整 V1 规格；[本地结论与正文保存状态](final-implementation-spec-v1.md)分别登记 |
| IP-6E Ticket Dependency Graph | COMPLETE / APPROVED | 已批准 24 张票；[完整直接依赖、交付和验收边界](ticket-dependency-graph-v1.md)已保存 |
| IP-7 Implementation Readiness Review | PASS | 实施准备审阅通过 |
| 已知 Code-Start blocker | 0 | 是批准规划结论，不表示本地输入已无缺失 |
| IP-8 Implementation Code-Start Gate | PASS | 独立实施开工门通过，不是实现验收 |
| Initial Ready Frontier | T01 only | 历史规划的初始可启动集合；T01 当前已完成，见下方执行状态 |
| Original M0 | OPEN | 历史门继续开放，来源债务保留 |
| Formal M0 PASS | NOT CLAIMED | 不从 IP-8、后续编码或测试倒推原门通过 |

## 当前实际执行边界

2026-10-21 的实施基线同步仅授权文档、路线权威性和任务入口调整，当轮未执行 T01 或运行设施。上述规划 PASS 本身不代表实现或运行验收。

截至 2026-10-23，T01 已完成限定工程验收，**20/20 PASS**；[PR #14](https://github.com/Gudundun/TradingSystem/pull/14) 已合并至 main，提交 `5a28044408ad16f0ba30b28961accb1897d11d2d`。[最终 PR CI](https://github.com/Gudundun/TradingSystem/actions/runs/39878199097) 与 [push CI](https://github.com/Gudundun/TradingSystem/actions/runs/39878193113) 均为 SUCCESS；[交付记录](T01-delivery.md)保留此前阶段，最终结果见 PR #14。T01 已满足 T02 的工程前置依赖；T02 尚未获得本轮实施授权，仍须核对本票详细验收上下文。本轮仅修正文档状态，不启动实施；T01 验收不扩大为生产、备份恢复或投资效果验收。

后续新会话只执行获授权的单张票，按[Git 工作流](../workflows/git-issue-development-v1.md)核对实际工作区、输入、依赖和允许路径。T01 的独立完整包和 IP-6D 全文已保存在项目中，见[正式规格入口](final-implementation-spec-v1.md)。IP-6D 阶段退出的“尚不能编码”是 IP-7/IP-8 前的历史状态，不替代当前开工门。新发现的 VAL-ALIGN-01 只暂停相关估值契约定型与实施，不由同步者自行裁决，也未重做规划门评审。T02–T24 的完整直接依赖、交付与据此整理的验收边界已保存；仍按真实依赖和当前票直接授权推进，不提前启动。T24 原稿中 IP-7/IP-8 Code/Release 的命名差异见任务图 GATE-NAME-01，不回退规划门或冒充实现验收。

## 原规划中的设施假设

IP-7/IP-8 原文称“仓库/CI/DB 尚不存在”，是当时背景。当前 Git 仓库及两份 Git/Issue 工作流已经存在；新会话先核查已有设施，保留用户成果，不重复初始化覆盖。数据库、业务工程、CI 的可用性须届时实际验证，本次没有运行这些设施。

原 IP-8 的 T01 后续交接包含 skills setup、tracker 配置、发布 IP-6D 和 T02–T24、建立原生依赖。它们是阶段安排，不代表已完成，也不自动授权安装、发布或外部写入；按届时现状和直接授权处理。

## 已保存来源定位

快照会话 ID `6abf8864-94dc-83e8-8d9c-52ad0bf06c61`；原件 SHA-256 见[核验记录](baseline-sync-verification.md)。

- IP-6E 批准确认：消息 `33423e78-d6c7-4ea2-9e99-2ddabcb18adc`，仅确认状态，未附逐票正文。
- IP-7：消息 `806251a7-e979-4f1d-a577-761e581add73`。
- IP-8 + 完整 T01：消息 `048d1bc8-c43d-49da-b228-9d2e819036d2`。

历史 [GAP-GATE-01](../prebuild/04_证据索引与会话归档交接.md#4-开工门口径差异登记)保留旧门差异；本轮以用户明确指定的 IP-8 为当前完整 V1 开工门，Original M0 不变。路线采用记录见 [ADR-007](../decisions/ADR-007_完整V1实施基线与历史路线权威关系.md)。
