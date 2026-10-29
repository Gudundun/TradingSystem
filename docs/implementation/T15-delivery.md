# T15 Stale Action 正式返回 Reevaluation

## 开工声明与限定方案（2026-10-29）

来源为本轮用户直接任务，无关联 Issue；Commit/Push/PR、完整 Standards/Spec 独审和 Premerge 已授权，Merge 未授权。唯一主执行为 Sol。base/live main=`c93d8d1cb86515263b73e8486269027ac51f6344`，本 clone `D:/TradingSystem_Development/T15-20261029-222000`，branch `codex/t15-stale-reevaluation`，首次 clean、独立 .git、无 alternates、worktree 仅本 clone。平台当前会话 projectId=`mcp:9b9985b4-13d2-4f61-b743-55a843bc8f3f`，项目 workspaceRoot 和 repository rootPath 均与本 clone 一致；不以 thread 空字段推断绑定。

已读现行 AGENTS/README/invariants、实施入口/开工门、IP6D §4.22–4.23、IP6E T15/T16、ADR005/006/007、GitWorkflow、协调约定/模型能力策略、prebuild02 Owner/PIT/事务/DAG、T10/T12/T13/T14 原交付及实际源码。`src/trading_system/main` 当前不存在；Main 的 WorkflowDefinition/Run/Request/Attempt Owner 已由 `workflow` 包和 CLI composition root 实现，缺少的是正式重评路由，不是整个 Main 能力。T14 merge CI40888931939 开工查询仍 IN_PROGRESS，候选 1115pass 与独审不冒充合并 SHA 最终 CI。

必要性：T14 已发布 stale 拒绝事实，但没有正式回到 Decision/PC&R 的因果链。复用 evaluate_fill 的年龄/价格偏离计算、T02 受理/重试/lease/publication/completion 恢复及既有 Owner ports；不另造决策或权限系统。

最小闭环：Execution 只发布事实并阻断同 Action 的后续旧执行；Main 校验精确 stale 事实，建立唯一、不可变 Reevaluation，保存显式新 Decision/Construction 输入，以稳定 intake key 有界驱动两个原 Owner 工作流。新 Decision 与 Plan 必须新身份、同 subject/State/mode；PC&R 仍核当前 ExpectedBaseVersion。Main 不自动生成金融判断或权限。新 Plan 后续必须重新 Approval，不复用旧 Envelope，不延有效期或改原时间戳。不自动反向交易。

拒绝边界：只有纯 stale 拒绝事实可进入本入口。expiry/revoke/消费/缺价/不可得/来源损坏/技术失败不泛化为 stale；错误须保留。Policy 新 head 不使合法冻结旧版本自动 stale；撤销仍阻断。Plan 新 head 按已确认 ExpectedBaseVersion/current Plan 规则识别；State 仅既有 Genesis v0，不自建 State 变更或 T16。新证据须经原 Owner 发布并由新 Decision/PC&R 精确消费，不能篡改旧证据。

技术选择：沿用 PostgreSQL/SQLAlchemy/Alembic、现有 workflow schema 保存 Main 重评记录，Execution 保存 stale Action 阻断事实；必要迁移同步 revision/health/表数并比较旧结构及行。只在本 clone 和平台隔离 worktree 写入。受控 TEST 时钟不是历史 Replay。

验收：真实 Owner SYNTHETIC TEST SHADOW 链 stale → Main Reevaluation → 新 Decision → 新 PC&R Plan；重复/并发仅一个重评、旧执行阻断、撤销/到期不触发、原子回滚、提交后丢 completion 恢复、exact 输入/PIT/版本和原历史不变；新 Plan 无 Approval 时无新 Authorization。迁移/相关回归/新 SHA CI/完整两轴独审分别留证。T16 只核对交接口，不启动；真实规则/资金/账户/收费/Strict PIT/投资价值未获本票验收。

## 当前状态

规格核对完成，限定方案实施中。测试、独审、PR、Premerge 尚未完成，不声明验收通过。
