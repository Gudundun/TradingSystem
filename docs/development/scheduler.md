# T21 TEST 调度入口

使用 `system scheduler-tick --scheduler-mode <mode> --command-file <json> --producer-registry <json>`。使用项目 TEST 环境，循环由调用者按需触发，进程完成一次调用即退出。

| 模式 | 命令文件字段 |
|---|---|
| `register` | `definition`。在首个逻辑时点前登记精确日历及规则。 |
| `tick` | `definition` 和 `work`。执行单一已登记版本。 |
| `startup` | `schedule_id` 和 `work`。按已登记版本顺序复查到期周期。 |
| `reconcile` | `definition` 和 `period_key`。对已记录的处置作有界历史查询，保存匹配或冲突回执。 |

`work` 是以 ISO 本地交易日期为键的对象，值为原 T20 Main 命令，含精确已发布 Trigger 和显式 NO_ACTION。tick/startup 同时提供 `--limit`（本次周期数）、`--scheduler-steps`（每周期工作流步数）和既有四个预算选项。原 JSON 值和预算进入精确准入比较。调用输出列出实际采样时点、各周期的逻辑时点、处置、已核对的运行 ID 及剩余日期。若外部没有派发回执，`dispatch_status` 为 UNKNOWN。业务完成以匹配的 Decision 发布为准。

迁移链单头为 `0025_learning_review → 0026_scheduler`。T21 通过 Main 的既有入库和发布机制处理业务工作流。两份新表保存计划版本、批次、周期意向和处置历史。精确半日时段、真实市场接入和 Windows 定时任务安装属于后续适用验收。

候选的真实验证以 PostgreSQL CI 回执为准。对多日均具备资格的补跑阳性，需要按当日真实时点登记计划和发布对应证据。开发时使用合成输入和已批准的 TEST 资源。
