# T18 单用户恢复版本准备

本文件给维护契约 v2 的 P3 支持目录提供待审核输入。T18-A 的旧格式与旧入口仍绑定 `0023_fill_delivery`。新支持路径需依版本验证后登记。这里以 T20 主线合并提交 `61309337a7eed44395f6770dbe4de11d0c03c60f` 和 T20/T22 文件树 `5d1ab3d5aa100f3b6e6ccfa3f5ed4510d52c7d1a` 核对增量。已核实主线 `3a7c7645752e4dff053e2c8b25786875fcf7999f` 的迁移头为 `0025_learning_review`。PR #48 候选 `353cb43b581107b7a321b84ae280e26e3fab069a` 增加后继 `0026_scheduler`，以下只登记其待验证的恢复覆盖范围。

| 来源版本 | 新增权威成员及校验 |
|---|---|
| `0024_monitoring_reevaluation` | 纳入 `monitoring.rules/observations/triggers` 与 `workflow.monitoring_inputs/monitoring_requests/monitoring_outbox`，冻结列、键、约束、不可变触发器及原有六表行内容。对历史触发与 Main 结果分别调用 Monitoring 和 Main 的历史读接口，验证精确 Market、Portfolio、Decision 引用及 T02 因果。冻结未发布意向、已提交未交付等边界保留原阶段，不因恢复重发。 |
| `0025_learning_review` | 再纳入 `learning.inputs/results/publications/outbox/horizons` 及保护函数和触发器。`inputs.content_key` 与 `content_hash` 绑定冻结字节，再从已验证类型解析声明的 `horizon_key`、版本前驱及相关权威引用；目录中的 `horizons.horizon_key` 同样要闭合到实际原件。已发布 ReviewCase、Declaration、ChangeProposal 走 Learning Owner 历史回读，逐项核对冻结时点、工作流、发布和 Outbox。核验未发布的 `learning.inputs` 只按冻结输入验证。 |
| `0026_scheduler`（PR #48 合并后复核） | 对 `workflow.schedule_definitions`、`workflow.schedule_events` 核对完整行、冻结定义和摘要、原事件顺序及身份、逻辑日期和记录时间、历史保护触发器及唯一约束。核验源与恢复目标的 identity 序列能够继续分配未使用编号。通过 Scheduler 与 T20/T02 权威读路径核对批次归属、未决意向、已认领运行、回执原事件及正式发布引用。调度表没有独立 CAS 内容键，其精确引用所依赖的 Owner 原件继续纳入联合校验。核验阶段只读，不执行 tick 或产生新的业务准入。 |
| 后续实际版本 | 针对真实单头逐版本列新增表、约束、CAS 引用和 Owner 读路径。只有完成数据库及 CAS 联合恢复、原版验证、受控升级和最终 Owner 重建，才登记为受支持。 |

## 拟验证的恢复路径

1. 在匹配版本的受管维护窗口先取得数据库及 CAS 的一致静止边界，保存发布清单、备份集合、原始工作流状态和维护证据。由新版本的独立恢复目录定位实际 adapter。未经登记的 schema、结构或引用得到拒绝。
2. 将各已登记源版本（当前准备 0024、0025，以及等待合并确认的 0026）的备份分别恢复到对应获准的新空目标及独立 CAS，独立验证原版再根据已审核迁移逐段升至最终版本。保留跨版本迁移的收据和原始清单。迁移后对原账本、PortfolioState、T02 的在途阶段及新 Owner 事实分别比较。目标需要新代际配对和显式放行。
3. 受控反例包括缺 CAS、换掉内容哈希、错资源代际、目标已有应用状态、缺正式历史发布或 Outbox、历史 run 尚未完成、进程中断以及放行响应丢失。每个反例保留可核查状态，阻止产生重复业务结果或未经审核的恢复放行。

## 目前的实现与资源门

