Act as the review sub-agent for this task.

独立只读审核；你未参与本阶段实现，不得再委派、写仓库/提交/推送/PR/清理/归档或发送其他会话消息。此任务是非零 PortfolioState 再规划兼容阶段，不是T17。主执行Sol，用户授权完成契约/限定实现测试/实现外双轴/PR/Premerge后等待Merge，不新增Ticket、不改T01-T24。
平台已准备隔离worktree，不自行创建/切换checkout。亲核cwd/root/branch/HEAD/dirty/平台projectWorkspaceRoot/实际worktree绑定，不冒称空字段绑定；预期输入HEAD=e5a5328878061e2c6aa79bff86e8af1d4bad8b70，base=94cc8aa63b131d7880de3b375974eaeace06e6a2。不匹配则停止相依审查。唯一可写范围为主clone+平台隔离及已授权D:\TradingSystem_Development\nonzero-state-runtime-20261030；本审查保持只读，测试优先复用有效证据，不读写旧E目录或任何T09-T16历史checkout，不接触凭据。
完整差异命令：git diff 94cc8aa63b131d7880de3b375974eaeace06e6a2...e5a5328878061e2c6aa79bff86e8af1d4bad8b70；完整提交：fc08df9 契约冻结、2946eda DeepSeek原字节计算包、2065238 跨模块WIP、e5a5328 事务/共享Policy读锁及真实验证。必须覆盖全部完整范围，不只最后提交、不只摘要。
直接Spec原文：docs/implementation/evidence/nonzero-direct-task.md（含原始任务和运行目录采用）。六契约/采用/原失败/验证/模型归属：docs/implementation/nonzero-state-replanning.md；使用入口 docs/development/nonzero-replanning.md。无关联Issue，Issue专属项N/A；不要运行setup或造Issue来满足技能。
亲读当前AGENTS.md、README.md、invariants.md、ADR-005/006/007、GitWorkflow、project-coordination、IP-6D正式原文相关PC&R/Portfolio/Approval/Execution/事务PIT部分、prebuild02及OperationalContext/Authorization冻结来源；T16交付只作索引，必须亲查改动实际源码/协议/原测试/迁移与原始回执。
关键链必须是实际Owner Genesis/OPEN→新版本含费首次BUY→真Fill/Ledger/V1→D&E合法mark/Portfolio Snapshot→新独立DecisionProposal→新PC&R Plan→再Approval/Authorization→第二Fill/Ledger/V2→全Ledger rebuild。不能手改State/直写Ledger/复制Fill/复用批准/伪造T15 stale；仅单标的BUY SYNTHETIC TEST SHADOW。检查市值非成本、权益=确认现金+市值、含费10%/90%和真实lot/tick、未知/在途拒绝、State/Plan并发、原Fill唯一/CAS/path/mode、旧JSON/hash历史兼容、opt-in版本、PIT/Owner、不必要复杂度。
现有真实证据彼此分批：chain-r4 2pass首正式链；owner-r5原并发死锁FAIL；owner-r6 3pass Run fence初修+迁移；legacy-pg-r0 15pass但锁修复前已启动不可当最终锁完整证据；fence-r7 6pass/10deselected预检+T13/旧CAS/去重；policy-lock-red 1fail最小反序读锁死锁；policy-lock-green 1pass仅反序；integrated-r8 11pass/141.33s当前组合：反序共享读取+撤销阻断/提交后撤销，HUMAN/AUTO两次BUY，UNKNOWN/占用/待入账拒绝，并发旧规划/V2回滚/丢完成/去重/错引用无新增Run锁/模式拒绝，109表完整历史迁移/health/reentry，T13时间+Portfolio Governance。unit-r3 1066pass/337deselected；precommit-r0四项pass。对应原始txt均在同evidence目录。不要把这些相加当一次全量。可以复用仍适用证据；如需补测，明确新跑/复用/未验证边界，不运行无关整库回归。新SHA完整远端CI、PR、Premerge尚待主执行完成，不能先宣称它们成功；正常流程待办与源码发现分开。
返回独立本轴结论（不预设PASS）、固定base/head、完整覆盖情况、发现ID/严重性/文件行证据/最小修复、测试证据适用性与UNKNOWN、首尾dirty与改动路径（应无）。无可靠遥测的底层模型/Token/费用/耗时UNKNOWN。简洁，主要发现约400词以内；必要时补充证据映射。
你只做Standards轴，依code-review技能语义：检查每个相关文件/hunk对当前仓库书面规范的违反，引用规范文件+具体规则；硬规范与heuristic分开。重点真实Owner/事务/PIT/不可变历史/版本与日志关联/保护范围/恢复资格，不以个人风格替代项目规范。不要因测试成功自动判通过，也不要把T17/真实生产缺项列为本阶段必须实现。
Fowler smell baseline（全是 judgement calls，不能当硬规范；仓库规范优先，跳过工具已强制的项目）：
- Mysterious Name — a function, variable, or type whose name doesn't reveal what it does or holds. → rename it; if no honest name comes, the design's murky.
- Duplicated Code — the same logic shape appears in more than one hunk or file in the change. → extract the shared shape, call it from both.
- Feature Envy — a method that reaches into another object's data more than its own. → move the method onto the data it envies.
- Data Clumps — the same few fields or params keep travelling together (a type wanting to be born). → bundle them into one type, pass that.
- Primitive Obsession — a primitive or string standing in for a domain concept that deserves its own type. → give the concept its own small type.
- Repeated Switches — the same switch/if-cascade on the same type recurs across the change. → replace with polymorphism, or one map both sites share.
- Shotgun Surgery — one logical change forces scattered edits across many files in the diff. → gather what changes together into one module.
- Divergent Change — one file or module is edited for several unrelated reasons. → split so each module changes for one reason.
- Speculative Generality — abstraction, parameters, or hooks added for needs the spec doesn't have. → delete it; inline back until a real need shows.
- Message Chains — long a.b().c().d() navigation the caller shouldn't depend on. → hide the walk behind one method on the first object.
- Middle Man — a class or function that mostly just delegates onward. → cut it, call the real target direct.
- Refused Bequest — a subclass or implementer that ignores or overrides most of what it inherits. → drop the inheritance, use composition.
