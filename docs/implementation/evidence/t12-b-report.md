## T12-B 交付报告（PortfolioConstraintPolicy 纯模块）

### 1. 实际身份与平台绑定

| 项目 | 实测值 |
|---|---|
| 实际 cwd | `C:\Users\tanghulu\.t3\worktrees\T12-20261029-094000\t3-be71d309` |
| git root | 同上（独立 worktree，未自行创建 checkout） |
| 分支 | `t3/portfolio-constraint-policy` |
| HEAD | `a13b098f4559928dfa83d52164c454e2fe55bdcf`（与指定输入提交一致） |
| base | `26924b28b398f33394c91f9861f56431fdab8cff` |
| 初始状态 | 工作区干净；结束时仅两个白名单文件为 `??` 未跟踪 |
| T3 绑定 | `attached=true`；worktreePath 同上；environmentId `37ccf30f-321a-441e-b13c-5cb64d355e13`；label `THL-PC`；project root `D:\TradingSystem_Development\T12-20261029-094000` |

未执行 Commit/Push/PR、清理、子委派、迁移、CLI、外部调用或真实服务；未创建任何白名单外文件。

### 2. 读入版本与规则

- [t12-b-brief.md](C:\Users\tanghulu\.t3\worktrees\T12-20261029-094000\t3-be71d309\docs\implementation\evidence\t12-b-brief.md)：SHA256 `dc80d506f1f3af08ff91387a015de15648b02f775da8855e5f00549f5a0a77bf`
- `invariants.md`：`5b9d1ea4…93ca75`
- `docs/decisions/ADR-006_共享项目记忆与接续.md`：`f72d23f2…915920`（含模型能力准入与派单）
- `docs/implementation/sources/ip-6d-final-spec-user-20261021.md` §4.14 PC&R、§4.16 Governance：`2f79ad70…b007b3`
- AGENTS.md、T12-delivery、`docs/reviews/2026-10-19_第三阶段模型能力档案与执行前方案.md` 的“当前有效能力策略”、既有 governance 模块风格。
- 模型标识为平台自述 `auto/deepseek-v4.1-flash[1m]`；底层有效档位、Token、费用、耗时均无可靠遥测，**UNKNOWN**。未使用付费服务。

### 3. 完整改动路径（仅两文件，均为新增）

| 路径 | 行数 | SHA256 |
|---|---|---|
| `src/trading_system/governance/portfolio_policy.py` | 143 | `dc16af782c2527819f96ce5e6979cea19e1cf35a9e03ea99b84d7a8f5eee471c` |
| `tests/test_portfolio_policy.py` | 493 | `2ff65b557128af4524731e30b1c91e15f12e68c27e9f0bdd962ff9683dcae13a` |

两文件均为新文件，没有任何既有文件被修改或删除；因此**完整 diff 即两文件全文**，可用以下命令逐字节核验：

```bash
git diff --no-index -- /dev/null src/trading_system/governance/portfolio_policy.py
git diff --no-index -- /dev/null tests/test_portfolio_policy.py
git status --porcelain=v1   # 仅这两条 ??
```

### 4. 实现内容

- `FAMILY = "PortfolioConstraintPolicy"`，`METHOD = "portfolio-constraint@1"`。
- `PortfolioConstraintParameters`：frozen、extra forbid；6 字段全必填；operator 拒绝空白/首尾空白；三比例强制 Decimal/数字字符串，拒绝 float/bool/int、NaN/Infinity，闭区间 [0,1]；不设跨字段冲突校验（max_instrument > max_risk 合法，取更严约束）。
- `ConstraintTarget`：frozen、extra forbid；三字段必填但金额可为 `None`（真实未知，不转 0）；equity 有限且 >0，其余非空时有限且 ≥0。
- `ConstraintDecision`：frozen、extra forbid；outcome/violations 必填，method 为唯一固定字面量（默认值仅供求值器返回，不含任何数值参数）。
- `evaluate_constraints`：先 `model_validate(model_dump())` 重验两个输入，拒绝 `model_construct`/`model_copy` 绕过；任一金额 `None` 返回 `INDETERMINATE/('UNKNOWN_TARGET',)`；否则固定顺序报告 `INSTRUMENT_LIMIT → RISK_ASSET_LIMIT → CASH_FLOOR → CAPITAL_MISMATCH`，严格比较、等号通过。
- 精确性：用 `localcontext` 提高精度的**乘法**比较金额与 `equity × 比例`，无除法舍入；加法同样局部提高精度；全局 decimal 上下文未被修改（有测试断言 prec/rounding/Emax/Emin/flags 不变）。
- 无默认阈值、无演示工厂、无排序/数量生成/Plan/审批/IO。

