# T02 测试工作流复现

仅 DEV/TEST 本地 PostgreSQL，使用 T01 的外部秘密文件与安装步骤。不要把凭据复制进仓库。下面 `$runtime` 指向本次独立运行目录，示例参数仅是合成测试配置，不是投资、生产或费用政策。

```powershell
$runtime = 'C:/Users/tanghulu/.local/share/tradingsystem-t02/runtime-v2'
uv sync --locked
uv run --locked python scripts/with_local_env.py --root $runtime --environment TEST -- uv run --locked alembic upgrade head
uv run --locked python scripts/with_local_env.py --root $runtime --environment TEST -- uv run --locked system workflow-test --key demo-001 --value 7 --max-attempts 3 --elapsed-seconds 300 --lease-seconds 10 --backoff-seconds 2 --limit 3
```

诊断日志写入 stderr（标准错误流），含命令、trace_id、耗时、失败类别及已知 Run/Request/Attempt 身份，经过既有 SecretRedactor 脱敏；不输出异常正文。stdout（标准输出）保留机器可读结果。

命令输出 Run ID、两个 Request ID、Attempt 数量、稳定 completion identity 与精确 result_ref。成功退出 0；尚未完成或处理器阻断退出 2；技术错误退出 1，只输出错误类别。第一次发布值 7，第二步依赖第一次已发布引用，发布 49。结果是合成测试 fixture（测试支架），不属于任何投资领域 Authority。初始输入、环境、定义和显式执行预算被固定保存；重试只增加 Attempt。此例不涉及 PIT、投资 Policy 或业务 Current，不能据此宣布它们已验收。

相同 `--key` 及相同参数返回原 Run；同 key 异参数报 WorkflowConflict。`--limit` 是本次命令最多执行的步数，不是持久重试政策。CLI 没有后台定时循环，退避未到会退出，下次启动重新读取持久条件。

```powershell
# 把 <run-id> 替换为实际输出；同样通过 with_local_env.py 注入。
uv run --locked system workflow-status --run-id <run-id>
uv run --locked system workflow-resume --run-id <run-id> --limit 3
uv run --locked system workflow-recover
uv run --locked system workflow-deliver --limit 100
```

上述四行须在外部已注入 TEST 配置的进程运行，或逐行加上首例的 with_local_env 前缀。recover 会扫描所有非终态 Run，恢复原身份，先查发布再处理租约；没有对外查询/交易/模型副作用。实际领取和发布使用 PostgreSQL 获取行锁后的服务器时间，不信任调用者携带的旧时间。测试专用固定时间入口仅允许 TEST，不由 CLI 暴露。旧租约过期后不能发布或续租。已发布但未完成控制关联时，启动扫描补齐关联；未提交的本地事务在隔离锁内确认无 publication 后才允许新 Attempt。

Outbox（事务事件出口）与测试结果/publication 在同一事务提交。测试消费者的 receipt（持久消费凭证）去重，投递和确认有独立提交边界；至少一次投递，不保证网络 exactly-once。显式 limit 约束每轮投递。只有本地测试消费者已安装，不接邮件、消息或外部系统。

SIGINT（Ctrl+C 中断信号）停止下一次领取，已完成事务保留；极短本地操作会在当前 tick 内收尾。硬退出则在租约到期后恢复。没有取消审批、外部未知副作用处理器、完整 Scheduler/Catch-up 或业务 handler；缺旧定义/操作会阻断。这里的测试定义 `t02.local-square@1` 不会静默切到新定义。后续业务能力须在对应票内增加公开入口/适配器并沿用控制身份与恢复约束。

增量迁移新增 5 个 workflow 控制表和 4 个 platform 合成支架表，不改 T01 历史迁移。降级明确拒绝自动删历史，若未来确需回退须单独制定迁移方案。新结果不可通过 Runtime API 覆盖。数据库管理身份的任意手工 SQL 不是本次 API 的安全沙箱。

完整检查沿用 `scripts/verify_bootstrap.py`；从新空数据库执行时设置 TS_EXPECT_EMPTY_DB=1，已有库不设。专项入口为 `pytest -q tests/test_workflow.py tests/test_workflow_policy.py`。真实 PostgreSQL、实际子进程硬退出、事务中断、重复投递和服务器时间隔离都有测试；合成故障只操作专用 TEST 记录并保留证据，不接生产。当前只建立 T02 最小链，未覆盖其他 V1 业务、生产恢复或投资能力。
