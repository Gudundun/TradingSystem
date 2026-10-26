# T04｜经过核验的财务 Evidence 与 Context freeze

## 开工声明（2026-10-26）

来源：本轮直接用户任务，无关联 Issue，不创建 Issue。唯一主执行窗口为 `mcp:ab8d9937-c9c8-4c65-91ea-132625594403`；实际绑定 `C:/Users/tanghulu/.t3/worktrees/TradingSystem/codex-t04-verified-pit-evidence`，分支 `codex/t04-verified-pit-evidence`。开工 HEAD/base/live main 均为 `1df1eebfe0ab27dfd3c784a0dea0bf23067a7ac3`，初始 dirty 为空；T03 已合并，树预期 `2c2cb433f45fb92b0123254efe6281cf1f14824d`，另用 Git 核验。不读取旧主目录 dirty 资料。

授权：本票 worktree、编码、TEST 数据库迁移与测试、Commit、push、PR、独立审核及范围内修复，直到通过独立审核的 PR 等待 merge 决定。不 merge main、不 force/reset/clean、不删历史分支/worktree、不启动 T05、不做生产/交易/新架构/未经批准付费调用。

输入：本 base 的 AGENTS、README、invariants、implementation README/final spec、IP-6D §4.3–4.6/§4.10/§5.1–5.5/§5.9–5.11、IP-6E T03/T04、ADR005/006/007、两个 Git/执行 Workflow、prebuild01/02 及本票 Context 条款、T03-delivery、真实 D&E/CAS/Workflow 代码。Main/Workflow 原文缺失债务不推定恢复。

允许路径：`src/trading_system/de/**`、承接0003的本票 migration、`tests/test_extraction*`/`test_verification*`/`test_research_context*`及合成 fixtures、`docs/development` 本票说明、本文件、`evidence/t04*`；CLI、health revision、迁移测试预期及依赖锁仅作必要最小适配并说明。源规范/旧证据只读。

最小方案：复用 T02 本地 capability/fenced publication，D&E 独占写入；使用成熟 PDF 文本解析库，仅处理窄财务字段，不用 LLM/OCR。RAW 精确 ref 与原件 hash → immutable candidate（原文、两期值、报告同比、单位/期间/页位、失败与缺失状态）→ deterministic validation → 显式人工决议（candidate/hash/actor/时间/决议绑定）→ Structured Evidence → 精确 Context。单独保存解析用途依据，不扩大 T03 的四项用途。真实人工决议必须由用户执行；合成测试 actor 明显标记，不作真实签认。更正追加版本、旧记录保留；未知时间拒绝严格 PIT。

最小验收：真实 PostgreSQL TEST 空库/0003增量/重复迁移与T02/T03身份保留；合成PDF经正式Workflow/CLI闭环；缺失/未披露/NULL/失败/0/false；损坏/替换原件、单位/期间/来源；未核验/校验失败/过期/绑定冲突拒绝；拒绝追溯、更正历史；精确Context与未来/未知可得时间反例；原子发布/响应丢失恢复；静态检查与固定SHA独立只读 Standards+Spec审核。

UNKNOWN/停止点：本worktree未定位到已提交真实 BYD PDF；真实解析用途、Gate A、Strict PIT实证、真实人工确认、下游consumer、价值均 UNKNOWN。合成工程PASS不能消除这些未知。冻结Owner/Contract/PIT冲突暂停相依部分。费用无法核实仅暂停DeepSeek。无可靠Token/费用/总耗时证据则UNKNOWN。

## 子任务与模型分工表

| 可验收开发工作包 | 实际 model/provider/options/taskId | 状态及解决问题 | Commit/测试/PR | 失败/重写/限制 |
|---|---|---|---|---|
| 窄抽取、校验、人工核验、Structured Evidence、Context与集成 | codex/gpt-6.1-sol; reasoningEffort=medium, serviceTier=default; 主窗口见上 | 执行中 | 待交付 | 真实材料与业务核验UNKNOWN |
| 独立合成PDF fixtures与局部边界测试（计划） | 指定DeepSeek V4 Flash，尚未调用 | 暂停：目录有路由但无既有额度/零新增费用证据 | 无 | 不改V4.1、不推断免费 |
| 独立Standards+Spec审核（不计开发分母） | 计划codex/gpt-6.1-sol medium/default | 待固定HEAD | 无 | 只读、不重跑测试 |

已完成且主执行验收的开发工作包：Sol/DeepSeek数量与占比均UNKNOWN（尚未完成）；审核不入分母，比例不表示Token/耗时/贡献。
