# T18 单用户恢复版本准备

本文件给维护契约 v2 的 P3 支持目录提供待审核输入。T18-A 的旧格式与旧入口仍绑定 `0023_fill_delivery`。新支持路径需依版本验证后登记。这里以 T20 主线合并提交 `61309337a7eed44395f6770dbe4de11d0c03c60f` 和 T20/T22 文件树 `5d1ab3d5aa100f3b6e6ccfa3f5ed4510d52c7d1a` 核对增量。已核实主线 `3a7c7645752e4dff053e2c8b25786875fcf7999f` 的迁移头为 `0025_learning_review`。PR #48 候选 `353cb43b581107b7a321b84ae280e26e3fab069a` 增加后继 `0026_scheduler`，以下只登记其待验证的恢复覆盖范围。

| 来源版本 | 新增权威成员及校验 |
|---|---|
| `0024_monitoring_reevaluation` | 纳入 `monitoring.rules/observations/triggers` 与 `workflow.monitoring_inputs/monitoring_requests/monitoring_outbox`，冻结列、键、约束、不可变触发器及原有六表行内容。对历史触发与 Main 结果分别调用 Monitoring 和 Main 的历史读接口，验证精确 Market、Portfolio、Decision 引用及 T02 因果。冻结未发布意向、已提交未交付等边界保留原阶段，不因恢复重发。 |
| `0025_learning_review` | 再纳入 `learning.inputs/results/publications/outbox/horizons` 及保护函数和触发器。`inputs.content_key` 与 `content_hash` 绑定冻结字节，再从已验证类型解析声明的 `horizon_key`、版本前驱及相关权威引用；目录中的 `horizons.horizon_key` 同样要闭合到实际原件。已发布 ReviewCase、Declaration、ChangeProposal 走 Learning Owner 历史回读，逐项核对冻结时点、工作流、发布和 Outbox。核验未发布的 `learning.inputs` 只按冻结输入验证。 |
| `0026_scheduler`（PR #48 合并后复核） | 对 `workflow.schedule_definitions`、`workflow.schedule_events` 核对完整行、冻结定义和摘要、原事件顺序及身份、逻辑日期和记录时间、历史保护触发器及唯一约束。核验源与恢复目标的 identity 序列能够继续分配未使用编号。通过 Scheduler 与 T20/T02 权威读路径核对批次归属、未决意向、已认领运行、回执原事件及正式发布引用。调度表没有独立 CAS 内容键，其精确引用所依赖的 Owner 原件继续纳入联合校验。核验阶段只读，不执行 tick 或产生新的业务准入。 |
| 后续实际版本 | 针对真实单头逐版本列新增表、约束、CAS 引用和 Owner 读路径。只有完成数据库及 CAS 联合恢复、原版验证、受控升级和最终 Owner 重建，才登记为受支持。 |

## 拟验证的恢复路径

1. 在匹配版本的受管维护窗口先取得数据库及 CAS 的一致静止边界，保存发布清单、备份集合、原始工作流状态和维护证据。由新版本的独立恢复目录定位实际 adapter。未经登记的 schema、结构或引用得到拒绝。
2. 将各已登记源版本（当前准备 0024、0025，以及等待合并确认的 0026）的备份分别恢复到对应获准的新空目标及独立 CAS，独立验证原版再根据已审核迁移逐段升至最终版本。保留跨版本迁移的收据和原始清单。迁移后对原账本、PortfolioState、T02 的在途阶段及新 Owner 事实分别比较。目标需要新代际配对和显式放行。
3. 受控反例包括缺 CAS、换掉内容哈希、错资源代际、目标已有应用状态、缺正式历史发布或 Outbox、历史 run 尚未完成、进程中断以及放行响应丢失。每个反例保留可核查状态，阻止产生重复业务结果或未经审核的恢复放行。

## 目前的实现与资源门

- P0a 已有纯内存契约及限定独审。P0b 仍需明确 scratch 与预算，在获准根中验证锁、进程退出和回执。
- P1／P2 在最终单头、独立 SQL 权限与受管写入口设计明确后开展；P3 需逐一核实 TEST source、合法空 target、分离角色、CAS 根及容量。暂未有这些新增运行资源的批准与身份证据。
- 仅做静态映射。未改变旧恢复入口、数据库、权限、真实运行或备份资格。既有 0023 的验收证据与 0024／0025 的迁移 CI 继续分别使用。
