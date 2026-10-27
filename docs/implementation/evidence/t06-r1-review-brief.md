# T06 R01 — 固定版本独立只读审核简报

审查 base=`c40bb01af5567b72b52bf8c2d63fbe6528dcf7e5`；审查 HEAD 为本简报所在候选提交（启动消息给出完整 SHA），覆盖完整 base→HEAD，不能仅看主线总结。直接用户任务，无关联 Issue，不创建/修改 Issue。

用户授权可见 Sol 6.1 Medium/default 独审窗口，独立 worktree 固定 HEAD；只读，不安装、不运行/重跑测试、不写文件/Git/GitHub、不再委派。先核验 cwd/root/branch/HEAD/dirty/worktree/T3绑定/实际model/options，读 AGENTS README invariants、IP6E T06、IP6D §4.3/4.9/4.29/§5、相关 prebuild01/02、ADR005/006/007和Git流程；只展开必要资料。

目标：唯一 Gateway、显式 Capability→configured alias→provider/model，版本 Prompt 与调用前冻结的精确输入 snapshot/hash/ref；ModelResponse不是research/decision Authority；实际requested/actual身份区分、usage/token/cost UNKNOWN的诚实语义、本地执行latency、失败/归因、秘密边界、Fake确定性与T02必要集成。无真实Provider授权，只Fake工程闭环。不做动态路由/SDK/通用计费/外部对账/T07/T08，不因真实输入UNKNOWN阻塞本票。

两轴由本窗口自行完成：Standards（规则、架构/唯一Owner/路径、必要性与复杂度、秘密/日志）＋Spec（正式T06与用户边界、恢复/计费/身份/时间正确性、最小充分反例）。核对实际代码、迁移、测试和原始回执，区分“代码存在/测试/独立验收/用户价值”。不以数量或自述代替证据。

重点质疑：journal独立提交和publication本地事务之间的锁/租约/失败边界；Logical Request/Workflow Attempt/Provider call identity；unknown outcome不能假作失败/0费，Fake重算不等于真实exactly-once；input/prompt哈希与ref可复核且不可覆盖，secret拒绝与redaction分开；requested alias不能当actual；失败也保存可得metadata；未知adapter不获T02本地恢复授权；公开response只从已发布Model结果读取；Outbox无consumer声明；费用、底层、token、总耗时UNKNOWN；没有改旧迁移/源规格/治理规则过测试。

原始证据：t06-fixed-sha-checks.txt（受测c12ac09：静态/mypy/231 pure/15真PG/precommit均0）；t06-candidate-integration.txt（22dde5d：T06+T05真PG44 pass）；t06-r0-*（dirty开发中红灯与复验，保留失败，不宣称固定SHA）。src/migrations从22dde5d未变，c12ac09只加强T06迁移前真实行相等测试。完整差异含接口309d147、S01原样整合8c019c8、核心22dde5d、迁移测试c12ac09及文档证据。S01由DeepSeek在固定接口后仅fake.py/test_model_fake.py自然开发包，无主线接管重写；主线独立复跑。

交付：报告固定base/HEAD、完整变更路径、Standards/Spec分别结论、P1/P2/P3带文件行号及具体触发/影响/最小修复；无发现也报告限制/UNKNOWN。通过 t3_thread_send 主动回传主窗口 mcp:86bbe7ea-f6c0-4131-8440-a450f7775869 完整报告并停止。不要写报告文件（主线保存回执）、不要推送/合并/清理/归档。审查不是新开发包，不计模型开发包比例。
