# T01 本地工程交付与验收记录

本文件主体保留首次本地交付的授权和验收现场。2026-10-22 用户后续已批准本分支推送、创建 PR 和范围内 CI 修复；合并、清理与 T02 仍未授权。发布阶段记录追加在文末，不将此前未运行状态改写成当时已经通过。

任务来源：2026-10-22 用户直接任务《TradingSystem — T01 工程 Bootstrap》。该任务正式授权 T01 工程实施、免费依赖、配置、测试、修复、独立只读审查和本地提交；没有关联 Issue，Issue 状态及原生依赖查询不适用。禁止 push、PR、merge、清理旧 worktree、真实交易、付费模型接口和 T02。

开工声明：仅采用已批准 T01 包及其 20 项验收，技术路线为 Python 3.14、uv、PostgreSQL 18、SQLAlchemy、Alembic、Pydantic、CLI 与本地 CAS。保留冻结 Owner、契约和不变量。IP-8 规划门 PASS 不等于本票实现验收，Original M0 不变。

## 基线与隔离

- 仓库：Gudundun/TradingSystem，origin 为对应 GitHub 地址。只读 `git ls-remote origin refs/heads/main` 核实远端 main 为 `eaa9783878f5310d9e9c42b8a286cf00b623d56c`。
- 正式目录 `E:/ChatGPT/_Projects/TradingSystem` 的本地 main 为 `ba3856753e96d9f878e5bdfa0a29d9144ad733ee`，有既存修改/未跟踪成果；本轮没有向该目录写入工程文件。
- 新 worktree：`C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t01-bootstrap`；分支 `codex/t01-bootstrap`；从完整指定实施基线 eaa9783 建立，初始干净。没有复制主目录未提交材料，没有重新初始化仓库。
- 实读资料均来自该实施基线：AGENTS、README、不变量、implementation 入口/T01/最终规格/完整依赖图/开工门、IP-6D §4.1–4.3/4.38/§5 相关要求、prebuild 01/02 与 03 §5 完整任务包、ADR-005/006 和两份 Git/Issue 工作流。当前 checkout 不提供项目接续摘要；直接核验正式资料，未从私人记忆推定状态。

## 实际能力及运行环境

工程项目可用 `uv sync --locked` 安装。新建的外部 fresh-venv 实际安装 37 个包，并成功运行 TEST health。Python 3.14.7、PostgreSQL 18.6、uv 0.12.3；主要锁依赖 SQLAlchemy 2.1.6、Alembic 1.20.1、Pydantic 2.14.1、psycopg 3.3.6、pytest 9.1.1、Ruff 0.17.1、mypy 2.4.0、pre-commit 4.7.0。

Python 官方已有 3.14.8，但本次 `uv python install 3.14.8` 实际失败：`No download found for request: cpython-3.14.8-windows-x86_64-none`。本票未改技术主版本，锁定可实装的稳定补丁 3.14.7；并未声称这是官方最新补丁。

DEV 与 TEST 使用同一仅监听本机的 PostgreSQL 实例，但数据库、非特权身份、密码和存储命名空间独立。测试身份跨连 DEV 被数据库实际拒绝。14 个领域 schema 已通过 Alembic 建立，没有业务表。Kernel 保留 ID/Ref/模式，13 个业务包仅预留边界；Platform 提供配置、Secret、Clock、CAS、DB、日志、健康和未来 outbox 接口。

最终真实运行目录在源码之外：`C:/Users/tanghulu/.local/share/tradingsystem-t01/runtime-v5`（端口 55435）。原始及中间运行目录保留；旧实例在本票结束前停止，最终实例用于本地开发/测试。秘密仅保存在受当前用户访问限制的外部秘密文件内，不进入此报告。重新启动/停止与注入方式见 [复现说明](../development/bootstrap.md)。

## 20 项 Acceptance Criteria（验收条件）

