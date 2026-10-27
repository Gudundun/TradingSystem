T07直接用户授权任务，无关联Issue。新增TEST-only Minimal Governance：显式版本参数与确定性InvestmentScope evaluator、追加生命周期/审计、ActiveHead并发切换/恢复/撤销，以及T02 Admission事务内冻结精确PolicySnapshot和EvaluationContext。

新Run使用当前head；旧Run的执行/恢复/只读精确再评估继续使用原版本。缺旧handler、快照/参数损坏或已撤销政策会阻断执行。Governance只写自身Authority，Main仍拥有Workflow；没有Policy DSL或生产治理平台。

验证代码SHA：0237c23e7e9973afdb0a825748c0b5484eb00458。262 non-integration、18真实PG测试（含子进程T02既有21项）、ruff/format/strict mypy/pre-commit全部通过；PG覆盖空库与0006增量重复迁移、历史身份保留、两种锁等待顺序、CAS竞争、旧Run恢复、损坏/缺handler、原子发布/丢响应/实际租约反例。原始命令与退出结果见docs/implementation/evidence/t07-fixed-sha-checks.txt。

首次CI暴露旧迁移测试表数预期35未同步44（379pass/1fail）；874fee2仅修正该预期并完成同测试红→绿、固定SHA targeted/静态复验。R02受审e531dc8的PR/push CI均SUCCESS，PR全套380 passed。

两轮独立只读Sol审核完成：R01/R02均Standards PASS、Spec PASS_WITH_LIMITS、范围内发现0；R02绑定e531dc8，确认修正后代码/测试/迁移精确版本。原始回执与历史失败见T07-delivery.md及evidence/t07-*。最终文档封存不改受审代码/测试/迁移/依赖；其自身SHA CI另核，不冒用旧绿灯。

真实投资政策参数与签认仍UNKNOWN；所有参数/操作都是显式SYNTHETIC_TEST。Outbox仅持久发布，无consumer；不声称完整Replay、真实业务或投资价值。本PR等待用户Merge决定，不自动合并或清理。
