# T13 审批入口（部分工程，等待参数决定）

当前版本仅有 `approval.display@1` 展示闭环，尚无正式审批或授权签发。仅支持专用 PostgreSQL 18 TEST、正式 T12 Plan 和 SHADOW Genesis。不得用于真实权限、真实 AUTO 或交易。迁移 `0015_approval_display` 新增一张 append-only 展示回执表，bootstrap/health revision与业务表数81同步。

在现有 TEST 环境和凭据注入方式下执行；秘密不得写进命令文件或输出：

```powershell
uv run --locked system approval-display --command-file <plan-ref.json>
uv run --locked system approval-display-status --command-file <display-ref.json>
```

首个文件仅含 `{"plan_ref":{"object_id":"<正式Plan ID>","version":"1"}}`；状态文件仅含 `{"display_ref":{"object_id":"<输出回执 ID>","version":"1"}}`。不能直接传自造 Plan。CLI 通过正式 PC&R Owner 验证发布DAG、精确引用、当前Plan版本、政策与期限；不会改写Plan或State。

第一条命令输出完整中文摘要（UTF-8、LF）并flush成功后，才保存展示回执并输出receipt。回执绑定完整Plan哈希、摘要文本哈希、内容寻址存储及本地OS principal。Windows通过系统目录的whoami.exe读取SID，POSIX读取effective UID；环境用户名和任意caller字符串不充当身份认证。该身份仅标识进程账号，不证明人为操作，也不赋予审批权限。

`CLI_STDOUT_FLUSHED` 仅证明输出通道完成；人是否看见保持UNKNOWN。自动化测试捕获真实CLI输出不是用户人工验收。输出失败不落回执；输出后数据库提交失败可能留下未关联输出/CAS对象，二者均无权限，不清理历史证据。重试产生新的展示回执，不能凭旧输出创造授权。

撤销或旧Plan不能用于新的当前展示；已留存展示可按历史模式核验原内容，历史读取不恢复今天的执行资格。CAS损坏、错版本或缺发布DAG拒绝读取。后续人工动作需绑定实际展示回执、身份及精确政策，并在动作/签发/消费时分别校验；这部分尚未实现，需先取得测试权限与期限方案的明确选择。
