# T02 Durable Workflow 最小闭环

任务来源：2026-10-23 用户直接授权，无关联 Issue，Issue 状态及原生依赖不适用。

开工声明：仅实施 IP-6E T02 的 CLI 测试 Operation、持久控制链、lease、retry、幂等与启动恢复。沿用 T01 Python/PostgreSQL/SQLAlchemy/Alembic；不引入服务或依赖。允许本地编码、迁移、测试、修复、Commit 和独立只读复核。禁止远端写入、清理、真实业务模型、交易、付费服务及外部数据。主写入者为当前 Codex 会话 `a5134d7a-f082-49a8-9a88-74aaf29cbf94`。

基线：`d531698aec2cdbca9768ceccc24d0d5d7def6cf4`，与执行前远端 main 一致。目录 `C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t02-durable-workflow`，分支 `codex-t02-durable-workflow`，初始干净，T3 绑定一致。旧主目录历史修改保留，无复制输入。

## 来源与缺口核对

实际读取当前基线 AGENTS、README、invariants、ADR-005/006、Git/自主执行工作流、implementation README、正式规格入口、IP-6D 原文、IP-6E 依赖图/交付、code-start gate、T01 交付、prebuild 01/02/04 和原 workflow.json。

Main 原消息 `c13dc093-b5b1-4f3a-b151-71270f5e9037` 长 20,000 字符，truncated=true，止于 §65 标题，全文债务未关闭。T02 必需条款存在：该消息 §8–18 固定版本、不可变请求、可恢复条件、单 active/unknown Attempt、先持久化后派发；§20–21 依赖精确已发布结果；§30–42 重试/未知先对账/稳定 Completion/发布冲突；§51–54 正式发布与完成分离；§64 恢复原 Run。IP-6D §4.3/4.28/4.29 及 prebuild 02 §7 补足最小物理约束。没有发现本次测试操作必需语义缺失；不推断截断尾部，不恢复 Original M0，不定型其他业务契约。

T01 工程依赖已由当前基线记录正式验收合并；本轮授权独立来自用户。完整 Scheduler、人工审批恢复、Trigger storm、业务 Current promotion、外部 effect 对账及 Replay 留在对应后续票，不冒称 T02 覆盖。

## 票内最小可执行验收清单

以下由本次用户授权在既有交付内细化，不称历史批准的独立正式清单。

1. DEV/TEST PostgreSQL 增量迁移可从 T01 升级、重复升级；健康检查识别新版本。
2. CLI 测试操作保存 Run、不可变 Request、固定 definition/policy/input、Attempt 执行快照及 transition history；Result/Publication/Outbox 均有持久身份。
3. 重复提交相同 intake identity 返回原 Run/Request，异参冲突拒绝；技术重试同 Request、新 Attempt、稳定 Completion。
4. 并发领取最多一个 active/unknown Attempt；租约过期及旧 worker 被隔离，未知先对账，禁止直接重试。
5. 显式提供 attempt/time/lease/backoff 参数并冻结；有限重试有持久条件，耗尽为终态，不填投资/费用默认值。
6. 测试结果与 publication/outbox 原子发布；相同 completion 同结果复用，不同结果拒绝，未发布结果不能完成请求。
7. 启动扫描延续原 Run，核查已发布结果、缺失 handler、过期 lease 和 retry 条件；真实子进程崩溃前后可恢复，不重复结果。
8. Outbox 至少一次投递，测试消费者用持久 receipt 幂等；投递后确认前崩溃、重复投递可查。
9. graceful shutdown 不再领取、在途保留可恢复；旧 definition 精确恢复，未知版本阻断；未知外部副作用不自动重做。
10. 合成失败、并发、事务回滚、预算耗尽与隔离反例，以及相关静态/架构/秘密保护检查通过；独立只读复核固定 SHA。

## 接续

当前（2026-10-25）：最终独立只读复审已完成，本地T02最小链Gate=PASS_WITH_LIMITS；Spec=PASS，Standards=PASS_WITH_LIMITS，原日志关联P2关闭。三项P3及证据限制已明确接受，见文末R5原始回执。人工反馈未验证。未推送、未建 PR、未改 Issue；耗时/费用无完整计量，UNKNOWN。


## 实施与运行阶段证据

新增 5 个 workflow 控制表、4 个 platform 合成结果/发布/outbox/receipt 表。两个合成步骤演示精确已发布结果依赖；Main 没有新增任何投资业务结果。CLI 入口与完整复现见 [工作流说明](../development/workflow.md)。默认实际租约判断使用 DB 行锁之后的服务器时钟；固定时钟仅用于 TEST 反例。框架没有安装生产、模型、行情或交易 handler。

