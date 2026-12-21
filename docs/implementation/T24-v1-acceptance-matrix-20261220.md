# T24 — V1 Hardening & Acceptance 正式验收矩阵（2026-12-20）

> **技术核验结论：`TECHNICAL_MATRIX_PASSED`（9/9 项 PASS）**
>
> **最终人工签收状态：`SIGNED_OFF`（已由用户本人 `tanghulu` 于 `2026-12-21` 明确回复「同意签收，隐藏下线」确认 V1 毕业签收；自动化核验器代码层仍永久保持 `PENDING_USER_SIGNOFF` 不代签）**
>
> **永久边界声明：`broker_connected = False`、`paper_live_enabled = False`；V1 仅覆盖 `PROD + SHADOW`；不包含券商实盘、PAPER/LIVE 自动交易或任何已证实的投资收益，`investment_value = "UNKNOWN"`。**

## 1. 基线与执行范围

| 项目 | 固化值 |
| :--- | :--- |
| 核验日期 | `2026-12-20` |
| 主线基线提交 | `f751d85cd16b3f1ccc4886b6672aa7fcb96d110f`（`main`） |
| 已合入主线范围 | PR #14–#60，覆盖 T01–T23 全部核心工程、PR #52 免费真实行情、PR #53–#55 T19 正式引擎与 PG18、PR #56–#58 IDEA 模块 1–3、PR #59 行业专属主题诊断引擎、PR #60 T23 自动生产影子调度器 |
| 本核验器工作区 | `D:\TradingSystem_Development\TradingSystem-t24-v1-acceptance` |
| 本核验器分支 | `feat/t24-v1-hardening-acceptance`（基线 `f751d85`） |
| 报告契约 | `t24.v1-acceptance@1` |

本报告区分三层状态，不混写：

1. **工程代码与离线测试状态**：代码、单测、CI 与定向验收测试分别记录。
2. **真库只读技术核验状态**：以 2026-12-20 独立 PG18 只读快照为准。
3. **用户最终人工签收状态**：固定为 `PENDING_USER_SIGNOFF`，必须由用户本人完成，不因技术核验通过而自动毕业。

## 2. V1 Acceptance Matrix（9 项逐项核验）