| # | 原条件 | 本地结果与证据 |
|---|---|---|
| 1 | 新环境按说明安装和运行 | PASS：独立 fresh-venv 的 `uv sync --locked` 安装 37 包并成功运行 TEST health；完整 clone/另一台机器尚未实测 |
| 2 | uv.lock 存在且版本控制 | 本票提交包含锁文件；锁定安装成功 |
| 3 | DEV/TEST PostgreSQL 配置隔离 | PASS：派生独立 DB/user/storage suffix，真实跨连拒绝 |
| 4 | 空库 Alembic 建立 Schema | PASS：最终全新实例设置 TS_EXPECT_EMPTY_DB=1，先断言无版本表/Owner schema，验证 health 报 REVISION_NOT_INITIALIZED，再 upgrade head 并重复 upgrade；14 schema/版本表可查 |
| 5 | 类型配置无效输入 fail-fast | PASS：错误端口、非本机地址、非法环境、数据库/身份 override、源码内/相对存储和普通配置 Secret 被拒绝 |
| 6 | Git/日志/测试不泄露 Secret | 本地遮盖测试通过，提交前对暂存集合扫描本票生成的真实密码值；不输出驱动原异常；没有真实业务凭据输入 |
| 7 | Storage Root 可配置 | PASS：外部注入 DEV/TEST 根，配置和真实 health 均验证 |
| 8 | CAS 写入/去重/完整性 | PASS：bytes/file、首次及既存内容并发重复、损坏读/写拒绝、注入发布失败/临时文件清理、非法 key、真实 Windows junction 拒绝 |
| 9 | FixedClock 测试可用 | PASS：固定带时区时间可复现，拒绝无时区时间 |
| 10 | 结构化日志含 trace context | PASS：关联 trace/request，允许 workflow/attempt 为空；输出经 SecretRedactor |
| 11 | 正常 health 健康 | PASS：DEV/TEST 均有真实正常输出和退出码 0 |
| 12 | DB/Storage 故障 health 失败 | PASS：实际不可达 DB 端口、被文件阻挡的存储路径，失败且 CLI 返回 1；迁移未初始化/版本不符单独标明 |
| 13 | 架构测试阻止非法跨层依赖 | PASS：源码扫描与合成违规反例；含相对导入、ORM、文件/网络、模型 SDK、邻居内部、Kernel 业务对象 |
| 14 | Ruff | PASS：lint 与 format 检查 |
| 15 | mypy | PASS：严格类型检查，含 src/tests/migrations/scripts |
| 16 | pytest | PASS：本地完整测试；实际数量见本地检查输出 |
| 17 | PostgreSQL integration | PASS：4 项真实 PostgreSQL 集成测试，无 SQLite/模拟替代 |
| 18 | CI 完整通过 | **NOT RUN / BLOCKED**：已写 GitHub Actions，用户未授权 push，因此未触发远端运行，不能声称 CI Green |
| 19 | 无正式投资业务 | PASS（代码范围自检）：无 WorkflowRun runtime、Research/Decision/Plan/Approval/Execution/Ledger 等业务实现 |
| 20 | README/开发说明足以复现 | 本地照命令完成新虚拟环境与运行；提供完整数据库/迁移/检查/秘密注入说明。独立新机器复现未验证 |

**本地工程能力可用，但第 18 项未通过，因此不声明 T01 Definition of Done 全部完成或 T01 全验收 PASS。** CI 的限制来自本轮远端写入边界，不属于数据库不足，也不会以本地测试替代远端绿灯。

## 真实测试和失败保留

首次固定提交的完整 pytest 通过 40 项，其中 4 项为真实 PostgreSQL 集成测试，耗时 11.02 秒，见 [首次检查记录](evidence/t01-local-checks.txt)。该次检查使用全新 runtime-v5，设置 TS_EXPECT_EMPTY_DB=1，包含迁移前空库断言。独立审查后再加入“测试失败报告不泄露秘密”的回归测试；最终数量为 41 项，mypy 检查 38 个源文件，最终命令和退出码见 [最终检查记录](evidence/t01-final-checks.txt)。

pre-commit 初次在候选文件尚未纳入 Git 时输出 `no files to check / Skipped`，不计为检查通过；纳入明确暂存集合后四项全部实际 Passed。最终记录保留首次空库证据，不用已迁移数据库的重复检查替代空库断言。

保留以下实际失败与修复：

