**T15 R03 Spec：PASS_WITH_LIMITS（在下述限制内通过）。**固定 HEAD `8953f9b69979d4d5e5632e6920234847a44776f6` 上，missing/partial **0 项**、scope creep **0 项**、实现错误 **0 项**；无新增需列 P 级的 Spec 发现。本次确为修正测试的数据库时区前提，未改变业务语义、放宽恢复资格或精确时间比较。**此结论不表示新 SHA CI 已通过，也不构成 Premerge 完成。**

**实际身份与审查覆盖。**已亲核 cwd、Git root、Git worktree 与平台会话绑定一致：

- 路径：`C:\Users\tanghulu\.t3\worktrees\T15-20261029-222000\t3-6876f1e0`
- 分支：`t3/t15-r03-independent-review`
- HEAD：`8953f9b69979d4d5e5632e6920234847a44776f6`
- base／实际 merge-base：`c93d8d1cb86515263b73e8486269027ac51f6344`
- 首尾工作区均干净；平台回读确认本会话为独立审查子会话，绑定上述分支和目录：<t3-thread://v2/37ccf30f-321a-441e-b13c-5cb64d355e13/thread:delegated-task:command%3Amcp%3A27b4236c-77a2-4c1c-988f-200e6523cb7a%3Adelegate-task%3At15-r03-spec-20261030-01>。

完整任务范围为 **7 提交、60 文件**，对应：

```text
git diff c93d8d1cb86515263b73e8486269027ac51f6344...8953f9b69979d4d5e5632e6920234847a44776f6
```

覆盖方式是复用 R01／R02 未受影响的完整覆盖，加本轮亲查两段全部增量及受影响原路径：

| 范围 | 本轮处理与结论 |
|---|---|
| base → `c32b5df`，5 提交／52 文件 | 已读 R01、R02 两轴全部原简报与原报告，包括原 P2、Standards 与 Spec 的不同判断、修复及关闭依据；复用其未受影响覆盖，并重新打开相关 Owner 源码与原测试 |
| `c32b5df..2e12ed6`，完整 5 文件 | 四份 R02 简报／报告及交付记录；未扩大规格、授权或验收声明，未把文档 HEAD 写成受审 SHA |
| `2e12ed6..8953f9b`，完整 6 文件 | 1 个测试文件、交付记录及 4 份 CI／红绿／precommit 回执；全部检查 |
| `c32b5df..8953f9b` 的运行实现 | Git 路径差异确认 `src/`、迁移、`scripts/`、依赖文件、CI 配置均未变化；测试变化仅为 `tests/test_reevaluation_integration.py` |

已读取本 checkout 的 AGENTS、README、invariants、Git Workflow §5／§6.1、ADR-006、IP-6D §4.12／§4.22／§4.23、开发入口与交付最新失败段。无关联 Issue，以直接用户任务作为范围来源。私人记忆仅用作定位索引，结论依据当前 Git、源码和原始回执。

**时区修复的 Spec 判定。**

1. **同一未来时刻保持不变。**[测试时钟实现](C:/Users/tanghulu/.t3/worktrees/T15-20261029-222000/t3-6876f1e0/tests/test_reevaluation_integration.py:54)仍取 `h.target + 3 秒`。`publication_clock` 从传入的真实事务连接读取 `clock_timestamp()`，仅取得其 `tzinfo`，返回 `now.astimezone(database_now.tzinfo)`。时区转换保留同一时间点；查询得到的当前时间没有成为发布时刻。旧 Candidate／Decision expiry、Plan、Authorization、既有记录与时间戳均未因本次修改而调整，TTL 未延长。

2. **严格比较和发布资格原样保留。**[Decision 原比较](C:/Users/tanghulu/.t3/worktrees/T15-20261029-222000/t3-6876f1e0/src/trading_system/decision/infrastructure.py:243)仍重建结果并逐值比较，失配仍抛 `Decision/Proposal replay mismatch`；PC&R 的 exact replay 比较也未改。Decision 新冻结／发布继续执行当前 Policy、expiry、证据与输入时间检查。Main 的历史读取仍只核已发布因果；[原撤销阻断测试](C:/Users/tanghulu/.t3/worktrees/T15-20261029-222000/t3-6876f1e0/tests/test_reevaluation_integration.py:558)继续要求未发布 NO_ACTION 在当前 Policy 撤销后保持 `INPUT_INTEGRITY/PENDING`，没有利用历史读取获得新发布资格。

