# T13 B：审批可读摘要与展示清单

授权：2026-10-29 用户授权 T13 局部实现、测试、自修；只在平台隔离 worktree 写入。输入 base `1204aa40868dd0230da9b21fc09792a2eae9d957`，以主执行提交的本简报为接口版本 `t13-display@1`。先读 AGENTS.md、invariants.md、Git Workflow、ADR-006 当前能力策略及 IP6D §4.18/4.19、prebuild 02 §10。不要再委派。

白名单仅 `src/trading_system/approval/presentation.py`、`tests/test_approval_presentation.py`。交付可本地提交，不 Push/PR/外部调用，不修改规则或其他模块。不得决定审批权限、AUTO规则或有效期；无数据库、时钟、身份认证或真实展示回执写入。

完整内聚实现包：审批可读摘要及确定性展示清单，含验证、测试与自主修复。公共接口 `build_display(plan: dict[str, Any]) -> dict[str, Any]`，`verify_display(plan: dict[str, Any], display: dict[str, Any]) -> None`；非法输入/不一致抛 ValueError。输入是主执行从正式 Plan Owner 读端口取得的完整 `pcr.plan@1` JSON 对象；本模块验证呈现所需结构，不冒充来源认证。

输出严格四键：`contract_version='approval.display@1'`, `plan_hash`（完整输入 JSON sort_keys=True,separators=(',',':'),allow_nan=False UTF8 SHA256，默认ensure_ascii=True）, `text`（完整可读Unicode字符串）, `display_hash`（text UTF8 SHA256）。text包含醒目 SYNTHETIC/TEST/SHADOW 与真实投资资格UNKNOWN声明、PlanVersion/StateRef/Policy精确引用、全部ActionRef/ActionScope、每个经济目标所有字段、候选/行情引用、上游状态与UNKNOWN、生成时间。可使用中文标题加缩进排序JSON以避免遗漏未知字段；必须完整呈现整个plan（可读JSON也是摘要细节的一部分），不能缩略/吞掉UNKNOWN。文本只支持四种正式 HUMAN 选项，明确审批不会改变经济目标、不表示真实投资适配性。AUTO不是人工处置。

最低输入约束：owner=pcr、contract_version=pcr.plan@1、applicability=SYNTHETIC_TEST_ONLY、execution_authority is False；plan_ref/state_ref为object_id/version非空精确引用；actions非空list，每个action owner=pcr、plan_ref与总Plan一致、action_ref精确且唯一、scope和economic_target为非空dict。target/risk_assessment/construction_evaluation为非空dict。缺上游状态、real_investment_eligibility、investment_value、candidate_ref、market_ref、policy、generated_at拒绝。真实资格必须UNKNOWN，不做任何晋升。拒绝NaN、非JSON/不合法字段结构；不要新增通用schema框架。无任意模板插值执行、无IO、不改输入、重复调用完全一致。verify_display重建并比较整个输出，防附加/篡改字段。

参考真实结构：`src/trading_system/pcr/infrastructure.py::_content`。测试用合成完整plan字典，不需要PG；覆盖多Action、嵌套UNKNOWN、非ASCII与引号换行、全输入字段变更影响hash、篡改text/hash/额外键/错引用/空动作/真实资格/NaN拒绝、输入不变。运行目标pytest/Ruff/strict mypy/architecture，并记录失败和修复。自主决定普通实现方法，不需逐项请示。最终报告实际cwd/branch/HEAD、完整差异、命令结果、原始失败、局限、两文件SHA256；无真实权限或已实际展示声明。
