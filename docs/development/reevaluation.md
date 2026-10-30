# T15 TEST stale → Main → Decision → PC&R

本入口只用于 SYNTHETIC / TEST / SHADOW、既有单 BUY / Genesis v0。它没有自动投资判断、自动审批、反向交易、Portfolio 入账或真实业务准入能力。

`system reevaluation-submit` 接收一个显式新请求：`contract_version=main.reevaluation@1`、`applicability=SYNTHETIC_TEST_ONLY`、新 UUID `reevaluation_id`、精确 `execution_ref`，以及完整的既有 `decision`（T10 DecisionCommand）。PROPOSAL 携带精确 `construction`（T12 ConstructionCommand）；NO_ACTION 必须显式 `candidate=null`、`construction=null`。既有对象格式见 [Decision](decision.md)、[PC&R](pcr.md) 的实际契约/入口；准确字段以 `workflow/reevaluation_contracts.py`、`decision/contracts.py`、`pcr/contracts.py` 为准。

Main 从 Execution Owner 读取并校验原 publication/outbox、输入哈希、原 Envelope 和旧 PC&R Plan；不接受 caller 传入的 stale 原因、价格、历史资格或时间替换。只有 `REJECTED`、零 Fill、未消费且 reasons 集合恰为 `STALE_REQUIRES_REEVALUATION` 的首个 Action stale 事实可建立请求。重复原因可保留，混合到期/撤销/缺价/不可得等原因不进入本入口。普通输入完整性/技术失败由原 Workflow 保留，不转换成新重评。

原 Plan/Action/State/Mode effect 身份的首个不可变 stale 事实同时作为旧执行阻断依据，HUMAN/AUTO 路径和新请求 key 不能绕过；不自动撤销或改写原 Envelope。复用旧授权执行新 Plan/Action 的 exact binding 仍会失败。历史源只供核对事实；后续新请求仍由 Decision/PC&R 当前 admission/publication 检查，历史恢复不授予新资格。

新请求必须新 Decision ID；PROPOSAL 另须新 Plan ID、同 instrument / BUY / exact Genesis State，PC&R candidate_ref 必须精确指向新 Decision 的 `:proposal`。NO_ACTION 由 Decision Owner 检查其实际 Thesis 标的与原 stale Action 一致，不创建经济目标、Plan 或权限。用户显式提供新声明、Evidence/Thesis/Valuation/Policy refs 和期限，PROPOSAL 另提供 Market/ExpectedBaseVersion，不查询 latest，不自动放宽阈值。旧冻结 Policy 仍有效时可继续用其 exact 版本；撤销阻断新发布，新增 Policy head 本身不撤销旧版本。Plan head 已被替代通过明确的 PlanSuperseded 信号形成 stale；当前 Genesis 没有 State v1，本票不声称验证了未来 CurrentState 变更。

执行示例（所有预算由操作者明确填写）：

```powershell
uv run --locked system reevaluation-submit --command-file <new-command.json> --key <stable-key> --max-attempts <n> --elapsed-seconds <seconds> --lease-seconds <seconds> --backoff-seconds <seconds> --limit <ticks>
uv run --locked system reevaluation-status --run-id <main-run-id>
uv run --locked system reevaluation-resume --run-id <main-run-id> --max-attempts <same-n> --elapsed-seconds <same-seconds> --lease-seconds <same-seconds> --backoff-seconds <same-seconds> --limit <ticks>
```

Main 先发布不可变 REQUESTED 记录和 outbox，再保存下游 exact command、技术预算、稳定 intake key 和实际路由时间。相同请求/预算重试返回原路由；同源另建请求或不同内容冲突拒绝。每次最多执行 `limit` 次已有 T02 tick，无无限循环、后台 scheduler 或 Monitoring 自动触发。

Decision 完成后，Main 为尚未受理的**新 PC&R 请求**取得 DB 实际 cutoff，保存到不可变 PCR route，再调用 PC&R。输入 construction.as_of 是模板字段，实际新请求使用该路由保存的 cutoff；不是更新历史 Plan、Candidate expiry 或旧输入时间。重试不再次取 cutoff。PC&R 仍验证每个实际输入在该 cutoff 前可得、当前 ExpectedBaseVersion、Candidate expiry、Policy 和完整 DAG。

阶段间中断后使用同 run-id/预算续跑。已发布但丢 completion 先由 T02 对账原效果；已存 route 但丢派发以同 intake key 受理。状态输出分别显示 Main run、两个下游 run、精确 source 和最终 Plan。Main 的 REQUESTED 是不可变事实，最终 Plan 是 PC&R Authority。`new_authorization=null` 表示本编排没有创建授权，不替代对后续独立 Approval 状态的审计。

状态输出增加精确 `decision`、`business_completed` 和 `business_outcome`。Main 会校验 Decision 的 Owner 结果、路由哈希、原始实际受理命令、run 身份及生成时间都属于本次重评，不能把旧独立 Decision 冒充本次完成。NO_ACTION 的正式 Decision 完成后，`business_completed=true`、`business_outcome=NO_ACTION`，CLI 返回成功，且禁止建立 PCR route；历史核对不重新授予当前发布资格。PROPOSAL 只有 PC&R Plan 形成后才 `business_outcome=PLAN_FORMED`。尚未完成或当前输入被撤销时仍为 PENDING/阻断，不能伪装 NO_ACTION。

形成新 Plan 或正式 NO_ACTION 后停止；Plan 必须另走既有 Approval 才能产生新 Authorization，NO_ACTION 不产生 Plan/Authorization。T16 只读取 Execution FillFact/费用/Mode；本票不生成 LedgerEvent、Posting、CurrentState 或会计重建。Recovery 是恢复已提交效果，不是 Offline Replay；受控 TEST 时钟不证明真实历史 PIT、真实身份/AUTO、来源许可或投资价值。