初轮专项 21 passed；加入事务内硬退出、投递后确认前硬退出、服务器时间与环境身份反例后，Workflow 集成专项 18 passed。中途完整套件 65 passed in 18.29s；最终冻结版本的完整数量另见下方，不以中途结果代替最终结果。首次静态检查有长行和严格类型错误，修复后 Ruff/mypy 通过；Linux 目标 mypy 也通过。

数据库失败现场：runtime-v1 在 55436 端口启动失败，PostgreSQL 明确报告 bind 失败，系统查询确认该端口已有监听进程；没有停止或修改原进程。失败目录保留。runtime-v2 在 57252 成功，DEV→TEST 和 TEST→DEV 均由 PostgreSQL 拒绝；秘密保留外部限制访问文件。

自动恢复边界：仅已注册本地事务合成操作可以在写锁下确认无发布后重试。未知或缺失操作阻断，不伪装确认无外部效果。外部 effect reconciliation、审批等待、生产恢复、完整 Scheduler/Replay 和其他票业务未实现，历史 Main 全文来源债务保留。只证明此最小链与列明反例。


日志修正前的全新空库检查：从全新 runtime-v3（127.0.0.1:52508）空 TEST 库运行 `TS_EXPECT_EMPTY_DB=1` 的完整检查入口，**69 passed in 18.18s**，含 22 项真实 PostgreSQL 集成测试；Ruff、format、严格 mypy（50 文件）、health、新迁移版本、四项 pre-commit 均退出 0。[原始脱敏检查回执](evidence/t02-local-checks.txt)。独立 Linux 目标 mypy 通过；没有运行 Linux 程序或远端 CI。本地精确暂存前，对 19 个 UTF-8 变更文件比对本次实例真实密码，无命中。新迁移建立 9 表，重复 upgrade 无新增变化，T01 空库前置与跨库隔离反例保持通过。

验收清单 1–9 的实现/运行证据见 `tests/test_workflow.py`、`tests/test_workflow_policy.py`、T01 集成测试及上述回执；其中 graceful stop 验证的是 Runtime 协作停止，未实测 Windows 控制台外部发送 Ctrl+C。清单 10 的运行检查通过，独立复核待下方补录。没有使用测试计数外推生产或真实业务能力。


## 独立审查及修正

首轮固定审查对象 `999bd33d3f843762863bcc6d4eda33155323b275`，完整 base→HEAD 20 文件。使用 code-review 双轴独立只读流程，审查者均为未参与实现的 Codex / gpt-6.1-sol / medium / default；模型配置与返回一致，实际用量及费用 UNKNOWN。审查者未安装、运行测试或写任何文件；测试数量属于执行方运行证据。

- Standards（规范）首轮：1 项 P2，0 项 P1。新增 Workflow 入口未接入 prebuild 02 §9 规定的结构化诊断，失败不能关联已知 Run/Request/Attempt。原写入者已沿用现有 StructuredLogger/SecretRedactor，诊断写 stderr，固定 trace、命令、耗时与已知身份，保持 stdout 机器结果和不输出异常正文。Runtime 的 active_claim 仅作诊断上下文，不参与恢复 Authority；每次 tick 前清空，避免误归属旧尝试。
- Spec（规格）首轮：PASS，0 项确认 P1/P2/P3。稳定身份、未知先对账、并发隔离、原子发布、固定版本和来源债务边界符合本最小链；未要求提前完成其他票。

首轮 taskId 后缀分别为 `t02-standards-r1-20261023`、`t02-spec-r1-20261023`，所属 orchestration command `73b27f5f-470a-4242-bd03-505ce1fcbe99`。修正后需要针对新提交的第二轮只读复审，使用新的 `t02-standards-r2-20261023` / `t02-spec-r2-20261023` clientRequestId；最终审查结论以这两轮实际固定 SHA 回执为准，不用首轮 PASS 覆盖改动。

修正验证：领取/发布/完成三个失败边界注入包含受保护值的异常，输出先做秘密检查再断言，确认关联已知身份且无异常正文；配置失败也有 trace。专项 **29 passed in 11.76s**；完整复验 **73 passed in 29.84s**，含 **25 项 PostgreSQL 集成测试**，Ruff/format/mypy（50 文件）/health/四项 pre-commit 全部退出 0。Windows/Linux 目标 mypy 均通过。[修正后检查回执](evidence/t02-final-checks.txt)。该次用已迁移 TEST 库，空库证据仍来自前一回执，不混为一次执行。

