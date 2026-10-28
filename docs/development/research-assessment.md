# T08 合成 Research Assessment

入口为 `system research-prepare / research-submit / research-status / research-resume`。
仅允许独立 PostgreSQL TEST 数据库，复用原本的 T02 Workflow、T04 Context、T06 Fake Gateway 与 T07 InvestmentScopePolicy。没有真实模型、来源抓取或自动补充研究。

## 最小操作顺序

1. 使用 T04 `financial-submit` 冻结一个精确 `context_ref`。它必须完全由已核验合成 Evidence 组成。
2. 使用现有 `GovernanceStore` TEST API 注册/批准/激活显式合成 Policy，经 T02 `governance.scope-check@1` 发布评估。主体必须精确为 `002594.SZ@1`，`as_of` 必须等于 Context 的 `requested_as_of`；必须 PASS。这不是用户真实投资政策或签认。
3. 准备 JSON 文件，字段见下。运行 `system research-prepare --command-file prepare.json`，将 stdout 的模型 Command JSON 保存到本地 `model-command.json`。这个操作只组装冻结模型输入，不调用 Provider 或发布 Assessment。
4. 用既有 `system model-submit --command-file model-command.json --key <唯一逻辑键>`，显式给出 `--max-attempts 3 --elapsed-seconds 600 --lease-seconds 30 --backoff-seconds 0 --limit 1`。模式为 `research_proposal`，仅本地 Fake 回声；ModelRun 对应的 Request ID 可在该命令的 Workflow `requests[0].id` 读取。
5. 创建 `assessment.json`：`{"model_request_id":"<上述 Request ID>"}`。运行 `system research-submit --command-file assessment.json --key <唯一逻辑键>`，使用同样四个执行预算和 `--limit 1`。
6. `system research-status --run-id <Research Run ID>` 返回正式 Assessment。`research-resume --run-id ... --limit 1` 先通过 T02 对账再恢复；同一逻辑键及输入幂等，不能用同一个 ModelRun 在另一键下重复形成 Authority。

`prepare.json` 示例，ID 和时间来自实际 TEST 输出，不接受 `latest/current`：

```json
{
  "context_ref": {"object_id": "<Context ID>", "version": "1"},
  "policy_evaluation_id": "<已发布 PolicyEvaluation ID>",
  "trace_id": "TEST-research-example",
  "synthetic_proposal": {
    "schema_version": "research.proposal@1",
    "claims": [
      {
        "evidence_ref": {"object_id": "<Context 内 StructuredEvidence ID>", "version": "1"},
        "field": "revenue",
        "slot": "current",
        "value": "0"
      }
    ],
    "missing_facts": [],
    "missing_explanations": []
  }
}
```

数字是 T04 的精确十进制字符串，布尔值保持 JSON `true/false`。支持 revenue/net_profit/adjusted_profit/operating_cashflow 的 current/prior/yoy，以及 unaudited/report_explanation 的 value。源披露文字仅标 `SOURCE_REPORTED_FACT`，不把公司说明转换为外部事实或因果结论。

## Authority 与恢复边界

Fake 的提案是人为控制的合成候选回声，用于验证拒绝路径，不能证明模型推理或证据验证。Research 从正式 Context 查到同一字段、期间、单位、精确值和页码/片段后生成事实陈述；不接受模型自由陈述，也不接受只附合法 EvidenceRef 的外部事实。重复候选不增加 Claim 数。

Assessment 保存实际 ResearchInputSnapshotRef、ContextRef、Policy Snapshot/Version/Evaluation、ModelRun/Call、Prompt/Route、as_of/cutoff、生成时间、Workflow/Request/Attempt 和 Trace。输入快照包含实际模型输入/输出、usage 与真实 Fake 身份，供精确只读重算。历史不按今天的 ActiveHead 或新 Context 替换；撤销阻断未发布任务，已发布历史仍可只读重放，不表示今天仍有执行资格。

Unknown 与零/false 不混同。Context 中同指标/期间的值或单位不一致、或上游标注冲突时不直接晋升；未知、被拒候选和冲突保留。无合法事实时 `INCONCLUSIVE` 是合法业务结果，Workflow `SUCCEEDED` 只表示已发布这一结果。

缺额外事实形成 `ContextExpansionRequest`，缺解释形成 `FollowUpResearchRequest`；请求有精确身份、原 Assessment/Context 引用和 `route=MAIN,state=PENDING`，随 Assessment 原子保存并进入 Research Outbox。**T08 不实现请求 consumer，不自动抓取、扩 Context 或调用下一任务。** 请求里的模型问题标为 `MODEL_QUESTION_UNVERIFIED`，不是事实。

迁移 `0008_research` 只新增四张 Research 表及历史保护触发器，空库与 0007 增量均支持重复升级。Result/Publication/Outbox 同事务；T02 继续负责租约与提交围栏。维护表锁在读取输入和生成时间前取得，时间用数据库工作时钟；中断后只对账本地确定性结果，没有真实外部效果重试权限。若发布已提交但完成回执丢失，恢复校验先在同一事务确认精确输入快照已有匹配的 Assessment/Publication，再按历史模式核验完整输入供 T02 对账；之后的 Policy 撤销不改写既有发布。没有既有发布或尝试新发布时，仍按当前资格拒绝已撤销 Policy。

仍有三项限制：只证明 SYNTHETIC/Fake 工程链，真实 BYD/Provider/政策签认/Gate A/Strict PIT/投资价值 UNKNOWN；只覆盖 T04 窄财务结构的逐字段投影，未实现通用语义蕴含、产业研究或 T09；Outbox 和补充请求持久发布，尚无下游交付证明。
