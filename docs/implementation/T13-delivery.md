# T13 Human/Auto Approval → Authorization 交付

当前进展：已按下述采用决定实现完整SYNTHETIC/TEST主链，本地组合188passed；完整固定SHA独审、新候选CI和Premerge仍待执行。下文早期“部分工程/参数未采用/CI待结果”保留为对应版本历史，不代表当前授权。

## 已采用决定：2026-10-29 接续

用户本轮直接转交并确认已明确采用：『采用上述测试权限方案及5分钟上限』并要求Continue。仅TEST数据库/SYNTHETIC SHADOW；测试Policy绑定单用户本机OS principal；HUMAN四种正式处置；AUTO路径独立，仅明确登记的exact合成PlanVersion+ActionRef+StateRef白名单，无金额/风险自动阈值；valid_from=issued_at，expires_at=min(issued_at+5分钟,Plan expiry)，权威表示为绝对UTC时间。仅工程测试，不构成真实身份签认、真实AUTO规则或生产默认期限。此前pending段落保留为历史；发送失败parent_not_active不否定用户决定。相依签发逻辑现已解除暂停，不重复询批。

本轮恢复核验cwd/root仍为本clone，branch仍codex/t13-approval-authorization，HEAD=bd5e7716981bfa11df8c70a5af7bd5e89488a9b4、clean，实时main/base仍1204aa40868dd0230da9b21fc09792a2eae9d957。原PR34接续；旧923passed仅适用于旧部分工程。复用B及有效证据，Sol负责权限/PIT/事务/集成，完整实现后按原base→固定候选独审与候选CI、Premerge收尾，不自动Merge/T14/清理归档。

## 开工与授权

2026-10-29 用户直接授权 T13 实现、测试、自修、Commit/Push/PR、独立两轴审核、CI 和 Premerge，停在等待 Merge；无关联 Issue。不授权 Merge、T14、成交事实、真实资金、收费服务、清理归档或旧目录写入。

实际 cwd/root `D:\TradingSystem_Development\T13-20261029-111100`，branch `codex/t13-approval-authorization`，首次 clean；base/live main=`1204aa40868dd0230da9b21fc09792a2eae9d957`。独立 `.git` 目录，无alternates，仅本clone worktree。平台项目 `mcp:0ffabbe0-84fa-45e7-9605-6d338dc45129` root与clone一致、autoPull=false；主会话 branch/worktreePath=null，平台根绑定与Git实际路径分别核实。

已读现行AGENTS/README/invariants、Git Workflow、ADR005/006、coordination、实施入口/开工门/规格入口/IP6D4.18/4.19、IP6E T13、冻结Owner/PIT/事务/展示契约及T12实际源码。必要性：T12只能发布Plan，尚无审批Authority；复用T02与Governance/Owner端口，补最小正式处置和exact授权，不增加工作流框架。

## 未决测试参数

已报总调度待用户裁决：仅TEST/SYNTHETIC SHADOW的OS本地Operator绑定、HUMAN四处置、独立AUTO exact合成Plan/Action/State白名单；建议测试窗口五分钟且不超过Plan expiry，或者逐测试显式绝对UTC边界。建议不是采用，相关授权签发逻辑暂停，其余工程继续。真实AUTO规则、实际权限、投资价值UNKNOWN，不由合成声明晋升。

## 分工

Sol负责主链、权限/契约、Owner读取、PIT/事务恢复与集成。B局部摘要与展示清单完整实现/测试/自修，见[t13-b-brief](evidence/t13-b-brief.md)，不承担来源认证、实际展示或审批资格。已核实时capabilities：magpie/auto/deepseek-v4.1-flash[1m]支持effort=high/thinking=true，能力档案为PR32现行版本；后端构建/用量/费用UNKNOWN。

尚无实现验收、CI、独审或Premerge通过声明。

## 参数决定前的独立工程

B平台子任务已completed，实际branch `t3/approval-display-summary`，HEAD `77002e862246e84a499b1b9d45f8028e425643f1`，仅两个白名单文件；[平台原回复](evidence/t13-b-report.md)保留其Python环境失败、测试转义期望修正和格式化自修。主执行逐文件读取并原字节整合，两文件SHA256与回执一致，独立摘要+架构检查128passed。随后主线发现自身接口简报错误：正式StateRef V0是int0，简报误将所有ref版本统一为字符串；主线仅修摘要的StateRef验证及fixture为正式int0，98passed。此为Sol接口/集成修正，不写成B交付原字节从未改变或B能力失败。

Sol补充 `PlanStore.approval_input` 公共端口，复用正式Owner的完整Plan/DAG/发布回执与输入重验，当前消费额外核对Plan head/期限及未撤销政策，历史模式不取得当前资格。没有跨域读表或改变经济目标。新增本地OS账号采集及 `system approval-display/approval-display-status`，见[使用说明](../development/approval.md)。先输出并flush完整UTF-8/LF摘要，再记录不可变回执；进程身份不等于人签认，human_perception=UNKNOWN，approval_authority=false。