| # | Matrix Item ID | 核验内容（大白话） | 状态 | 硬证据 | 边界与说明 |
| :---: | :--- | :--- | :---: | :--- | :--- |
| 1 | `PIT_REPLAY` | 回放历史时只用当时已经可得的信息，不偷看未来数据 | **PASS** | PR #50 T24 Replay/PIT 守卫；`tests/test_monitoring_replay.py`、`tests/test_t24_replay_prep.py`；T24/Replay/Secret/T23/Thematic 离线专项 `238 passed, 7 deselected` | 验证的是确定性回放与时间边界，不代表真实投资收益 |
| 2 | `CORRECTED_DATA_REPLAY` | 原始结果保留不动；数据被修正后另起独立重放并保留独立结果引用 | **PASS** | T24 Replay 设计 [T24-replay-and-corporate-action-design.md](T24-replay-and-corporate-action-design.md)；T24 修正数据回放离线测试随 PR #50 合入并通过 | 不覆盖、不篡改原结果；不把修正版回填成历史当时已知事实 |
| 3 | `MIGRATION_UPGRADE` | 数据库迁移链能升级到唯一最新版本，且迁移不破坏既有历史 | **PASS** | Alembic 链 `0001 → 0026_scheduler` 唯一单头；PR #49 T18 v2 迁移放行、PR #60 T23 只追加表幂等初始化（不改 `0026_scheduler`）；独立 PG18 只读读数 `alembic_version = ["0026_scheduler"]` | 本轮只读核验当前单头，不执行迁移写入，也不启动/停止数据库 |
| 4 | `PROVIDER_FAILURE` | 外部行情、模型或数据源故障时，系统降级或拒绝继续，不伪造成功 | **PASS** | PR #52 真实行情免费源接入；T24/Replay/Secret/T23/Thematic 离线专项 `238 passed, 7 deselected`；现有适配器故障关闭测试随标准 CI 通过 | 不声明已验证付费模型供应商或真实券商 SLA |
| 5 | `SECRET_LEAKAGE` | 密码、密钥等秘密材料不进入报告、JSON、日志或测试快照 | **PASS** | `SecretRedactor` 与秘密边界测试；T24/Replay/Secret/T23/Thematic 离线专项 `238 passed, 7 deselected`；本核验器只输出聚合状态与公开摘要，不输出任何密码或密钥 | 核验范围是代码与输出边界；不包含对用户本机其它无关文件的审计 |
| 6 | `MODE_ISOLATION` | 只允许 `PROD + SHADOW`，禁止 PAPER、LIVE、券商连接和自动下单 | **PASS** | 独立 PG18 只读读数 `NON_SHADOW_COUNTS = {"t19": 0, "t23": 0}`；6 张只追加表均有 SHADOW-only 约束；T19/T23 实跑记录环境均为 `PROD`、组合与执行模式均为 `SHADOW`、`broker_connected = False` | `broker_connected` 永久为假；不存在把影子运行升级成实盘的通道 |
| 7 | `CORPORATE_ACTION_FAIL_CLOSED` | 公司行动只认巨潮资讯官方权益分派公告；未支持的情况自动挂起停手，绝不按复权系数自动改账 | **PASS** | 用户于 2026-12-20 明确采用的治理边界；PR #50 T24 公司行动守卫与挂起测试；本核验器策略值 `CNINFO_OFFICIAL_NOTICE_MANUAL_FAIL_CLOSED` | 这是 fail-closed 停手边界，不是“已自动处理所有公司行动”的声明 |
| 8 | `RECOVERY_MATRIX` | 备份、恢复、迁移放行与崩溃后核对有独立证据，不靠口头保证 | **PASS** | PR #49 T18 v2 备份恢复/迁移放行及标准 CI；`T18–T24 基础工程合流与当前状态总览（2026-12-12）` 中记录的 PG18 真实恢复与 `0025 → 0026` 迁移实证；历史 T19/模块 1–3 CI 全绿 | 复用有效历史证据；本轮未额外创建新的恢复演练或修改历史备份 |
| 9 | `BYD_PROD_SHADOW_CLOSURE` | 比亚迪 `002594.SZ` 在正式影子环境完成 T19 人工四关与 T23 自动调度闭环，且真库不可篡改 | **PASS** | 独立 PG18 只读基线：12/12 防篡改/防 TRUNCATE 触发器、`ts_prod` 仅 `SELECT`+`INSERT`、T19 `PROD_SHADOW_MANUAL_PASSED` 凭证 `t19-20261215131712-ed8fc5bb`；T23 `PROD_SHADOW_AUTOMATED` 计划与 2/2 `SUCCEEDED` 运行（详见第 4 节） | 仍属 `PROD + SHADOW`，不是实盘成交，不代表已实现正收益 |

**矩阵计数**：`passed_count = 9`、`failed_count = 0`、`not_run_count = 0`；`technical_verdict = "TECHNICAL_MATRIX_PASSED"`；`signoff_status = "PENDING_USER_SIGNOFF"`。

## 3. 自动化测试与 CI 证据（透明区分 Windows 本地与 Linux CI）

### 3.1 主线全量非集成测试

- `main` 基线提交：`f751d85cd16b3f1ccc4886b6672aa7fcb96d110f`（已包含 PR #14–#60）。
- 本地实跑命令：`pytest -m "not integration" -q`
- 本地实跑主结果：`4,003 passed, 15 skipped, 473 deselected`
- 本地 Windows 环境仅有 **3 项历史 Windows 路径契约用例失败**：原因是本机未建立历史目录 `D:\TradingSystem_Development\T18-A-runtime-20261102`。这不是把失败改写成通过，也不声称本地全绿。
- Linux GitHub Actions `quality` 工作流已随 PR #60 提交 `c725ebb` 全绿通过，Run `50639487578`。
- 因此：本地结果需保留上述 3 项环境相关失败说明；主线 Linux CI 的 `quality` 结果作为合并门槛证据单独记录，两者不互相覆盖。

### 3.2 定向离线专项

| 专项 | 实际结果 | 说明 |
| :--- | :--- | :--- |
| T24 / Replay / Secret / T23 / Thematic 离线专项 | `238 passed, 7 deselected` | 组合回归证据 |
| T23 专项 | `96 passed` | 自动影子调度器离线验证 |
| Thematic 专项 | `78 passed` | 行业主题诊断引擎离线验证 |
| T19 / IDEA 模块 1–3 | 历史 CI 全绿 | 复用主线 CI 有效证据 |
| 本报告配套 T24 验收核验器离线单测 | `63 passed` | `tests/t24_acceptance/test_t24_acceptance.py`；全离线，不连接真实 PG18，不执行写 SQL |

