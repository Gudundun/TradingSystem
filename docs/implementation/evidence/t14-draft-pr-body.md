T14 本次限定阶段交付显式 TEST 参数/费用试算、严格下一交易日候选价以及持久拒绝评估/恢复。复用 T02、Governance 和 Approval/D&E Owner，固定原始 open 与精确引用；缺价、过期/撤销、基底冲突或 stale 不能形成成交。

直接用户授权任务，无关联 Issue。用户已明确采用：保留五分钟授权与真实下一交易日语义，正向Fill暂停；每个SYNTHETIC场景显式提供版本化费用/税费/数据年龄/价格偏离参数和准确单位，无生产默认，允许显式零，ZERO_V1固定。具体测试向量是执行者给定的合成输入，非真实规则或用户逐项签认。

所有结果固定REJECTED、execution_success=false、fill_count=0、authorization_consumed=false；无Fill/Order/消费/Portfolio写入口。CLI退出码3表示拒绝已保存，T02的技术SUCCEEDED不能解释为成交成功。整体T14仍PARTIAL/BLOCKED；本PR仅申请限定阶段的工程审核，不申请自动Merge。

实现分工：DeepSeek High 隔离完成候选解析源码与测试；Sol 核验原差异后整合，补正式 D&E 模型公共接口、精确 tick 检查与真实 Owner 接入测试。B 三次自修、Sol 接口适配错误文案和集成 fixture 时间修正均保留原记录。

验证：复用原107项/B/Owner证据；本阶段单元/架构115passed；实际PG主链6passed，正式T13授权在下一交易日观察时钟下过期且零Fill、相同key并发、3发布边界回滚及撤销恢复均验证。CLI定向1passed（跨进程读取及拒绝退出码3），空库/重入迁移1passed；最终边界增量43passed，precommit四项通过。迁移0017新增4张拒绝历史表，bootstrap/health与表数同步91。原失败及修复归属见 docs/implementation/T14-delivery.md；新SHA CI及原base→阶段候选独立两轴审查待绑定。

边界：仅TEST/SYNTHETIC；无真实行情/账户资金/收费服务，无T15重评、T16入账或PortfolioState更新，无清理归档。真实身份/AUTO/Strict PIT/投资价值及上游全链跨数据库时区恢复仍UNKNOWN。

R01独立两轴已完成：固定原base d1dd0fecb0bbc0b8e2a93008030b5977a54309b9→c4cb3520f31031948a03e171310d42e1025c90cd完整39文件/3提交，Standards PASS / Spec PASS_WITH_LIMITS，各0发现。两位独立Sol只读核对源码与原证据，未重跑测试；原简报/报告存于evidence/t14-r01-*。后续仅文档收尾不改变代码/测试/迁移/依赖；主执行单独核对文档适用性。最终HEAD CI仍须独立绑定成功，当前不是完整T14或自动Merge授权。
