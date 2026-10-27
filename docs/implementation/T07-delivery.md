# T07 Minimal Governance 交付与接续

2026-10-27，直接用户任务，无关联 Issue。主写入者 Sol，实际 T3 窗口
[T07 主任务](t3-thread://v1/mcp:8e457375-0cdf-4297-bb0d-b9b76b1c79fa)，
codex/gpt-6.1-sol，reasoningEffort=medium，serviceTier=default。
cwd/root=`C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t07-minimal-governance`，
branch=`codex/t07-minimal-governance`，base/初始 HEAD/live main=
`fdc93a1bc108b209b51e5d445e84e08ec1760a95`，初始 dirty 空。
T3 绑定已读取，只有当前 T07 窗口；开放 PR 为空，无同名重复 worktree。

## 范围、授权与依据

用户授权本票独立分支/worktree、可见 S01/独审、编码测试、Commit/push/PR、范围内修复至独审结束等待 Merge。
不授权 Merge、归档清理、下一票、真实政策制定/生产激活、额外费用或真实交易。
唯一直接依赖 T02 已由 base 包含；T05/T06 真实部署 UNKNOWN 不阻塞本票。
已读本 base AGENTS、README、invariants、implementation README/final-spec/DAG/code-start，
IP-6E T07、IP-6D §4.16–17/4.28–29/4.33–34/§5、ADR005/006/007、Git/自主执行流程，
prebuild01/02 Owner/Contract/Admission/恢复及其 Governance 原文（会话规范摘录约9930–11135行）。
旧 Governance 来源中的 Decision owns Plan 已被 prebuild02 后到 PC&R Owner 替代，不复制旧 Owner。
T02 admission/capability/recovery/publication 实码已核对；T03–T06 仅复用相关边界经验。

允许路径：`src/trading_system/governance/**`、0007迁移、`tests/test_governance*` / `tests/test_policy*` /
`tests/fixtures/t07*`、本文与 `evidence/t07*`；必要公共 T02 admission 接缝、health revision/表数、开发说明最小适配。
0001–0006、源规格与旧证据只读。不访问/复制 E: 旧 dirty 工作区。

## 最小实现与验收

Governance 唯一写 PolicyFamily/Version/Snapshot/Evaluation/ActiveHead。
Typed Python Evaluator + 显式版本参数，不建 DSL、调度器、审批平台、投资执行或完整 Replay。
精确版本注册、追加生命周期/ActiveHead审计、expected-base 并发切换；Admission 在同一 DB 事务内冻结
实际 head 与业务输入，重复 intake 返回原冻结结果。执行/恢复只读该 Snapshot，不查询当前 head。
旧 evaluator 缺失、参数/CAS损坏阻断；评估保存输入/规则快照、hash、方法、判定和理由。
测试覆盖真 PG 空库/0006增量/重复迁移及旧身份、allow/deny/缺输入、冲突/CAS并发、
Admission切换竞争、旧Run恢复/精确再评估、新Run新head、原子发布/丢响应/lease、隔离与诊断。
“重放”仅指冻结输入+冻结参数+精确 handler 的确定性再评估，不声称后票完整历史 PIT Replay。

## 真实政策与 Unknown

`docs/投资政策声明.md` 中允许品类/排除项为 null。没有已签认真实 InvestmentScope 参数。
本票仅 TEST + `SYNTHETIC_TEST`，参数必须逐次显式给出；真实批准、签名/Owner、治理晋升及投资效果 UNKNOWN。
空值/未列范围不能默认为允许。运行成功、评估质量与业务判定分轴。
Outbox 若无消费者只声明持久发布。模型底层路由/实际参数、token/费用/可靠总耗时 UNKNOWN。

## 窗口与接续

计划自然开发包：Sol 主线接口/存储/并发/Admission/恢复；DeepSeek S01 纯确定性范围 evaluator 与局部测试。
先提交公共契约再以该 SHA 创建独立可见 S01，白名单仅 evaluator.py 与 test_policy_evaluator.py；
主线不触碰这两个文件。完成后读完整 diff、独立复跑并精确整合。候选 SHA 后创建独立 Sol 只读审核。
普通顶层关联窗口，不虚称原生父子；Codex 原生侧栏 UNKNOWN。当前质量=实施中，PR/独审尚未开始。

## 已实现入口与版本

主线接口 `cfcceee`；核心存储/Admission `da91e5f`；结果读取与竞争反例 `e347b8e`。
S01 [可见窗口](t3-thread://v1/mcp:7d163033-5d6c-4a3d-ae03-ea13289c8f50)，
实际独立路径 `C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t07-s01-scope-evaluator`，
branch `codex/t07-s01-scope-evaluator`，平台 model/options 为
magpie/auto/deepseek-v4.1-flash[1m] effort=high/thinking=true。
其 `34566a5d5fc4a18b85092b1c587e4a69fde9b897` 仅两份白名单文件，主线读完整 diff 后
原样 cherry-pick 为 `2bc3b86`，独立复跑目标+相关84 pass、全套strict mypy93 files、ruff通过。
未接管或改写 S01 两文件。S01 自修3轮均为测试定义/格式/注解；实现文件未因失败改动。
S01 全量测试误含未配置PG的旧票，37个fixture error与排除新文件基线一致，不能记全套通过；
本票主线另用实际私有PG18验证，不重复其无环境全套运行。

入口是 Python composition root（装配入口），本票没有新增 CLI 或后台服务：
`GovernanceStore(engine, cas, "TEST", {"investment-scope@1": evaluate_scope}, redactor)`。
先 `register` 显式版本/ScopeParameters/method，再 `approve_test`、`activate_test`，
每次 mutation 显式 actor/reason；这些是合成操作标签，不是人的签名。
`head()` 返回 generation、精确快照 Ref 和审计事件；`activate_test`/`revoke_test` 要求 expected_generation。
ACTIVE不可改参数；SUPERSEDED可显式恢复为新快照/新generation，REVOKED不可重新激活。
所有生命周期和切换审计在同一事务追加；审计/快照失败则切换不生效。heads是唯一可变当前投影。

把该实例注册为 T02 `governance.scope-check@1` LocalCapability，definition为`t07.investment-scope@1`；
用 `PostgresRuntime.admit_operation` 提交 ScopeInput 的JSON数据。注册Owner的freeze自动执行，
不能省略参数绕过，不能把缓存快照当新输入传入。Main在intake锁之后锁Governance head，
冻结PolicySnapshotRef和PolicyEvaluationContextRef，再原子提交Run/Request；Governance不跨写Workflow表。
重复intake比较原始输入，返回原Run，不重新解析今日head。运行只消费已冻结Ref；切换不修改旧Context。
执行时锁序run→head，激活只锁head；服务器时间由T02在锁后和实际发布末端核对lease。

`PolicyChecks` 公开只读 `result(evaluation_id)` / `reevaluate(evaluation_id)` / `head()`。
Result含精确PolicyVersion/Snapshot/Context/Evaluation Ref、输入与参数hash、方法、判定理由、Run/Request/时间。
`reevaluate` 只重新计算并比对原判定，不产生新权威业务结果或新执行资格。
SUPERSEDED旧版可继续旧Run；REVOKED阻断继续执行，历史只读再计算仍可复现原结果。
精确handler不存在、CAS字节/记录hash不一致、Snapshot成员或方法不一致均明确拒绝，不使用新规则兜底。
Outbox只做本地事务内持久发布，无consumer。回滚可能留下未引用CAS字节，不形成权威记录，不自动清理。
运行SUCCEEDED不意味着政策PASS；FAIL/INDETERMINATE是正常形成的业务判定，质量与实际投资价值另记。

## 固定版本检查与已知红灯

代码/测试固定SHA=`0237c23e7e9973afdb0a825748c0b5484eb00458`。
[原始检查回执](evidence/t07-fixed-sha-checks.txt)保留命令、SHA、退出结果：
ruff check/format、全套strict mypy（93 files）、262 non-integration、18 T07真PG测试、pre-commit均exit0。
PG测试含0006→0007已有T02实际历史行与旧表/列身份hash不变、重复升级、另一空库全链重复升级；
并在专用已迁移PG库中子进程运行既有T02全21项，断言21 passed。
不重做T03–T06全面验收；远端CI将按其既有配置运行整套检查。
17项首次PG预检亦通过，见[原始回执](evidence/t07-r0-pg.txt)，对应2bc3b86；它不覆盖后来新增的T02回归项。
首次固定检查在4d8cd2b因整合后evaluator导入排序红灯即停止，见[原回执](evidence/t07-r0-static.txt)；
主线0237c23只调整test_governance导入排序后完成上述检查，不改S01或业务行为。
主线未发生功能测试红灯；S01自修及无PG全套限制如前文。测试集群/秘密均在Git外，脚本结束只停止本次私有PG服务，保留目录和证据。

质量状态：工程实现与固定版本检查完成，独审和PR/最终SHA CI待完成。人工反馈/实际使用价值UNKNOWN。
封存文档提交须核对src/tests/migrations树与上述受测版本相同；不为纯文档追加重复跑同套测试。

## R01与远端CI表数修正

PR [#25](https://github.com/Gudundun/TradingSystem/pull/25) 已创建并关联主窗口，首次候选
`0a5e62a7d761a5cca7fe30604040769b34e4e90d`；未Merge。
[T07-R01](t3-thread://v1/mcp:8953c000-31d4-44ea-a69b-4a789ad5f73a)
实际codex/gpt-6.1-sol Medium/default、独立worktree/分支codex-t07-r01-independent-review，
普通顶层，起止clean与固定SHA一致；只读未安装/重跑/写入/再委派。
[原始最终报告](evidence/t07-r1-report.md)：Standards PASS、Spec PASS_WITH_LIMITS，范围内P0–P3均0。
该审核明确未核验实时CI，不把审核PASS转成远端测试通过。

首次[PR CI](https://github.com/Gudundun/TradingSystem/actions/runs/40502858530)真实FAIL：
379 pass/1 fail，旧`test_market_integration::test_empty_migration_and_reentrant`断言总表数35，
0007后实际44。主线漏了第二处表数同步，是集成覆盖遗漏，不是外部环境故障或S01能力问题。
[原CI失败日志](evidence/t07-ci-0a5e62a-failure.txt)与[本地同测试红灯](evidence/t07-ci-count-local-red.txt)保留。
仅将该旧测试预期改为44（35+9），未改业务实现、迁移或放松Owner/规范；
[本地绿灯](evidence/t07-ci-count-local-green.txt)证明同场景通过。

修正固定SHA=`874fee29e29c8b4819c10423f4e840c4ba6c0a4c`，
[固定SHA复验](evidence/t07-r2-fixed-checks.txt)记录完整唯一代码/测试diff、该真PG空库重复迁移测试、
ruff/format/strict mypy全部exit0。src/migrations与R01完全相同；tests仅上述一行预期/注释变化。
复用仍有效的262 pure/18 T07 PG/T02回归证据，不因这一行预期重复全部旧票本地验收。
新R02独审会以新的固定候选核对完整范围并复用R01未变实现审查，确认表数最小适配与测试树。
当前最终验收/最终SHA CI仍待完成，不能建议直接Merge。

## R02最终限定验收与封存

[T07-R02｜固定SHA独立复核｜Sol](t3-thread://v1/mcp:9d648b01-7d23-4667-b6f4-bdc368e8760d)
已完成并由主线读取完整平台回执及核对：[原始最终报告](evidence/t07-r2-report.md)。
实际codex/gpt-6.1-sol Medium/default，worktree/branch为codex-t07-r02-fixed-review，
起止clean与固定受审HEAD=`e531dc83c5dcec39634c22bef33ea3d793e9f40a`一致。
普通顶层关联，未编辑/安装/重跑/远端写入/再委派。
**Standards PASS、Spec PASS_WITH_LIMITS，P0/P1/P2/P3均0。**
R02确认35→44是必要且足够的表数同步，未删除/放宽断言，无实现/迁移/Owner变化。

主线实时API核实e531dc8的[PR CI](https://github.com/Gudundun/TradingSystem/actions/runs/40503652926)
和[push CI](https://github.com/Gudundun/TradingSystem/actions/runs/40503645993)均SUCCESS。
[原API回执](evidence/t07-ci-e531dc8.json)绑定SHA、步骤和URL；PR全套日志实际记录380 passed，
另包含DEV迁移/health和全部静态/pre-commit步骤通过。旧0a5e62a失败不被删除或改写。

受测修正874fee2与受审e531dc8的树：src=`ff62fce41f3684859ef48cb61263262a28c57f31`、
tests=`a2094c2861b7be28be1dd18514caa35186cfbd5c`、migrations=`e11198e1b902dc228c485592f25f110adecb24c3`。
最终封存只追加/更新T07交付、审核/CI回执和PR说明；提交后核对这三棵树以及pyproject/uv.lock与受审版本相等。
最终封存SHA的CI须按其自身SHA实时核验，在最终回复给出结果，不把e531dc8的绿灯挪用为新SHA绿灯。
未变代码/测试不再新开审核或重复本地全套；若最终CI出现新失败，继续范围内处理。

相比原governance预留目录，本票新增能实际运行的TEST版本化规则、原子Admission冻结、
ActiveHead并发控制、精确评估/读取/恢复及历史再计算闭环。工程实现/固定检查/独审已完成；
真实业务功能和使用价值不因此完成，真实Policy仍未启用。
当前无未处置的范围内工程发现；最多三项限制：真实政策/签认/生产晋升UNKNOWN；
Outbox无consumer且下游送达未证；只读精确再计算不等于完整PIT/修正事实Replay或投资价值。
在最终SHA CI成功且无新增发现的前提下，建议用户可Merge本TEST工程PR；本窗口没有Merge授权也不会执行。

自然开发包共2个：Sol主线1/2（50%），DeepSeek S01 1/2（50%）；本次CI修正计原Sol包，
R01/R02审核单列不入开发包分母。事后包数量不是贡献、token、时间或质量比例，不用于配额。
主线一次整合导入排序红灯、一次旧表数覆盖遗漏；S01三次局部测试定义/格式/注解自修，
无升级/接管/源实现重写，未观察到外部服务故障。底层路由/实际推理参数、Token、费用、可靠总耗时UNKNOWN。
总调度在开工、S01/接口、PR/候选、CI修正、R02与封存节点收到主动消息。
PR保持OPEN，实时main仍为原base；不Merge、不归档/清理、不启T08或下一票。

## 模型表现与下一任务分配建议（5行）

1. T04/T05局部fixtures、T06 Fake实现已有验收记录；T07在冻结接口后扩到纯确定性evaluator，S01原样通过主线验收，无接管重写。
2. T07 S01三次自修属测试定义/格式/注解，未证明复杂并发/恢复/真实政策能力；全量无PG运行的37 errors属于其环境范围误选，不算实现回归。
3. Sol主线T04/T05曾有锁等待/时间返工、T06漏路由映射、T07漏第二处旧表数预期；分别按实际证据记录，不能用模型名替代规格/集成检查。
4. 继续让Sol主导公共契约、ActiveHead并发、Admission/恢复与独审；DeepSeek承担已冻结接口后的清晰局部实现/测试包，按质量逐步扩大，不按比例分配。
5. 运行/审核通过不等于真实政策或投资价值；实际用量/费用UNKNOWN。本票结束即停止，后续任务须另有直接授权。