迁移 `0015_approval_display` 仅新增1张展示表，业务表数80→81，bootstrap/health revision和两个硬编码断言同步；既有历史迁移保留。测试使用既有隔离PG18 provisioner，新建本票TEST集群，结束后仅停止测试进程，数据/失败证据保留。没有关联旧.git或历史工作区。

主线原始[r0](evidence/t13-display-r0.txt) 2failed/5passed/1warning：撤销测试遗漏原有expected_generation；Windows stdout默认编码与UTF8验证不一致导致解码失败。前者补完整生命周期参数，后者CLI显式UTF8/LF输出，未降低哈希核验。[r1](evidence/t13-display-r1.txt) 13passed/39.47s（目标集+T11 Genesis跨迁移+身份单元，-W error）。首轮静态检查发现测试回调类型、错误方法名和平台API注解，已修；本轮全库Ruff/format通过，strict mypy158文件通过。r1期间又收敛了stdout类型检查/测试patch导入，最终代码需以r2复验为准。

完整T13尚未完成：四种正式人工处置、独立AUTO、精确AuthorizationEnvelope、撤销与授权事务恢复尚缺；测试权限/AUTO白名单/期限方案仍等待用户明确选择。当前展示闭环不是审批验收，不申请Merge，不将局部测试或后续CI晋升为T13完整通过。

最终[r2](evidence/t13-display-r2.txt) **143passed/55.06s**，`-W error`；覆盖正式链路、Windows真实CLI输出字节与跨进程读取、Plan新版本阻断旧当前展示但历史不变、撤销政策、CAS损坏、append-only、输出失败/提交失败不落回执、既有PCR CLI及Genesis跨迁移。没有调用真实行情/云模型或产生新的ModelRun。相同代码树全库Ruff check/format与strict mypy158文件通过；未本地重复全库PG回归，精确候选CI另核。当前无完整T13独审结论或Premerge通过声明。

[pre-commit](evidence/t13-partial-precommit.txt)四项通过。原始r0日志保留pytest输出中的3处行尾空格，未为消除`git diff --check`提示而改写失败原件；排除该原始日志后其余暂存差异检查无空白错误。完整T13独立两轴审查延至参数采用和主链完成后，避免把局部呈现审查冒充完整授权验收。

## Draft CI平台类型检查修复

Draft PR34首次HEAD=`93db9dbb0e51a756977feef3a8ee215969c0b35b`。PR CI40812368008在Linux mypy失败，[原日志](evidence/t13-ci-93db9db-failure.txt)保留两错：ctypes.windll不存在、Windows平台忽略注释在Linux冗余。迁移/全测试/DEV health因此SKIPPED，不能报告通过。

[最小复现](evidence/t13-ci-platform-red.txt)为 `uv run --locked mypy --platform linux src/trading_system/platform/local_operator.py`，确定性复现完全相同两错。根因为os.name不是本工具可识别的静态平台分支；错误已明确且一文件复现，未额外增加假设枚举/运行日志。改为sys.platform==win32，移除平台专用ignore，并调整已有测试的平台注入。身份来源、拒绝任意caller身份字符串与权限边界未改变，无新框架或检查放宽。

修复后单文件Linux/Windows类型检查均通过；[全库Linux](evidence/t13-ci-platform-linux-green.txt)与[全库Windows](evidence/t13-ci-platform-win32-green.txt)各158文件通过；身份+架构36passed，目标Ruff/format通过。未重复PG展示组合：改动仅平台静态分支与测试注入，既有143passed仍只覆盖原代码树；新SHA完整CI待平台事件。测试权限/AUTO/有效期决定仍未采用，Draft和完整独审/Premerge状态不变。

## 采用后的主链与新增能力

复用T02受理、重试预算、事务发布、completion核验与恢复；新增 `approval.decide@1`。Governance复用PolicyLifecycle/CAS，新增ApprovalPolicy参数只含SYNTHETIC声明、单用户OS principal与exact AUTO三引用白名单，不新增政策DSL/框架或真实限额。HUMAN绑定实际展示回执、精确Plan/Action/State/Policy，只允许四种正式处置；AUTO无需/禁止Human display与caller disposition，自行匹配白名单产生APPROVE或REJECT。

动作时记录数据库时间、当前OS账号和完整输入；签发及消费时重验OS账号、政策、Plan版本/期限与输入完整性。APPROVE才原子写Decision+Envelope+publication/outbox，其余三种独立处置不写Envelope。目标与ActionScope从正式Plan逐字绑定，不重新计算或改写经济目标。签发时间在实际锁取得后取DB clock并规范UTC，valid_from=issued_at，expires_at=min(issued_at+5分钟,Plan expiry)，不接受caller期限或身份覆写。

提供当前TEST资格消费端口 `authorize(transaction,decision_id,expected)`，精确核五键Plan/Action/State/Policy/Mode并与撤销串行化；`approval-check`只检查资格，不产生Execution/Fill。原OS账号可追加不可变撤销审计，包括已过期或原Policy已撤销的历史授权（仅缩减权限）；相同审计重试原样返回，冲突拒绝。`approval-audit`明确历史读取current_eligibility=NOT_EVALUATED。历史已发布completion可核验补完成；未发布的撤销/过期/版本冲突不能借历史路径签新Envelope。

