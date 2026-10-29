# T12-B PortfolioConstraintPolicy 纯模块冻结契约

来源：2026-10-29直接用户T12授权。基线26924b28b398f33394c91f9861f56431fdab8cff及包含本简报的主执行提交；子任务由平台isolation=worktree准备独立checkout，先报告实际身份。读AGENTS/invariants/ADR006当前能力策略、IP6D4.14/4.16及本简报；不假定继承父历史。

仅写两文件：`src/trading_system/governance/portfolio_policy.py`、`tests/test_portfolio_policy.py`。主执行不写这两文件。完成实现、测试、自修和交付，不只添加测试。禁止其他文件、迁移、CLI、外部调用、真实阈值、目标分配、Commit/Push/PR、子委派、清理。可运行uv现有locked环境；无适用依赖则报告。

该包是Governance公开的纯值与评价模块，不写数据库。Sol负责注册/激活/冻结/撤销、PIT、正式Owner输入及PC&R构建与发布。所有数值参数须调用者显式传入；没有已批准的真实参数，本模块不得提供默认数字/演示工厂/自行选值。测试可使用明确标注的任意合成边界向量，不能宣布用户已采用建议。

固定公开API：

- `FAMILY = "PortfolioConstraintPolicy"`, `METHOD = "portfolio-constraint@1"`。
- `PortfolioConstraintParameters`：Pydantic frozen、extra forbid。字段全部必填：`provenance: Literal['SYNTHETIC_TEST']`、`operator: str`、`declaration: Literal['SYNTHETIC_CONSTRAINTS_ONLY_NOT_INVESTMENT_POLICY']`、`max_instrument_fraction: Decimal`、`max_risk_asset_fraction: Decimal`、`min_cash_fraction: Decimal`。operator拒绝空白/首尾空白；三比例有限[0,1]。Decimal输入允许Decimal/数字字符串；拒绝float/bool/int，拒绝NaN/Infinity。接受max_instrument大于max_risk，闭包取更严限制，不人为认定冲突；零上限有效。
- `ConstraintTarget`：同样frozen/extra forbid，必填 `equity: Decimal`、`target_notional: Decimal | None`、`remaining_cash: Decimal | None`。equity有限且>0；另两项非空时有限且>=0；同样Decimal输入规则。None是真实未知，不转0。
- `ConstraintDecision`：同样frozen/extra forbid；`outcome: Literal['PASS','FAIL','INDETERMINATE']`、`violations: tuple[str,...]`、`method: Literal['portfolio-constraint@1']`。
- `evaluate_constraints(parameters: PortfolioConstraintParameters, target: ConstraintTarget) -> ConstraintDecision`：重新model_validate(model_dump())以拒绝construct/copy绕过的非法模型。任一target金额None -> INDETERMINATE，violations=('UNKNOWN_TARGET',)。否则按固定顺序检查（严格>或<，等号通过）：target_notional/equity > max_instrument_fraction -> INSTRUMENT_LIMIT；target_notional/equity > max_risk_asset_fraction -> RISK_ASSET_LIMIT；remaining_cash/equity < min_cash_fraction -> CASH_FLOOR；target_notional+remaining_cash != equity -> CAPITAL_MISMATCH。存在违规FAIL，否则PASS。用Decimal精确乘法比较金额与equity*比例，避免先除法舍入；不得修改全局decimal上下文。该方法仅检查单候选Genesis下给定目标，绝不用于已有仓位/多候选/未知操作暴露/真实政策。无输入排序、数量生成、Plan、审批、交易或外部IO。

自主设计覆盖：必填/extra/声明/空白/枚举、Decimal拒绝路径、0/1边界、None、全部违规顺序和相等通过、资金恒等式、篡改模型重验、输入不变、同输入确定性。负例须检查具体错误/结果，不只断言模型能创建。限制在当前单Genesis用途，不做扩展框架。

验收：目标pytest、两文件ruff check/format和可行strict mypy；保留首次失败/自修、实际命令退出与限制，报告两文件SHA256和全部diff。主执行独立复跑和检查，再整合。工具/资料/契约缺失、白名单外改动、需要选择金融方法或参数时停止相依部分并报告。自修可在固定接口内自主进行，不逐项询批。平台配置不证明实际底层档位/免费/Usage，未知写UNKNOWN。
