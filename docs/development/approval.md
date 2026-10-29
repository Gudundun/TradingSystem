# T13 SYNTHETIC/TEST 审批入口

用户已采用测试权限方案及5分钟上限。仅支持专用 PostgreSQL 18 TEST、正式 T12 Plan 和 SHADOW Genesis。不得用于真实权限、真实 AUTO 或交易。迁移0015新增展示回执；0016复用Governance增加ApprovalPolicy家族，并增加6张审批/授权历史表，bootstrap/health revision与业务表数87同步。实现与工程验收状态以T13交付及精确SHA回执为准。

在现有 TEST 环境和凭据注入方式下执行；秘密不得写进命令文件或输出：

```powershell
uv run --locked system approval-display --command-file <plan-ref.json>
uv run --locked system approval-display-status --command-file <display-ref.json>
```

首个文件仅含 `{"plan_ref":{"object_id":"<正式Plan ID>","version":"1"}}`；状态文件仅含 `{"display_ref":{"object_id":"<输出回执 ID>","version":"1"}}`。不能直接传自造 Plan。CLI 通过正式 PC&R Owner 验证发布DAG、精确引用、当前Plan版本、政策与期限；不会改写Plan或State。

第一条命令输出完整中文摘要（UTF-8、LF）并flush成功后，才保存展示回执并输出receipt。回执绑定完整Plan哈希、摘要文本哈希、内容寻址存储及本地OS principal。Windows通过系统目录的whoami.exe读取SID，POSIX读取effective UID；环境用户名和任意caller字符串不充当身份认证。该身份仅标识进程账号，不证明人为操作，也不赋予审批权限。

`CLI_STDOUT_FLUSHED` 仅证明输出通道完成；人是否看见保持UNKNOWN。自动化测试捕获真实CLI输出不是用户人工验收。输出失败不落回执；输出后数据库提交失败可能留下未关联输出/CAS对象，二者均无权限，不清理历史证据。重试产生新的展示回执，不能凭旧输出创造授权。

撤销或旧Plan不能用于新的当前展示；已留存展示可按历史模式核验原内容，历史读取不恢复今天的执行资格。CAS损坏、错版本或缺发布DAG拒绝读取。

## 测试权限与政策

`system approval-policy --command-file <policy-action.json>` 逐次操作现有Governance TEST生命周期，不是投资审批。注册文件字段为action=register、version、reason、parameters。parameters精确为provenance=SYNTHETIC_TEST、declaration=ADOPTED_T13_TEST_PERMISSIONS_NOT_REAL_AUTHORITY、local_principal（当前OS principal）及auto_allowlist。白名单成员仅三个完整引用plan_ref/action_ref/state_ref；StateRef.version必须int0，不得字符串化。不设置金额或风险自动阈值。空白名单允许存在，但所有AUTO检查均REJECT。

之后分别调用action=approve_test（version/reason）和activate_test（version/reason/expected_generation），响应head给出精确policy_snapshot_ref。注册/TEST批准不是人的真实政策签认。撤销使用revoke_test及expected_generation；新版本激活不改已受理快照，撤销阻断尚未发布授权与当前消费。

## 正式合成处置与授权

`system approval-human` 与 `system approval-auto` 使用不同CLI入口。命令JSON完整字段：

```json
{
  "contract_version": "approval.decide@1",
  "applicability": "SYNTHETIC_TEST_ONLY",
  "decision_id": "<UUID>",
  "path": "HUMAN",
  "plan_ref": {"object_id": "<Plan ID>", "version": "1"},
  "action_ref": {"object_id": "<精确PC&R Action ID>", "version": "1"},
  "state_ref": {"object_id": "<正式Genesis PortfolioRun ID>", "version": 0},
  "policy_snapshot_ref": {"object_id": "<已激活测试ApprovalPolicy快照>", "version": "1"},
  "display_ref": {"object_id": "<本账号实际展示回执>", "version": "1"},
  "disposition": "APPROVE"
}
```

HUMAN仅四种disposition：APPROVE/REJECT/DEFER/REQUEST_REEVALUATION。AUTO必须path=AUTO、display_ref=null、disposition=null，独立由白名单匹配产生APPROVE或REJECT，不伪造人选择。每次提交必须显式提供 `--command-file --key --max-attempts --elapsed-seconds --lease-seconds --backoff-seconds --limit`；这些预算是T02技术重试预算，不是授权有效期。状态及恢复使用 `approval-status --run-id`、`approval-resume --run-id --limit`。

受理时记录实际数据库动作时间、OS principal、完整展示/Plan/Policy。发布事务原子写入Decision、仅APPROVE的Envelope、publication/outbox；HUMAN和AUTO均不改Plan/State/目标。非APPROVE可审计历史Plan并提出重评，仍须当前有效测试权限；未创建重评工作流（下游票负责）。AUTO当前Plan或权限失效时阻断，白名单不匹配则正式REJECT。

Envelope为approval.authorization@1，绑定Operator、独立路径/Mode、PlanVersion、ActionRef/ActionScope/经济目标、PortfolioBaseState、精确ApprovalPolicy及建设政策。issued_at由所有锁取得后实际数据库时钟生成并规范为UTC；valid_from=issued_at，expires_at=min(issued_at+5分钟,Plan expiry)。不接受caller填写期限。上游UNKNOWN原样保留，real_execution_eligibility=UNKNOWN；仅TEST工程权限，不是实盘准入。

## 消费核验、撤销与恢复

`approval-check --command-file` 文件含decision_ref（version=1）和expected（完整plan_ref/action_ref/state_ref/policy_snapshot_ref/mode五键）。当前读取须重验政策、Plan版本/期限、原子发布、当前OS账号、绝对时间边界和撤销；API `ApprovalStore.authorize(transaction, decision_id, expected)` 在调用者事务内完成核验和撤销串行化。本票只暴露TEST资格，不生成Fill或Execution，不证明下游账本隔离或成交安全。

`approval-revoke --command-file` 文件仅含decision_ref、revocation_id、reason。仅原绑定OS账号可撤销；允许对过期/已撤销政策下的历史授权追加安全撤销审计，此操作缩减权限、不授予新权限。相同ID/原因重试返回原审计，冲突内容拒绝；不改写Envelope。历史状态可查不表示仍可消费。

`approval-audit --command-file` 文件仅含decision_ref，返回不可变原Decision与独立撤销事实。current_eligibility=NOT_EVALUATED；审计展示不替代approval-check。

T02只对精确已发布completion核验历史并补完成；撤销、过期或版本冲突后的未发布结果不能取得历史豁免。一次原子事务失败不留下半份Envelope；重复相同intake复用原动作/Decision，改内容或另用相同decision_id冲突。测试使用故障注入/重建适配器验证恢复，不冒充真实PROD灾难恢复或人的实际投资审批。
