# TradingSystem 免费行情数据接入专项开发说明

> **适用基线**：基于 `origin/main`（`40a24a4`，已合并 T01–T21 工程基线）在独立 worktree `feat/free-market-data-ingestion` 实施。
> **定位**：面向个人 A 股主板个股与 ETF 的低成本、可持续更新、可替换数据源的真实行情接入层（1–3 个月研究周期为主，不接入真实券商交易账户、不建机构级基础设施、不要求电脑全天在线）。

---

## 1. T05 兼容性与工程影响分析（T05 / T18 / T21 / T24）

### 1.1 现有基线核查结论

| 核查模块 | 现状与约束 | 本专项影响评估 | 处置策略 |
|---|---|---|---|
| **T05 市场参考链** (`de/market_contracts.py`, `de/market/infrastructure.py`, `0005_market_reference.py`) | `Instrument.symbol` 与 `DailyBar.symbol` 硬编码为 `Literal["002594.SZ"]`；`MarketRecord` 硬编码 `fixture: Literal[True]`、`identity: ^SYNTHETIC:...` 且强依赖 PostgreSQL 18 与 `environment="TEST"` | **零破坏**：不修改现有 T05 合成契约、`0005` 迁移或 `MarketCapability` | 新增 `de/market_feed_contracts.py` 与 `de/market_feed/`（同属唯一 Owner `de`），保留 `FeedDailyBar.to_t05_daily_bar_if_supported()` 与 `FeedTradingCalendar.to_t05_calendar()` 精确桥接 |
| **T18 备份恢复** (`platform/recovery_contracts.py`, `platform/recovery.py`) | 冻结 `SCHEMA_REVISION="0023_fill_delivery"`、`CAS_REFERENCE_COLUMNS` 与 `REF_TABLE_REGISTRY` | **零破坏**：不新增 Alembic 迁移（保持 `BOOTSTRAP_REVISION="0026_scheduler"` 不变），不改动 PG 表结构与恢复集合注册表 | 行情底库落在 `settings.storage_path / "market_feed/market_feed.sqlite"`，原始报文复用同一 `LocalCAS`（`settings.storage_path / "objects"`），按 `DEV`/`TEST`/`PROD` 命名空间隔离且位于仓库外 |
| **T21 调度器** (`workflow/scheduler.py`, `0026_scheduler.py`) | 使用显式 `TradingCalendar`（逐日 `OPEN`/`CLOSED`，禁止周几推算） | **完全兼容**：本专项 `OfficialCalendarAdapter` 生成的 `FeedTradingCalendar` 可直接通过 `.to_t05_calendar()` 产出 T21 所需显式日历 | 暂不引入分钟级或后台常驻调度，电脑关机数日后按官方日历自动补齐缺失交易日 |
| **T24 公司行动准备** | 依赖不复权原价与独立除权除息/复权因子记录 | **正向支撑**：底库只持久化 `UNADJUSTED` 原价与独立的 `FeedAdjustFactor`（追加式版本化）；前/后复权均在查询时确定性派生，绝不原位覆盖历史 | 为后续 T24 公司行动规则提供真实不复权 + 复权因子数据基础 |
| **架构边界守卫** (`tests/architecture_guard.py`) | `BUSINESS` 包内禁止外部 SDK（仅允许标准库 + `pydantic` + `trading_system`），禁止裸 `open()` / `getattr()` / `importlib`；跨模块仅允许导入 `contracts` / `application` | **零妥协、零放宽**：全部 6 个适配器、对账器、追加存储、同步服务均采用 **100% Python 3.14 标准库 + Pydantic** 实现，`pyproject.toml` 与 `uv.lock` 零新增外部依赖 | `research/market_query.py` 仅通过 `trading_system.de.application` 公开只读端口消费行情 |

### 1.2 最小兼容性修订说明（为何不直接放宽 T05 `DailyBar`）

当前 T05 契约中的 `DailyBar.symbol: Literal["002594.SZ"]` 与 `MarketRecord.fixture: Literal[True]` 被既有 T05/T17/T18/T21 集成测试和验收证据严格锁定。若直接放宽，需要同步修订历史验收基线和 T18 恢复契约。因此本专项采用**非破坏性并存 + 精确桥接**：

- 在 `de` 领域内以 `de.market-feed@1` 承载多标的（SH/SZ/BJ 个股、ETF、指数）真实免费行情；
- 所有单位与精度与 T05 完全一致：`Decimal`（禁止二进制浮点）、`CNY_PER_SHARE`、`SHARE`（股）、`CNY`（元）、`Asia/Shanghai` 时区、`UNADJUSTED` 原价保存、追加式不可变历史触发器；
- 对 `002594.SZ` 及交易日历提供无损投影到 T05 `DailyBar` / `TradingCalendar` 的方法；未来如获准升级正式 V1 T05 契约至多标的真实数据，只需放宽 T05 `symbol` 正则与 `fixture=False` 门禁即可无缝切换。

