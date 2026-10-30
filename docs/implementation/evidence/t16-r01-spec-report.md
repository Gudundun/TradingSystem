**Spec 结论：PASS_WITH_LIMITS。** 对本轮已采用的限定 TEST 范围，未发现可确认的规格缺失、越界行为或实现逻辑错误；本结论不代替 Standards、候选 CI 或 Premerge。

实际身份：平台已核为 codex／`gpt-6.1-sol`，本轮 medium；[本审查会话](<t3-thread://v2/37ccf30f-321a-441e-b13c-5cb64d355e13/thread:delegated-task:command%3Amcp%3Ac60b8cdc-4937-4f99-bc64-f781f6e1fd83%3Adelegate-task%3At16-r01-spec-20261030-01>)绑定指定 `t3-6fd7c51e` 隔离目录，分支 `t3/t16-spec-review`，首尾 clean。HEAD 精确为 `8b75fbecdb325d7c0cacb569f3922d4f0d242024`。

覆盖指定 base `ec54cb1d35ff98f4df3629a68c3a5a9a988b1f50` 至候选的完整 **3 提交、45 文件、4102 新增／11 删除**，包括源码、迁移、测试、交付历史及本票原始回执；已读取指定规则、正式规格、采用条款及前置规格核对原报告。

三类发现数：**(a) missing/partial＝0；(b) scope creep＝0；(c) 实现逻辑错误＝0；无 P 级发现。**

关键核对依据：

- **隔离与资格：** OPEN 和首次 Plan 共用 Run 资格锁，`assert_unused` 拒绝已规划历史 Run；授权提交／消费经 Portfolio 端口重验 path 与 CurrentState。旧 V0 保留历史读取，推进后不能产生新交易效果。对应 `portfolio/ledger/infrastructure.py:210–234,382–391`、`pcr/infrastructure.py:132–133,507–528`。
- **唯一权威与恢复：** 新 BOOK 重验 Execution exact Fill／费用及原日历；发布后沿冻结输入、Ledger、全局 receipt、State、T02 publication/outbox 核验恢复。未见恢复生成新资格或省略本域发布链的路径。对应 ledger `:121–181,330–363,427–442,576–640`；原 T14 effect identity 未变。
- **会计与纠错：** 原精度费用资本化、部分卖出分摊与清仓结余、原日历 T+1／UNKNOWN 均符合采用条款；CORRECT 无调用者金额，按原 Fill／Policy 追加冲销替代，迟到事实按经济时间完整重建。对应 `accounting.py:139–290`、`projection.py:107–208`、ledger `:471–497`。
- **原子性：** Ledger／State／receipt／CAS／outbox 同属 T02 事务，原提交前后 fence 保留；旧表、V0 DTO 和历史触发器未修改。

**测试全部复用，审核者未重跑。** 已核 r7 原回执 `122 passed / 208.40s` 与 precommit-r1 四项通过，早期失败分别保留。非零状态后续交易、正式 SELL 链及旧上游任意跨数据库时区重算仍未证明；完整 Linux exact-SHA CI 尚未运行。上述限制不作为本轮实现 bug，也不扩大为生产或 Merge 许可。

本轮未写文件、安装、测试、提交、远端操作或再委派；私人记忆仅用于审查流程索引，候选结论来自本轮核验。


