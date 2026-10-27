# T05-S01 合成行情边界 Fixtures（SYNTHETIC_TEST）

本目录只包含**合成测试样本**，用于 T05「最小市场参考链」在实现前固定边界案例。所有数值、日期、开休市安排、状态与时刻都是为测试虚构的标签；不冒充真实交易规则、官方历史日历、真实行情或任何真实权利。

- 标识 `002594.SZ` 仅作待测证券标识；本目录不声称其真实上市、发行人、场所或任何真实属性。
- 每个 JSON 文件顶层的 `synthetic_fixture` 记录来源、权利声明、作者标签与 `schema_status: CANDIDATE_TEST_SHAPE_NOT_APPROVED_CONTRACT`。
- 这些 JSON **不是**已批准的 DTO 或业务 Contract；字段名只为本目录测试用例服务。生产映射、PIT 判断与契约冻结由主线（Sol）负责。

## 文件

| 文件 | 内容 |
|---|---|
| `calendar.json` | 合成开休市表 `SYNTHETIC-T05-CAL@1`；开休市完全由表中 `is_open` 声明，不由工作日推断。 |
| `instrument.json` | 合成证券身份、声明单位（价格 CNY/股、成交量股、成交额 CNY）及交易规则占位（值全为 `null` = 未知）。 |
| `daily_market_data.json` | 日行情可观测样本、晚到修订两版、显式复权派生序列、`as_of` 探针与反例集合。 |

## 案例与期望读法（作者意图，非生产契约）

`daily_market_data.json` 的 `observations`：

| case_id | 要点 |
|---|---|
| `NORMAL_UNADJUSTED_BAR` | 正常未复权 OHLC，Decimal 字符串；价格 CNY/股、成交量股、成交额 CNY；`published_at`/`available_at`/`system_seen_at` 三个时点可区分。 |
| `SUSPENDED_NO_TRADE` | 停牌：供应商明确报告该标的当日停牌，身份与原因存在，价格为空。 |
| `MISSING_QUOTE` | 缺报价：合成开市日供应商没有返回行，`provider_row_present=false`，无原因。与停牌是**不同状态**。 |
| `NULL_TURNOVER_NOT_ZERO` | 供应商未提供成交额：`turnover` 为 `null`，不得写成 `"0.00"`。 |
| `AVAILABLE_AT_UNKNOWN` | 价格存在但 `published_at`/`available_at` 均为 `null`；未知不得用 `market_date` 或 `system_seen_at` 顶替。 |
| `AVAILABLE_AFTER_AS_OF` | 晚发布：`market_date` 早于 `as_of` 探针，但 `available_at` 晚于探针；按 PIT 不得进入该 as-of 上下文。 |

`correction_chain`：同一 `(instrument_id, market_date)` 的两个版本。v1 是当时系统看到的值（`system_seen_at` 较早），v2 是供应商后续修订并 `supersedes: 1`。两版并存，v1 不被覆写；使用 v1 冻结的上下文仍应读到 v1 的 `close`。

`adjusted_derived`：显式标记的 `FORWARD_ADJUSTED_DERIVED` 分析派生序列，与 `UNADJUSTED_ACTUAL` 实际交易价格隔离；同一日期价格不同，且不带成交额。

`invalid_counterexamples`：单位不一致（CNY 快照中的 USD 成交额）、证券身份不一致、以 `0.00` 冒充未报告成交额、休市日上的行情行。这些在主线映射验证中应被拒绝，本目录只固定案例本身。

`as_of_probe` 仅记录作者对 `as_of = 2026-03-09T16:00:00+08:00` 时的可用性分组，便于测试证明案例确有差异；它不构成 PIT 实现或生产判断。

## 范围说明

本目录不导入生产代码，测试也不校验任何真实交易规则（涨跌幅、整手、费用、结算等）。真实数据、供应商 Adapter、数据库与官方日历均不在本票范围内。
