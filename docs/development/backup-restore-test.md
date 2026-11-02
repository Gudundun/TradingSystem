# T18-A RecoverySet 入口（SYNTHETIC/TEST）

此入口只对专用 PostgreSQL 18 **TEST** 集群做静默逻辑备份、全新目标恢复和只读核验。它不是生产备份方案，不声明生产 RPO/RTO，不调用任何业务恢复/续跑/delivery/ack，也不写 Ledger/State。冻结契约见 [T18-A 实施记录](../implementation/T18-A-backup-restore.md)。

## 命令

四条命令都只接受位于授权 runtime 根内的运行目录；环境文件必须显式为 `TS_ENVIRONMENT=TEST`、loopback 数据库和独立 storage。

```powershell
uv run --locked system recovery-backup  --run-dir <runs/uuid> --set-id <uuid>
uv run --locked system recovery-restore --run-dir <runs/uuid> --set-id <uuid> --case-id <uuid>
uv run --locked system recovery-verify  --run-dir <runs/uuid> --set-id <uuid> --case-id <uuid>
uv run --locked system recovery-status  --run-dir <runs/uuid> --set-id <uuid> [--case-id <uuid>]
```

- `recovery-backup`：停止源应用写入、隔离源 CAS、生成 `db.dump`、复制全部 CAS、计算结构/内容/序列/权限/引用闭包与 Owner State 重建，最后才原子发布 `completion.json`。
- `recovery-restore`：只恢复到本轮新建、空的另一个 TEST 集群；校验集合、目标身份、空库、空 CAS 后才单事务 `pg_restore`，再复制 CAS 并做只读核验。目标已有对象、非空 CAS、与源相同集群或端口均拒绝。
- `recovery-verify`：不修改目标，重新核结构、内容、序列、权限、CAS 闭包、Owner State 重建，并确认 `ts_test` 不可登录、验证角色只读。
- `recovery-status`：只读报告集合/manifest/completion/receipt 是否存在，不执行恢复。

成功输出单行 JSON，含 `ok`、`operation`、`set_id`、`case_id`、`manifest_sha256` 等。失败输出只含 `failure_category` 与 `error_type`，不输出 SQL、数据库 URL、路径内容或凭据。CLI 退出码：`0` 成功，`1` 拒绝或失败。

## Runtime 布局

```text
<authorized-root>/runs/<run_uuid>/
  source/                         # 新 TEST 源集群；test.env + .admin-password + cluster/ + storage/
  targets/<case_uuid>/            # 每个恢复案例一个全新目标集群；失败后不复用
  sets/<set_uuid>/
    manifest.json                 # 版本、源身份、DB/CAS 哈希、结构/内容/序列/权限/闭包、阶段
    completion.json               # 仅全部成员核验通过后原子发布，含 PUBLISH 阶段
    db.dump                       # pg_dump custom archive
    cas/sha256/...                # 全部最终 CAS 对象
    schema.json content.json sequences.json permissions.json closure.json owner-rebuild.json
  evidence/<operation_uuid>/      # 阶段日志、pg_dump/pg_restore 日志、硬退出边界标记
  control/                        # 本轮凭据，只在 runtime；绝不进入 RecoverySet/Git
```

Windows 授权根固定为 `D:\TradingSystem_Development\T18-A-runtime-20261102`，源/目标端口固定 `63181`/`63182`。Linux CI 使用 `$RUNNER_TEMP/t18a/<uuid>` 新资源，动态端口并以实际集群身份核对。单轮 DB+CAS 预算 512 MiB，runtime 累计 10 GiB；超限拒绝，不自动清理旧失败。

## 安全与拒绝条件

- **静默源**：先 `ALTER ROLE ts_test NOLOGIN`，再检查 `pg_stat_activity` 无其他客户端会话、`pg_prepared_xacts` 为空。发现不明会话/SQL 写事务/ prepared transaction 即拒绝，不批量 kill。
- **CAS 写入隔离**：Windows 用 `icacls` 对本轮源 CAS 目录及子项拒绝写/追加/删除权限，并以真实创建/追加探针证明拒绝、读取仍可用；POSIX 移除写位并做同样探针。硬退出时隔离保持 fail-closed；正常完成才恢复源权限。没有真实写拒绝证据不发布集合。
- **只读角色**：源 `t18a_backup`、目标 `t18a_verify` 仅 `pg_read_all_data` + CONNECT，且角色属性非超级用户、无建库/建角色/复制/绕过 RLS；应用角色 NOLOGIN。凭据只写 runtime 受限控制目录。
- **引用闭包**：显式列注册表覆盖 `de`、`governance`、`model`、`research`、`thesis`、`decision`、`pcr`、`approval` 的 CAS 引用；嵌套 JSON 只接受已列成员名。未注册文本列出现 CAS 形状、未知嵌套成员、裸列表引用、缺失/损坏/配对哈希不符均拒绝，不只靠正则扫描。
- **恢复**：`pg_restore --single-transaction --exit-on-error`，不关闭触发器/约束、不忽略错误；不调用业务 recover/resume/deliver/ack。恢复后 `ts_test` NOLOGIN，验证角色只读。
- **核验**：schema/constraints/indexes/triggers/稳定内容/序列/权限、CAS 字节/大小/哈希/闭包全部比较；所有 `portfolio.accounting_states` 通过原 Owner `read_state` 重建并与源一致。行数或工具 exit 0 不被当作成功。
- **失败**：缺件、损坏、未知结构、预算超限、工具失败、版本不支持均停止对应操作并保留集合/目标/日志；不使用旧失败目标重试。成功、不完整、拒绝分别记录。

## 测试

```powershell
uv run --locked pytest tests/test_t18a_contracts.py tests/test_t18a_backup_restore.py tests/test_t18a_process_recovery.py -q
```

- 契约/路径/摘要/ACL 单测：`tests/test_t18a_contracts.py`
- 真实 TEST 备份→新目标恢复→CLI 核验、状态保留、秘密扫描：`tests/test_t18a_backup_restore.py`
- 真实独立进程硬退出（导出后、CAS 复制后、完成标记前、恢复后、验证中、回执前）、不明会话、非空目标、坏工具/版本：`tests/test_t18a_process_recovery.py`

所有新集群、集合、目标、失败现场和日志保留在授权 runtime；测试只停止本轮创建且能用路径/pid 确认的进程，不删除数据。Linux 上的 POSIX CAS 隔离分支未在本地 Windows 执行，由后续 CI 运行记录；本轮未做独立审查、未 push、未创建 PR、未 Ready、未 Merge，也未启动 T18-B/C/D/T19。
