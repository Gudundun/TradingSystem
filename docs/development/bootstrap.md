# T01 开发环境复现说明

本票在既有仓库上增加工程骨架。需要 Git、uv 0.12.3、Python 3.14.7 和 PostgreSQL 18.x。依赖精确版本在 `uv.lock`（依赖锁文件）中；不执行 git init。运行数据和凭据必须放在源码目录之外。

## 安装与独立数据库

在本票工作区根目录执行，Windows PowerShell 示例：

```powershell
uv python install 3.14.7
uv sync --locked
```

Python 3.14.8 在官方已发布，但当前 uv 的托管下载目录没有对应 Windows 构建，本次锁定实际可安装的稳定 3.14.7；升级解释器时需重新验证。免费 PostgreSQL 18 二进制可从 [PostgreSQL 官方 Windows 入口](https://www.postgresql.org/download/windows/)进入 [EDB 二进制下载](https://www.enterprisedb.com/download-postgresql-binaries)获取。本次实际版本 18.6，用户目录安装，不注册系统服务。

设置下列两个变量为自己机器上的绝对路径。`$pgBin` 是解压后含 initdb/pg_ctl 的 bin 目录；`$runtime` 是**尚不存在**的外部目录。脚本拒绝复用已有目录，避免覆盖数据库。端口默认 55432；被占用时通过 `--port` 指定另一个本机空闲端口。

```powershell
$pgBin = 'C:/your-tools/pgsql/bin'
$runtime = 'C:/your-runtime/tradingsystem-t01'
uv run --locked python scripts/provision_postgres.py --bin-dir $pgBin --root $runtime
```

Linux 可对已安装的 PostgreSQL 18 使用相同脚本，`--bin-dir /usr/lib/postgresql/18/bin`，以普通用户运行。Linux CI 的真实执行尚待远端验证。

独立实例显式设置 `unix_socket_directories = ''`，只通过 127.0.0.1 TCP 接入；不使用发行版默认的系统 socket 目录，不要求放宽 `/var/run/postgresql` 权限。初始化脚本通过其现有的集群管理连接读取服务器实际设置，避免只写配置却没有生效；应用身份不增加查看受限设置的权限。

脚本创建仅监听 127.0.0.1 的独立集群，生成独立密码和以下隔离身份：

| 环境 | 数据库 | 数据库身份 | 存储路径 |
|---|---|---|---|
| DEV | ai_investment_dev | ts_dev | 外部根/storage/dev |
| TEST | ai_investment_test | ts_test | 外部根/storage/test |

每个身份只拥有自己的数据库；撤销 PUBLIC 的跨库连接资格。账号不是超级用户，不具有创建角色、创建数据库或复制权限。外部目录按当前用户限制访问，`.dev.env`、`.test.env` 和 `.admin-password` 是本地秘密文件，不打印、不提交、不上传。T01 命令拒绝 PROD（生产环境），也不建立生产库。

## 迁移、运行与测试

以下命令通过外部秘密文件为子进程注入配置，不把密码放入命令行。

```powershell
uv run --locked python scripts/with_local_env.py --root $runtime --environment DEV -- uv run --locked alembic upgrade head
uv run --locked python scripts/with_local_env.py --root $runtime --environment TEST -- uv run --locked alembic upgrade head
uv run --locked python scripts/with_local_env.py --root $runtime --environment DEV -- uv run --locked system health
uv run --locked python scripts/with_local_env.py --root $runtime --environment TEST -- uv run --locked system health
uv run --locked ruff check src tests migrations scripts
uv run --locked ruff format --check src tests migrations scripts
uv run --locked mypy
uv run --locked python scripts/with_local_env.py --root $runtime --environment TEST -- uv run --locked pytest
uv run --locked pre-commit run --all-files
```

Alembic（数据库结构版本迁移工具）创建 14 个 Owner 命名空间及版本表；不创建投资业务表，不使用 create_all。集成测试不清空数据库，只建一个事务内探针表并回滚。TEST 的首次迁移可直接由完整 pytest 命令执行，以验证从空数据库开始。重复执行迁移应无新增变化。

只跑无数据库测试可用 `uv run --locked pytest -m 'not integration'`。完整测试必须明确注入 TEST 密码和环境；缺失时失败，绝不自动换用 DEV、PROD 或 SQLite。健康命令输出 JSON（结构化文本）日志，含环境身份、数据库连通与版本、存储/CAS 探针和 trace_id（本次操作追踪编号）；失败退出码为 1，成功为 0。原始数据库异常可能带凭据，所以输出错误类别而不输出原始驱动字符串；诊断先检查对应连通/迁移/存储检查项。

若要连同“迁移前确为空库”的断言验证，首次 TEST 运行前设置 `$env:TS_EXPECT_EMPTY_DB='1'`；运行后用 `Remove-Item Env:TS_EXPECT_EMPTY_DB` 撤销。已有数据库上不设置此标志。统一检查入口为 `uv run --locked python scripts/with_local_env.py --root $runtime --environment TEST -- uv run --locked python scripts/verify_bootstrap.py`，包括安装锁检查、静态检查、完整 pytest、健康、提交前检查和差异空白检查。

`pre-commit`（提交前检查工具）配置使用锁定依赖。为了不改动其他 worktree 共用的 Git hooks，本票只运行检查、不向共享 hooks 目录安装。独立 clone 如需自动触发，可自行执行 `uv run --locked pre-commit install`；本票工作区使用上述显式检查命令。

可安全停止本票实例，文件和证据保留：

```powershell
& "$pgBin/pg_ctl.exe" -D "$runtime/cluster" -m fast -w stop
```

再次启动时 Windows 应隐藏窗口；用下列命令（Linux 用相同 pg_ctl 参数即可）：

```powershell
$starter = Start-Process -WindowStyle Hidden -PassThru -FilePath "$pgBin/pg_ctl.exe" -ArgumentList @('-D', "$runtime/cluster", '-l', "$runtime/postgres.log", '-w', 'start')
$starter.WaitForExit()
if ($starter.ExitCode -ne 0) { throw 'PostgreSQL start failed; inspect external startup logs' }
```

## 配置与模块边界

配置优先级为安全默认值 → 可选 TOML 环境 profile → `TS_` 环境变量 → 显式参数。调用 `load_settings(profile=Path(...), db_port=...)` 可组合后两层。profile 允许 environment、db_host、db_port、storage_root，密码必须由统一 SecretProvider 注入，不能进入 Settings。数据库名、身份和存储环境后缀由环境派生，普通 override 无法改成生产数据库或取消后缀。存储目录必须为源码外绝对路径；环境命名空间拒绝链接。

`src/trading_system/kernel` 只含 ID、精确版本 Ref 和三个独立模式枚举。`platform` 提供配置、秘密、Clock（可替换时钟）、数据库、CAS（按 SHA-256 内容身份存储）、结构化日志和 outbox（未来事务事件出口）接口。13 个业务包只声明模块边界，不实现业务类；后续按需要增加 domain/application/contracts/infrastructure。模块 de 表示 Data & Evidence，pcr 表示 Portfolio Construction & Risk，model 表示 Model Services；thesis 统一预留 Thesis/Valuation 边界。

CAS 用临时文件、SHA-256 校验、同文件系统的原子不覆盖发布（hard-link 后移除临时名称）和读时校验。相同内容返回同一逻辑 key，已存在的损坏内容报错，不静默覆盖。此版本要求支持 hard-link 的本地文件系统（本次 Windows NTFS）；不是网络对象存储或生产备份恢复能力。健康探针只在专用临时子目录写入并清理。

Architecture Tests（架构边界测试）扫描源码并用非法合成代码验证检测器：Domain 不依赖 ORM/文件/网络/平台；业务模块不直接引用第三方模型 SDK 或邻居内部实现；Kernel 不新增业务对象。静态检测不能证明任意恶意动态 Python 的安全性，后续扩展公共 Kernel 仍需审查。正式 Audit persistence（审计记录持久化）和 WorkflowRun 运行逻辑均不在 T01。

GitHub Actions 配置会在获准推送后运行同样的锁依赖质量检查和真实 PostgreSQL 集成测试。本轮不推送，因此没有远端 CI 绿灯证据。后续票依赖实际 T01 验收结果；本说明不授权启动 T02。
