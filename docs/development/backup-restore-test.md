# T18-A RecoverySet 入口（SYNTHETIC/TEST）

此入口只对专用 PostgreSQL 18 **TEST** 集群做静默逻辑备份、全新目标恢复和只读核验。它不是生产备份方案，不声明生产 RPO/RTO，不调用任何业务恢复/续跑/delivery/ack，也不写 Ledger/State。冻结契约见 [T18-A 实施记录](../implementation/T18-A-backup-restore.md)。

## 命令

四条命令都只接受位于授权 runtime 根内的运行目录；环境文件必须显式为 `TS_ENVIRONMENT=TEST`、loopback 数据库和独立 storage。

```powershell
uv run --locked system recovery-provision --run-dir <runs/uuid> --owner-kind source [--pg-bin <pg18-bin>]
uv run --locked system recovery-provision --run-dir <runs/uuid> --owner-kind target --case-id <uuid> [--pg-bin <pg18-bin>]
uv run --locked system recovery-register  --run-dir <runs/uuid> --owner-kind source
uv run --locked system recovery-register  --run-dir <runs/uuid> --owner-kind target --case-id <uuid>
uv run --locked system recovery-backup  --run-dir <runs/uuid> --set-id <uuid>
uv run --locked system recovery-restore --run-dir <runs/uuid> --set-id <uuid> --case-id <uuid>
uv run --locked system recovery-verify  --run-dir <runs/uuid> --set-id <uuid> --case-id <uuid>
uv run --locked system recovery-status  --run-dir <runs/uuid> --set-id <uuid> [--case-id <uuid>]
```

- `recovery-provision`：受支持的创建入口。它要求 owner 路径全新，先写 `control/creation-intents/` 的 intent，再调用现有 `scripts/provision_postgres.py --test-only`，记录真实返回码/起止/输出哈希为 provision result，成功后写入 cluster 内 `.t18a-provision-nonce`；source 默认迁移到 head，target 不迁移；最后自动登记 creation receipt。`--pg-bin` 省略时使用 `TS_T05_PG_BIN` 或平台默认 PostgreSQL 18 目录；Windows 固定端口 63181/63182，POSIX 每次选择空闲 loopback 端口。失败时 intent/result 保留用于审计，owner 不可复用。
- `recovery-register`：用于复核已完成的创建链并（重新）写入回执，不创建集群。它核对 intent、provision result、nonce、run/owner/端口后保存回执，不再使用文件 mtime/ctime 推断创建时间。缺 intent 或 result/nonce 的事后注册（包括对既有集群）一律拒绝，`recovery-provision` 之外的既有集群无法补登记。backup/restore 在任何数据库写入前核对回执与实际连接；`--set-id` 仅 backup/restore/verify/status 需要。
- **信任边界**：intent/result 位于 run 的 `control/`（当前 OS 用户受限 ACL），nonce 位于 cluster 内 `0600` 文件。三者绑定“同一用户执行的本次 provision”，能拒绝复制旧集群后补登记；不防御已经拥有该用户全部本地写权限的进程。没有新增管理员权限或身份绕过。
- `recovery-backup`：停止源应用写入、隔离源 CAS、生成 `db.dump`、复制全部 CAS、解码受解释的 CAS 快照并核 typed refs/版本/递归依赖、计算结构/内容/序列/权限/引用闭包与 Owner State 重建，最后才原子发布 `completion.json`。
- `recovery-restore`：只恢复到本轮新建、空的另一个 TEST 集群。**首次 DB 写入前**完成目标路径/创建回执、应用角色 NOLOGIN、现有客户端会话与 prepared transaction 检查、全应用对象空库和空 CAS 检查；随后才单事务 `pg_restore`，再复制 CAS 并做只读核验。目标已有对象/函数/类型/schema、非空 CAS、与源相同集群或端口、已有登录会话均拒绝。
- `recovery-verify`：不修改目标，重新核结构、内容、序列、权限、CAS 内容闭包、Owner State 重建，并确认 `ts_test` 不可登录、验证角色属性/成员关系/有效写权限只读。每次 verify 生成独立 operation_id、阶段日志、证据哈希和 `verify-receipt.json`。
- `recovery-status`：只读报告集合/manifest/completion/receipt 是否存在，不执行恢复。

成功输出单行 JSON，含 `ok`、`operation`、`set_id`、`case_id`、`manifest_sha256` 等。失败输出只含 `failure_category` 与 `error_type`，不输出 SQL、数据库 URL、路径内容或凭据。CLI 退出码：`0` 成功，`1` 拒绝或失败。

