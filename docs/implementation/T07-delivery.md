# T07 Minimal Governance 交付与接续

2026-10-27，直接用户任务，无关联 Issue。主写入者 Sol，实际 T3 窗口
[T07 主任务](t3-thread://v1/mcp:8e457375-0cdf-4297-bb0d-b9b76b1c79fa)，
codex/gpt-6.1-sol，reasoningEffort=medium，serviceTier=default。
cwd/root=`C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t07-minimal-governance`，
branch=`codex/t07-minimal-governance`，base/初始 HEAD/live main=
`fdc93a1bc108b209b51e5d445e84e08ec1760a95`，初始 dirty 空。
T3 绑定已读取，只有当前 T07 窗口；开放 PR 为空，无同名重复 worktree。

## 范围、授权与依据

用户授权本票独立分支/worktree、可见 S01/独审、编码测试、Commit/push/PR、范围内修复至独审结束等待 Merge。
不授权 Merge、归档清理、下一票、真实政策制定/生产激活、额外费用或真实交易。
唯一直接依赖 T02 已由 base 包含；T05/T06 真实部署 UNKNOWN 不阻塞本票。
已读本 base AGENTS、README、invariants、implementation README/final-spec/DAG/code-start，
IP-6E T07、IP-6D §4.16–17/4.28–29/4.33–34/§5、ADR005/006/007、Git/自主执行流程，
prebuild01/02 Owner/Contract/Admission/恢复及其 Governance 原文（会话规范摘录约9930–11135行）。
旧 Governance 来源中的 Decision owns Plan 已被 prebuild02 后到 PC&R Owner 替代，不复制旧 Owner。
T02 admission/capability/recovery/publication 实码已核对；T03–T06 仅复用相关边界经验。

允许路径：`src/trading_system/governance/**`、0007迁移、`tests/test_governance*` / `tests/test_policy*` /
`tests/fixtures/t07*`、本文与 `evidence/t07*`；必要公共 T02 admission 接缝、health revision/表数、开发说明最小适配。
0001–0006、源规格与旧证据只读。不访问/复制 E: 旧 dirty 工作区。

## 最小实现与验收

Governance 唯一写 PolicyFamily/Version/Snapshot/Evaluation/ActiveHead。
Typed Python Evaluator + 显式版本参数，不建 DSL、调度器、审批平台、投资执行或完整 Replay。
精确版本注册、追加生命周期/ActiveHead审计、expected-base 并发切换；Admission 在同一 DB 事务内冻结
实际 head 与业务输入，重复 intake 返回原冻结结果。执行/恢复只读该 Snapshot，不查询当前 head。
旧 evaluator 缺失、参数/CAS损坏阻断；评估保存输入/规则快照、hash、方法、判定和理由。
测试覆盖真 PG 空库/0006增量/重复迁移及旧身份、allow/deny/缺输入、冲突/CAS并发、
Admission切换竞争、旧Run恢复/精确再评估、新Run新head、原子发布/丢响应/lease、隔离与诊断。
“重放”仅指冻结输入+冻结参数+精确 handler 的确定性再评估，不声称后票完整历史 PIT Replay。

## 真实政策与 Unknown

`docs/投资政策声明.md` 中允许品类/排除项为 null。没有已签认真实 InvestmentScope 参数。
本票仅 TEST + `SYNTHETIC_TEST`，参数必须逐次显式给出；真实批准、签名/Owner、治理晋升及投资效果 UNKNOWN。
空值/未列范围不能默认为允许。运行成功、评估质量与业务判定分轴。
Outbox 若无消费者只声明持久发布。模型底层路由/实际参数、token/费用/可靠总耗时 UNKNOWN。

## 窗口与接续

计划自然开发包：Sol 主线接口/存储/并发/Admission/恢复；DeepSeek S01 纯确定性范围 evaluator 与局部测试。
先提交公共契约再以该 SHA 创建独立可见 S01，白名单仅 evaluator.py 与 test_policy_evaluator.py；
主线不触碰这两个文件。完成后读完整 diff、独立复跑并精确整合。候选 SHA 后创建独立 Sol 只读审核。
普通顶层关联窗口，不虚称原生父子；Codex 原生侧栏 UNKNOWN。当前质量=实施中，PR/独审尚未开始。
