# T18 个人维护 v2：实施映射与分包候选

日期：2026-11-25。映射版本：`t18.personal-implementation-map@1`。状态：**MAPPING_CANDIDATE / CODE_NOT_STARTED / RESOURCE_UNQUALIFIED**。本文件承接固定契约，不修改契约，也不是独立审查或实施验收。

## 1. 固定输入、实际绑定与本轮边界

规范基准为 `7508409eaf89ca21f7181180bb0d20583753d222` 的 [T18 v2 契约](T18-personal-maintenance-v2.md)，尤其 §4–§10。已回读 [R3 独立双轴原始回执](t3-thread://v2/37ccf30f-321a-441e-b13c-5cb64d355e13/thread:delegated-task:command%3Amcp%3Ab6819c1e-a767-4931-893b-80d0eb448ef4%3Adelegate-task%3Ats-formal-20261125-t18-contract-audit-r3)：Standards=PASS，Spec=PASS，范围仅为该 SHA 的静态设计；R1、R2 的 FAIL 与 F1/F2 历史保留。契约末尾原“待审”段是当时交付快照，本映射引用真实回执，不原位改写快照。

本轮授权来自[正式工程总调度](t3-thread://v2/37ccf30f-321a-441e-b13c-5cb64d355e13/31bae53c-d4d2-46db-8353-d3afeb2f9a2c)：原契约作者准备最小可编码、可独审的映射，只新增本文件并作一个本地提交。正式用户集中授权仍是上位范围，资源/费用/PROD 等限制不变。无关联 Issue，不另建台账，不派子任务。

实际 cwd/Git root：`C:/Users/tanghulu/.t3/worktrees/TradingSystem/t3-0f748b3a-71bdd43355979d09`；branch：`t3/t18-maintenance-contract`；起始 HEAD/base：`7508409eaf89ca21f7181180bb0d20583753d222`，clean。工程基础代码来自 `aee7c272ca5a1419cebaca109e20e5d06724bb41`，其后本分支仅有契约文档提交。common Git dir 为 `E:/ChatGPT/_Projects/TradingSystem/.git`；不改变原 main。交付提交另报 SHA，避免文档自引用。

只读核验的旧 B 为 `D:/TradingSystem_Development/T18-B-release-gate-20261109`，clean HEAD `689c0d4c7881ad05e46acbf52ea4260bab206372`；冻结契约为 `d715445d08dde9359d67285864e226ab9045c682:docs/implementation/T18-B-release-gate.md`。它是独立 clone，**只作代码/失败证据来源，不接管其进程、数据库、账户、权限或 runtime**。本工作树没有其维护模块/0024，原 B 未在远端的状态按本次派单输入处理，本轮未向远端查询或写入。

同时读取 [正式不变量](../../invariants.md)、[实施入口](README.md)、[IP-6D](sources/ip-6d-final-spec-user-20261021.md) §4.35–4.42/§5.10、[IP-6E](sources/ip-6e-ticket-breakdown-user-20261022.md) T18、[T18-A](T18-A-backup-restore.md)。本轮不编码/实作 DDL、不连接 PG、不启动/创建环境、不读密钥、不改系统账户/ACL、不付费、不 Push/PR/Merge；PROD 禁止。

## 2. 最小闭环与分包门槛

先把版本/身份/状态与摘要做成离线可审的纯契约，再落实 DB 权限与运行会话，最后接全写入口及恢复链。这样可先交付小包，而无需用未核准目标验证。仅有 P0 不能开门，P1 不能单独宣称产品受保护；完整准入等待 P2/P3 及对应独审。下列是**未来路径候选上限**，不是本轮写入白名单；映射独审后由总调度按已有授权接续。

| 包 | 精确路径 | 交付及进入下一包的门槛 |
|---|---|---|
| P0a 纯内存初包（本轮范围） | 新 `src/trading_system/platform/maintenance_contracts.py`、`src/trading_system/platform/release_manifest.py`；新 `tests/test_t18p_contracts.py`、`tests/test_t18p_manifest.py` | 具体闭集 DTO/状态/身份/引用、规范化摘要及无副作用比较；仅消费调用方提供的内存值，不采集真实运行组合，不写锁/回执文件，不接 engine/角色/DDL/业务入口 |
| P0b 锁与文件部分（等待 scratch） | 新 `src/trading_system/platform/maintenance_io.py`、`tests/test_t18p_locks.py` | 真实锁、身份创建及回执文件读写单列；必须先有明确 scratch/预算授权与对应独审。P0a 测试通过不构成 P0b 或整体 P0 运行验收 |
| P1 DB 及会话原语 | 新 `src/trading_system/platform/maintenance_gate.py`、`src/trading_system/platform/maintenance_session.py`；新 `migrations/versions/t18_personal_maintenance_v2.py`；新 `tests/test_t18p_schema.py`、`tests/test_t18p_session.py`、`tests/t18p_support.py`、`tests/t18p_worker.py` | §3 的单头父版本先明确，§4–§6 的 SQL/权限候选独审后才生成/运行 DDL；真实测试另需资源批准。门、两表、窄函数及 begin/end/observer/运维路径形成固定候选，单测不替代真 PG |
| P2 守卫与受管入口 | 新 `src/trading_system/platform/guarded_cas.py`、`src/trading_system/release_cli.py`、`tests/test_t18p_gate.py`、`tests/test_t18p_process.py`；修改 §7 所列现有文件 | P1 语义/权限通过；所有真实写构造点与事务同连接接入，close/release 和 F1/F2 全路径可测试。未接完前禁止对长期数据开启 v2；资源不足不运行 PG 场景 |
| P3 联合恢复与版本桥 | 修改 `src/trading_system/platform/recovery.py`、`src/trading_system/platform/recovery_contracts.py`、`src/trading_system/recovery_cli.py`；新 `tests/test_t18p_recovery.py`；按需修改 `tests/t18p_support.py`、`tests/t18p_worker.py` | §8 支持矩阵、两端角色与目标资格先审；真实 DB+CAS 备份→新空目标恢复→独立只读验证；A 原默认行为不放宽。无目标即 BLOCKED，不降低 backup_required |
| P4 集成与交付 | 修改 `.github/workflows/t01-quality.yml`、`tests/conftest.py`、`tests/test_postgres.py`、`tests/test_architecture.py`；新 `docs/development/personal-maintenance-test.md`；更新本映射的交付段 | 单一候选树、P0–P3 关键测试、独立实现两轴；标准 CI 精确绑定该 head。远端操作须本包实际授权，本子任务不执行；Merge 仍另授 |

每包只在原作者目录写入，先固定输入 SHA、路径差异和已满足门槛。新的主线/T20 改动进入后先检查受影响路径，不机械重测全库；接口/DDL/恢复支持发生实质改变则补相关审核。设计 PASS 不提前填任何 V 项 PASS。

## 3. 迁移命名与 T20 单头整合

本地基础头是 `0023_fill_delivery`；旧 B 的 `0024_maintenance_gate` 是历史私有分支版本，不能作为本次已安装前置，也不能把 T20 的新迁移碰巧编号 0024 当成维护表。DDL 候选文件使用无数字路径 `migrations/versions/t18_personal_maintenance_v2.py`，其 `revision` 和 `down_revision` 在合流前由总调度锁定，本文分别记 `R18` 与 `H`，**不是可执行版本字符串**。

推荐最小整合：T20 与 T18 的获准候选确定顺序后，T18 新迁移接在包含 T20 的单一头 H 之后；若集成选择 T18 在前，则由 T20 作者将其未发布/未部署迁移接在 R18 后。只由各自唯一作者改各自新文件，不改历史 0001–0023，不直接编辑 T20 文件、不自动移动已部署 revision。出现已部署多头则停止相依 DDL，另给显式 merge/兼容计划，不暗中重命名历史。

DDL 开始前的整合回执必须覆盖最终实际纳入的 **T18/T20/T22 全部候选**：逐项列 actual HEAD 完整 SHA、dirty/WIP/审核/合入状态、每份迁移文件 hash、revision/parent、有序父链、各 Authority/引用闭包/Owner 重建/恢复目录版本；未纳入者明确排除及原因。汇合后再记录唯一最终头 `F`、empty→F 与 supported previous→F 的路径、业务表与两控制表归属，不能仅收两候选或预选版本编号。无 DB 的图检查可用 Alembic ScriptDirectory 读取文件，不连接环境；任何引入 env.py/Secrets 的命令不算离线。仅有编号相同、文件名或表数相同不能认定兼容。本轮 P0a 不采集这些实时输入，不把当前值冻结为未来合流事实。

契约 §8 的 empty/0023→旧 0024 是语义候选，不是新部署 revision。实施支持目录须把这些场景对应为 empty/0023→F 的实际链，并分别验证 T20 历史语义；F 若加入其他未核组件则不自动受支持。旧 B 现存 0024 资源只读留证，不列 v2 原地升级路径；不导入其 gate/OPEN/epoch。

`migrations/env.py` 将接收经身份核验且绑定 operation/阶段/迁移链的专用 Connection；裸 caller Connection/环境 skip 值不构成授权。普通 APP 启动不迁移。DEV 现有 bootstrap 与 A 固定 0023 采用独立已核入口，不能把 v2 缺门解释为可写 legacy。`BOOTSTRAP_REVISION`、支持目录和 profile 必须按实际 F 分别定义，禁止全局把 A 的 `SCHEMA_REVISION` 改 F。

## 4. 两张语义表：字段、约束与事件归属

复用旧 B 的表名/责任，**新候选数据库中创建** `platform.maintenance_gate` 与 `platform.maintenance_events`；本工作树当前不存在它们。不会向旧实例 ALTER，也不增加第三张会话表/授权表。以下为待独审 DDL 说明，无 SQL 已执行。

### 4.1 maintenance_gate 单例

| 字段 | 类型/空值候选 | 约束与负责接口 |
|---|---|---|
| gate_id | smallint，非空，主键 | 只能为 1；缺行/多行运行期拒绝，DELETE/TRUNCATE 拒绝 |
| gate_contract/state | text，非空 | 固定 `t18.personal-maintenance@2`；状态闭集 OPEN/CLOSING/CLOSED/MIGRATING/VERIFYING/READY_TO_RELEASE |
| epoch | bigint，非空 | >=0；初始 0；每次状态转换严格 +1，expected state/epoch/incarnation 条件更新；会话开始/结束不增加 gate epoch |
| resource_incarnation | text，非空 | 非空、创建链绑定；正常生命周期不改，恢复新资源新建，不在旧行换身份 |
| database_identity/cluster_identity/cas_root_identity | 各为 jsonb 闭集对象，非空 | DB 名＋OID、cluster system_identifier＋data_directory/loopback endpoint、CAS 真实路径/平台文件身份＋nonce；组成契约 resource_identity，禁止 caller 仅报字符串通过；不能直接复用旧 B 将三者序列化为 text 的比较代码 |
| operation_id/from_release_hash/to_release_hash | UUID/text；初装可空 | maintenance operation 必需；摘要非空时 64 位小写十六进制；OPEN 对应已验证 release；不把 code SHA 混作 manifest hash |
| last_verified_hash | text；初装可空 | READY/OPEN 必需且来源为真实验证签发链；session 函数无权改 |
| runtime_session | jsonb，非空 | 闭集见下段；UNKNOWN/缺键拒绝，不用 NULL 等同 CLEAN |
| reason/actor/updated_at | text/text/timestamptz | actor、时间非空，由受控入口采集；actor 不是人的批准签名 |

`runtime_session` 精确键为契约的 `{nonce,root_process_identity,backend_identity,start_epoch,state,outcome,verification_hash}`。NONE 仅初装，身份/nonce/start_epoch/outcome/hash 为 null；ACTIVE 的 nonce、根身份、backend 身份、start_epoch 非空，outcome/hash 为 null；CLEAN 保留同一身份与 nonce，outcome=COMPLETED 时不伪填验证 hash，outcome=RECONCILED 时 hash 必需且匹配 operator 事件。root 身份含 PID、进程启动时间、实际 Windows principal、已登记子进程/执行代码摘要；backend 身份由数据库采集 PID、backend_start、session_user、DB/cluster 绑定，不接受调用方覆盖。

DDL 的 JSON 形状检查只承担闭集/类型/空值组合；跨表唯一结束、原始证据、进程存活等由窄函数与应用观察器共同校验。SQL 无法证明 Windows 根进程实际身份或生命周期锁持有；受信 wrapper 用 OS 实测证明，未知拒绝，不声称抗同用户恶意伪造。不可用 JSON 自述替代实测。

### 4.2 maintenance_events 追加事实

保留旧 B 的 `event_seq` identity PK、唯一 `event_id`、`operation_id`、`authorization_id`、`from_state/to_state`、`expected_epoch/actual_epoch`、`resource_incarnation`、`evidence_sha256/log_sha256`、`result/error_category`、`actor/reason/recorded_at`、`prev_event_hash/event_hash`；新增 `gate_contract`、`event_kind`、`session_nonce/root_process_identity/backend_identity/session_start_epoch` 的有类型成员。event_seq/epoch 为 bigint，身份/动作/结果等为 text，进程/backend 为闭集 jsonb，recorded_at 为 timestamptz。operation_id/event_id 非空且按 UUID 文本校验；authorization_id 只在相关授权动作非空，hash 非空时校验 64 位小写十六进制；prev_event_hash 仅首事件可空。session 专有成员仅相关事件非空，其他事件显式 null。session 事件与 gate 字段不得只靠自由 reason 字符串关联。

event_kind 闭集：INSTALL、STATE_TRANSITION、SESSION_BEGIN、SESSION_END、SESSION_RECONCILED、REJECTION。result 沿用 APPLIED/REJECTED/UNKNOWN；拒绝记录不是成功状态转移。SESSION_BEGIN/END 的 from/to state 与 epoch 相等；STATE_TRANSITION 的 actual_epoch=expected_epoch+1。CLOSING 事件保留 from OPEN epoch，permit 与 end 只接受该直接关系，不接受“任意相邻 epoch”。

约束候选：成功 SESSION_BEGIN、SESSION_END 各自按 `(incarnation,session_nonce,event_kind)` 唯一；RECONCILED 也必须唯一并与 END 互斥，由锁定 gate 的同事务核验；释放成功的 authorization_id 唯一，拒绝/未知不消费授权。事件 UPDATE/DELETE/TRUNCATE 均拒绝，sequence 不给 APP/recorder/observer；数据库重启造成 sequence 间隙不表示事件遗失，不要求序号连续。hash 链用于损坏检测，不声称抵抗 owner。

所有状态/会话更改与对应 APPLIED 事件在**同一数据库事务**提交；缺事件即不构成终态。DB 时间记录在事务内；外部命令回执独立记“响应未知”，不得反过来决定数据库提交结果。若记录拒绝须新短事务，不在已回滚事务中声称拒绝日志已持久；写拒绝失败单独报告 UNKNOWN。

## 5. 连接、实际数据库权限与窄函数

建议复用 APP `ts_test`；新增逻辑角色别名 `GATE_OWNER/RECORDER/OBSERVER/OPERATOR` 分别拟名 `t18p_gate_owner/t18p_session/t18p_observer/t18p_operator`，最终名字绑定获准资源包。本节是权限候选，不批准创建 DB 角色或修改既有资源。Windows 仍单用户，不创建系统账户。

| 连接类别与实际 SQL 身份 | 允许权限 | 明确拒绝 |
|---|---|---|
| 普通 APP：ts_test | 原有 Owner 业务权限；SELECT 两门表；正常事务许可所需只读 SQL | 两控制表直接 INSERT/UPDATE/DELETE/TRUNCATE、sequence、CREATE/替换维护函数、SET ROLE operator/owner/recorder；不持运维凭证 |
| 根进程专用 APP 记录连接：t18p_session | CONNECT、USAGE platform、仅 EXECUTE `session_begin_v2` / `session_end_v2`；同 backend 跨两个短事务保持 idle | 业务表读写、普通业务许可、CAS/发布、两控制表直接写、SESSION_RECONCILED、release；不得继承 ts_test 权限 |
| observer：t18p_observer | CONNECT、USAGE 指定 schema；SELECT 门/事件及已列明的兼容/完整性输入；读注册 backend 状态的窄投影 | 一切业务/控制写、session 函数、CREATE/TEMP、recover、探针；读不到关键身份字段即未知 |
| operator：t18p_operator | 两表 SELECT、gate 条件 UPDATE/初始化 INSERT、events INSERT、相应 sequence USAGE；明确只读完整性目录；操作能力由受控 CLI 再核 | 不授业务 DML；events UPDATE/DELETE/TRUNCATE 不授；不默认给 DB owner/CREATEROLE/跨库角色能力 |
| NOLOGIN gate owner：t18p_gate_owner | 维护表/函数所有者，供固定函数执行；不可被 APP/recorder/observer SET ROLE | 无可登录凭据，不让其成为通用业务连接 |
| provision/恢复控制：独立获准身份 | 仅授权资源的创建、精确 DDL/role 安装、APP/recorder LOGIN↔NOLOGIN、pg_restore 阶段 | 不经 open_engine 变普通 APP；不授给 operator 全局 CREATEROLE 来解决关登录；不读/使用旧 admin Secret |

记录连接属于 APP 信任域但权限单独隔离，这不是把普通 APP 连接标一个布尔值。它只能预先在 OPEN 打开；记录 backend 登录后由根进程独占。关闭时 APP 和 RECORDER 均 NOLOGIN，已存在的记录 backend 可完成窄结束，断开则不得重连。会话记录连接不挂普通业务 before-SQL guard，凭 ACL/窄函数限定能力，不提供通用 unguarded engine 工厂。

两函数使用 SECURITY DEFINER（由固定所有者执行的数据库函数），固定安全 search_path、对象全限定、无动态 SQL，PUBLIC 的默认 EXECUTE 撤销，仅向 RECORDER 授 EXECUTE。禁止 PUBLIC/APP 在可搜索 schema CREATE、禁止临时对象遮蔽；函数所有者与部署权限核验进入 V02/V07。begin/end 不接受任意表名、SQL、角色或目标状态；身份取 `session_user`、`pg_backend_pid()` 与当前 backend_start，不能只比较调用方参数；SECURITY DEFINER 内 current_user 是函数 owner，不能误当认证主体。

`session_begin_v2(expected_identity,expected_epoch,previous_evidence,nonce,root_identity)`：锁 gate 行，复核 NONE/CLEAN 与事件、版本/发布/代际及读写间未变；仅 OPEN，写 ACTIVE＋BEGIN。`session_end_v2(expected_identity,start_epoch,nonce,root_identity)`：同认证 backend、同 nonce/根、当前仍原 OPEN 或直接匹配 CLOSING，写 CLEAN/COMPLETED＋END；既有完成则拒绝再次 END，不以重试查结果。不得调用业务许可或在此函数更改 gate 状态/epoch/验证 hash。operator 的 RECONCILED 路径独立，须 CLOSED、验证 hash、原身份及旧写者结束证明；再新授权 release。

observer 的输入包括 workflow.runs/requests/attempts、结果/发布/投递/ack、各 Owner 的版本/Policy/引用/重建输入；以 §8 的显式只读接口目录展开 GRANT，不授 `SELECT ALL TABLES` 或默认未来对象权限。注册 backend 的退出判定须 PID＋backend_start＋DB/cluster；不能只比较 PID/应用名。不显示查询文本/连接串。若系统视图在该身份下遮蔽字段，必须 BLOCKED；资源包可申请仅对 NOLOGIN gate owner 的必要统计读取能力及只返回注册 backend 的窄函数，须先审/授权，不能默认授 observer `pg_monitor` 或 superuser。此权限可行性当前未运行验证。

业务 ts_test 的历史 DB owner 不在本包静默重建；表级 ACL 可拒绝正常 DML，但不承诺阻止其恶意 DDL。须核角色成员、对象 owner、默认 ACL 以及 session_user/current_user；所有业务正例用 APP，记录正例用 RECORDER。用 provision 连接跑绿不算。gate owner 不给 APP 继承，即便同 Windows 用户可读所有凭据，v2 也只承诺受信程序遵守协议。

## 6. 并发次序、调用路径与证据

`maintenance_session.py` 负责生命周期/连接编排及 OS 观察；`maintenance_gate.py` 负责持久 gate、SQL 函数调用、事务许可、状态/授权；`maintenance_io.py` 负责固定锁/创建身份/受限回执读写。不得把 CLI 导入平台模块，不把内存 token 注册表当持久事实。

| 阶段 | 次序与连接 | 必须记录/观察 |
|---|---|---|
| 启动观察 | 根持资源生命周期 OS 锁 → observer 只读前次会话/事件与旧根/子进程/backend 退出 → 关闭 observer | 前次终态证明、当前 OPEN 版本/发布关系、真实 OS/SQL 观察；不能用成功响应替代终态 |
| 开始会话 | 仅 OPEN 打开独立 RECORDER → begin 短事务锁 gate 重核 → ACTIVE/BEGIN 同提交 → 记录连接 idle | start_epoch、实际 backend 身份、nonce、根/代码身份；读后变更拒绝，不把旧观察当冻结事实 |
| 正常业务 | 生命周期锁在外；每事务 DB shared advisory → 锁后独立 SELECT → Owner 锁/SQL；CAS 同 Connection → CAS OS 锁 → 完整文件生命周期 | 真 READ COMMITTED、实际事务/锁、同资源/nonce；记录连接不占业务屏障，不全 CLI 持 DB shared session 锁 |
| 开始关闭 | operator 单执行者锁 → 独立短事务 CLOSING/事件持久 → 释放该事务/行锁 → provision 窄阶段 NOLOGIN APP/RECORDER | from_epoch/operation/角色实查；新业务许可拒绝；旧许可同事务可结束 |
| 排空/窄结束 | operator 不持 DB 独占/CAS 等生命周期锁；APP 组等全部业务提交/文件 finally/子进程结束 → 原 RECORDER end 短事务 → 持久 CLEAN/END → 断记录连接 → 放生命周期锁 | F1：NOLOGIN 后原 backend 结束可达，无新业务准入；连接断开/未知业务副作用不能写正常 CLEAN |
| 关闭完成 | operator 得生命周期锁 → DB exclusive 屏障 → CAS OS 锁 → 核确切连接/prepared/身份 → CLOSED/事件提交 | backend 已断而 writer 存活时不能 CLOSED；未知连接不按角色整体豁免、不批量 kill |
| 维护/释放 | CLOSED 后受控 backup/DDL/verify；READY 恢复必要 LOGIN 并核 → OPEN/事件/授权消费同事务 | 不运行 recover/resume/deliver/ack；未知提交只读查 operation，不盲重复 release |
| 结束响应丢失 | 原响应 UNKNOWN；随后启动仍持生命周期锁，用 observer 读取持久 CLEAN/END 与旧写者退出，begin 原子复核 | F2 三分：未提交→阻断；已提交/响应丢失→证据充分可普通准入；已确认→同样核证据；不制造第二 END |

begin/end 锁 gate 行只在短事务内；close 绝不能持 gate 行锁等生命周期释放。operator 独占屏障不能在 end 之前取得，否则会反向堵塞。observer/RECORDER 的连接 PID 按阶段逐个登记，不按角色整体豁免，也不保留多余 observer 跨越 A `_stop_write`。

业务 guard 在 CLOSING 只接受本次 from OPEN epoch 已获的**同连接/同事务**许可；新事务、savepoint 回滚已丢锁、连接池复用均不能继承 Connection.info。必须核真实 pg_locks/事务身份及 matching 关闭事件。根死亡后不开始新事务/发布阶段，旧文件进程的 finally 仍保持 CAS 锁。锁文件固定在 CAS 外，生命周期/运维/CAS 三把锁用途不同，禁止替换/重建锁路径；重入限定线程/进程，不把 fork 继承句柄当新进程已获许可。

最小实现默认单根进程；必须使用写子进程的测试/命令，在 BEGIN 前预建尚未执行业务的 worker 并登记其 PID/启动时点/执行身份，BEGIN 后不动态增加未登记写者。登记目录作为开始事件所引用的闭集证据，与 root 身份绑定；每个 worker 仍有自身 DB/CAS 许可。结束及下一次启动逐一核退出，不以根进程退出推导全部子进程已退出。需要运行中动态扩展进程树时，先补持久登记协议映射并独审，不临时加通用进程调度器。

审计权威归属：DB 只认同事务的 gate/事件；OS 观察证明进程/锁/文件；Owner 证明业务 Authority 与重建；恢复回执证明实际集合/阶段；测试父进程证明触达故障边界。调用回执只证明调用/传输，不代替任何一项。持久证据充分且原响应丢失，保留两种事实，不把传输 UNKNOWN 覆盖数据库终态。

## 7. 既有代码接入的精确范围与旧 B 处置

P2 的现有路径候选如下，修改仅限资源注入、同事务许可/CAS 和运行会话包装，不改领域算法、Owner 或金融语义：

- 平台/接线：`src/trading_system/platform/database.py`、`src/trading_system/platform/config.py`、`src/trading_system/platform/cas.py`、`src/trading_system/platform/health.py`、`src/trading_system/cli.py`、`src/trading_system/workflow/entrypoint.py`、`src/trading_system/workflow/infrastructure.py`、`migrations/env.py`。
- CLI：`src/trading_system/accounting_cli.py`、`approval_cli.py`、`execution_cli.py`、`fill_cli.py`、`fill_delivery_cli.py`、`financial_cli.py`、`market_cli.py`、`model_cli.py`、`portfolio_cli.py`、`reevaluation_cli.py`、`replanning_cli.py`、`research_cli.py`、`thesis_cli.py`（后续文件名均在同一 `src/trading_system/` 目录）。包括无 CAS 的 portfolio 命令；名字含 status 的入口按真实副作用分类。
- Owner 内 CAS 实写：`src/trading_system/approval/infrastructure.py`、`src/trading_system/decision/infrastructure.py`、`src/trading_system/governance/infrastructure.py`、`src/trading_system/model/infrastructure.py`、`src/trading_system/pcr/infrastructure.py`、`src/trading_system/research/infrastructure.py`、`src/trading_system/thesis/infrastructure.py`、`src/trading_system/thesis/valuation_store/infrastructure.py`。其他仅接收 CAS、无 put 的适配器继续通过构造注入受管 CAS；若实查新 put 出现，先补路径映射。
- provision 边界：`scripts/provision_postgres.py`、`scripts/with_local_env.py`、新 `scripts/bootstrap_personal_maintenance_test.py`。普通脚本不默认创建 v2 环境，不从文件存在推断获准。现有 Windows provision 会执行 icacls，不能原样运行满足本轮禁止 ACL 的约束；未来需另核必要凭据保护/资源授权，未核前不运行。

P4 受影响迁移回归路径精确为：`tests/test_approval_wait_migration.py`、`tests/test_fill_delivery_migration.py`、`tests/test_nonzero_planning_migration.py`、`tests/test_pcr_migration.py`、`tests/test_portfolio_accounting_migration.py`、`tests/test_reevaluation_migration.py`。保留各自历史 revision 断言；新增最终头 F 的断言，不把原 114 改成盲目 116。T18 增量仅两控制表，T20 的业务增量单列。现有 `tests/test_market_integration.py`、`tests/test_local_operator.py` 按组合影响复用，不为形式重复全量。

| 只读复用来源 | 可迁移的实现/案例 | 明确拒绝继承的路径/声明 |
|---|---|---|
| 旧 B `release_manifest.py` | 闭集 Pydantic 模型、canonical/combination、实际目录比对、非终态成员检查 | 旧 `TARGET_REVISION=0024`、旧契约默认、空目录当完整、hash 自洽当实际组合、未核历史读取者权限 |
| 旧 B `maintenance_gate.py` | READ COMMITTED、锁后新 SQL、真实许可锁检查、事件链、一次性授权与签发/消费两处核验 | 整包复制巨型模块；公开任意登记/“注册已通过”；内存 authority 代替持久消费；OPEN 提交前取消/消费；替身 transition 冒充真 PG |
| 旧 B `guarded_cas.py` / `maintenance_io.py` | 固定资源上下文、同连接 put、OS 锁全 finally、路径/nonce/预算校验；重入/fork 拒绝案例 | 默认 allow、任意 alternative lock/root、父进程锁继承即许可、清理吞原异常、失联仍发布；v2 不移植持续 ACL/S4U 依赖 |
| 旧 B `release_cli.py` / 0024 | close/verify/release 的阶段经验；两表责任与历史不可删规则 | 将旧角色 owner/宽 schema CREATE/旧 bootstrap 授权原样安装；旧 OPEN 配新资源；假定旧 0024 已部署；旧资源借用 |
| 旧 B tests | `test_t18b_manifest.py`、`test_t18b_gate.py`、`test_t18b_process.py` 的适用反例和 A 不放宽案例 | 原 114 passed/41 skipped 当新通过；无限假流/未达边界的异常当正证；脏 SHA 标 clean；transition 替身支撑释放/提交矩阵 |
| 本树 T18-A | `recovery.py/contracts.py` 的原生 archive、引用闭包、schema/稳定内容/序列/权限、Owner rebuild；`tests/test_t18a_contracts.py`、`tests/test_t18a_backup_restore.py`、`tests/test_t18a_process_recovery.py` | 改 A 全局 profile/revision/根/端口/摘要；A finally 撤销 v2 外层控制；A PASS 推出 v2 已恢复 |

原 B 在 `2170d90…` 两轴 FAIL，后续静态修复和 `689c0d4` 局部证据仍不是完整独立通过。尤其 B03–B06、B10–B12 的真实并发/故障/恢复链继续有缺口；任何搬用代码须记录源 SHA＋实际差异、按 V 项重新取证。R1 的 F1 排空死锁和 R2 的 F2 丢响应判定也不得在实现中回归。本文不裁定旧实现的新漏洞、不复现利用、不覆盖旧红证据。

## 8. 联合恢复接口与版本目录

当前 A 接口为 `backup(run_dir,set_id,...)`、`restore(run_dir,set_id,case_id,...)`、`verify(run_dir,set_id,case_id,...)`，返回原版本文档；其内部 `reference_closure`、`validate_cas_contents`、`owner_rebuild`、`validate_owner_history` 是复用点，现有 A 的外部 API/默认语义不变。P3 只增加闭集个人 profile 适配，不让 env/path/dict 成为任意恢复能力。

候选 v2 内部接口为 `backup_personal(context,set_id)`、`restore_personal(context,set_id,target_admission)`、`verify_personal(context,set_id,target_admission)`，放现有 recovery.py；context 是经过创建链、角色、版本、预算与 CLOSED/operation 核验的不可任意构造能力，含已核连接/协调锁和精确 profile。CLI 不接收 caller supplied PASS；读取同一 operation 的实际回执。正常恢复 API 不含 recover/resume/delivery/ack，故障边界只在测试 worker。

| 文档/版本 | 来源与兼容规则 | 支持状态 |
|---|---|---|
| `t18a.recovery-set@1`、`t18a.creation-intent@1`、`t18a.creation@1`、`t18a.restore-receipt@1`、`t18a.verify-receipt@1` | 原 A，固定 0023/profile；原摘要与原字节不加默认字段 | 仅继承 A 原限定证据，不扩大 |
| `t18.personal-maintenance@2` / `t18.personal-release@2` | 固定契约；运行组合含最终迁移链 F、T20 等实际组件 | 静态契约已过 R3；实现 NOTRUN |
| `t18p.recovery-profile@1` | 新的闭集资源/profile：批准根/端口/预算/角色、source/target 支持目录、协作式锁语义 | 候选，未获准具体实例；不映射旧 B 资源 |
| `t18p.recovery-set@1`、`t18p.creation@1`、`t18p.restore-receipt@1`、`t18p.verify-receipt@1` | 建议新 DTO 分支，复用字段算法但显式含 gate_contract/profile/迁移链 hash/Authority 目录版本/协调证据；版本结构由 P3 独审 | NOT_IMPLEMENTED；不能以读取 A JSON 后补字段冒充新集合 |
| `t18p.recovery-compatibility@1` | 独立 sidecar 引用原集合 hash/code/source/schema、目标 F/新代际与实际验证；不改原集合 | 候选；仅有完整真实链才可签发 |

支持目录逐项记录：source schema/代码/Authority 目录版本、backup adapter 版本、target 初始 empty 资格、restore 后原 schema、随后受控迁移到 F、工具链、gate 版本/代际和新核验。empty→F 不需要数据备份，仅在确实无 Authority 时；0023→F 必须有匹配资源和静止边界的预备份。F→clean F 需要新 adapter 的真恢复正例；不支持时明确 BLOCKED，而非把 0023 的演练当 F 的备份能力。含 T20 Authority 的集合必须增加其精确引用/Owner 重建目录，不知道结构就拒绝，不能只验 T18 两表。

backup 全程持 v2 外层协调，A helper 不能释放他人持有的锁/撤销运维控制；A 默认 ACL 分支继续原契约，新 profile 不调用其持续 OS 隔离作为 v2 必备证据。数据库 dump/copy、完整 CAS 及引用闭包来自同一静止边界。restore 只进合法新空目标，单事务、遇错终止，角色定义先按获准目录准备；不可忽略原 archive 角色引用错误。

恢复后原 gate/事件按恢复事实保留，旧 OPEN 不授新资源权限。先由外部 intent/NOLOGIN/协调锁阻断，独立验证原集合，再通过显式新代际配对的受控迁移建立新资源 CLOSED；记录旧→新身份及重建证据，不覆写旧业务事实或复用授权。两表原事件历史的表示/序号如何保存必须在 P3 给出明确恢复映射并审查；未形成可验证映射前不接受该版本恢复目标。永久丢失的 Authority 不由“新 incarnation”掩盖。

版本引用无环：Release 引用 RecoverySet hash；独立验证引用二者；gate/release 授权引用验证 hash。Manifest 的实际采集目录包含代码/tree/dirty、schema+完整迁移链、contracts、workflows/capabilities、prompts、routing、policy refs、非秘密 config、资源、toolchain/lockfile；所有目录与实际加载实现比较。新字段未知/未核不 N/A，不保存连接串、秘密值或其 hash。

## 9. V01–V14 逐项测试与最小资源门

所有新 V 项当前 **NOTRUN**。各文件负责的断言如下；单元替身与真 PG/进程结果分开，不能将不同 SHA 的成功相加。

| 项 | 路径及分包 | 必须证明 | 最小条件 |
|---|---|---|---|
| V01 | P0 `test_t18p_contracts.py` / `test_t18p_manifest.py` | canonical/hash、闭集/版本/秘密/N/A；P2 真组合补实际目录核验 | 纯内存先行；实际组合需获准 observer |
| V02 | P1 `test_t18p_schema.py`；P3 `test_t18p_recovery.py` | empty/previous→F、默认 CLOSED、两表/函数/ACL、真实 APP 与 provision 分离、历史语义 | 单头 F＋获准专用 source；完整恢复另需新空 target |
| V03 | P2 `test_t18p_gate.py` / `test_t18p_process.py` | 真事务 barrier、锁后新快照、旧许可完成、新许可拒绝、savepoint/跨连接拒绝 | 一个专用 PG、多独立 backend；不必第二集群 |
| V04 | P2 同上＋`test_t18p_locks.py` | CLI 预上传、Owner 同连接、全 finally、关闭竞争无死锁 | 一个专用 PG＋CAS，多进程可观察边界 |
| V05 | P2 `test_t18p_process.py` | backend 失效而 writer 活着，CLOSED 必须等待文件锁/清理 | 专用 PG，父进程仅终止核身份的自有测试 backend/worker |
| V06 | P2/P3 `test_t18p_process.py` | 契约 §6 全崩溃矩阵，初装/DDL/维护/响应两侧 | 自有新资源、边界标记；失败不可复位冒称新空 |
| V07 | P1/P2 `test_t18p_schema.py` / `test_t18p_session.py` | 各实际角色权限、错身份/缺门/旧资源/prepared/未知写者目标拒绝，错误资源零副作用 | 真 APP/RECORDER/observer/operator 连接；负例用新合成身份，不触碰旧资源 |
| V08 | P2/P3 `test_t18p_gate.py` / `test_t18p_recovery.py` | WAITING/RUNNING/未知提交/未complete/未ack 原事实，非终态不隐式推进 | 正式 Owner 合成建样；不手写 Fill/Ledger/State |
| V09 | P0 `test_t18p_manifest.py`；P2 `test_t18p_gate.py` | 非终态所有成员/Owner 版本及兼容缺项拒绝 | 先纯目录；真实历史对应源资源再补 |
| V10 | P3 `test_t18p_recovery.py`＋原 A 三套件适用回归 | DB+CAS→真空目标→完整性/Owner rebuild→独立验证；A 默认未放宽、不支持 F 拒绝 | 至少 source＋一个合格新空 target，需物理独立性/介质证据另列 |
| V11 | P2 `test_t18p_gate.py` / `test_t18p_process.py` | 授权错绑/重放/过期、权限恢复中断、OPEN 前后事务/丢响应真结果 | 专用 PG＋真实角色；不能 monkeypatch transition 代替提交 |
| V12 | P1 `test_t18p_session.py`；P2 `test_t18p_process.py` | NOLOGIN 后原 backend 窄 END；三种结束结果；observer 启动重核/BEGIN 原子复核、重复 END/错身份/残留写者拒绝；release 无业务效果 | 专用 PG＋生命周期/CAS 锁、根/子进程及 observer 身份可核 |
| V13 | P0 contracts/locks；P1 support；P3 recovery | 链接/身份/预算先拒绝、Secret 不外泄、原错误＋清理错误保留；不承诺硬配额/同用户强隔离 | 受批准 scratch/容量；任何 runtime 写前有具体授权 |
| V14 | P4 architecture/现有迁移回归与标准 CI | 确切 head、单头 F、DEV/A 不放宽、Windows 实测与 Linux 适用分支分列 | 现有批准标准 runner；无 CI 便记 NOTRUN，不能借旧 main 绿 |

`tests/t18p_support.py` 只接收已批准的资源计划；不会默认 provision 或 import 时创建目录/启动 PG。`tests/t18p_worker.py` 仅有闭集测试动作与父进程校验的边界，不在 runtime 放产品实现。只终止能证明属于该轮的新 worker/backend，不对未知会话批量 terminate；失败现场保留。

每个实际运行保留契约/映射/代码 SHA、dirty、完整迁移链与目录 hash、命令/起止/exit、operation/epoch/nonce、实际 SQL 身份和角色权限、cluster/DB/CAS/进程身份、触达边界及预期错误、批前后容量、原日志/证据 hash、fresh/reused/notrun。机密载体不进入 Git，日志只输出非秘密身份。原调用的“响应未知”单列；父进程与 observer 的持久查询是不同证据来源。

## 10. 资源资格、可先行项与当前阻塞

本轮只读源码/文档/Git 对象，没有扫描凭证、连接/启动 PG 或核准任何目标。原 B 8/8 集群、2 live、63281/63282、6 GiB/5 GiB 属历史授权边界，**本映射不继承为新的可用额度，也不重置累计值**；旧资源不接管。当前所有候选 source/target、端口、目录、DB 角色、介质和可用空间为 UNQUALIFIED。

P0 纯契约可不依赖运行数据库；实际 OS 锁文件测试仍需经批准的外部 scratch 及字节预算，不能顺手用系统 Temp 绕过限制。P1/P2 真 PG 最少一个全新专用 TEST source＋CAS、必要分离 DB 角色、多个 backend/worker；P3 真恢复最少再有一个明确获准且从未承载应用对象的新空 target＋新 CAS。source/target 串行使用可减少并发，但不把不同 DB 名冒充不同合法资源身份。

最低资源申请须列：新根/精确端口及冲突处理、创建证明、source/target revision 与角色、OS 普通用户可用工具链、Secret 保护方式、DB/CAS/archive/WAL/日志及失败残留保守预算、累计集群数/并发/停止线、实际盘余量和独立介质。禁止先创建后补授权。若现有工具必须 ACL 或提升权限才能保护凭据，则报告具体必要差异，不暗中运行原 provision。预算未知不能用压缩 dump 大小估算全部空间；无硬配额不承诺增长硬界。失败目标不清理/重置，额外目标也须在预算和创建数授权内。

当前最多三个阻塞/未决：

1. **本映射尚待独立审查。** 特别是 RECORDER 窄函数/observer backend 可见性、两表约束及权限候选；契约 R3 PASS 不覆盖本映射或未来 SQL。无必要设计阻塞后，P0 才可作为最小编码包接续。
2. **T20 合流的具体 H/R18/F 尚未固定。** 不需要用户选择任意编号；由总调度与各迁移唯一作者核对实际候选后冻结单头链，P1 DDL 受此门约束，P0 不受影响。恢复后门历史保存/新代际配对的具体 SQL 映射属于 P3 必审项。
3. **真实 PG/恢复资源及角色权限可行性未核准。** 真 PG 与 V10 BLOCKED；只读文件证据不使目标合格。需要资源时提交最小具体申请，期间可继续已审 P0 和独立无资源工作；不请求重复采用既定单用户方向。

本轮新增可用成果是一份能分包编码/审核的精确实施映射，没有新增运行能力。实际自检与提交 SHA 由交付回执报告；代码/DDL/测试/恢复/CI 全部未运行，未远端写入。耗时、token、实际费用无完整计量，UNKNOWN；未调用付费业务服务。下一个可见成果为绑定本映射完整 SHA 的独审结果及获准 P0；T18-C/D、PROD 与 T19 正式依赖解除仍待各自门槛。

## 11. P0a 纯内存实施交付（2026-11-25）

本段承接后续直接派单，以上 §1/§10 的未实施状态保留为映射形成时快照。映射 `3b0be54a5c11ed15fbfe0eb18acd2a5ae13dc5ff` 的[独立映射 R1](t3-thread://v2/37ccf30f-321a-441e-b13c-5cb64d355e13/thread:delegated-task:command%3Amcp%3Ab6819c1e-a767-4931-893b-80d0eb448ef4%3Adelegate-task%3Ats-formal-20261125-t18-ddl-mapping-audit-r1)已回读，Standards PASS / Spec PASS_WITH_LIMITS，仅放行纯内存 P0。原作者本轮据授权先完成 §2 的 P0a/P0b 拆分和 §3 的 T18/T20/T22 回执要求，再仅实现四个获准文件及本段，不改固定 v2 契约。

实际新增能力：`maintenance_contracts.py` 提供严格、冻结、拒绝未知字段的数据结构，覆盖 TEST 资源/代际、进程/backend、NONE/ACTIVE/CLEAN 会话形状、门引用、精确 CLOSING 关系与窄结束的结构匹配；`release_manifest.py` 提供内存 JSON 解码、规范化摘要、闭集发布内容、封装 hash、解析完整性和两个调用方提供组合的比较。复用现有 Pydantic 及 A 的 canonical_bytes/canonical_digest，不增加依赖或通用框架。

目录成员按身份唯一并规范排序；迁移链保持有意义的顺序并要求单一头，不固定版本编号。清单包含契约/workflow/prompt/routing/Policy/config/资源/toolchain/恢复引用和目录完整声明。空目录须有固定规则的 N/A 证据，UNKNOWN 不当 N/A；缺字段/未知字段、错资源/代际、摘要篡改、重复 JSON 键、非有限数字、凭据形状、后续 release verification 回引及错误恢复引用均拒绝。比较同时检查非终态兼容依据，UNKNOWN/BLOCKED 不返回匹配。

**纯层限制：** 这些值由调用方提供，hash 和结构自洽不证明实际环境、真实证据或独立测试已成立。session_end_matches 只判结构前提，不证明锁、原连接、写者排空或可提交 CLEAN；compare_release 只比较两份声明，不授予 release/业务权限。凭据检查只拒绝已知字段和形状，不能识别任意无特征秘密；因此只允许白名单非秘密成员。P0b、所有 DB/进程/文件及恢复证据保持 NOTRUN。

实际验证使用已安装 Python 3.14.7 工具链（`D:/TradingSystem_Development/T18-B-release-gate-20261109/.venv/Scripts/python.exe`），只作为现有解释器使用，不接旧 B 数据资源。PYTHONPATH 指向本工作树 src/根，已输出两个实际模块路径确认没有误测 D: 代码；未创建环境/安装依赖。设置 PYTHONDONTWRITEBYTECODE=1，Python `-B`；pytest 禁用插件自动加载、磁盘缓存/断言重写与文件捕获，全部 fixture 为内存数据。Ruff 使用 --no-cache；mypy 使用 --no-incremental --cache-dir=nul。未使用 scratch/锁文件/回执文件。

| 验证 | 实际结果与范围 |
|---|---|
| 两组定向测试 | `python -B -m pytest -s -p no:cacheprovider --assert=plain tests/test_t18p_contracts.py tests/test_t18p_manifest.py -q --tb=short`：**75 passed**；包括禁止 open/stat/mkdir/网络/子进程的纯函数反例 |
| Ruff | 四个新增文件 check --no-cache、format --no-cache 检查通过 |
| mypy | --no-incremental --cache-dir=nul --follow-imports=silent 四新增文件：Success，checked 4 source files；未声称全库类型检查 |
| 架构 | 直接只读调用既有 architecture_guard.violations(Path("src/trading_system"))，返回 []；没有运行会创建 tmp_path 的架构测试 |
| 文档/范围 | UTF-8、相对链接、完整暂存差异、diff --check 及五路径范围核对；提交 SHA 见交付回执 |

红绿记录：首轮 **19 failed / 54 passed**，问题是父级前置校验与严格 JSON 模式的解析路径不一致，以及 Literal[True] 会接受整数 1；改为类型完成后的凭据检查，并为布尔声明增加类型核验，复跑 73 passed。随后补充非终态依据变化和无 IO 反例，最终 75 passed。首次 mypy 有 25 条类型错误（exclude 的 frozenset 类型及测试 kwargs 的字典推断），已精确修正；早期 Ruff 格式/导入错误也已修正。原始失败输出保留在本会话工具记录，不将其覆盖为初次通过，不另写未授权日志文件。

本轮未开展独立实现审核；本地测试不替代其结论。无 PG、DDL、真实锁/文件、业务入口、PROD、旧资源、费用或远端操作。P0a 是本地可测试候选，下一步由总调度固定本提交组织独审；P0b 等待 scratch，P1/P3 仍受权限、单头合流和合法恢复目标门槛约束。耗时/实际费用无完整计量，UNKNOWN。

## 12. P0a 两项 Spec P2 返修（2026-11-25）

本次派单附带的固定 `e1b5fb72b1ae5bfc69b921e9c179242f9e5b2a00` 独审结论为 Standards PASS_WITH_LIMITS / Spec FAIL。历史结论及 §11 的 75 项本地通过记录保留，不改为验收通过。仅修改 `release_manifest.py`、`tests/test_t18p_manifest.py` 与本交付段，`maintenance_contracts.py`、A 和固定设计 `7508409` 不变；当前返修仍待新的独立复审。

1. **目录证据不足：** 原 CatalogCoverage 七个裸布尔值不能表达冻结契约 §7 要求的证据。现改为七个固定目录各自必需的 CatalogVerification，包含固定 catalog 身份、directory_id/version、精确成员 inventory_sha256、非空原始证据 `{object_id,version,sha256}` 集合、带时区 verified_at、PASS/BLOCKED/UNKNOWN 结果。拒绝缺目录、缺原件引用/摘要/时间/结果、无时区时间、错目录、重复原件身份和成员摘要不符；旧布尔结构不兼容，不自动升级。实际目录成员先按既有规则规范排序，再与证据摘要核对。任一侧任一目录 UNKNOWN/BLOCKED 均禁止正向比较。
2. **首次加载纯性：** 移除对 A recovery_contracts 的导入，因为该模块顶层 SOURCE_ROOT 会调用 Path.resolve。清单模块用标准库 json.dumps 的相同 UTF-8/键排序/分隔符/非有限数拒绝规则与 hashlib.sha256 实现原 P0 有限 JSON 域的相同摘要语义；不改 A、不引入共享泛化模块。四组兼容向量与从 A 源码提取的三个纯函数定义比较字节/hash，不执行 A 的模块顶层。

组合摘要保留目录身份/version/成员摘要及所有真实契约、workflow、prompt、路由、Policy、配置/资源、工具链成员；仅移除目录验证时间、结果、动态原始回执引用等验证元数据。完整 manifest_hash 仍覆盖这些证据。换验证时间/原始回执 hash/结果不会改变组合摘要；更新成员/目录身份则改变组合摘要，旧证据也不能覆盖新成员。比较结果另检查目录结果，不能因组合 hash 相同放行 UNKNOWN。所有引用仍是内存声明，未读取证据原件或证明实际运行完整。

新增首次加载测试在允许的源码加载/编译之后，用全新模块命名空间首次执行模块体：拦截运行期 Path.resolve/stat/open、mkdir、网络及子进程，并显式拒绝导入 recovery_contracts；不把 Python 解释器读取依赖模块本身冒称为禁止事项，也不宣称做了新的冷启动进程/系统级无 IO 证明。原有纯函数调用测试继续保留。测试只读加载仓库 Python 源码，没有 scratch、锁或回执文件读写。

实际复验沿用 §11 的既有 Python 3.14.7 解释器和禁缓存/禁字节码/禁 pytest 文件捕获配置：两套定向测试 **94 passed**；本次两改动 Python 文件 Ruff check/format check 通过，mypy `--no-incremental --cache-dir=nul --follow-imports=silent` 显示 checked 2 source files 成功。初次 mypy 出现 1 条测试 AST 的 list 不变性类型错误，已加精确 `list[ast.stmt]` 标注；初次 Ruff 的 5 条长行由格式化修正。工具原始输出与历史 FAIL 保留，不另写日志文件。另核 UTF-8、文档链接、三路径差异和 diff --check；提交 SHA 由交付回执报告。

本次未启动任何数据库/新环境/进程故障演练，不创建磁盘运行锁或 scratch，不改 DDL、业务入口、PROD、资源和 A，不读私有数据/秘密，不付费、不远端写入、不派子任务。动态证据继续 NOTRUN；两项修复只是提交给新独立复审的本地候选，不自签关闭 Spec FAIL。耗时与实际费用无完整计量，UNKNOWN。

## 13. P0a R2 独审与组合摘要返修

`4c2edf5` R2 Standards PASS_WITH_LIMITS／Spec FAIL。一项 P2：恢复独立验证回执和 N/A 实测依据刷新会误改变同一运行组合。只从组合投影删除 recovery_refs 的 verification 和 not_applicable 的 evidence_hash；完整清单摘要仍覆盖证据，原 RecoverySet 身份、原 manifest、code、schema、源与目标绑定和 N/A 枚举理由仍参与组合比较。复验两类回执刷新不改变组合摘要、改变完整摘要；更换实质 RecoverySet 原 manifest 则改变组合摘要。R1 两项关闭和 R2 FAIL 保留。94 项纯测试、修改两文件 Ruff／格式／mypy 通过；先前另一套 mypy 启动内部错误未作通过证据。动态锁、PG、恢复及 CI 仍 NOTRUN。

### P0b 本地 Windows 锁与文件证据

P0b 按用户本轮直接授权开工。仅使用当前普通 Windows 用户及专用 D:/TradingSystem_Development/T18-P0b-scratch-20261125。执行前检查盘根、父目录及实际目标均无重解析点。每个用例新建并仅清理自身目录，三轮均在确认空目录后移除 scratch 根。锁文件为空；四次小记录尝试每轮最多四个 8 KiB 内容上限，加少量合成标记，三轮累计即使按上界亦少于 100 KiB，低于 16 MiB。上界为应用测试预算，未使用系统硬配额。

新增 maintenance_io 的固定生命周期、运维和 CAS 文件锁、根设备和文件节点绑定、创建一次的身份和回执，以及有界摘要回读。Windows 三把锁分别由独立子进程持有，另一进程确实拒绝，子进程 os._exit 后同一文件重新可锁。回执拒绝重复创建、错根、错摘要和非法路径；硬链接与实际目录联接被拒绝；超大小限制不产生文件。真实符号链接创建获 WinError 1314，跳过，未提升权限。

首轮出错在测试握手把启动进程 PID 与实际执行解释器 PID 当作同一值，记录为 3 failed、96 passed、1 skipped。保留独立进程、管道握手及实际竞争的验证，复测为 100 passed、1 skipped；补上输入重验与大小拒绝后为 101 passed、1 skipped。Ruff 和 mypy 定向通过。Windows 用例不证明 POSIX 分支、突然断电持久性、DB 门/会话、受管资源抗恶意改写或联合恢复。本候选待独立审核。未接 PostgreSQL、系统账户、旧资源及生产环境。

### P0b R1 修订及复验

保留 R1 对 7b833e1 的 Standards / Spec REVISE。主缺口为普通加锁可按同名重建已丢失或被替换的固定锁。现将排他初始化与普通使用分开，身份记录封存三把固定锁的文件身份。常规加锁只开放已存在的文件，核身份、实际句柄和根，以及原身份记录的摘要。固定锁丢失时保持缺失，换成另一普通文件时拒绝。回执也绑定同一原身份记录。该摘要必须来自维护流程已可信登记的创建回执，文件原语本身不签发 DB 或业务授权。

补测可展开的 KeyboardInterrupt 保留原错并清理临时文件。进程硬杀发生在硬链接发布和临时别名清理之间仍可能留双链接，回读拒绝，交给后续明确对账。测试直接启动实际基底解释器并核实自有 worker PID，超时只处理这条已启动的进程。第四轮实跑 103 passed、1 skipped，临时根仍在验证为空后删除。累计记录内容按每轮 8 KiB 上限和固定次数保守不超过 160 KiB，未用系统硬配额。Ruff、格式、mypy 通过，待增量独审闭合。

## 14. 写入口纳管清单与验收矩阵

盘点基线为 T18 `8037be54`，另对照当前合入的 T20／T22、T21 候选 `56570919` 和 T24 候选 `8d68325`。不同分支的接线保持各自归属，最终验收使用实际合流提交。表中“未接线”表示维护资源继续拒绝该入口。常规独立 TEST／DEV 路径保留原身份及用途。

| 业务边界 | 写入口及实际写点 | 纳管分工和验收证据 |
| --- | --- | --- |
| Evidence／原始工件 | `evidence-submit`、`evidence-resume`；原始字节和可得性基准入 CAS，证据版本与 T02 状态入库 | 已有合成切片。复核 CAS 全阶段和同事务许可，崩溃、恢复、错资源及无许可反例 |
| Portfolio Genesis | `portfolio-genesis`、`portfolio-resume`；T02 事务写初始 Ledger、状态与发布；不写 CAS | 首个本轮常规接线包。验证仅恢复该次运行，原登记、首次推进与重复推进受门，status／rebuild 保持只读 |
| Portfolio Ledger | `portfolio-accounting`、`portfolio-accounting-resume`；受理与记账各经 T02 的同连接事务许可，原件通过只读 CAS 读取 | 本地 `4f24586` 已接线，独审 Standards PASS／Spec PASS_WITH_LIMITS。真实受管写、关门竞争及故障恢复待验 |
| 成交交付 | `fill-delivery*`；平台交付登记、原回执确认及 Accounting workflow 有各自事务 | 当前未接线。按最终 T24 守卫版本核对 intake 与 ack 的直接写事务，再分别注入许可。status 查询及每次原回执核验保持原语义 |
| Execution 拒绝评估 | `execution-assess`、`execution-resume`；评估和同事务 PC&R 复核走 T02 许可，CAS 只读 | 本地 `92cfb99` 接线；`052a37a` 保留输入错误退出码 1。已记录拒绝仍为 3、零 Fill，真实受管流程待验 |
| 批准、执行策略、Opening 与成交 | `approval-*`、`execution-policy`、`execution-opening*`、`execution-fill*`；审批显示和 opening 输入可写 CAS | 未接线。逐项区分 status 与有副作用的恢复、处置、撤回，在真实物理根核对 CAS 归属 |
| 行情、财务、模型及研究 | `market-*`、`financial-*`、`model-*`、`research-*`、`thesis-*`、`valuation-*`、`decision-*`、`pcr-*`；Owner 内 Governance 和各 CAS 写点 | 未接线。先按实际构造和事务绑定 CAS，再开入口；不为本轮启用外部数据或模型写入口 |
| 重评、监控及复盘产品接线 | `portfolio-planning`、`reevaluation-*`，合入后的 Monitoring／Learning 以及候选中的 Scheduler／Replay | 以各独立产品分支为准。T18 只纳管已冻结 Owner，跨候选不替代最终合流验收。Replay 专用角色不得借用 T18 APP |
| 基础设施写入 | workflow 入口和 T02 事务、health 临时 probe、迁移、备份与恢复 | 普通受管资源的 health 未取得 DB 准入时不得创建文件；迁移和恢复使用已审批的独立运维窗口及真实闭门回执 |

资源闭集为获准 T18 loopback 专用 TEST 源 `63371`、阶段门通过后的洁净目标 `63372`、各自的 CAS 根与其外部运维控制根。准入核对实际 PostgreSQL 数据目录、系统标识、DB OID、Windows 根进程 SID／创建时间、托管写进程、固定代码/树及原读回证据。写角色按 APP `ts_test`、会话记录 `t18p_session`、运维 `t18p_operator` 和 NOLOGIN 门所有者分权；`t18p_observer` 只读。provision 凭据仅在预期运维阶段使用。每一个环境、入口或额外可写授权均须有确切映射。

统一验收顺序为组合与资源核对、实际许可正反向、关闭并排空、独立验原件及身份、一次性签发消费、重放与异常恢复、数据库及 CAS 的完整性证据。占用锁、未排空状态、偏离候选、无独立原件或结果未知时，应在各自边界拒绝并保留事实。拒绝测试和合法 OPEN 分别取证。P3 核对 Learning 输入 `content_key` 与同一行 `content_hash`；`0025` 探针及 `0026` 实际合流恢复按各自资源和证据记录。