额外人工命令实跑：runtime-v3 DEV 先迁到 `0001_bootstrap`，health 正确报告 REVISION_MISMATCH；升级 head 后 health 正常且 revision=`0002_workflow`。TEST 上两次相同 `t02-local-acceptance-v3` CLI 命令返回同一 Run `a3c743bf-7698-45bb-be9c-206c75e3b6db`、同两 Request/Result 引用，各 1 Attempt；随后 `workflow-deliver --limit 100` 实际投递 2 项。该演示在日志修正前执行，修正后行为由完整回归覆盖。

## 下一依赖与停止点

T02 在本分支通过本地检查并完成独立复审后，依赖图下一集合为 T03、T05、T06、T07、T11（均直接依赖 T02；工程底座 T01 已满足）。它们均未启动，仍需逐票直接授权与必要输入。推荐下一可见成果为 T03 的人工 PDF→原件证据链；T05/T06 另有供应商选择/用途/费用边界，T07/T11 按各自正式契约复审。不得从本地 T02 候选推断远端 main 已具有该能力；新工作区需包含本地交付提交或另获授权发布后的版本。

收尾保留当前 branch/worktree、runtime-v1 失败现场及 runtime-v2/v3；不清理，不推送、不建 PR、不改 Issue。当前本地能力限合成操作。整体 V1、生产/备份恢复、真实业务模型与投资效果未验收。人工使用价值未验证，不需要当前范围的用户决策；本任务后停止，不自动启动下游。


## 最终接续：复审入口不可用，仅暂停独立验收

2026-10-23 用户再次要求继续，重新核验：cwd/branch/T3工作区仍为本票隔离目录，代码 HEAD=`9d6a372c67f55966d9b7d543c404bb8e364e69a0`，工作区干净。R2 规范与规格任务均失败，回执为 `You've hit your usage limit`（审查账号用量上限）；没有产生代码审查结论，不视为发现代码问题或审查通过。所属 command=`541ccdce-b8af-4b5f-9d30-680fcb02ce96`，task 后缀为 `t02-standards-r2-20261023` / `t02-spec-r2-20261023`。

实时目录仍提供已配置备用 Codex instance `codex_f08c4ad2-9f15-4057-897e-172c39943d7a`。原写入者只尝试一次新的规范复审 R3，返回的 provider/model/options 与请求一致（gpt-6.1-sol / medium / default），但随后启动失败：`Failed to open codex provider session`，根因 UNKNOWN。所属 command=`db8eef54-4409-44d6-95ef-4fdead7784e9`，task 后缀=`t02-standards-r3-personal-20261023`。没有继续向同一不可用入口派发另一条相同依赖的规格任务，没有新增服务、付费接入、模型配置或权限变更。

质量状态：**本地实现和 73 项测试通过；正式最终独立验收 NOT COMPLETE。** R1 Spec PASS 只适用于999bd33；R1 Standards的P2已经编码修复并由针对性/完整测试验证，但新代码的独立确认仍待完成。不得把执行者自检或测试替代该确认，也不得据此正式解除下游质量依赖。没有新增契约/设计阻塞，历史Main全文债务不扩大为本最小链的阻塞。

安全恢复点：无需重做实现或重跑未变的测试。待已有审查入口恢复后，以本文件记录的原简报、R1问题与修复、新日志与失败反例、R2/R3工具失败为上下文，创建新的规范/规格只读复审 task；固定审查代码9d6a372与本次后续仅文档交接提交，复核完整base→HEAD范围和代码未变。复审结束核对实际HEAD、干净状态及回执，再更新质量结论。当前无运行写入或待整合子任务；不自动定时重试，不申请升级/付费，不启动其他票。

本次收尾只补充这段事实记录并作本地文档Commit，代码/测试/迁移与9d6a372相同，73项回执仍对应相同代码。最终工作区/分支/提交以Git核对为准。下一依赖候选仍为T03/T05/T06/T07/T11，但须先完成此独立验收、获得对应逐票授权并使用含T02的版本。当前不需要业务或设计决策；人工使用反馈仍未验证。


## 2026-10-25 受限多模型接续

