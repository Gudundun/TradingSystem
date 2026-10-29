T12 已有正式 Plan；本次补齐最小 SYNTHETIC/TEST SHADOW 审批到授权闭环。HUMAN 从实际 CLI 可读摘要回执发起四种正式处置；AUTO 使用独立入口和精确 PlanVersion/ActionRef/StateRef 白名单，只有合法 APPROVE 才原子发布绑定原 Plan 经济目标的 AuthorizationEnvelope。

用户已明确采用测试权限及5分钟上限：单用户 OS principal、固定绝对 UTC 有效期，expires_at=min(issued_at+5分钟,Plan expiry)，无金额/风险 AUTO 阈值、真实身份签认或生产默认值。此前 pending 是历史，不再阻断本轮。本票为直接用户授权，无关联 Issue；禁止自动 Merge、T14、真实资金/收费服务及资源清理归档。

复用 T02 admission/publication/recovery、Governance 生命周期/CAS 和正式 Owner 读端口。动作/签发/消费三时点核验身份与政策；同 key 幂等、内容冲突拒绝；未发布的撤销/过期/版本冲突不能借历史重放签发；仅精确已发布 completion 可历史核验补完成。撤销为独立不可变事实，消费核验与撤销串行化。审批不写 Plan、State、成交或账本。

迁移0015/0016共新增7张 Approval 表，bootstrap/health/schema断言同步87。入口及参数见 docs/development/approval.md；完整授权、分工、原始失败、自修与证据见 docs/implementation/T13-delivery.md。

本地相关组合188passed（-W error，实际PG18），含四Human/独立AUTO、非法权限/caller覆写、三时点OS身份、到期/撤销/版本冲突、并发重复/内容冲突、四发布边界回滚与恢复、历史重放、Plan期限裁剪、真实表锁时间/撤销串行化、CLI跨进程及迁移/Governance回归。Linux/Windows strict mypy各168文件、全库Ruff/format、pre-commit四项通过。新候选精确SHA CI和完整原base两轴独审另核，旧bd5e771双CI923passed不套用新候选。

限制：仅SYNTHETIC/TEST工程；真实身份签认、真实AUTO规则、Strict PIT/真实投资准入与投资价值仍UNKNOWN。T14执行去重、Fill、双Ledger隔离未实现或验收。额外跨DB session时区的全链恢复探索在既有Research冻结输入核验失败，脚本/原日志已保留；只验收原数据库配置下的T13恢复，不声称全系统跨时区恢复。Draft待独审、CI及Premerge，不自动合并。
