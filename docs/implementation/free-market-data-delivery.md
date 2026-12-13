# TradingSystem 免费行情数据接入专项交付与证据记录

> **任务来源**：用户直接授权《TradingSystem 免费行情数据接入专项开发指令》（无关联 GitHub Issue，不自行创建 Issue）。
> **开发基线**：`origin/main` `40a24a4`；独立隔离分支 `feat/free-market-data-ingestion`；独立 worktree `C:\Users\tanghulu\.t3\worktrees\TradingSystem\feat-free-market-data-i-191b8100d7e00c3a`；未改动主目录 `E:\ChatGPT\_Projects\TradingSystem`。

---

## 1. 严格状态分层（禁止混同）

| 状态分类 | 具体项 |
|---|---|
| **已实现** | 契约与协议（`de/market_feed_contracts.py`）、6 个纯标准库适配器（TDX 本地 `.day`/`.lc5`、Baostock TCP 00.9.40、新浪 JSONP、腾讯快照/日线、深交所官方日历+Baostock 备源、QuantSonar 候选桩）、跨源对账与 PIT 复权计算（`reconciler.py`）、追加式 SQLite+LocalCAS 存储（`store.py`）、初始化/补齐/故障切换/断点恢复服务（`sync_service.py`）、D&E 只读端口导出（`de/application.py`）、研究层统一查询门面（`research/market_query.py`）、CLI 入口（`market_feed_cli.py` + `cli.py`） |
| **已测试（离线自动化）** | 129 项专项、架构守卫与 T05 回归测试通过（`pytest` exit 0）；`ruff check src/ tests/`、`ruff format --check src/ tests/`、`mypy --strict src/ tests/`（283 文件）全部 exit 0；全仓离线回归 1,397 项通过（2 项既有失败为 GitHub Actions CI 环境变量 `RUNNER_TEMP` 与 `AUTHORIZED_WINDOWS_ROOT` 缺失，与本专项无关） |
| **真实环境验证通过（隔离 TEST 存储）** | 已在隔离临时 TEST 目录复跑通过：① 本地 `D:\new_tdx\vipdoc` 只读导入 9,629 只标的清单 + 5 只跨所/跨类标的 + 北交所样例（`899050.BJ`），原文件 SHA-256 与 `mtime_ns` 未变；② 深交所官方日历（准确识别 `2026-10-01` 国庆休市）；③ 模拟多日未开机自动补齐 43 个缺失交易日（`2026-09-30..2026-12-04`）；④ 5 只标的（`002594.SZ` / `600519.SH` / `510300.SH` / `159915.SZ` / `000300.SH`）Baostock vs 新浪跨源对账全部 `COMPLETE` + `VERIFIED`（全量 0 硬冲突，160 条均为沪深 300 指数第 4 位小数圆整 `WARNING`）；⑤ Baostock 40 条真实复权因子落库；⑥ 幂等重跑 0 新增/0 修订；⑦ 腾讯 5 标的实时快照；⑧ Baostock/新浪 5 分钟线轻验（各 48 根）；⑨ T05 `DailyBar`/`TradingCalendar` 桥接；⑩ 真实 `system market-feed-query` / `market-feed-snapshot` CLI 子进程通过。完整回执见 [free-market-feed-live-verification.json](evidence/free-market-feed-live-verification.json) |
| **待验收** | 用户对 PR 推送/创建/合并及日常试用的最终确认（独立只读复核 R2 已通过） |
| **未完成 / 明确不在首期范围** | 分钟级调度器与 5 分钟线完整性缺口检测（已预留契约、解析器与存储表）；QuantSonar 实网接入；正式 V1 T05 契约放宽至多标的真实数据及 PostgreSQL 0027 迁移；真实券商账户/自动化实盘交易；生产环境（PROD）部署（CLI 已显式拒绝 PROD） |

---

## 2. 实际模型分工与交付证据

> 实际底层推理参数、逐任务 Token 消耗、上下文占比与现金费用无平台计量遥测，均如实记为 **UNKNOWN**；本次免费数据源调用与开发过程产生的新增外部数据费用为 **0 CNY**。

