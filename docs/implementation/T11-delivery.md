# T11 正式 Genesis Portfolio State

## 直接授权与开工

2026-10-28 用户直接授权：先合并T10 PR30，再启动T11；T11允许开发、测试、Commit/Push/PR、独立审核及Pre-merge，不允许自动Merge T11或启动T12。无Issue，不建Issue。禁止历史清理、归档、真实账户/资金/服务、额外费用和无必要流程/文档。

T10已按精确HEAD `b1b4870e4b96606a2da7861f532bcea1ad707004` 授权squash合并：[PR30](https://github.com/Gudundun/TradingSystem/pull/30)，Merge SHA `59414b045a5fdfe2d50caa4b7ca95748f974fccc`，实时origin/main已确认包含；整个合并树与最终HEAD完全相同，合并前HEAD/main/CI/冲突/独审有效性均未实质变化，未重复测试或审核。T10记录为 **SYNTHETIC/TEST 限定工程验收通过**。合并后main CI [40686273544](https://github.com/Gudundun/TradingSystem/actions/runs/40686273544)启动时IN_PROGRESS，最终状态另核；不把排队/运行中说成成功。

本T11工程base是该Merge SHA。原T10分支、两个子任务worktree、runtime和历史资源全部保留；主会话在本clone新建 `codex/t11-coordination` 仅准备派单，项目root及实际目录仍 `D:\TradingSystem_Development\T10-20261028-163908`。T11实现须使用平台delegate准备的独立worktree，实际绑定由执行者回报，不假定thread空字段或目录名表明失败。

## 正式范围与最小实现

依据IP-6E T11及DAG（唯一直接依赖T02）、IP-6D §4.15/4.24/4.25、冻结Portfolio Owner与账本→状态事实链，使用现有Python/PostgreSQL/Alembic/T02工作流，不新增服务或新治理机制。

Portfolio Owner正式创建SHADOW PortfolioRun，记录人民币1000000元Genesis事实，由账本事实形成State V0；提供确定性reducer重建与一致性核验。验证幂等、可追溯、原子发布/失败恢复，拒绝测试Fixture直接冒充State。真实资金/账户无输入。T11不实现Fill记账、T12 Plan、审批、交易或泛化多事件会计框架。

工程执行与证明分开：DEV可经正式Owner入口创建本地SHADOW Genesis事实并重启读取/重建；TEST隔离环境验证同一Owner路径及负例，不把Fixture直接当State，不把TEST/DEV等同PROD。不放开T01的PROD禁用，生产部署和Restore门仍保留。正式Genesis指由Owner经事务账本产生且可追溯，不是以测试夹具绕过Owner，也不表示存在真实资金。

Sol负责Owner契约、主链、事务/恢复与集成；优先评估冻结后可独立验收的DeepSeek V4 Flash High窄包，如纯结构校验/有限确定性reducer及负例。金融账本关键边界由Sol定型并独立核验，不为比例拆包。正式独审与开发分开。后续在本记录追加实际包、路由、返工、证据与限制，不另建台账。

当前仅完成授权/规格恢复和隔离派单准备，尚未实现、测试、PR或审核；不宣称T11工程或业务验收。
