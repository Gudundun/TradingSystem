# R02 原始可见窗口完整协调回执

来源：[T06-R02｜F1修复独立复核｜Sol](t3-thread://v1/mcp:4657736b-5384-49cc-9a30-b2b9b2e28039)
固定审核 HEAD：12dc8e47aca2b1c7b9a2f42592445116004b807c；平台 activity position18 的 t3_thread_send.input.message 完整原文，主线保存，不改审查结论。

T06-R02 独立只读复核原始回执

结论：Standards=PASS；Spec=PASS_WITH_LIMITS（仅已授权的 Fake 工程范围）。原 P2 F1 已关闭；本轮新增 P1=0、P2=0、P3=0。没有需主线修复的新发现。该结论不代表真实模型接入、业务效果、远端新 SHA CI 或 Merge 验收。

绑定与来源：
本窗口 [T06-R02｜F1修复独立复核｜Sol](t3-thread://v1/mcp:4657736b-5384-49cc-9a30-b2b9b2e28039)，T3 read 确认普通顶层，parentThreadId/relationshipToParent=null。
cwd=root=C:\Users\tanghulu\.t3\worktrees\TradingSystem\codex-t06-r02-routing-review；branch=codex/t06-r02-routing-review；Git worktree 与平台绑定相符；起止 dirty 均为空。
固定 HEAD=12dc8e47aca2b1c7b9a2f42592445116004b807c；base=c40bb01af5567b72b52bf8c2d63fbe6528dcf7e5，merge-base 与 base 相等。
T3 当前 run/provider/model 为 codex/gpt-6.1-sol；主窗口 activity position124 的原始 launch 输出确认本窗口 reasoningEffort=medium、serviceTier=default，workspaceStrategy 为 worktree/base12dc8e4/指定分支。本运行环境也明确为 gpt-6.1-sol medium。平台记录证明所选运行配置，不额外声称独立鉴定后端内部实现。

范围与方法：
本窗口自己完成 Standards 与 Spec；未再委派。覆盖完整 base→HEAD 七个提交、26 个文件，聚焦 0251d4c→HEAD 的 F1 修复与增量回归，复用 R01 已通过且未受影响的有效检查。
范围为 model/{application,contracts,fake,infrastructure}.py、model_cli.py、cli.py、platform/database.py、0006_model_gateway.py、test_model_contract.py/test_model_fake.py/test_model_gateway.py/test_market_integration.py/test_postgres.py，以及 T06-delivery.md 和 evidence/t06* 的全部13份文档/回执。
已读 R02/R01 简报、R01 原始报告、交付记录、实际代码/测试/迁移、固定检查与历史失败/复验回执；对照 AGENTS/README/invariants、实施入口、IP-6D原文§4.9及相关恢复/日志语义、IP-6E T06、prebuild01/02 Owner与UNKNOWN边界、ADR005/006/007与Git流程。不是只按主线摘要验收。

Standards=PASS：
未发现规范、Owner、秘密或范围违规。路由修复只增加三个小型不可变配置数据对象及直接查找/校验，复用现有 Pydantic、stdlib、CAS、T02、Clock、日志和数据库，无新SDK、网络、表、动态选择或通用路由/计费框架。冻结 tuple 与 frozen 子对象足够承载当前配置，未见需要扩展机制的实际需求。
0006、T02、S01 fake.py/test_model_fake.py 相对R01均未变化；其他既有代码只做CLI装配、revision/表数适配。没有改旧迁移、源规格或治理规则过检查。持久业务写入仍限Model Services，不产生Research/Decision Authority。
本轴 P1/P2/P3 均0。

Spec=PASS_WITH_LIMITS；F1=CLOSED：
正式依据 IP-6D原文第387行 Capability→configured model alias→concrete provider/model。
1. application.py:43/51/61：RoutingConfig校验重复能力、重复alias及悬空映射；resolve要求能力存在、alias存在且正确配对，并比较请求provider/model与配置目标。未知/错误配对/冲突不能继续。
2. application.py:71/88；infrastructure.py:53：默认显式 summarize→local-ci→deterministic-local-fake/fake-text@1。stage先snapshot/resolve，再秘密检查、CAS和Prompt写入；CLI显式注入FAKE_ROUTING。业务Command不能带入routing配置，额外字段被拒绝。
3. application.py:97-100：完整config、config hash、resolved_route与精确输入/Prompt一起进入同一规范化快照；infrastructure.py:110-122从冻结config重建并逐字节比较完整快照，因而同时校验映射、hash、解析目标和输入，恢复不依赖今天的默认配置。
4. infrastructure.py:161-162保留routing version/hash归因，:253-254从冻结解析目标构造ProviderRequest；实际身份仍由Fake独立报告，并由原身份校验阻断不符结果。
5. tests/test_model_contract.py:80/85/108覆盖未知、已配置错误配对、目标冲突、重复/悬空、不可变与hash；tests/test_model_gateway.py:458覆盖无效准入前无CAS/无call、alternate alias成功、过期Attempt后换新实例恢复及篡改解析结果阻断。目标冲突还受Command的Fake-only Literal限制，静态路径与反例相互支持。
原“任意标签仍调用固定Fake”的触发已被准入解析截断，不需要真实Provider即可关闭F1。本轴新 P1/P2/P3 均0。

增量关键边界：
请求/Attempt/call身份、journal独立提交、发布事务、租约服务器时间检查没有被修改；T02 publication先validate，调用后仍在提交边界执行fence。冻结配置校验增加在调用之前，没有削弱原租约与恢复资格。
只有已注册的准确Fake类型能获得本地确定性重算资格；未知adapter仍被拒绝。成功journal可复用，未知中断有独立UNKNOWN outcome，未泛化为真实外部exactly-once。
新routing字段也经过原秘密检查；未新增输入/异常正文日志。requested/actual保持区分，费用None/UNKNOWN未变，Fake字符计数仍标DETERMINISTIC_FAKE，本地latency仍为LOCAL_MONOTONIC。ModelResponse仍只读已发布Model结果，Outbox仍无consumer。

证据复用与限制：
0849459352aa400c79ab90ee9dcc406e72a7293a 与本HEAD三棵Git树逐一相同：
src=6231029b5464880df137eaa791a410a9865101ff
tests=e2ae846bf9f8dc67c46398968f53861d9d714d25
migrations=6e8474179bf63c7e66dae44d84d839db401d09f8
0849459→HEAD只有T06交付、R02固定检查、R02简报三份文档变动。
t06-r2-fixed-checks.txt固定0849459记录ruff/format/mypy、236 non-integration、16真PG、precommit均exit0；主窗口原始activity同时保留F1初期格式/mypy红灯及后续修复记录，未用dirty targeted 77通过覆盖红灯。c12ac09的231/15与22dde5d的T06+T05 44项证据仅复用其未变部分；历史开发期失败保留，未冒充当前通过。本窗口没有安装、执行或重跑任何测试。
真实Provider/Key/业务外送/费用/部署无授权；真实token/账单/额度、真实输入、外部恢复、下游交付与用户实际使用价值均UNKNOWN或未实施。未核验12dc8e4的新远端CI/当前PR状态，不把0251d4c的旧绿CI转移到新HEAD。本窗口总token/费用/总耗时UNKNOWN。
没有真实输入不阻塞本次Fake工程闭环。后续由主线保存此完整回执、按已有授权完成本票PR收尾，并保留Merge决定给用户。本窗口未写文件/Git/GitHub、未watch/清理/归档/merge，现停止。