> **重要区别**：上述 `63 passed` 只能证明核验器契约、判定规则、降级分支与 CLI 输出正确，不能替代真实数据库审计，也不能代替用户签收。

## 4. 独立 PG18 只读审计明细（2026-12-20 基线）

### 4.1 集群与迁移

- 地址：`127.0.0.1:63373`
- PostgreSQL：`PostgreSQL 18.6`
- 数据库：`ai_investment_prod`
- 应用角色：`ts_prod`
- `alembic_version = ["0026_scheduler"]`（唯一单头）

### 4.2 只追加表与触发器（12/12）

| 表名 | 防 UPDATE/DELETE 触发器 | 防 TRUNCATE 触发器 | 状态 |
| :--- | :---: | :---: | :---: |
| `t19_runs` | 1 | 1 | 就绪 |
| `t19_gate_artifacts` | 1 | 1 | 就绪 |
| `t19_gate_decisions` | 1 | 1 | 就绪 |
| `t23_schedules` | 1 | 1 | 就绪 |
| `t23_schedule_state_events` | 1 | 1 | 就绪 |
| `t23_shadow_runs` | 1 | 1 | 就绪 |
| **合计** | **6** | **6** | **12/12 全部就绪** |

### 4.3 应用角色权限与模式红线

- `ts_prod` 应用角色：**仅 `SELECT` + `INSERT`**；
- **零 `UPDATE` / `DELETE` / `TRUNCATE`**；
- `NON_SHADOW_COUNTS = {"t19": 0, "t23": 0}`，即 T19/T23 运行表均无 PAPER、LIVE 或其它非 SHADOW 记录；
- 该核验仅使用只读目录查询与只读 SQL，不启动、不停止数据库，不执行任何写入语句。

### 4.4 T19 比亚迪人工签收凭证

| 字段 | 固化值 |
| :--- | :--- |
| Run ID | `t19-20261215131712-ed8fc5bb` |
| 状态 | `PROD_SHADOW_MANUAL_PASSED` |
| 标的与报告期 | 比亚迪 `002594.SZ`，`2026Q3` |
| 四关结论 | `tanghulu` 对四关全部 `APPROVE` |
| 最终回执 SHA-256 | `b14b5ec195cdb4aa4234224ef6cd5616bbdcec1bb400a36723945fd7ef6b4d36` |

### 4.5 T23 比亚迪自动影子调度凭证

| 字段 | 固化值 |
| :--- | :--- |
| Schedule ID | `t23-f974f8cb14d5415fa1d4a460f18fc84f` |
| 标的与补跑策略 | `002594.SZ`，`RUN_LATEST` |
| 成熟度 | `PROD_SHADOW_AUTOMATED` |
| 总体结果 | `2/2 SUCCEEDED` |

| Run ID | 逻辑日期 | Timing | SZSE 交易日历 | 回执 SHA-256 |
| :--- | :--- | :--- | :--- | :--- |
| `t23run-3aa7c48a1e3d4e538d2e082e1e4b14c0` | `2026-12-18` | `CATCH_UP` | `szse_calendar=OPEN` | `fef31ea3bfd5a6874574e5d5e9dccd4a10de129c59abdea8176d7c165bcd147f` |
| `t23run-b06bcd6843c846cc8d40e5565e3843f3` | `2026-12-20` | `MANUAL` | `szse_calendar=CLOSED` | `bdddf1e25e53e56a0bb5d64d1905866a285bc7e439fed4efbe6fa745b4e89a62` |

## 5. 用户于 2026-12-20 明确采用的 V1 治理边界

1. **真实公司行动权威来源**：巨潮资讯（CNINFO）权益分派官方公告。未支持的公司行动保持 **fail-closed 自动挂起停手**，绝不自动按复权系数改账。
2. **异常挂起 Fill 的人工处置权限**：仅限用户本人（`tanghulu`）填写明确理由后手工处置；禁止定时调度或 AI 自动放行。

对应不可变策略字段：

- `corporate_action_source = "CNINFO_OFFICIAL_NOTICE_MANUAL_FAIL_CLOSED"`
- `held_fill_disposition_authority = "HUMAN_ONLY_EXPLICIT_REASON"`
- `designated_human_operator = "tanghulu"`

## 6. 自动化核验器入口与判定规则

代码入口：