- P0a 已有纯内存契约及限定独审。P0b 仍需明确 scratch 与预算，在获准根中验证锁、进程退出和回执。
- P1／P2 在最终单头、独立 SQL 权限与受管写入口设计明确后开展；P3 需逐一核实 TEST source、合法空 target、分离角色、CAS 根及容量。暂未有这些新增运行资源的批准与身份证据。
- 仅做静态映射。未改变旧恢复入口、数据库、权限、真实运行或备份资格。既有 0023 的验收证据与 0024／0025 的迁移 CI 继续分别使用。

## 2026-11-30｜P1–P3 一次性资源决策单

P0b 固定 `5182d9e` 的 Windows 本地验收已闭合。现有 Windows 工具目录已有 PostgreSQL 18.6、initdb、pg_ctl、pg_dump 与 pg_restore，仅验证了文件存在和版本，尚未启动实例。D 盘为 NTFS，预检约余 64.7 GiB。未观察到运行的 postgres.exe 或占用拟用端口的连接。旧 T18-A 资源固定 0023，旧 B 资源和累计配额保留历史；P0b scratch 只曾获准本地文件锁测试，三个范围均不可作为本轮可写源或恢复目标。

| 请求 | 建议授权范围与用途 | 可替代、阶段门 |
| --- | --- | --- |
| P1/P2 TEST 源 | `D:/TradingSystem_Development/T18-v2-TEST-source`，loopback `127.0.0.1:63371`，一个新建 PostgreSQL 18 集群，一个专用合成 TEST DB 与同代际 CAS。验证受管写 STOP/CLOSED、真实锁等待、回滚、原会话结束和显式放行。不放真实投资数据。 | 已获准且能证明版本、代际、角色、空间及合成事实资格的现有 TEST 源可替代，当前无。只核准源可先做 P1/P2；目标保持未创建。 |
| SQL 身份 | 所有角色限定在本次专用集群。APP 保留既有业务职责，recorder 仅执行 begin/end，observer 只读且使用登记目录，operator 仅条件更新门并追加事件，gate owner 为 NOLOGIN。仅专用 provision 身份可安装 DDL/角色、切换 APP 和 recorder 登录、执行恢复。 | Windows 普通用户保持原样，无管理员、系统账号或系统级 ACL。operator 无全局 CREATEROLE；observer 无默认 pg_monitor。若无法证明凭据在同用户边界内妥善保管，或 observer 无法识别注册 backend，停止对应步骤。 |
| P3 洁净目标 | `D:/TradingSystem_Development/T18-v2-TEST-target`，loopback `127.0.0.1:63372`，一个独立新集群及独立空 CAS。从未承载应用对象，创建证明、cluster identity、DB OID、CAS 根与新 nonce 均独立。先恢复原版逐字节验证，再受控升级和重建 Owner 状态。 | 可指定相同证据条件的已获准洁净目标。数据库改名、旧资源重置或新 schema 不构成洁净目标。P2 证据及目标路径、端口预检通过后排他创建。首次恢复写入前再验实际集群、DB、CAS 身份和洁净状态。 |
| DB / CAS / archive / WAL / 日志预算 | 本轮新增总上限 **6 GiB**，提前停止线 **5 GiB**，最多累计 **2 个新集群**、并发至多 **2 个**。合成样本每个源版本预计 DB 预算 **64 MiB**、CAS **32 MiB**。总体计入失败残留和证据；按实际测量和阶段预测入场。 | 普通用户无系统硬配额。启动前核验至少留下 1 GiB 检查间隔的超量余量；逐阶段记录 DB/CAS 复制、WAL、日志与 archive 暂存的最大预估增长，预估无法落在余量内即停。达停止线不得再启动写阶段。端口被占、路径存在或出现重解析点即停，不迁移其他服务。失败资源保留供取证。 |

凭据仅由受控进程经核准的 SecretProvider 或 stdin/权限受检的短时凭据文件交给对应连接。禁止放入命令行、日志、回执或 Git。若普通 Windows 用户当前没有符合该隔离要求的机制，动态步骤暂停，另提供最小差异评估。现有凭据机制是否满足条件待核，旧资源凭据不复用。

