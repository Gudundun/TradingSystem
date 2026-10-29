# T13 Human/Auto Approval → Authorization 交付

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