重新核验本 worktree 干净，HEAD=325fd896；代码/测试/迁移与9d6a372相同。现行ADR-006、能力准入和Git流程已读。实时T3提供delegate_task及已配置的DeepSeek Harness/Magpie路由；目录不证明运行、现金费用或完整审查能力。用户明确确认截图所选magpie自动路由组只用既有额度、不新增现金费用后，才使用唯一DeepSeek Task。调用及初步发现见[专项证据记录](evidence/t02-deepseek-review-20261025.md)，输入blob见[本轮快照](evidence/t02-review-snapshot-20261025.json)。

DeepSeek没有最终Gate权限；其主要字段/身份/异常正文核对可复核，但存在白名单外只读搜索/片段读取，故不把执行完成当作严格边界合格或提升能力。主Codex已核验关键引用并纠正一项失败路径误读；保留身份断言强度、非异常终态诊断分类和日志器故障影响stdout的低优先级限制，交独立最终审查判断。

本轮未修改实现、测试或迁移，未重跑73项测试，未新增运行服务。用户另行明确授权最多1个Codex独立只读最终复审Task（现有codex / gpt-6.1-sol / medium / default，仅既有额度、无新增现金费用），复用首轮完整审查及既有测试，核验修复和当前记录后决定Gate。历史R2/R3失败回执保留为当时事实，不代表本轮仍必须失败；此阶段的最终结论尚待审查回执。


## 2026-10-25 最终独立复审完成

**本地 T02 最小闭环最终独立 Gate = PASS_WITH_LIMITS；Spec = PASS；Standards = PASS_WITH_LIMITS；原日志关联 P2 关闭。** 未确认需要阻断本范围交付的 P1/P2。此结论由未参与实现的新 Codex 审查者作出，主控核对工具回执、固定SHA、代码/测试/迁移相等性后采用，没有以DeepSeek自评、主控自检或测试数量替代独立审查。

审查输入HEAD=`d5336e9661d346b07b862a4ef2445a9db450df1f`，base=`d531698aec2cdbca9768ceccc24d0d5d7def6cf4`，复用R1完整双轴结果并独立核对修复与后续文档差异，共23文件。代码仍为`9d6a372c67f55966d9b7d543c404bb8e364e69a0`。开始/结束工作区均干净，七个快照blob与输入HEAD一致；审查者未运行测试、启动数据库、写入或访问网络/GitHub/凭据，也未再委派。原始结论及完整taskId见[R5固定版本独立回执](evidence/t02-final-independent-review-20261025.md)。登记路由为codex / gpt-6.1-sol / medium / default，与用户另行授权一致。

三项P3按本地DEV/TEST合成范围接受，均不改写为“已修复”：身份测试主要验证存在性而非逐项DB相等；非异常未成功终态的stderr分类不够清楚但stdout/退出码/持久失败原因保留；日志器自身失败可能影响机器输出且未注入验证。后者还意味着该异常环境下不能保证输出/异常正文保护。它们不改变持久Authority或下次启动恢复依据，不据此声称生产稳健性。本轮不扩大修复或新建任务。

执行证据继续复用2026-10-23空库69项及诊断修复后73项通过回执；25项integration来自原交付/收集记录，不冒称原点阵回执单列了该数量。原执行SHA/文件哈希未记载的部分仍UNKNOWN，新快照不追溯补证。2026-10-25本轮没有重新运行73项测试，没有启动/重启数据库或改动实现/测试/迁移。

本轮新增模型Task准确为：1个DeepSeek路由组受限初核（completed，但读取白名单执行不完全合格，不提升能力准入），加上用户另行授权的1个Codex独立最终复审（completed）。无自动重试、其他新增模型任务或顶层会话。两次现金费用条件均以用户明确确认为依据，预算上限0；底层路由组真实Provider/Model、实际Token与账单用量UNKNOWN，不以配置或模型自述补造。

本次收尾提交仅保存原始审查结论及更新入口/交付文档。它不改变受审代码；封存后再次比对src/tests/migrations与受审HEAD完全相同。审查输入SHA与后续仅文档封存提交分别记录，不称审查者预先审过其尚未生成的封存SHA。

质量状态为本地最小链独立验收带限制通过；人工使用价值仍未验证；远端发布/PR/CI/main合入未执行且未获本轮授权。Main历史全文债务、外部副作用/Approval/Scheduler/Replay/生产恢复和投资能力的边界不变。依赖图T03/T05/T06/T07/T11现在仅表示本地T02质量前置已满足，后续仍须对应逐票授权和包含本交付的版本，本轮不启动T03或其他票。推送、PR、合并、Issue写入及清理继续另行授权。