CLI入口、完整参数及权限声明见[使用说明](../development/approval.md)。HUMAN工程路径不证明真实人为签认，AUTO规则仅上述合成白名单；上游UNKNOWN不晋升为真实准入，Envelope.real_execution_eligibility=UNKNOWN。无真实行情/云模型/成交/账本写入；T14及HUMAN/AUTO执行去重、双Ledger隔离不在本票验收。

新增迁移0016仅扩原Governance家族CHECK并增加6张审批历史表（actions/decisions/envelopes/publications/outbox/revocations）；加0015共7张，表数81→87，bootstrap/health revision及硬编码断言同步。原历史迁移保留，原T11 Owner Genesis升级后仍一致。

## 主线失败、自修与本地验证

- [审批r0](evidence/t13-approval-r0.txt)：1failed，数据库timestamptz读回的本地偏移与UTC签发文本不同，历史精确重建不匹配；_content统一UTC，未放宽引用/内容校验。
- [审批r1](evidence/t13-approval-r1.txt)：16passed/1failed；版本变化时T02正确阻断为INPUT_INTEGRITY/PENDING，测试误期待异常外抛。仅改为检查阻断和零发布；[定向复验](evidence/t13-approval-r2-targeted.txt)2passed。
- [CLI/锁r0](evidence/t13-approval-cli-lock-r0.txt)：1failed，撤销首返UTC与重试DB本地偏移文本不一致；首次/重试/审计均规范UTC。[复验](evidence/t13-approval-cli-lock-r1.txt)3passed/51.29s，含真实PG表锁后签发时间和消费事务与撤销串行化。
- [完整相关组合r3](evidence/t13-adopted-combined-r3.txt)：**188passed/341.58s，-W error**。覆盖四Human、独立AUTO、非法绑定/caller覆写、三时点账号检查、版本冲突、相同key并发/内容冲突、4个发布边界回滚+同completion恢复、撤销/到期/未到valid_from、Plan期限裁剪、原配置下历史重放、Policy新head不改冻结快照、CLI跨进程/实际输出/注册激活核验撤销审计、展示CAS/append-only、Genesis迁移及原Governance回归。仅期限负例显式注入观察时间，未真等5分钟；恢复故障注入不冒充PROD实际灾难恢复。
- 全库Ruff/format通过，Linux/Windows strict mypy各168文件通过。首轮静态格式问题见[原输出](evidence/t13-approval-static-initial.txt)，已在Sol主线修复；B未被重新委派或接管重写。

额外[时区切换探索脚本](evidence/t13-timezone-replay-exploration.py.txt)及[原失败](evidence/t13-timezone-replay-red.txt)保留：切换DB session UTC/Asia-Shanghai后在既有Research._model_envelope的冻结成员核验失败，早于T13历史Decision检查；当前没有跨全链切换数据库时区的恢复验收。不将该探索加入正式通过计数，不扩大修补旧上游。原数据库配置下的T13精确历史重放与撤销恢复已在188项中通过；独审须评估此范围/限制，不能把它描述成全系统恢复通过。

## R01 Spec P2与修复（原结论保留）

完整base→381d694的[独立Spec原报告](evidence/t13-r01-spec-report.md)为NEEDS_CORRECTION/1P2。独审固定上游输出后复现本票自身ApprovalPolicy.activated_at和Display.emitted_at偏移变化导致冻结比较失败。此前全链探索先遇上游失败，未隔离出本票两个时间字段，主执行接受这处漏检；不能将T13自身缺陷完全排除为上游限制。381d694不记Spec通过，Standards另待独立结果。

最小修复：本票两个读口新输出统一UTC；_load先验证原始冻结内容哈希、原动作身份/时间，再只对这两个字段做不改原件的UTC时间表示比较。原始frozen、content_hash、历史Decision/Envelope继续原样返回与重建，不迁移或更新历史行；其他字段和引用仍精确比较。无时区时间、真正不同的时间点及额外字段仍拒绝。

[针对性red](evidence/t13-r01-time-red.txt)为1failed，证实旧输出不是规范UTC；[初次green](evidence/t13-r01-time-green.txt)2passed。使用正式Owner验证过的Plan输入副本作为稳定只读测试端口，隔离既有Research时区问题；Policy/Display/Action/Decision/Envelope仍使用真实PG。既有旧格式记录由测试在首次INSERT模拟旧writer，禁止更新已有行。UTC/Asia-Shanghai两会话下验证历史读取、validate恢复门、当前资格、撤销审计；新旧格式均保持数据库原内容和原哈希完全不变。只证明本票端口时间兼容，不冒充上游跨时区验收。

[修复后组合](evidence/t13-r01-fixed-regression.txt)11passed/73.37s（-W error）：上述两种格式、时间点/naive/附加字段负例、旧展示回归及实际发布锁/撤销串行化。全库Ruff/format、strict mypy169文件通过；新增测试闭包B023告警已用显式默认参数绑定修正，未放宽lint。原188passed仍对应修复前主链，新候选CI/独立复审须绑定新SHA；P2尚待独立关闭，不自评PASS。