T18-v2 §8 另外要求自动备份至独立介质，并在实际首次使用前、季度及重大存储变化后复演。同一 D 盘的两个隔离根只验证 TEST 逻辑恢复；不同盘符也不能证明物理独立。请指定或暂缓独立物理介质及其可用容量，并确认自动备份频率与保留、恢复点与恢复时间目标。正式灾难恢复在这些输入和实测齐备前保持未验。该项不阻断本单获准后的合成 TEST 验证。

资源许可单独授予 TEST 实跑，不决定支持版本。没有合法目标时可继续静态目录和 P1/P2 源验证，P3 保持 NOTRUN。新版恢复仍需含实际 F 的源备份、对应 target 的独立回读，在同一父链内核对 schema、数据库行、CAS 闭包、T02 原状态与 Owner 正式重建。一次使用目标后不能再声称其洁净。若后续必须分别实证多个不同源版本的独立空目标，需要追加目标或收窄首轮支持版本，不能复位旧目标充数。建议首轮联合恢复跑最终受支持版本，并按已审核的升级范围处理旧版。实跑仍须绑定精确最终单头、DDL 独审及角色预检。

### 基线和推送前离线收据

远端 main 固定 `3a7c7645752e4dff053e2c8b25786875fcf7999f`，已含 T20/T22。T21 本地候选 `56570919c8a5559fc8b8d2761f716ed910e0d6f0` 正式 CI 仍未启动，保留为条件输入，尚未纳入 main。P0b `5182d9e` 只增加文件控制，没有新迁移。T24 回放准备未纳入本轮 P1 DDL。Alembic ScriptDirectory 只读核对候选唯一头为 0026，未加载数据库配置。相关 Git blob 如下：

| revision | 父版本 | Git blob |
| --- | --- | --- |
| 0023_fill_delivery | 0022_approval_human_wait | `438ce3ddf067597f483e9c41f803fd37910c5f00` |
| 0024_monitoring_reevaluation | 0023_fill_delivery | `f39b4f140f1600858855545a26ab2559e1c9a540` |
| 0025_learning_review | 0024_monitoring_reevaluation | `72cff51c3be5140fa7d03c94b066db5a6af459fd` |
| 0026_scheduler（候选） | 0025_learning_review | `cd66d4786dc5cba4533831829c36313d8be7b11c` |

源、目标、角色、预算均待批；F 必须由最终合流收据确定。此收据不解除 P1 生成 DDL 前的冻结要求。

## 本轮授权及源预检回执

已获准按上表的两个固定根与端口、角色分工及总容量控制推进一次最终受支持版本的 TEST 逻辑恢复。独立物理介质及其采购暂缓。沿用 P0b 的 Windows 限定验收。

使用现有 PostgreSQL 18.6 的 TEST-only provisioner 创建源。确认普通 Windows 令牌、无链接根、当前用户及现有系统内建身份的凭据 ACL、实际侦听 127.0.0.1:63371，DEV DB 和角色缺失。标准迁移入口实际升级到 `0025_learning_review`，以 APP 登录复核库及角色身份。只读查询确认尚无 workflow runs、原件记录、PortfolioState 或 Learning 发布。创建批准的三个登录角色与 NOLOGIN 门所有者；这些新身份无 superuser、createdb、createrole。准备源尚未纳入正式维护门。初始文件 49,782,929 字节，基础迁移后 72,365,377 字节。目标未创建。原 A/B 工作区及根不纳入。

## 个人系统备份建议

以下仅为后续决策的候选值，须用实际 TEST 备份和恢复耗时校准。建议每个有新采集、计算或记账结果的使用日结束前做一次一致备份，迁移或显式维护变更前额外做一份；长时间未开机不记作已完成，重新启动先核查上次备份。可先保留最近七个有效使用日的备份及四份周备份，容量不足时先核验证据依赖再清理。参考目标为最多重做一个有写入的使用日、在启动恢复后一个工作时段内完成可核验回读；待样本规模、耗时和实际介质确认后再定数值。首次正式使用前、以后季度及重大存储变更后复演。当前同盘逻辑 TEST 不证明物理盘损坏后可恢复。
