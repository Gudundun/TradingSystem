# T18–T24 基础工程合流与当前状态总览（2026-12-12）

> **一句话结论**：截至 **2026-12-12**，完整 V1 规划的 **T01–T24 全部核心工程代码、Alembic 迁移链（`0001 → 0026_scheduler`）与 3,714 项自动化测试均已合入 `main`（提交 `4b93715`）**。
>
> **边界声明**：本记录验收范围严格限定在 **SYNTHETIC TEST（合成数据 / 假供应商）与标准 GitHub Actions CI**；**PROD 生产部署、真实行情/公告/公司行动源、真实大模型付费 Provider、券商实盘接入，以及 T19/T23/T24 正式生产影子人工验收**均尚未启动，须另行获得用户明确审批。

## 1. 主线合并与验证证据（`main` `4b93715`）

| PR | 范围 | 合并提交 | 标准 CI（`T01 quality`） | 关键结果 |
| :--- | :--- | :--- | :--- | :--- |
| [PR #44](https://github.com/Gudundun/TradingSystem/pull/44) | T18-A 静默备份与隔离恢复 | 已合入 | SUCCESS | 初始备份/恢复基线 |
| [PR #45](https://github.com/Gudundun/TradingSystem/pull/45) | T20 市场监测触发正式重评 | 已合入 | SUCCESS | Observation → Trigger → Main Reevaluation |
| [PR #46](https://github.com/Gudundun/TradingSystem/pull/46) | T22 合成行动复盘与 Learning 发布 | 已合入 | SUCCESS | ReviewCase / ActionDelta / ChangeProposal |
| [PR #47](https://github.com/Gudundun/TradingSystem/pull/47) | T20/T22 统一迁移链合流 | 已合入 | SUCCESS | 迁移头对齐 `0025_learning_review` |
| [PR #48](https://github.com/Gudundun/TradingSystem/pull/48) | T21 交易日调度、停机补跑与 Main 恢复 | `40a24a48` | `46856417437` SUCCESS | 迁移头推进至 `0026_scheduler`，1,809 passed |
| [PR #49](https://github.com/Gudundun/TradingSystem/pull/49) | **T18 v2** 个人研究维护契约、P3 恢复与 0026 迁移放行 | `3f801275` | `48933497464` / `48933503271` SUCCESS | `3636 passed, 22 skipped`，DEV health `0026_scheduler` |
| [PR #50](https://github.com/Gudundun/TradingSystem/pull/50) | **T24** PIT/修正 Replay、公司行动守卫与持久挂起 + **T19/T23** 边界测试 | `4b93715e` | `48982481769` / `48982476532` SUCCESS | **`3714 passed, 19 skipped`**，4/4 `pre-commit` 与 DEV health 全绿 |

## 2. 本地真实 PostgreSQL 18 实证摘要（2026-12-12，用户授权 A + B + C1 + C2）

- **Auth A（`127.0.0.1:63371` 源库封口发布）**：在 `CLOSED/3`、`0025_learning_review` 源库发布合格 RecoverySet（`set_id=2bb1005d-8b63-4379-9052-760be9f17779`），10 项成员与 `manifest.json` / `completion.json` 离线复读全部通过。
- **Auth B（`127.0.0.1:63372` 洁净目标 P3 全链路）**：洁净目标建库 → `pg_restore --single-transaction` → Pkg 4 五部件联合核验 → Pkg 5 `maintenance_rebind_v2.sql` 新代际配对（Gen-2 `CLOSED/0`）→ Pkg 6 六角色闭集与序列就绪核验 → 3/3 真实 `pg_catalog.nextval()` 续号证明全部通过。
- **Auth C1（`127.0.0.1:63371` 升级、放行与故障核账）**：实测 `0025 → 0026_scheduler` 迁移与 9 事件完整链路（`seq 12..20`：`MIGRATING → VERIFYING → READY_TO_RELEASE → RELEASE_AUTHORIZED → OPEN → SESSION_BEGIN → 真实子进程异常退出 → CLOSING → CLOSED/9 → SESSION_RECONCILED`），低权 `t18p_observer` 回读 `CLEAN/RECONCILED`，写登录与临时传输权限全部撤回。
- **事后安全状态**：`63371` / `63372` 均已停库（监听端口 = 0）；历史冻结备份包（18 份 `.bundle`）与旧目录均保持完好未动。

## 3. T01–T24 整体进度对照

| 任务区间 | 工程代码与 TEST/CI 状态（`main` `4b93715`） | 正式 PROD / 人工运行验收状态 |
| :--- | :--- | :--- |
| **T01 – T16** | 已全部合入 `main`（PR #14 ～ PR #39） | 均为合成测试验收；待接真实行情源与真实 LLM Provider |
| **T17** | 已合入 `main`（PR #40 ～ PR #43，限定阶段验收） | 整票保持 `PARTIAL`，待真实运行期收口 |
| **T18** | 已合入 `main`（PR #44 + PR #49），本地真库备份/恢复/升级/崩溃核账已实证 | TEST 级闭环；PROD 集群尚未建立 |
| **T20 / T21 / T22** | 已全部合入 `main`（PR #45 ～ PR #48，`0026_scheduler`） | TEST 级验收；T21 保留自然午夜等少量实跑未测项 |
| **T19** | 合成四关影子交接回读测试已合入 `main`（PR #50） | **OPEN（待开启）**：需建 `PROD+SHADOW`、选真实模型/数据，并由用户完成 BYD 四个人工 Verification Gate（达 `PROD_SHADOW_MANUAL`） |
| **T23** | 调度器非 TEST 边界拒绝测试已合入 `main`（PR #50） | **OPEN（依赖 T19）**：须先通过 T19，再启用正式定时调度与 catch-up（达 `PROD_SHADOW_AUTOMATED`） |
| **T24** | PIT/修正 Replay、公司行动守卫与挂起、实库集成已合入 `main`（PR #50） | **工程就绪 / 总验收 OPEN（依赖 T23）**：待确认真实公司行动来源、挂起 Fill 处置权限及最终 V1 Acceptance Matrix 签收 |

## 4. 下一阶段进入条件（均需用户另行明确决策）

1. **真实外部能力选型**：确定首个真实 LLM Provider 及费用上限（T06 适配器位）、首个真实 A 股行情与交易日历数据源（T05 适配器位）。
2. **交互体验选择（可选）**：当前全部入口为 CLI + JSON；可按需在只读/审批边界之上增加轻量本地报告或网页视图，降低人工四关操作门槛。
3. **PROD+SHADOW 建库与 T19 人工四关授权**：在确认不触碰实盘/券商的前提下，单独批准 `PROD+SHADOW` 隔离环境与首次真实 BYD 公告全链人工试运行。