测试覆盖 92 项：必填/extra/冻结/枚举/声明、operator 空白、Decimal 拒绝路径（int/float/bool/NaN/Inf）、0/1 边界、None 未知、各违规单发与固定顺序、等号通过、资金恒等式、无除法舍入的判别性向量、篡改模型重验、输入不变与确定性、全局 decimal 上下文不变。

### 5. 首次失败与自修（真实首轮证据）

首轮结果：

- `pytest tests/test_portfolio_policy.py -q` → **3 failed, 89 passed, exit 1**
  1. 空字符串 operator 触发 `Field(min_length=1)` 的 `string_too_short`，与测试断言的 `value_error` 不符；
  2. `instrument_limit_may_exceed_risk_limit` 测试向量沿用默认 `remaining_cash=900000`，导致额外 `CAPITAL_MISMATCH`（测试数据错误）；
  3. 确定性测试的参数组合只产生 3 项而非预期的 4 项违规（测试数据错误）。
- `ruff check` → **10 × E501，exit 1**
- `ruff format --check` → **2 files would be reformatted，exit 1**
- `mypy`（strict）→ **7 errors，exit 1**：`Decimal.as_tuple().exponent` 的 `int | Literal['n','N','F']` 联合类型 3 处；测试中 `extra=` 未知关键字、2 处 frozen 属性直接赋值、1 处多余的字面量比较。

自修（全部在固定接口内）：

1. operator 改为 `mode="before"` 校验并移除 `min_length`，空串/纯空白/首尾空白统一为 `value_error`；
2. 修正两处测试向量的 `remaining_cash`，使资金恒等式成立；
3. `ruff format` 格式化两文件；
4. 新增 `_exponent` 断言辅助函数收窄 mypy 类型；测试改用 `model_validate` 注入 extra、`__setattr__` 验证冻结、删除冗余比较。

实现语义未因测试失败而改变（失败均属校验顺序与测试向量/类型问题）。

### 6. 最终验证命令与退出码

| 命令 | 退出码 | 结果 |
|---|---|---|
| `uv run --locked pytest tests/test_portfolio_policy.py -q` | 0 | 92 passed |
| 同上 `-W error` | 0 | 92 passed |
| 同上重复运行 | 0 | 92 passed（确定性） |
| `uv run --locked ruff check <两文件>` | 0 | All checks passed |
| `uv run --locked ruff format --check <两文件>` | 0 | 2 files already formatted |
| `uv run --locked mypy <两文件>` | 0 | Success: no issues found |
| `pytest tests/test_architecture.py tests/test_governance.py tests/test_policy_evaluator.py -q` | 0 | 74 passed |
| 隔离解释器 smoke（`python -I`） | 0 | INDETERMINATE / PASS / FAIL 与 `ctx prec=28` 符合预期 |

### 7. 限制与未覆盖

- 本包仅实现纯值与评价模块，**未**接入 Policy 注册/激活/冻结、PIT、Genesis State、PC&R 或数据库；这些仍归 Sol。
- 未选择任何真实或演示阈值/目标分配；测试中的比例与金额均为明确标注的任意合成向量，不构成用户采纳。
- 未运行全套 pytest（PostgreSQL 18 集成环境未使用）；仅目标测试与相关治理/架构测试。
- `ConstraintDecision.method` 使用固定字面量默认值（非数值参数）；若主执行要求方法字段也必须显式传入，可在接口内调整为必填，当前按 T07 既有决策模型风格处理。
- 传入非模型对象时会抛出 `AttributeError` 而非返回决策（契约只接受两个 Pydantic 模型）。
- 未 Commit/Push/PR/清理；费用、Token、底层有效模型档位：UNKNOWN。
- 文件仍为未跟踪状态，等待主执行独立复跑、审查与整合。

交接：主执行可直接读取上述两个绝对路径并独立复跑；本会话不再扩大范围。