## Runtime 布局

```text
<authorized-root>/runs/<run_uuid>/
  source/                         # 新 TEST 源集群；test.env + .admin-password + creation-receipt.json
  targets/<case_uuid>/            # 每个恢复案例一个全新目标集群；creation-receipt.json + restore-started.json
  sets/<set_uuid>/
    manifest.json                 # 版本、源身份、DB/CAS 哈希、结构/内容/序列/权限/闭包、阶段
    completion.json               # 仅全部成员核验通过后原子发布，含 PUBLISH 阶段
    db.dump                       # pg_dump custom archive
    cas/sha256/...                # 全部最终 CAS 对象
    schema.json content.json sequences.json permissions.json closure.json owner-rebuild.json
  evidence/<operation_uuid>/      # 阶段日志、pg_dump/pg_restore 日志、硬退出边界标记、verify-receipt、rejection
  control/                        # 本轮凭据，只在 runtime；绝不进入 RecoverySet/Git
```

Windows 授权根固定为 `D:\TradingSystem_Development\T18-A-runtime-20261102`，源/目标端口固定 `63181`/`63182`。Linux CI 使用 `$RUNNER_TEMP/t18a/<uuid>` 新资源，动态端口并以实际集群身份核对。单轮 DB+CAS 预算 512 MiB；runtime 累计硬上限 16 GiB、阶段线 15.5 GiB，本轮 B3 最后动态补证新增 ≤0.75 GiB，有效停止线 `min(16 GiB, 15.5 GiB, 15,432,749,717 + 805,306,368) = 16,238,056,085 bytes`；超限在写前拒绝，不自动清理旧失败。

## 安全与拒绝条件