| 工作包 | 主责模型与实际平台配置 | 隔离提交 / 范围 | 主调度核验与修正记录 |
|---|---|---|---|
| **主架构、契约冻结、存储、同步服务、研究入口、CLI、真机验证与 R1 修复** | Gemini 4 Neon（主调度，`antigravity / gemini-4-neon`） | `3eec812`（契约冻结）、`e374d66`（首轮候选集成）、本 R1 修复提交 | 架构审阅（T05/T18/T21/T24）、修复 Windows SQLite 句柄关闭与真机实测两项数据源差异、完整关闭 R1 全部 5 项 P1 / 5 项 P2 / P3 发现 |
| **D1：6 个纯标准库适配器与 64 项离线测试** | DeepSeek V4.1 Flash High（请求 `magpie / auto/deepseek-v4.1-flash[1m]`，`effort=high, thinking=true`；平台回报 `group/auto-deepseek-v4-1-flash`） | 隔离 worktree 提交 `23b9a94cfa2a8f9e4e858db47bb9207dba0b831f`，精确 7 文件，64 passed / mypy 0 / ruff 0 | 原样整合后，经真机 Baostock 实测修正 `query_adjust_factor` 列索引 10 与空串；后按 R1 修复 `TencentDailyAdapter` 禁止 `qfqday` 误标、Baostock 空返回抛 `EMPTY_DATA`、Sina `datalen` 计算、SZSE `jybz` 严格校验与网络异常包装 |
| **D2：跨源对账器、冲突隔离与复权派生及测试** | DeepSeek V4.1 Flash High（请求 `magpie / auto/deepseek-v4.1-flash[1m]`，`effort=high, thinking=true`；平台回报 `group/auto-deepseek-v4-1-flash`） | 隔离 worktree 提交 `0175ce8beb43ad09c27e901d1f083f0984778666`，精确 2 文件，48 passed / mypy 0 / ruff 0 | 原样整合后，经真机沪深 300 实测增补仅对 `INDEX` 的 `0.001` 容差；后按 R1 增加 `as_of_date` PIT 复权锚定、除权日 `pre_close` 因子、拒绝重复复权输入、清理死配置 |
| **R1：首轮独立只读审核** | Gemini 4 Neon（独立上下文 worktree，`antigravity / gemini-4-neon`，平台回报 `gemini-4-neon-high`） | 审核 `40a24a4..e374d66` 全部 23 文件；结论 `Standards=FAIL, Spec=FAIL` | 检出 5 项 P1、5 项 P2 与 5 组 P3，主调度全部接受并逐项关闭 |
| **R2：独立只读复核** | Gemini 4 Neon（全新独立上下文 worktree，`antigravity / gemini-4-neon`，平台回报 `gemini-4-neon-high`） | 审核 `40a24a4..3073858` 全量差异与 R1 全部发现；结论 **`Standards=PASS, Spec=PASS_WITH_LIMITS`** | 全部 5 项 P1、5 项 P2 与 5 组 P3 均核验 `CLOSED`；0 项 P0/P1/P2，仅留 3 项非阻塞 P3 细项 |

---

## 3. 真机实测暴露并关闭的 3 个关键缺陷（Mock 测试无法发现）

1. **Windows SQLite 连接句柄未显式关闭**：`sqlite3.connect` 的 `with conn:` 仅提交事务不关闭连接，Windows 上会导致数据库文件被进程锁定（`WinError 32`）。已改为 `@contextmanager` 在 `finally` 中强制 `conn.close()`。
2. **Baostock `query_adjust_factor` 真实线缆协议列位置为索引 10 且无分红 ETF 返回空串**：Mock 假服务器最初复用日线索引 8；真机实测 `002594.SZ` 与 `159915.SZ` 后修正为 `fields_index=10` 并允许空记录串，修正后实测成功落库 40 条真实复权因子。
3. **沪深 300 指数跨源小数位差异**：Baostock 返回 `4005.7912`（4 位），新浪返回 `4005.791`（3 位）。已仅对 `instrument_type == "INDEX"` 增加 `index_ohlc_abs_tolerance = Decimal("0.001")`（记 `WARNING` 仍判 `VERIFIED`），个股与 ETF 保持严格 `0` 容差。

---

## 4. 独立只读审核 R1 发现与修复闭环（原记录保留）