---

## 2. 数据源架构与适配器清单

| 适配器 | 模块路径 | 角色 | 协议 / 实现方式 | 关键口径处理 |
|---|---|---|---|---|
| **通达信本地底库** | `de/market_feed/tdx_local.py` | 历史底库批量读取（只读） | 纯标准库 `struct` 解析 `vipdoc/{sh,sz,bj}/lday/*.day`（32 字节）与 `.lc5` 5 分钟线 | 个股/指数 `/100`，ETF（`51/56/58/15/16`）`/1000`；`amount` 为 `float32`，显式标 `DEGRADED_AMOUNT_PRECISION`；严格只读，绝不修改客户端目录 |
| **Baostock 增量与复权** | `de/market_feed/baostock_adapter.py` | 日线增量、停牌/ST、复权因子、5 分钟线、日历备源 | 纯标准库 TCP 实现 Baostock `00.9.40` 协议（`public-api.baostock.com:10030`、CRC32、`zlib`、分页） | 内置 **EOF 断连防护**（彻底根治官方库死循环 bug）与重连；`tradestatus=0` 转 `SUSPENDED`；精确到股与分 |
| **新浪财经（AKShare 新浪通道）** | `de/market_feed/sina_adapter.py` | 备用日线 & 跨源交叉核验 | 纯标准库 HTTPS 请求 `quotes.sina.cn` JSONP（`scale=240` 日线 / `scale=5` 5 分钟线），支持外部注入 `akshare` 回调 | 成交量精确到股；`amount=None`（绝不补零）；识别 403/429 限流 |
| **腾讯行情** | `de/market_feed/tencent_adapter.py` | 盘中准实时快照 + 日线末级兜底 | 纯标准库 HTTPS 请求 `qt.gtimg.cn`（GBK）与 `web.ifzq.gtimg.cn` | 成交量由“手”乘 100 统一为“股”，成交额统一为“元”；日线明确标明 `amount=None` |
| **官方交易日历** | `de/market_feed/calendar_adapter.py` | 交易日判断 & 缺日检测 | 深交所官网 `monthList` 月度接口为主 + Baostock `query_trade_dates` 兜底 | 逐日显式 `OPEN`/`CLOSED`，严禁按周六周日推算；覆盖缺失显式报错 |
| **QuantSonar 候选** | `de/market_feed/quantsonar_candidate.py` | 研究候选来源预留 | 显式候选描述与桩适配器 | 保留扩展位，不引入未授权外部调用 |

---

## 3. 存储、PIT 与容错设计

1. **追加式不可变存储（`de/market_feed/store.py`）**：
   - 7 张核心事实表（`market_feed_bars`、`market_feed_adjust_factors`、`market_feed_calendar_days`、`market_feed_quote_snapshots`、`market_feed_intraday_5m`、`market_feed_conflicts`、`market_feed_sync_runs`）均装配 SQLite `BEFORE UPDATE` 与 `BEFORE DELETE` 阻断触发器。
   - 幂等去重：相同 `(symbol, trade_date, price_basis, provider, content_hash)` 重复导入自动跳过，不产生重复行。
   - 版本修订：若同一标的同一日出现新数值，追加 `version = max + 1`，旧版本原样保留；查询支持 `as_of_fetched_at` 精确回放当时系统已获取的版本。
   - 原始证据留存：每次拉取的原始字节写入 `LocalCAS`（SHA-256 内容寻址校验），事实记录保存 `raw_cas_key`。
2. **跨源对账与冲突隔离（`de/market_feed/reconciler.py`）**：
   - OHLC 要求精确相等（容差 `0`），任何偏差均标为 `CONFLICT_ISOLATED` 隔离入库并记录 `ReconciliationConflict`，绝不污染正常研究查询。
   - 针对实测差异设置透明容差：Baostock vs 新浪成交量容差 `0` 股；含通达信本地 `.day` 时允许 `±2` 股与 `1e-4` 相对成交额容差（仅记 `WARNING`，不阻断 `VERIFIED`）；含整手截断源（腾讯日线）允许 `<=100` 股 `WARNING`。
   - 隐含均价（`amount / volume`）越界校验自动拦截“手/股”或“元/万元”单位错配数据。
3. **多日未开机补齐与中断恢复（`de/market_feed/sync_service.py`）**：
   - 每次同步先对照官方交易日历计算 `missing_open_days`，仅拉取缺失区间（例如关机 5 天后重启自动补齐缺失的开市日，自动跳过周末与法定节假日）。
   - 主源超时/断连/限流/空数据时自动按序切换备用源，记录 `fallback_events`。
   - 批量同步按标的写入 `market_feed_checkpoints`；若中途中断，用同一 `--run-id` 重跑将跳过已完成标的并续跑未完成部分。