- **创建证明**：cluster 原始路径及其祖先在 `resolve` 前拒绝 junction/symlink；provision 前写入受保护、版本化 creation intent，provision 后写入 provision result 与 cluster nonce 并保存 `creation-receipt.json`，绑定 intent 哈希、provisioned_at、provision result 哈希、nonce 哈希与 PG_VERSION 大小。backup/restore 在停止写入、创建角色或 `pg_restore` 前核对 intent→result→nonce 链及回执与实际连接（含 `app_admin`），不以 env、同名数据库、同主版本或事后 register 充当创建证明。该链能拒绝复制旧集群后补登记，但不能抵御同时可写 run 控制目录与 cluster 的本地伪造。
- **静默源**：先 `ALTER ROLE ts_test NOLOGIN`，再检查 `pg_stat_activity` 无其他客户端会话、`pg_prepared_xacts` 为空。发现不明会话/SQL 写事务/prepared transaction 即拒绝，不批量 kill。
- **恢复前门**：`pg_restore` 前锁定 `ts_test`、拒绝除本操作明确 PID 外的所有客户端会话/prepared transaction，并检查目标库无非默认 schema、relation（含 composite relkind `c`/foreign table）、function、独立 type（含 composite/enum/domain）、extension、default ACL，CAS 根为空；任何一项不满足都在首次 DB 写入前拒绝。
- **CAS 写入隔离**：Windows 用 `icacls` 对本轮源 CAS 根及子项拒绝写/追加/删除权限，并以真实创建/追加探针证明拒绝、读取仍可用；POSIX 记录并移除根及成员写位，保留同样真实探针。硬退出时隔离保持 fail-closed；正常完成才恢复源权限。没有真实写拒绝证据不发布集合。
- **只读角色**：源 `t18a_backup`、目标 `t18a_verify` 仅 `pg_read_all_data` + 精确数据库 CONNECT；严格核对角色属性、成员闭集、有效表写/schema CREATE/数据库 CREATE+TEMP 权限。已有额外权限拒绝，不悄悄归一化；只删除经核验的精确两侧 CONNECT 差异。凭据只写 runtime 受限控制目录。
- **引用闭包**：显式列注册表覆盖 `de`、`governance`、`model`、`research`、`thesis`、`decision`、`pcr`、`approval` 的 CAS 引用；嵌套 JSON 只接受已列成员名。对受解释快照解码并按 DTO 顶层/嵌套成员、contract、self-hash 及所属 DB 行（Research model_request_id、PC&R plan_id、Decision/Thesis identity、display/market 行）校验；同一 CAS 的每个登记用途分别验证，字节读取去重不跳过类型校验。递归扫描 CAS 内嵌套 CAS 引用，按闭表解析 `{object_id,version}` typed refs；`:claim:N`/`:request:N`/`:proposal` 必须核实际成员存在，不只去后缀查父对象。未注册文本列、未知嵌套成员、裸列表、缺失/损坏/配对哈希、版本或成员不符均拒绝；PDF/文本按原类型验证。CLOSURE 阶段使用正式 Owner 组合（`build_plan_store`）对全部 Research/Thesis/Decision/PC&R 快照执行只读 `_load(historical=True)`，重建权威成员并比较冻结字节；PC&R 输入快照在尚无 `pcr.plans` 行时仍合法，只有存在 Plan 时才核 `_content` 输出与 publication completion 绑定。
- **恢复**：`pg_restore --single-transaction --exit-on-error`，不关闭触发器/约束、不忽略错误；不调用业务 recover/resume/deliver/ack。恢复前 `ts_test` 已 NOLOGIN，所有失败窗口保持锁定。
- **核验**：schema/constraints/indexes/triggers/稳定内容/序列/权限、CAS 字节/大小/哈希/内容闭包全部比较；所有 `portfolio.accounting_states` 通过原 Owner `read_state` 重建并与源一致。行数或工具 exit 0 不被当作成功。独立 verify 生成 operation_id、阶段起止/exit/错误类别/证据哈希与日志引用；拒绝路径在已验证 run evidence 下留 rejection，不写未验证路径。
- **预算**：provision、backup 的 dump/CAS 复制/发布前、restore 前及恢复后核累计 16 GiB、阶段 15.5 GiB 与本轮新增 ≤0.75 GiB 的较小停止线 `16,238,056,085 bytes`；DB 与 CAS **分别** ≤512 MiB，不相加。传入预算只能收紧、不能高于授权停止线；backup 预留按 DB×2 + CAS×2 + 64 MiB（dump 后按 dump + CAS×2 + 64 MiB），restore 写前按源实际 DB×3 + CAS×2 + 256 MiB 预留，写后重读实际 runtime；超限停止，不清理旧证据/换根/提额。该预留是保守经验上界，不是无 OS 配额时的硬保证。
- **失败**：缺件、损坏、未知结构、预算超限、工具失败、版本不支持均停止对应操作并保留集合/目标/日志；不使用旧失败目标重试。成功、不完整、拒绝分别记录。真实进程故障覆盖导出中、CAS 复制中、完成标记前、恢复中、验证中、回执前；导出/恢复中故障用 lock-wait 同步点证明工具仍阻塞，父进程终止并在 finally 确认 child 消失/事务回滚，再核查 NOLOGIN/无完成标记或回执。边界标记绑定 child 创建令牌、backend pid/backend_start/xact_start；测试按名称+创建令牌区分 PID 复用，绝不误杀同名新进程，并有界等待 backend、prepared xact 与锁终态。CLOSURE/OWNER_REBUILD 的闭包、Owner 重建和 Owner 历史校验在阶段 action 内执行；安全定位 run 后的预算上限拒绝进入 operation 审计；hard exit 只有 START，结束状态保持 UNKNOWN/未完成，不伪造 END。verify 失败阶段也进入 receipt 并绑定日志哈希。

## 测试

```powershell
uv run --locked pytest tests/test_t18a_contracts.py tests/test_t18a_backup_restore.py tests/test_t18a_process_recovery.py -q
```

- 契约/路径/摘要/ACL/未知嵌套/缺失成员单测：`tests/test_t18a_contracts.py`
- 真实 TEST 备份→新目标恢复→CLI 核验、状态保留、秘密扫描、verify receipt：`tests/test_t18a_backup_restore.py`
- 真实独立进程硬退出（导出中/后、CAS 复制中/后、完成标记前、恢复中/后、验证中、回执前）、创建回执/链接误绑、已有登录/非空 CAS/非空函数目标、坏工具/版本、预算、只读角色额外授权、CAS 嵌套缺失/错误版本：`tests/test_t18a_process_recovery.py`

所有新集群、集合、目标、失败现场和日志保留在授权 runtime；测试只停止本轮创建且能用路径/pid 确认的进程，不删除数据。Linux 上的 POSIX CAS 隔离分支未在本地 Windows 执行，由后续 CI 运行记录；本轮未做独立审查、未 push、未创建 PR、未 Ready、未 Merge，也未启动 T18-B/C/D/T19。R01 双轴发现、修复映射和保留的旧失败见 [T18-A 实施记录](../implementation/T18-A-backup-restore.md)。