- **R1 审核对象**：`40a24a4..e374d66dbd83792a5fa7c8a8be87d058a6d12e59`（独立 worktree `t3-70e103b0-972dd9434b2be3f1`，零修改，只读完成）。
- **R1 结论**：`Standards = FAIL`、`Spec = FAIL`（P0=0，P1=5，P2=5，P3=5 组）。
- **逐项修复与回归证据**：
  - **P1-1（跨日期窗口去重失效）**：`_bar_fact_digest` / `_factor_fact_digest` / `_intraday_fact_digest` / `put_snapshots` 排除 `source_locator`；新增 `test_p1_1_dedup_ignores_source_locator_window_changes`。
  - **P1-2（`CONFLICT_ISOLATED` 修订复活旧版或未验 TDX）**：`store.query_daily_bars` 改为先按 `(trade_date, provider)` 归并到最新修订，再统一执行隔离过滤（若该日存在最新态为 `CONFLICT_ISOLATED` 且无 `VERIFIED` 源，则整日不暴露于干净查询）；新增 `test_p1_2_conflict_isolated_revision_never_resurrects_v1_or_unverified_tdx`。
  - **P1-3（`adjusted_bars(..., as_of=...)` PIT 前视偏差）**：`query_adjust_factors` 增加 `as_of_fetched_at` 过滤；`compute_adjusted_series` 增加 `as_of_date` 参数，在 PIT 模式下仅使用 `ex_dividend_date <= as_of_date` 的复权因子并以 `back_factor(trade_date) / back_factor(as_of_date)` 计算无前视偏差前复权；新增 `test_p1_3_and_p2_5_pit_adjusted_bars_no_lookahead_and_naive_rejected`。
  - **P1-4（腾讯 `qfqday` 静默标为 `UNADJUSTED`）**：移除 `TencentDailyAdapter._rows` 的 `qfqday` 回退，严格要求 `"day"`，缺失则抛 `EMPTY_DATA`；新增 `test_r1_fixes_tencent_rejects_qfqday_and_baostock_raises_empty_data`。
  - **P1-5（Baostock 空返回跳过回退链）**：`BaostockAdapter.fetch_daily_bars` / `fetch_5m_bars` 在空结果时抛 `EMPTY_DATA`，同时 `sync_service` 对任意空返回触发回退；新增 `test_p1_5_empty_primary_bars_triggers_fallback_to_sina`。
  - **P2-1（新浪 `datalen` 未按当前日期与 5m 密度缩放）**：改为从 `max(end_date, today) - start_date` 计算，5 分钟线按每日 48 根缩放。
  - **P2-2（SZSE 未知 `jybz` 静默转 `CLOSED` & HTTP 中断未触发回退）**：严格仅接受 `"1"`/`"0"`，异常值抛 `PARSE_ERROR`；所有 HTTP 适配器捕获 `(OSError, http.client.HTTPException)` 包装为 `NETWORK`。
  - **P2-3（断点续跑丢弃 `SyncRunReport`）**：移除 `market_feed_sync_runs.run_id` 唯一约束改为追加式尝试日志，删除 `except Exception: pass`。
  - **P2-4（冲突列表 500 截断且混计 `WARNING`）**：`query_conflicts` 支持日期范围、严重级别过滤与 `limit=None`；`MarketFreshnessReport` 拆分 `conflict_count` 与 `warning_count`；真机验证证据已刷新为全量非截断计数（`total=160, hard_conflicts=0, warnings=160`）。
  - **P2-5（naive `as_of` 时区歧义）**：`_utc_iso` 与 CLI `--as-of` 强制 `aware()` 校验并以 `microseconds` 统一 UTC 排序格式。
  - **P3 加固**：修正 `92xxxx` 归属 `.BJ`；`to_t05_daily_bar_if_supported()` 拒绝 `CONFLICT_ISOLATED`；TDX 校验符号链接/junction 与 `math.isfinite`；Baostock 帧缓冲改为 `bytearray` 并设 64 MiB 上限；CLI 显式拒绝 `PROD`、非法 `--tdx-dir` 立即报错、补全 CLI 边界单测；移除死字段 `max_daily_jump_ratio`；`compute_adjusted_series` 拒绝已复权输入、保留原 `quality_note` 并修正除权日 `pre_close` 因子；统一多源排序键。

---

## 5. 独立只读复核记录（R2）

- **R2 审核对象**：`40a24a4..30738585df49a8ecd2c7f225d881a312ba6b60c3`（全新独立 worktree `t3-fd139ead-48a7dc97e8fde253`，分支 `t3/market-data-ingestion-r2-review`，起止 `git status` 均干净，零代码改动）。
- **R2 独立只读核验结果**：
  - `pytest`（全部市场接入测试 + `test_architecture.py` + 既有 T05 市场参考测试）：**133 passed**，exit 0；
  - `ruff check --no-cache src/ tests/`：All checks passed，exit 0；
  - `ruff format --no-cache --check src/ tests/`：284 files already formatted，exit 0；
  - `mypy --no-incremental --strict src/ tests/`：Success: no issues found in 283 source files，exit 0；
  - 冻结边界检查：`0001`–`0026` 迁移、`de/market_contracts.py`、`de/market/infrastructure.py`、`platform/recovery*`、`workflow/scheduler.py`、`pyproject.toml`、`uv.lock` 全部零修改。
- **R1 关闭状态**：P1-1、P1-2、P1-3、P1-4、P1-5、P2-1、P2-2、P2-3、P2-4、P2-5 及全部 P3 组均核验为 **`CLOSED`**。
- **R2 双轴结论**：
  - **`Standards`：`PASS`**
  - **`Spec`：`PASS_WITH_LIMITS`**
  - **新增发现**：P0 = 无；P1 = 无；P2 = 无；仅 3 项非阻塞 P3 残留项：
    1. `store.py:_conflict_digest` 仍保留 `raw_cas_keys`，跨不同查询窗口重复对账相同告警日（如指数小数圆整 WARNING）可能追加重复告警行；
    2. `ResearchMarketReader.freshness_status(..., as_of=...)` 对 K 线与缺日已按 `as_of` 过滤，但 `query_conflicts` 尚未按 `as_of_detected_at` 截断计数；
    3. `SinaDailyAdapter.fetch_5m_bars` 未将 Pydantic `ValidationError` 包装为 `AdapterFetchError("akshare_sina", "PARSE_ERROR", ...)`，且部分新增防守守卫（`to_t05_daily_bar_if_supported` 拒绝隔离条、TDX 符号链接/非有限数校验）可后续补充专项单测。
- **PR 候选与远端状态**：候选分支 `feat/free-market-data-ingestion` 已在本地独立 worktree 固定就绪（本轮文档收尾仅修改本文件，未改动 R2 审定代码 `3073858`）；遵循项目 Git 流程，**未执行远端 `push`、未创建 PR、未合并、未清理 worktree**，待用户明确授权后一键推送并创建 PR。