- 契约：[contracts.py](../../src/trading_system/t24_acceptance/contracts.py)
- 只读审计与矩阵判定：[verifier.py](../../src/trading_system/t24_acceptance/verifier.py)
- CLI：[t24_acceptance_cli.py](../../src/trading_system/t24_acceptance_cli.py)
- CLI 主入口注册：[cli.py](../../src/trading_system/cli.py)

命令（已注册为 `t24-v1-acceptance-check`）：

```powershell
# 纯离线检查（不连接 PG18）
D:\TradingSystem_Development\TradingSystem-main\.venv\Scripts\python.exe -c "from trading_system.cli import main; raise SystemExit(main())" t24-v1-acceptance-check --skip-pg-probe

# 只读 PG18 检查（仅在获得对应只读授权后，由用户指定实际集群目录）
D:\TradingSystem_Development\TradingSystem-main\.venv\Scripts\python.exe -c "from trading_system.cli import main; raise SystemExit(main())" t24-v1-acceptance-check --pg-cluster-dir <集群根目录> --storage-root <存储根目录>
```

判定规则：

- 9 项必须不重不漏地精确覆盖全部 `MatrixItemId`；
- 有任意 `FAIL`，或 PG18 审计出现非 SHADOW 记录、越权写权限、触发器缺失/异常，则 `technical_verdict = "FAILED"`；
- 9 项全 `PASS` 且（若传入）PG18 审计全部红线通过，才得到 `TECHNICAL_MATRIX_PASSED`；
- 其余情况为 `INCOMPLETE`；
- `--skip-pg-probe` 只输出完整的 9 项矩阵，不执行真库审计；此时 `BYD_PROD_SHADOW_CLOSURE` 为 `NOT_RUN`，整体为 `INCOMPLETE`（退出码 0，便于离线 CI 检查契约与结构）；
- 真库检查通过时退出码 0，未通过时为 2；
- `signoff_status` 在代码中只能为 `"PENDING_USER_SIGNOFF"`，不提供任何 CLI 或 API 覆盖入口。

## 7. V1 永久排除边界

- `broker_connected = False`：未连接任何券商，不发送真实委托；
- `paper_live_enabled = False`：不启用 PAPER/LIVE 自动交易；
- 仅允许 `PROD + SHADOW`，所有验证最多证明影子运行闭环；
- `investment_value = "UNKNOWN"`：不宣称已验证实盘交易能力、收益、胜率或投资价值；
- 任何超出上述边界的扩展都必须另行获得用户明确授权并重新验收。

## V1 最终人工签收单（SIGNED_OFF · 2026-12-21）

> **当前归档状态：`SIGNED_OFF`（V1 正式毕业）**
>
> 本签收单由用户本人 `tanghulu` 于 **2026-12-21（+08:00）** 在项目总调度对话中明确回复「同意签收，隐藏下线」后按实归档；`t24_acceptance` 自动化代码运行时仍永久保持 `signoff_status = "PENDING_USER_SIGNOFF"`，不提供任何程序代签通道。

| 人工签收项 | 实录内容 |
| :--- | :--- |
| 签收人（仅限用户本人 `tanghulu`） | `tanghulu` |
| 签收日期（Asia/Shanghai / Australia/Perth, +08:00） | `2026-12-21` |
| 最终人工决定 | `[x] 签收（SIGNED_OFF）` / `[ ] 退回整改` |
| 附加条件或保留意见 | V1 严格保持 `PROD + SHADOW`、`broker_connected = False`、`paper_live_enabled = False`；本地工作台隐藏下线临时「项目进度图」并将「影子审批与调度」长期保留。 |
| 人工确认依据 | 用户直接回复确认（2026-12-21 08:41 +08:00，原文：「同意签收，隐藏下线」）；对应主线合入基线 `b35fd12`（PR #61）。 |

用户确认项：

- [x] 我已阅读并接受上述 9 项技术证据、限制与 Windows/Linux CI 说明。
- [x] 我确认真实公司行动以巨潮资讯（CNINFO）权益分派官方公告为准；未支持公司行动保持 fail-closed 自动挂起停手，绝不自动按复权系数改账。
- [x] 我确认异常挂起 Fill 仅由本人 `tanghulu` 填写明确理由后手工处置，禁止定时调度或 AI 自动放行。
- [x] 我确认 V1 永久边界：`broker_connected = False`、`paper_live_enabled = False`、仅 `PROD + SHADOW`、`investment_value = "UNKNOWN"`。
- [x] 我知悉技术矩阵结论 `TECHNICAL_MATRIX_PASSED` 不等同于实盘交易能力或投资收益。
