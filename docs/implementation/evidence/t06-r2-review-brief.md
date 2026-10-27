# T06 R02 — F1修复后新SHA独立只读复核

完整 base=`c40bb01af5567b72b52bf8c2d63fbe6528dcf7e5`；候选 HEAD 由启动消息给出。上一审查 HEAD=`0251d4caa0a989f05a6691f4fcf6f4e33a09d09f`；原R01结论 Standards=PASS/Spec=FAIL，一个P2 F1，无P1/P3，原窗口已停止。

这是新的可见Sol6.1 Medium/default普通顶层窗口、独立worktree，固定HEAD。只读，不安装/执行或重跑测试/写文件/Git/GitHub/再委派/watch/清理/归档/merge。先核对实际绑定和Git状态，读AGENTS README invariants/相关ADR及正式IP6E T06、IP6D4.9。没有关联Issue，无需新建。完整原目标和限制见t06-r1-review-brief.md；读取t06-r1-report.md和T06-delivery.md中的F1响应、实际代码/测试/回执，不只主线总结。两轴本窗口自行完成。

F1：原capability/alias仅为任意标签，未知能力/别名照样调用固定Fake，不满足configured chain。主线接受，没有异议；修复在0849459352aa400c79ab90ee9dcc406e72a7293a：application最小不可变RoutingConfig、CapabilityRoute、ConfiguredModel，只支持已授权Fake；默认summarize→local-ci→deterministic-local-fake/fake-text@1。stage在CAS写前解析并校验未知/错误配对/request target冲突，CLI明确注入；config/其hash/解析目标冻结入同一snapshot，_load从冻结config重建字节，ProviderRequest用冻结解析目标。context保留routing_version/hash。无新表/SDK/动态选择/计费/外部调用。

新增unit反例：未知能力/alias、已配置但错误配对、provider/model冲突、映射重复/悬空、不可变；新增真PG测试：错误准入不写CAS/不产生call，已配置alternate alias成功、换新实例后仍依据旧snapshot恢复，被篡改解析结果阻断。固定0849459的原始回执见t06-r2-fixed-checks.txt；之前c12ac09/22dde5d有效未变证据继续复用。0006迁移、T02实现与Fake adapter未变，不机械重审全部旧票，也不把真实Provider未授权作为阻塞。

审核覆盖完整base→新HEAD（Standards+Spec）并聚焦0251d4c→新HEAD和F1闭环，复用R01已通过有效部分；检查是否修复遗漏/引入回归，必要性与复杂度、秘密/Owner/费用UNKNOWN/恢复边界不降低。静态核对受测0849459与候选HEAD的src/tests/migrations相等性，不重跑。不因旧CI绿或单测数代替独审。

报告固定base/HEAD、实际绑定/配置、每轴结论、F1关闭与否、任何新P1/P2/P3带触发/行号/影响/最小修复、UNKNOWN与限制。主线保存你的完整原始回执；只用t3_thread_send主动回传mcp:86bbe7ea-f6c0-4131-8440-a450f7775869并停止，不写报告文件。本审核不计自然开发包比例，不新增开发任务。
