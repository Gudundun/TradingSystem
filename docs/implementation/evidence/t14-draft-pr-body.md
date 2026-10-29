T14 当前 Draft 交付严格下一交易日的候选开盘价格解析：消费 D&E Owner 的精确 MarketSnapshot 回执，固定首个显式 OPEN 日期，使用原始 open，绑定实际 Snapshot/Bar/Calendar/Rule 与模型版本。缺价、停牌、日期/引用冲突及派生价格拒绝；不跳日寻找更优价格。

这是直接用户授权任务，无关联 Issue。完整 T14 仍暂停相依成交路径：T13 的五分钟授权与下一交易日执行冲突，费用税费/freshness/tolerance 尚待用户明确裁决。Draft 不产生 Fill，不申请 Merge，不声称完整 T14 或业务验收通过。

实现分工：DeepSeek High 隔离完成候选解析源码与测试；Sol 核验原差异后整合，补正式 D&E 模型公共接口、精确 tick 检查与真实 Owner 接入测试。B 三次自修、Sol 接口适配错误文案和集成 fixture 时间修正均保留原记录。

验证：相关纯函数/架构/D&E 集合107passed；实际 PostgreSQL Owner接入定向1passed，既有Snapshot读取2passed；目标Ruff/format/strict mypy通过。原失败和适用版本见 docs/implementation/T14-delivery.md。新SHA CI待结果；完整原base到最终候选的独立Standards/Spec审查尚未执行。

边界：仅TEST/SYNTHETIC；无真实行情/账户资金/收费服务，无T15重评、T16入账或PortfolioState更新，无清理归档。真实身份/AUTO/Strict PIT/投资价值及上游全链跨数据库时区恢复仍UNKNOWN。
