# R01 Spec平台原回复

审查base=1204aa40868dd0230da9b21fc09792a2eae9d957，HEAD=381d6943ab7d4d777ae21a6f4de9b61bc92a10d5；来源为只读Spec子会话position40。下文保留原结论，不因后续修复改写。

**Spec 结论：NEEDS_CORRECTION，1 项 P2；不建议将当前候选记为完整 Spec 通过。** 原数据库配置下的核心审批链符合采用方案，但历史审计／恢复仍存在本票自身可定位的时间表示缺陷。本结论仅覆盖 Spec 轴。

**P2：相同绝对时间因数据库会话时区变化，被误判为冻结输入遭修改。**

- **位置：** [ApprovalPolicyStore:54](/C:/Users/tanghulu/.t3/worktrees/T13-20261029-111100/t3-d43bad44/src/trading_system/governance/approval/infrastructure.py:54) 将 `activated_at` 直接 `.isoformat()`；[DisplayStore:106](/C:/Users/tanghulu/.t3/worktrees/T13-20261029-111100/t3-d43bad44/src/trading_system/approval/infrastructure.py:106) 对 `emitted_at` 同样处理；随后 [ApprovalStore:128–136 的比较入口](/C:/Users/tanghulu/.t3/worktrees/T13-20261029-111100/t3-d43bad44/src/trading_system/approval/authorization/infrastructure.py:128) 按 JSON 字节重建比较。
- **触发与影响：** 保存动作后，会话时区由 UTC 切为 `+08:00`。即使时间点、Policy、Plan 和引用完全相同，历史读取仍报 `Frozen approval action mismatch`，阻断依赖该读取的审计、撤销和 completion 恢复；未发现因此放出非法授权。
- **独立证据：** 保留的全链探索确实先失败于既有 Research，不能据此直接归责 T13。我另用当前代码、固定上游端口返回值做内存隔离复现：UTC 读取通过；仅改变 Policy 时间偏移，同一时间点即触发上述错误。因此不能将问题完全排除为上游限制。
- **Spec 依据：** [直接审查简报第 5 行](/C:/Users/tanghulu/.t3/worktrees/T13-20261029-111100/t3-d43bad44/docs/implementation/evidence/t13-review-original-brief.md:5) 明确要求“原子发布/恢复/历史重放”；[IP-6E 第 55 行](/C:/Users/tanghulu/.t3/worktrees/T13-20261029-111100/t3-d43bad44/docs/implementation/sources/ip-6e-ticket-breakdown-user-20261022.md:55) 要求 Operator／expiry／revoke／Policy／Action binding 均可审计。相同事实仅因显示偏移变化而无法读取，使该要求部分实现。
- **最小建议：** 统一本票 Policy／display 时间的 UTC 序列化，明确既存冻结记录的兼容读取方式，保留哈希与精确引用校验；补充隔离上游的针对性回归。上游 Research 问题另列限制，不必扩大本票修补范围。

其余核心要求未发现遗漏或错实现：HUMAN 四正式处置、独立 AUTO exact 白名单、仅 APPROVE 生成精确 Envelope、不改经济目标，符合 [IP-6D 第 529–561 行](/C:/Users/tanghulu/.t3/worktrees/T13-20261029-111100/t3-d43bad44/docs/implementation/sources/ip-6d-final-spec-user-20261021.md:529)；数据库实际签发时间、五分钟与 Plan expiry 取最小值，符合[采用决定第 7 行](/C:/Users/tanghulu/.t3/worktrees/T13-20261029-111100/t3-d43bad44/docs/implementation/evidence/t13-review-original-brief.md:7)。显示→动作绑定、三时点权限、非法／撤销／过期／版本冲突／重复提交及事务 DAG 均已对照源码与测试。未发现未要求的实质范围扩张。执行去重、Fill、双 Ledger 隔离属于后续票，不据 [§5.7 第 1054–1061 行](/C:/Users/tanghulu/.t3/worktrees/T13-20261029-111100/t3-d43bad44/docs/implementation/sources/ip-6d-final-spec-user-20261021.md:1054) 倒推本票已完成执行验收。

**证据绑定与限制：**

- 实际 cwd/root：`C:\Users\tanghulu\.t3\worktrees\T13-20261029-111100\t3-d43bad44`；branch：`t3/t13-spec-review`；开始、结束均干净。
- base：`1204aa40868dd0230da9b21fc09792a2eae9d957`；HEAD：`381d6943ab7d4d777ae21a6f4de9b61bc92a10d5`。覆盖四提交 `743a54d、93db9db、bd5e771、381d694`，完整三点差异 **52 文件、3731+/25−**，包括 B 的实现／测试、原简报／原回复及主线 StateRef int0 修正。
- 已读项目规则、实施基线、IP-6D／IP-6E 相关条款、冻结 Owner／PIT／展示／事务要求，全部变更及相关现有 Plan、State、Governance、T02 代码，新旧迁移与 bootstrap／health／表数断言，以及全部 `t13-*` 原始失败与最终证据。
- **复用：** 本地 188 passed、143 passed、定向复验和 pre-commit 回执；未将旧 `bd5e771` 的 923 passed 套用到新 SHA。原失败与最终通过分别核对。
- **本轮实际执行：** Git／源码／原始日志核验、GitHub 只读查询及上述内存隔离复现。首次复现替身不满足 Connection 类型检查，修正替身后复现成功；这不是产品测试失败。未重跑 pytest／PG／全量测试，未安装或写文件。
- **远端实际状态：** [PR #34](https://github.com/Gudundun/TradingSystem/pull/34) 为 OPEN、Draft、未合并，base／HEAD 匹配；GitHub submitted reviews 为空。[候选 CI 40832805379](https://github.com/Gudundun/TradingSystem/actions/runs/40832805379) 查询时仍运行：lint／format／mypy／DEV migration 已成功，全量测试运行中，health／pre-commit 待执行。未 watch。
- 真实身份签认、真实 AUTO 规则、真实数据 Strict PIT、生产恢复及投资使用价值仍为 **UNKNOWN**。本轮没有远端写入、合并、清理或启动 T14。

PR https://github.com/Gudundun/TradingSystem/pull/34, head 381d6943ab7d4d777ae21a6f4de9b61bc92a10d5, checks and reviews CI in_progress; GitHub submitted reviews none; independent Spec NEEDS_CORRECTION (1 P2).

