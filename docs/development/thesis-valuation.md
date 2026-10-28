# T09｜Thesis 与 Valuation 合成工程入口

仅SYNTHETIC TEST。采用边界见[决定记录](../decisions/T09_估值语义澄清_20261028.md)，版本、验收与失败见[T09交付](../implementation/T09-delivery.md)。本入口不使用真实模型/行情/假设，不输出每股价格或安全边际，真实BYD/StrictPIT/政策签认/投资价值UNKNOWN。

实际路径：新合成PDF显式“金额币种：CNY” → 正式RAW intake → T04显式`extractor_version=byd-text-pdf@2`抽取与核验 → FrozenContext精确成员 → T07 Policy与T06本地Fake候选 → T08新版精确currency及net_profit/current Claims → T09实际Thesis/Requirement → 估值执行及Result提交 → 独立finalize提交Branch。

旧抽取命令缺extractor_version仍按@1；旧model-input@1、Research Method@1及Assessment@1重放不新增currency。v2文档级金额币种有源page/start/end/quote，金额与币种必须来自同exact EvidenceRef。缺失币种、仅有“元”、不支持币种、单位不明、冲突、零或负数均没有数值Result，不自动BNE。币种不换算。

Thesis输入JSON要求：

```json
{
  "provenance": "SYNTHETIC_TEST",
  "thesis_id": "TEST:unique-thesis-id",
  "assessment_ref": {"object_id": "actual-published-assessment-id", "version": "1"},
  "actor": "TEST:synthetic-operator",
  "hypothesis": "SYNTHETIC unverified test hypothesis",
  "requirement": "REQUIRED",
  "requirement_reason": "Explicit synthetic test-case requirement",
  "basis_refs": [{"object_id": "actual-consumed-structured-evidence-id", "version": "1"}]
}
```

Ref为运行后实际返回值，示例占位符不能直接作为证据。必要性可为REQUIRED/NOT_REQUIRED/UNKNOWN_REQUIREMENT，均须显式actor/非空理由/实际消费依据；声明truth=UNVERIFIED，不自动形成真实Thesis有效性、可用性或投资结论。当前只支持每个新thesis_id的业务版本1，后续修订不可覆盖旧版本。

估值执行JSON要求：

```json
{
  "provenance": "SYNTHETIC_TEST",
  "thesis_ref": {"object_id": "actual-thesis-id", "version": "1"},
  "requirement_ref": {"object_id": "actual-thesis-id:requirement", "version": "1"},
  "profit_ref": {"object_id": "actual-consumed-evidence-id", "version": "1"},
  "bne_assertion": null
}
```

仅本次采用的`synthetic-net-profit-product@1`、`synthetic-dimensionless-multiple-10@1`及`TEST_BASE@1`，实际输入快照显式保存倍数10及无量纲语义，不建可配置业务方法层。REQUIRED且合格正数VALUE才执行计算并提交同单位同币种“合成总股权价值”。CONTROL Workflow成功不等于估值业务完成；UNKNOWN/NOT_REQUIRED记录NOT_RUN，不造Branch/Result/model run。

BNE仅把bne_assertion改为受控对象：assertion_ref业务版本1、kind=`SYNTHETIC_OPERATOR_ASSERTION`、statement准确为“本测试案例在指定Method/Scenario下业务上不可估值”、actor、非空reason、实际assessment_ref/evidence_refs、上述method_ref和scenario_ref。应用核验绑定并保存版本化声明及实际输入；不由失败、缺数据或任意其他文字触发。该声明仅TEST业务依据，不能证明真实不可估值。

通过独立外部TEST runtime注入配置后调用（路径/Ref均换成实际值）：

```powershell
uv run --locked system thesis-submit --command-file $thesisJson --key $thesisKey --max-attempts 3 --elapsed-seconds 600 --lease-seconds 30 --backoff-seconds 0 --limit 3
uv run --locked system thesis-status --run-id $thesisRun
uv run --locked system thesis-resume --run-id $thesisRun --limit 3
uv run --locked system valuation-submit --command-file $valuationJson --key $valuationKey --max-attempts 3 --elapsed-seconds 600 --lease-seconds 30 --backoff-seconds 0 --limit 3
uv run --locked system valuation-status --run-id $valuationRun
```

从返回artifacts取得实际execution_ref；数值Result已提交且可从另一连接读取，或BNE声明已实际核验后，才可新建finalize JSON `{"execution_ref":{"object_id":"实际执行ID","version":"1"}}` 并运行：

```powershell
uv run --locked system valuation-finalize --command-file $finalizeJson --key $finalizeKey --max-attempts 3 --elapsed-seconds 600 --lease-seconds 30 --backoff-seconds 0 --limit 3
uv run --locked system valuation-finalize-status --run-id $finalizeRun
uv run --locked system valuation-finalize-resume --run-id $finalizeRun --limit 3
```

执行和finalize是不同Workflow/事务。FORMED Branch引用已提交Result；BNE Branch的ResultRef为空。失败留下真实T02 Attempt/诊断，不成为完成Branch。重复相同key不重复发布；不同key也不能为同execution提交第二个Branch。提交后completion丢失先对账，不重新执行；Policy撤销后的既有历史可读，未提交执行或新的finalize仍须当前资格，不借历史资格发布。

所有Thesis/Valuation Authority与Outbox append-only；Outbox未实现下游consumer，不宣称送达Decision。输入诊断API仍可用，见[原只读入口](thesis-input-inspection.md)。不Merge、不清理资源、不启动T10。