1. 首次静态检查发现格式超长行，初次 mypy 时 tests 尚未建立；补齐并格式化后复验通过。
2. Python 3.14.8 托管下载不可用，明确固定 3.14.7，记录兼容边界。
3. Windows 上 `pg_ctl start` 退出 0 且数据库已就绪，Python PIPE 读取仍挂起。最小探针复现：`PIPE_PROBE_TIMEOUT process_exit=0`。改为将启动输出写入外部控制日志后，从全新 runtime-v2 完成初始化（约 5.5 秒）；原目录/日志保留，不覆盖或伪造成功。
4. 新增跨库双向检查时，libpq 连接异常未提供 SQLSTATE，初版检查误判；改为在固定 C locale 下同时识别权限拒绝文本（不打印原文）。runtime-v3 保留，后续新实例实测 DEV→TEST 和 TEST→DEV 均拒绝。
5. 新增 Kernel 注解赋值反例时产生局部变量类型冲突，mypy 实际失败 5 项，改名后严格检查通过。
6. 补充 CAS 首次并发发布后出现 `1 failed, 39 passed`，路径探针在 5 轮中复现 4 轮：Windows resolve 对并发出现的路径偶发返回 `\\?\` 前缀，导致误报越界。保留 key 严格校验和逐级链接拒绝，去除对同一物理路径做二次 resolve 的不稳定比较后，原最小重现 5/5 通过（80 次写入），完整 40 项通过。发布失败注入及实际 junction 拒绝也通过。

未运行：远端 GitHub Actions、Linux CI 实际执行、其他机器完整复现、任何生产/恢复/真实研究/投资业务、T02。T01 没有安装系统服务、没有更改主目录共用 Git hooks，没有清理其他 worktree。

## 独立审查与后续

第一轮独立只读候选审查由不同执行上下文的 Codex（GPT-6.1 Sol / Medium）完成：无确认 P1，1 项 P2（Kernel 漏检注解赋值/类型别名）和 2 项 P3（迁移故障归属不清、当时交付记录缺失），结论 CHANGES_REQUIRED。现已分别补齐正常 Python 声明反例、分开数据库/身份/迁移检查、加入本记录；同时补齐审查指出的空库前置断言、首次并发发布和真实链接拒绝证据。结论属于候选版本，不能替代最终固定提交审查。最终审查对象、发现和修复在本轮交付汇报中列明；测试通过本身不构成独立审查。

第二轮审查对象为 `358fba36fb414a062acc9c3ee0f3361a69777a66`：确认前轮三项修复有效，无 P1，新增 P2 为 PostgreSQL 测试的秘密检测断言在失败时可能将真实密码或捕获输出展开到 pytest 报告。没有观察到实际密码泄露。现改为统一私密子进程结果检查：先检查秘密，再检查退出码，失败只用固定消息并关闭 traceback；新测试启动一个嵌套 pytest，使用合成假秘密制造两种真实测试失败，并在 `--tb=long --showlocals` 下检查输出没有假秘密或私密详情。两项内层失败是故意生成的反例，不是外层套件未通过。修复后固定提交仍须独立复审。

质量状态：本地验收证据可查，远端 CI 未运行。人工学习、试读与使用价值未验证，不推断用户认可或省时。授权状态：本地 T01 工程和提交已授权；远端发布、后续 T02 未授权。本轮结束后停止。

实际耗时：最早持久时间点为 2026-10-22 22:00:19 +08:00，最终检查带 UTC 时间戳；全会话完整计时 UNKNOWN。依赖免费，本轮未调用项目付费模型/行情 API；代理自身费用和 Token 用量无计量，UNKNOWN。

建议下一可见成果是针对本地提交的 Git 发布审查，并在另获授权的推送后观察真实 CI；T01 完整验收前不宣称 T02 前置质量已全部满足，本轮不启动 T02。

## Git 发布与远端 CI 续接（2026-10-23）

PR 为 [#14](https://github.com/Gudundun/TradingSystem/pull/14)，head 分支 codex/t01-bootstrap，原始实现提交 358fba3、852145c 均保留。发布前核对最新 main 为 ff637b7（PR #11 已合并）；与最新 main、开放的 PR #9 的合并树检查均无冲突。51 个原始文件全部通过 UTF-8、范围与真实秘密值比对，无数据库/运行产物，源码无机器固定绝对路径。仓库 PRIVATE，未修改其他 PR 或主工作区。

首次真实 CI：

- [push 运行 39800328761](https://github.com/Gudundun/TradingSystem/actions/runs/39800328761)：Python/锁依赖安装和 PostgreSQL 18 安装成功；初始化阶段 `CalledProcessError`，数据库及质量测试尚未执行，结论 FAIL。当时输出不足以确定 initdb/pg_ctl 的具体失败原因，根因 UNKNOWN。
- [PR 运行 39800330001](https://github.com/Gudundun/TradingSystem/actions/runs/39800330001)：PostgreSQL 安装的包索引获取约 6 小时后取消，后续全跳过，结论 CANCELLED。日志最后停在 Ubuntu 索引获取，不能据此诊断具体网络根因，也不能视为测试已执行。

本轮先增加安装 5 分钟、整任务 20 分钟边界和 apt 连接超时/有限重试；并为 initdb/pg_ctl 失败增加仅在角色创建前调用的诊断输出，明确列出子步骤日志且遮盖本次生成的全部密码，不输出秘密文件。新增合成秘密诊断测试。待新一次真实 CI 返回后再定根因及修复，AC18 仍未通过。运行回执由 GitHub Actions 链接保留。

后续 [42b2e3e 的 PR 运行 39877458596](https://github.com/Gudundun/TradingSystem/actions/runs/39877458596) 安装成功后在启动阶段失败；新诊断确认 PostgreSQL 18.6 已监听 127.0.0.1:55432，但报 `could not create lock file "/var/run/postgresql/.s.PGSQL.55432.lock": Permission denied`。根因为普通用户独立集群使用了发行版默认的系统 socket 目录。本票所有客户端均为本机 TCP，因此显式关闭 Unix socket，并通过初始化时已有的集群管理连接核验服务器实际设置；不提升应用身份权限、不修改系统目录或数据库隔离规则。最初把 SHOW 断言放在应用连接时实测得到 `InsufficientPrivilege`（无权查看受限设置），该反例保留于本轮执行记录，已将核验移到现有初始化管理连接。新提交仍以真实远端复验为准。

[278f286 的运行 39877903408](https://github.com/Gudundun/TradingSystem/actions/runs/39877903408) 已实际通过 PostgreSQL 安装/独立实例启动、Ruff 和格式检查；随后 mypy 在 Linux 报 `Module has no attribute "CREATE_NO_WINDOW"`，迁移与测试仍未执行。本地 `mypy --platform linux` 复现同一错误后，将 Windows 专有常量访问放入 `sys.platform == 'win32'` 分支，使类型检查器按目标平台选择定义；保留原有 Windows 隐藏窗口行为和 Linux flags=0。修复后分别检查 Windows 与 Linux 目标。
