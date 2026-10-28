# T08 R02 固定 SHA 复审上下文

本轮是新的独立只读审核，使用新的delegate，不send旧child续审。原始授权/规格/标准/重点反例完整保留在 [原始简报](t08-review-original-brief.md)，必须先全文阅读，及 [R01完整原报告](t08-r1-report.md)。固定base仍为 `7a40b964c71214d5e6683abec3295189f6ca76d1`，新HEAD由本轮delegate给出完整SHA，实际核对绑定、模型、起止clean及完整base差异。

R01受审80e329b，Standards PASS / Spec FAIL，唯一F1/P2：publish已提交但completion丢失后，Policy撤销使validate先失败，T02无法对账既有发布。主线认可，未提出未决异议，真实业务UNKNOWN不作缺陷。红灯实证 [t08-r1-red-revoked-recovery.txt](t08-r1-red-revoked-recovery.txt) 使用80e329b生产代码加新组合测试，1 failed/12.72s/exit1。修正固定4351b71仅Research.validate和一个组合测试，另为文档/原报告/红灯，不改T02、Governance、Model、DE、migration、依赖、schema或预算。

修正语义：validate在T02同事务/run围栏内查精确input_snapshot对应的正式Assessment/Publication，且completion相同。只有查到既有正式发布，才historical=True对完整冻结Context/Policy/模型/CAS再核验，供T02对账。没找到仍current资格；实际publish `_load`仍默认current。禁止用无条件historical放宽新发布。

固定 [4351b71复验原始回执](t08-r2-fixed-checks.txt)：67 passed（18 Research真实PG+30纯核验+19架构），Ruff/format/mypy/precommit全部exit0；组合测试既验证原Assessment身份恢复为SUCCEEDED、block清除、无新模型调用/Assessment/Publication/Outbox，也验证同Policy的另一未发布snapshot仍INPUT_INTEGRITY且无结果。代码没有绕过完整性校验；请重点确认跨任务/快照/完成身份不能误用历史资格，已发布输入损坏仍应拒绝对账。

新审核需检查完整base→新HEAD，重点核查F1关闭和新增影响。原始R01完整差异与未变有效证据可复用，但需自行确认树和实际diff，不只读主线汇总；两轴分别给结论，发现含文件行/反例/影响/最小修法，区分原回执阅读与本轮重跑。最多三项限制。只读、不安装/重跑/迁移/服务/写文件/GitHub/merge/watch/cleanup，不再委派。报告全文由主线保存，末行遵守PR/head/checks/reviews规则。
