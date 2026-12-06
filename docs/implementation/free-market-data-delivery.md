# TradingSystem 免费行情数据接入专项交付与证据记录

> **任务来源**：用户直接授权《TradingSystem 免费行情数据接入专项开发指令》（无关联 GitHub Issue，不自行创建 Issue）。
> **开发基线**：`origin/main` `40a24a4`；独立隔离分支 `feat/free-market-data-ingestion`；独立 worktree `C:\Users\tanghulu\.t3\worktrees\TradingSystem\feat-free-market-data-i-191b8100d7e00c3a`；未改动主目录 `E:\ChatGPT\_Projects\TradingSystem`。

---

## 1. 严格状态分层（禁止混同）

| 状态分类 | 具体项 |
|---|---|
| **已实现** | 契约与协议（`de/market_feed_contracts.py`）、6 个纯标准库适配器（TDX 本地 `.day`/`.lc5`、Baostock TCP 00.9.40、新浪 JSONP、腾讯快照/日线、深交所官方日历+Baostock 备源、QuantSonar 候选桩）、跨源对账与复权计算（`reconciler.py`）、追加式 SQLite+LocalCAS 存储（`store.py`）、初始化/补齐/故障切换/断点恢复服务（`sync_service.py`）、D&E 只读端口导出（`de/application.py`）、研究层统一查询门面（`research/market_query.py`）、CLI 入口（`market_feed_cli.py` + `cli.py`） |
| **已测试（离线自动化）** | 120 项专项与架构/T05 回归测试通过（`pytest` exit 0）；全仓 `ruff check`、`ruff format --check`、`mypy --strict`（283 文件）全部 exit 0；全仓离线回归 1,397 项通过（2 项既有失败为 GitHub Actions CI 环境变量 `RUNNER_TEMP` 与 `AUTHORIZED_WINDOWS_ROOT` 缺失，与本专项无关） |
| **真实环境验证通过（隔离 TEST 存储）** | 已在隔离临时 TEST 目录实跑通过：① 本地 `D:\new_tdx\vipdoc` 只读导入 9,629 只标的清单 + 5 只跨所/跨类标的 + 北交所样例（`899050.BJ`），原文件 SHA-256 与 `mtime_ns` 未变；② 深交所官方日历（准确识别 `2026-10-01` 国庆休市）；③ 模拟多日未开机自动补齐 43 个缺失交易日（`2026-09-30..2026-12-04`）；④ 5 只标的（`002594.SZ` / `600519.SH` / `510300.SH` / `159915.SZ` / `000300.SH`）Baostock vs 新浪跨源对账全部 `COMPLETE` + `VERIFIED`（0 硬冲突）；⑤ Baostock 40 条真实复权因子落库；⑥ 幂等重跑 0 新增/0 修订；⑦ 腾讯 5 标的实时快照（170.7ms）；⑧ Baostock/新浪 5 分钟线轻验（各 48 根）；⑨ T05 `DailyBar`/`TradingCalendar` 桥接；⑩ 真实 `system market-feed-query` / `market-feed-snapshot` CLI 子进程通过。完整回执见 [free-market-feed-live-verification.json](evidence/free-market-feed-live-verification.json) |
| **待验收** | 独立只读审核 R1 结论（本提交冻结后立即开展）；用户对 PR 合并与日常试用的最终确认 |
| **未完成 / 明确不在首期范围** | 分钟级调度器与 5 分钟线完整性缺口检测（已预留契约、解析器与存储表）；QuantSonar 实网接入；正式 V1 T05 契约放宽至多标的真实数据及 PostgreSQL 0027 迁移；真实券商账户/自动化实盘交易；生产环境（PROD）部署 |

---

## 2. 实际模型分工与交付证据

> 实际底层推理参数、逐任务 Token 消耗、上下文占比与现金费用无平台计量遥测，均如实记为 **UNKNOWN**；本次免费数据源调用与开发过程产生的新增外部数据费用为 **0 CNY**。

| 工作包 | 主责模型与实际平台配置 | 隔离提交 / 范围 | 主调度核验与修正记录 |
|---|---|---|---|
| **主架构、契约冻结、存储、同步服务、研究入口、CLI 与真机验证** | Gemini 4 Neon（主调度，`antigravity / gemini-4-neon`） | `3eec812`（契约冻结）及本分支主线集成提交 | 架构审阅（T05/T18/T21/T24）、修复 Windows SQLite 连接关闭锁问题、真机实测定位并修复 Baostock `adjust_factor` 列索引与指数 4 位小数圆整容差 |
| **D1：6 个纯标准库适配器与 64 项离线测试** | DeepSeek V4.1 Flash High（请求 `magpie / auto/deepseek-v4.1-flash[1m]`，`effort=high, thinking=true`；平台回报 `group/auto-deepseek-v4-1-flash`） | 隔离 worktree 提交 `23b9a94cfa2a8f9e4e858db47bb9207dba0b831f`，精确 7 文件，64 passed / mypy 0 / ruff 0 | 原样整合后，经真机 Baostock 实测发现 `query_adjust_factor` 字段列在索引 10 且无分红 ETF 返回空串，由主调度在 `baostock_adapter.py` 与假服务器测试中做最小修正并补回归用例 |
| **D2：跨源对账器、冲突隔离与复权派生及测试** | DeepSeek V4.1 Flash High（请求 `magpie / auto/deepseek-v4.1-flash[1m]`，`effort=high, thinking=true`；平台回报 `group/auto-deepseek-v4-1-flash`） | 隔离 worktree 提交 `0175ce8beb43ad09c27e901d1f083f0984778666`，精确 2 文件，48 passed / mypy 0 / ruff 0 | 原样整合后，经真机沪深 300 指数跨源实测发现 Baostock 4 位小数与新浪 3 位小数圆整差异，由主调度在 `reconciler.py` 增补仅针对 `INDEX` 的 `0.001` 容差与回归测试（个股/ETF 仍严格 0 容差） |
| **R1：独立只读审核** | 待本候选提交固定后在独立上下文发起 | `origin/main..HEAD` 完整差异只读审阅 | 审阅完成后补记于下文第 4 节 |

---

## 3. 真机实测暴露并关闭的 3 个关键缺陷（Mock 测试无法发现）

1. **Windows SQLite 连接句柄未显式关闭**：`sqlite3.connect` 的 `with conn:` 仅提交事务不关闭连接，Windows 上会导致数据库文件被进程锁定（`WinError 32`）。已改为 `@contextmanager` 在 `finally` 中强制 `conn.close()`。
2. **Baostock `query_adjust_factor` 真实线缆协议列位置为索引 10 且无分红 ETF 返回空串**：Mock 假服务器最初复用日线索引 8；真机实测 `002594.SZ` 与 `159915.SZ` 后修正为 `fields_index=10` 并允许空记录串，修正后实测成功落库 40 条真实复权因子。
3. **沪深 300 指数跨源小数位差异**：Baostock 返回 `4005.7912`（4 位），新浪返回 `4005.791`（3 位）。已仅对 `instrument_type == "INDEX"` 增加 `index_ohlc_abs_tolerance = Decimal("0.001")`（记 `WARNING` 仍判 `VERIFIED`），个股与 ETF 保持严格 `0` 容差。

---

## 4. 独立只读审核记录（R1）

> 本节将在独立只读审核 R1 完成并处置全部发现后更新。