---

## 4. 日常使用说明（CLI 与 Python 研究入口）

### 4.1 环境变量准备（严格隔离于代码仓库外）

```powershell
$env:TS_ENVIRONMENT = "TEST"                      # 日常研究可用 DEV 或 TEST
$env:TS_STORAGE_ROOT = "D:\TradingSystem_Data"    # 必须位于代码目录之外
```

### 4.2 常用命令行入口（`uv run --locked system ...`）

1. **首次历史初始化导入（本地通达信底库 + 联网自动补齐缺口 + 交叉核验 + 复权因子）**：
   ```powershell
   uv run --locked system market-feed-bootstrap `
     --symbols "002594.SZ,600519.SH,510300.SH,159915.SZ,000300.SH" `
     --start-date 2025-01-01 --end-date 2026-12-06 `
     --tdx-dir "D:\new_tdx"
   ```
2. **日常增量更新 / 电脑关机数日后一键补齐（幂等、可中断续跑）**：
   ```powershell
   uv run --locked system market-feed-sync `
     --symbols "002594.SZ,600519.SH,510300.SH" `
     --start-date 2025-01-01 --end-date 2026-12-06 `
     --run-id "daily-20261206"
   ```
3. **查询历史日线 / 前复权视图 / 新鲜度缺口检查**：
   ```powershell
   uv run --locked system market-feed-query `
     --symbol "002594.SZ" --start-date 2026-11-01 --end-date 2026-12-06 `
     --adjust QFQ
   ```
4. **盘中准实时快照（腾讯行情）**：
   ```powershell
   uv run --locked system market-feed-snapshot --symbols "002594.SZ,510300.SH,000300.SH"
   ```
5. **官方交易日历同步与查询**：
   ```powershell
   uv run --locked system market-feed-calendar --start-date 2026-01-01 --end-date 2026-12-31
   ```

### 4.3 研究模块 Python 只读调用示例

```python
from datetime import date
from trading_system.de.market_feed.store import MarketFeedStore
from trading_system.platform.cas import LocalCAS
from trading_system.platform.config import load_settings
from trading_system.research.market_query import ResearchMarketReader

settings = load_settings()
store = MarketFeedStore(
    settings.storage_path / "market_feed" / "market_feed.sqlite",
    LocalCAS(settings.storage_path / "objects"),
)
reader = ResearchMarketReader(store)

# 1. 不复权原始日线（含 PIT as_of 回放支持）
raw_bars = reader.daily_bars("002594.SZ", date(2026, 1, 1), date(2026, 12, 6))
# 2. 确定性前复权分析视图（不修改底库不复权数据）
qfq_bars = reader.adjusted_bars("002594.SZ", date(2026, 1, 1), date(2026, 12, 6), mode="QFQ")
# 3. 缺失交易日与冲突健康检查
freshness = reader.freshness_status("002594.SZ", date(2026, 1, 1), date(2026, 12, 6))
```

---

## 5. 待开发分钟线及其他扩展能力清单

| 阶段 | 扩展项 | 当前状态 | 说明 |
|---|---|---|---|
| **预留已完成** | 5 分钟 K 线契约与存储表 (`FeedIntradayBar`, `IntradayBarAdapter`, `market_feed_intraday_5m`) | 已建立契约、通达信 `.lc5` 与 Baostock/新浪 5 分钟线读取及轻量实测 | 首期不建分钟级调度与高频实盘链路 |
| **二期候选** | 5 分钟线增量同步与缺口检测 | 待规划 | 需结合盘中交易时段日历（09:30–11:30 / 13:00–15:00）定义分钟级完整性检查 |
| **二期候选** | 通达信本地 `.lc5` 盘后数据配合使用 | 待用户按需在通达信下载 5 分钟盘后数据 | 当前 `D:\new_tdx\vipdoc\*\fzline` 为空，用户勾选下载后 `TdxLocalAdapter.fetch_5m_bars` 可直接读取 |
| **二期候选** | QuantSonar 候选源正式对接 | 已预留 `quantsonar_candidate.py` | 明确来源接口与用途准入后再接入 |
| **二期候选** | 板块/概念/资金流与低频基本面指标 | 待规划 | 建议以“低频本地缓存 + 限流退避”方式独立接入，避免污染核心日线主链 |
| **二期候选** | 正式 V1 T05 契约多标的放宽 & PostgreSQL 同步 | 需专项契约评审与 T18 恢复契约同步升级 | 待单标的 T05–T24 正式验收基线收口后统一推进 |
