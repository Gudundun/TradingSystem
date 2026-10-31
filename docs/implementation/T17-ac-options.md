# T17 A/C 最小方案：只读研究，待用户决策

2026-10-31；基于 `6987980b53965d75e31ef56765940e6ffa6c32eb` 的实际契约与代码。只读研究由独立研究者完成，主执行核对入口后整合。没有编码、数据库操作或采用决定；不能关闭 R01 的 A/C 缺口。

## A：真实持久人工等待

实际需要是：人工看过精确 Plan 但尚未选择时，进程重启仍知道“等待谁处置哪个版本”，不自动批准、不换成最新 Plan。现有 [ApprovalCommand](../../src/trading_system/approval/contracts.py) 对 HUMAN 强制要求 display_ref 和明确 disposition；[freeze/authorize/revoke](../../src/trading_system/approval/authorization/infrastructure.py) 分别冻结已经作出的动作、核当前资格、撤销已有 Authorization。未提交命令、Runtime READY、DEFER、Display 回执都不等于未决人工等待。

若当前确需跨进程/跨时段审批，推荐 Approval Owner 持久保存最小待审批请求及追加的处置/失效事实，绑定稳定 wait_id、Run/HUMAN path、精确 Plan/Action/State/Policy/display refs、操作者及明确截止边界。状态投影只需等待、已有处置、失效/取消。Workflow 复用原执行、重试和 publication 对账，不用一个长期占用租约的 Attempt 等人，也不建通用审批引擎。

最小入口是创建/读取等待、明确提交现有 disposition、取消未决请求、启动时读回等待并检查资格。同身份同内容重复返回原结果，异内容冲突；等待关闭与处置受理须原子排他。只有明确 APPROVE 才进入既有 decide/Authorization 路径。恢复不续期、不替换 Policy/Plan、不自动签发；expiry、Policy revoke、State/head 变化应记录精确失效并要求新资格。合法已提交 Authorization 丢 completion 仍按原 publication 对账。

待用户决定：等待截止取何依据；同 Plan/Action 是否允许多个未决请求；取消权限；撤销未决等待与撤销已签 Authorization 的关系。现有 revoke 只撤已有 Authorization，不能直接当“取消等待”，也不能把某次 revoke 推导成所有未来请求都取消。

最小验收增加持久化迁移/历史 schema 盾、入口与真实进程场景：WAIT 提交后硬退出仍等待无授权；处置提交前/后退出；重复/并发选择；等待期间 expiry/revoke/State 变化不获新权；已提交历史只对账。成本明显高于测试修复，触及权限生命周期，应由 Sol 主导；工时与费用 UNKNOWN。若当前仍使用一次 CLI 的明确处置，可延后，A 继续未完成。

## C：Fill 交给已有 Portfolio 入账

最有实际作用的候选是 Execution 已成功 Fill→现有 Portfolio BOOK_FILL。[现有手动入口](../development/portfolio-accounting.md) 已能将 Fill 转为真实 Ledger/费用/State/head/全局 receipt；[AccountingStore](../../src/trading_system/portfolio/ledger/infrastructure.py) 已核同 Run/path/Policy、@3 原基准 State，锁 head、以全局 Fill receipt 防重复并原子发布。应复用这些边界，不另造经济幂等或直接写 Ledger。

自动接续的新增价值只在“操作者漏下一条 CLI 时，合法 Fill 不长期未入账，并可观察 backlog”。若没有这个实际运行需求，维持手动闭环更简单，C 保留未完成；不能为了测试 PASS 建消费者。[原 T02 deliver](../../src/trading_system/workflow/infrastructure.py) 硬编码 platform.t02_outbox/test_operation，仅可复用提交后确认、重复可重送的思路，不是假定已有业务消费者。

若用户采用，最小新增为显式、受限、TEST-only、单次有界的 Fill→Portfolio 适配入口，不预建后台服务。正式 execution.fill_outbox 关联 fill_results，可能是拒绝，必须通过原 Owner 验证实际成功 Fill。首次受理持久绑定 event→consumer/version→固定 BOOK_FILL command/Run/path/Policy/expected State，恢复复用原映射，不重新挑 Policy、命令身份或当前 head。只有入账已提交或已验证完全匹配的原 receipt/event 才保存业务 ack；不能以受理成功、无异常或空收据确认。不可变 Outbox 保留，技术投递/ack 另有明确 Owner。

最小故障验收：投递前退出待送；受理后执行前退出恢复原 Request；入账中退出全回滚无 ack；入账后丢 ack 由原全局 receipt 找回经济 event 再补 ack；与手动 BOOK_FILL 竞争时验证同 Run 原 receipt，不重复入账；错 Run/path/Policy、State 冲突和完整性失败保持阻塞，不空 ack、不悄悄刷新 expected_version。HUMAN Fill 的自动记账不等于 AUTO 投资审批。

Accounting Outbox 尚无明确且已实施的必要业务下游。PC&R 精确读取 State 不等同消息 ack，未来 Monitoring/Reevaluation 不能凭名称算现成消费者。推荐明确延后 Accounting downstream，不建空消费者。Fill 自动接续仍需投递持久化、稳定映射、迁移盾及进程复验；主要风险为消费拒绝结果、冻结输入漂移、手动竞争和跨 Run/path 混账。工时与费用 UNKNOWN。

## 决策与验收边界

建议分别决定 A 是否需要真实跨进程人工等待、C 是否需要 Fill→Portfolio 自动接续。两者均需具体范围与实施授权；本文不默认采用、不改依赖、不启动 T18。B/D/E 局部工程证据不等于 A/C、T17 整票验收或整票 Premerge PASS。