3. **四组合经过真实 Owner 链，各自使用新 TEST 库。**[新增参数化测试](C:/Users/tanghulu/.t3/worktrees/T15-20261029-222000/t3-6876f1e0/tests/test_reevaluation_integration.py:583)覆盖 UTC／Asia-Shanghai × PROPOSAL／NO_ACTION。复用的 [isolated_research fixture](C:/Users/tanghulu/.t3/worktrees/T15-20261029-222000/t3-6876f1e0/tests/test_valuation_integration.py:72)为每例独立 provision、迁移并创建引擎；ResearchHarness 构造阶段没有创建这条业务链的 Owner 事实。checkout listener 在 `setup()` 前注册，因此初始 Plan／授权、stale 事实与新 Decision／PC&R 均在指定会话时区下形成。测试明确检查实际 TimeZone、正式业务完成、分支结果和旧事实零 Fill；`finally` 移除 listener，fixture 只停止该测试进程并保留外部证据。这证明两种**初始会话设置**的兼容性，没有证明已有上游历史原地切换时区后的恢复。

4. **原业务与隔离边界继续成立。**本次未删除或放宽原测试，没有新增 skip／xfail。原 Plan／State 不变、新 Plan 无授权、旧授权不能绑定新 Action、精确 State／TEST SHADOW Mode、并发唯一结果、发布后丢 completion 恢复等断言保留。NO_ACTION 仍须本次新 Decision 的精确因果绑定，完成后零 PCR route／新 Plan／新授权；PROPOSAL 仍须新 Plan 形成才完成。相应证据见[原正向与历史保留测试](C:/Users/tanghulu/.t3/worktrees/T15-20261029-222000/t3-6876f1e0/tests/test_reevaluation_integration.py:111)、[恢复测试](C:/Users/tanghulu/.t3/worktrees/T15-20261029-222000/t3-6876f1e0/tests/test_reevaluation_integration.py:324)及[NO_ACTION 完成测试](C:/Users/tanghulu/.t3/worktrees/T15-20261029-222000/t3-6876f1e0/tests/test_reevaluation_integration.py:455)。

**原发现、失败与验证分开保留。**R01 在 `67bf30b` 的 NO_ACTION 缺口 **P2／需整改**继续有效；R02 在 `c32b5df` 的业务关闭依据仍成立，本次未破坏。原 Standards PASS 不能覆盖原 Spec P2，P2 关闭也不能等同 CI 完成。

本轮读取了 CI 失败摘录，并从主 clone 的完整原日志核对 13 项失败及两个恢复断言现场。旧 `2e12ed6` PR CI **40977554209** 的结果仍为 **13 failed／1207 passed，972.01 秒**：11 项直接 replay mismatch，另两项恢复／完成断言失败；后续 DEV health／precommit SKIPPED。Push **40977546874** 的 FAIL 由当前交付记录保留，本轮未重新查询其远端原 run。R02 复用本机证据漏掉平台时区前提的事实保留，不能称零返工。

验证均为**读取原回执并结合源码复核，本审未运行测试**：

- [UTC red](C:/Users/tanghulu/.t3/worktrees/T15-20261029-222000/t3-6876f1e0/docs/implementation/evidence/t15-ci-timezone-red.txt:1)：1 failed／21.54 秒，旧时钟行为在全新 UTC TEST 库重现相同 Decision/Proposal 错误。
- [修复 green](C:/Users/tanghulu/.t3/worktrees/T15-20261029-222000/t3-6876f1e0/docs/implementation/evidence/t15-ci-timezone-green.txt:1)：4 passed／114.29 秒，22 deselected；四次独立 provision／迁移／停止回执可见。
- precommit 原回执四项通过。旧 112、T15 集成 17 项分轮覆盖、NO_ACTION 相关分批验证、Fill 17、迁移相关 39＋1按影响复用；未累加为同轮全量通过。尤其原 CI 失败的恢复／并发用例，**本地新增四项绿灯不等于已逐项重新运行并通过**，其新 SHA 平台结果仍须由 CI 提供。

**适用限制与交接。**本轴没有新增整改项；剩余限制为：

1. 仅 SYNTHETIC／TEST／SHADOW、单 BUY、Genesis v0。已有上游历史跨时区恢复、Strict PIT、完整 OfflineReplay、真实许可／政策／身份 AUTO、真实业务与投资价值仍未验证。
2. 本次仅执行只读源码、Git 与证据复核，没有独立重跑测试。新四组合证明修复方向及对应场景，不能替代当前 SHA 的完整 CI。
3. [PR #37](https://github.com/Gudundun/TradingSystem/pull/37) 在交付输入中仍为 Draft；**本轮未查询其当前 checks、live main 或冲突状态**，这些实时状态保持未查／UNKNOWN，尚不能输出“可申请合并”。

本审无再委派、文件修改、Commit、远端写入、依赖安装、写入型测试或 watch。下一可见成果应由主执行取得 **`8953f9b69979d4d5e5632e6920234847a44776f6` 对应 CI 结果**，再按 Git Workflow §6.1 完成实际 Premerge 核对；本报告不授权 Merge、T16、清理或归档。
