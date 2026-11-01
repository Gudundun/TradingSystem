# T17-A SYNTHETIC/TEST 人工等待入口

此入口只为 HUMAN 保存“尚未选择”的精确审批请求。适用单用户 OS 账号、TEST 数据库与 SHADOW Portfolio；不证明真人已阅读，不赋予真实投资或交易权限。阶段版本、实际验证及缺口见 [T17-A 交付](../implementation/T17-A-human-wait.md)。旧 [Approval 入口](approval.md) 保持可用。

## 提交与重启查询

先按原入口展示正式 Plan，取得本 OS 账号的真实 `display_ref`。将以下文件保存为 UTF-8 JSON；所有 refs 必须来自对应 Owner，不能自造或使用 latest：

```json
{
  "contract_version": "approval.human-wait@1",
  "applicability": "SYNTHETIC_TEST_ONLY",
  "wait_id": "<新UUID>",
  "path": "HUMAN",
  "approval_contract_version": "approval.decide@1",
  "plan_ref": {"object_id": "<Plan>", "version": "1"},
  "action_ref": {"object_id": "<Action>", "version": "1"},
  "state_ref": {"object_id": "<PortfolioRun>", "version": 0},
  "policy_snapshot_ref": {"object_id": "<ApprovalPolicySnapshot>", "version": "1"},
  "display_ref": {"object_id": "<DisplayReceipt>", "version": "1"}
}
```

非零 State 的显式新版 `pcr.plan@2` 使用 `approval_contract_version=approval.decide@2`，并须与原 `approval.synthetic-replanning-opening@3` Policy 相容。旧版本不会因重启自动升级。

在已有专用 TEST 配置和安全凭据注入环境内运行：

```powershell
uv run --locked system approval-wait-submit --command-file <wait.json>
uv run --locked system approval-wait-status --command-file <wait-id.json>
```

查询文件仅含 `{"wait_id":"<输出的wait_id>"}`。提交返回稳定请求、完整冻结引用、`expires_at` 和 `WAITING`，此时没有 Approval action/Decision/Envelope，也没有 Workflow Attempt 或长期 lease。可以退出程序；以后用同账号、新进程查询同一身份。查询会核当前资格，必要时追加 `INVALIDATED` 及原因。完整性/基础设施错误报失败，不当作批准。

`expires_at` 来自原 Plan 的明确截止；等待不延长 Plan/Action/Policy。等待时间不使用已签 Authorization 的五分钟规则。重复提交相同内容返回原请求；同 Run/Plan/Action/账号换 wait UUID 也不会产生第二个独立等待。改 Policy/display/State 不能覆盖旧请求。

## 明确处置与恢复

处置文件仅含：

```json
{"wait_id":"<原wait_id>","disposition":"APPROVE"}
```

disposition 沿用 `APPROVE / REJECT / DEFER / REQUEST_REEVALUATION`；后两者是明确处置，不代表仍在等待。提交时显式传入原 Workflow 技术执行预算：

```powershell
uv run --locked system approval-wait-dispose --command-file <disposition.json> --max-attempts <n> --elapsed-seconds <seconds> --lease-seconds <seconds> --backoff-seconds <seconds>
uv run --locked system approval-resume --run-id <返回的workflow_run_id> --limit <n>
uv run --locked system approval-status --run-id <同一workflow_run_id>
uv run --locked system approval-wait-status --command-file <wait-id.json>
```

预算参数控制原 Workflow 重试，不是业务等待期限或投资授权期限。dispose 只原子受理并返回 `SUBMITTED` 与原 Workflow run ID；执行用原 `approval-resume`。只有明确 APPROVE 且在受理与发布时满足当前资格，原 decide 才能产生精确 Authorization。等待关闭与原审批 action 冻结同事务提交，失败回滚；重复处置保存同一 intake/command/预算，异内容冲突。

SUBMITTED 之后即使进程退出，也不重新作选择。用原 run ID 恢复；已发布结果只按原 publication 对账。后来的过期/撤销不抹除合法历史，历史可读也不表示现在可消费。状态为 APPROVE 或 Workflow SUCCEEDED 仍须区分授权存在、当前有效、实际成交和账务效果。

## 取消 pending 与撤销已签授权

取消文件含 `wait_id`、新 UUID `cancellation_id` 和非空 `reason`：

```powershell
uv run --locked system approval-wait-cancel --command-file <cancel.json>
```

仅原绑定 OS 账号能取消 pending 请求。取消是未决请求关闭事实，与处置原子互斥，不产生 Authorization。相同 cancellation ID/原因重试返回原记录；不同内容冲突。原权限后来撤销时仍可安全缩减自己的 pending 等待。

SUBMITTED 后不能用 cancel 改写审批历史；仍在执行时用原 Workflow 状态/恢复核实。已签 Authorization 必须按原 `approval-revoke` 操作追加撤销事实，原 Envelope、Decision 和等待记录保留。
