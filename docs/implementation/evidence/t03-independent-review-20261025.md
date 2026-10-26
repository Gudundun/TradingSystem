# T03 独立审核回执

受审 base：`27514b763f7d9c933a9751aa122182c4dce34835`。
受审代码 HEAD：`4090b461d057179dd1a9443787c3676c658dfb31`。
范围：该 base..HEAD 完整 13 文件差异，Standards 与 Spec 两轴，只读，不安装或重跑测试。

## R1 — provider 限额，未产生审查结论

- taskId：`node:delegated-task:command%3Amcp%3A9d62dbc7-5449-4b21-a318-98e9068a60f4%3Adelegate-task%3At03-independent-review-r1-4090b46`
- childThreadId：`thread:delegated-task:command%3Amcp%3A9d62dbc7-5449-4b21-a318-98e9068a60f4%3Adelegate-task%3At03-independent-review-r1-4090b46`
- 实际选择：provider `codex`、model `gpt-6.1-sol`，reasoningEffort `medium`、serviceTier `default`。
- 平台运行结束：2026-10-25T12:56:25.554Z；status `failed`，无 activeRun。
- 原始错误：`You’ve hit your usage limit. Upgrade to Pro (https://chatgpt.com/explore/pro), visit https://chatgpt.com/settings/usage to purchase more credits or try again at 9:44 PM.`
- 已有部分只读读取，但没有完整发现/Standards/Spec 结论，审核质量为 UNKNOWN，不可记 PASS，也不是代码被判 FAIL。

## R2 — 用户恢复后的一次同设置新审核

用户明确要求 `Continue where you left off.`。恢复时 HEAD/分支/工作区及 T3 绑定未改变，工作区干净；实时 remote main 仍为指定 base，无任务远端分支或 PR。UTC 当前时间核验为 2026-10-25 15:05:33（Perth 23:05），晚于 R1 的 21:44 重试提示。没有付费、更换 provider/model 或自动循环重试。

重新读取 live catalog 后，新建一轮 delegate_task，携带原完整简报、R1 错误及无既有审核结论的状态。平台实际返回相同 provider/model/options。

- taskId：`node:delegated-task:command%3Amcp%3A99709772-9724-4db4-b648-3705c5ef789a%3Adelegate-task%3At03-independent-review-r2-4090b46`
- childThreadId：`thread:delegated-task:command%3Amcp%3A99709772-9724-4db4-b648-3705c5ef789a%3Adelegate-task%3At03-independent-review-r2-4090b46`
- 完整结果已返回：Standards=FAIL，Spec=FAIL；两项 P2，无 P0/P1。该结论只适用于4090b461d057179dd1a9443787c3676c658dfb31。原报告见平台 R2 会话；审核者没有写入、安装或重跑测试。
- S1：contracts.py:77/92–109 原发布时间只支持 UNKNOWN/DATE/带时区SECOND，无法保留分钟或未知时区的来源时间；要求保留真实精度，不补时间。
- F1：infrastructure.py:212–220 按 Run 查询却校验同 Evidence 全部后续提交的用途文件；B独有用途文件损坏会错误影响A。要求精确限定本次输入并保留最初Authority必需依赖。
- 其他主要项 PASS：Owner/正式Workflow/CAS去重/镜像独立性/事务及Outbox/恢复/版本环境隔离/最小范围。真实PDF及用途/GateA/StrictPIT/价值仍UNKNOWN，不是本轮两个P2的根因。

收到完整独立结果后由主执行核对、保存发现与处理；若仍受限则保持真实审核阻塞。审核未完成前不宣称可审核 PR 已交付，也不以主执行自检替代。

## 主执行处置（待固定版本复核）

S1 在本票未发布的入参中增加 MINUTE 及 published_timezone_known；published_at 保持原字符串，分钟不补秒、未知时区不补偏移，均不提供 available_at 或 PIT消费资格。增加四组带/不带时区的分钟与秒的原样 stage/contract round-trip 以及时区声明冲突反例。

F1 为 Evidence 保存不可变 origin_request_id（0003尚未远端发布），精确查询本 Request 的 lineage 与最初 Authority 的 authority_lineage；分别核验本次用途依据及原始必需依据，拒绝缺失血缘。validate 在新接收/恢复时也核验既存 Authority 的原始依据。新增两次独立提交不同用途依据的 missing/corrupt 反例，证明查询集合不被后续提交改变，B缺件不影响A，A/原始必需依赖缺件仍拒绝。

使用新的隔离 TEST runtime-r3 验证修正后的空库迁移，旧 runtime-v1/runtime-empty 原样保留、不复用旧 schema。修复由原主执行完成，未启动T04。后续固定SHA、实际验证、独立复核结果另补，不提前宣布PASS。

## R3 — 修正版本独立复核PASS

- taskId：`node:delegated-task:command%3Amcp%3A99709772-9724-4db4-b648-3705c5ef789a%3Adelegate-task%3At03-independent-review-r3-001dc0e`
- childThreadId：`thread:delegated-task:command%3Amcp%3A99709772-9724-4db4-b648-3705c5ef789a%3Adelegate-task%3At03-independent-review-r3-001dc0e`
- 固定受审HEAD：`001dc0e11e57fca496b3e034d3b9493d3e907a94`；base不变。provider/model/options仍codex/gpt-6.1-sol/medium/default。
- 实际完成结论：Standards=PASS、Spec=PASS，限T03合成工程闭环；S1/F1两个P2关闭，无新增P2+。审核覆盖完整16文件及修复，不只核对总结，未写入/安装/重跑测试。
- 主执行已读取完整结果并对照实际差异核验；完整原报告见[t03-r3-report.md](t03-r3-report.md)。审核结束时工作区干净，HEAD未变。保存报告之后的文档提交不改受审代码、迁移或测试。
- 真实PDF/Source Usage/GateA/StrictPIT/使用价值仍UNKNOWN；PDF envelope/hash及无下游consumer限制不删除。审核PASS不授权merge/清理/T04。
