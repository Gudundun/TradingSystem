# T17-A 独立审查原简报

用户直接授权本独立限定阶段：契约核对冻结、实现、真实PG跨进程测试、独审、独立PR与Premerge。不Merge，不C/T18/Replay/SELL/AUTO新能力/真实交易/收费/清理/新Ticket/改依赖。原T17 B/D/E为历史限定PASS，整票T17仍PARTIAL。此次只判断A限定阶段，不能因C缺失给A捏造新的实现义务，也不能将A通过提升为整票通过。

固定base `306e7d9e546de67af68db8415948202ea6895c80`；完整候选SHA由派单指定。先实核cwd/root/common dir/branch/HEAD/dirty/平台绑定；核base/HEAD/merge-base及完整 `git diff <base>...<HEAD>`，不能只审最后commit或DeepSeek包。直接任务无关联Issue，不新建tracker，不改文件、运行数据库、push/PR/merge/清理或再委派。

标准来源：AGENTS/README/invariants；ADR005/006（含现行模型策略）/007；GitWorkflow§5/6.1；实施基线/IP6D§4.18/4.19/T17正式DAG；prebuild02 Owner/PIT/不可变事务/权限三时点/历史恢复。阶段合同与真实开工来源在 `docs/implementation/T17-A-human-wait.md`，用户操作入口在 `docs/development/approval-human-wait.md`；原A研究 `T17-ac-options.md` 作为缺口来源，非取代当前直接采用。读取实际Approval/Workflow/Portfolio/@2/@3调用与迁移，不凭简报造合同。

用户采用的关键约束：等待不延Plan/Action/Policy，不套已签授权5min，来源不足不得自造TTL；同精确Run/Plan/Action/审批身份无多个有独立效果活动wait；cancel须正式HUMAN身份/Owner权限，与approve原子互斥，不多审批人；pending cancel与已签auth revoke分开，不抹历史。当前实现从PC&R精确Plan输入取expires_at；沿单用户OS principal/原Policy身份与原审批路径，须判断是否符合原权限合同，不预设合法。

目标闭环：HUMAN未决请求→Approval Owner持久WAITING与稳定wait/request、精确Plan/Action/State/Policy/display→程序退出无长期lease→新进程读回同wait、零Approval/Envelope→有权人工明确approve/reject/cancel→受理和原Authorization commit重验当前资格与截止→只有合法APPROVE进原decide。重启不自动批准/换输入/重新签发/续期。等待请求、处置、失效事实可追溯且原子；复用原Workflow恢复，不建通用调度审批平台，不改旧DTO/哈希/历史授权，不加AUTO。

最小验收：真实PG提交后硬退出仍WAITING无审批；approve/reject/cancel终点；重复submit/disposition、并发approve/cancel最多一auth；等待间expiry/revoke/State/Plan变化无新权；合法已提交审批故障恢复不被cancel抹除；旧V0/SYNTHETIC TEST SHADOW及BDE不退化。WAITING业务事实与Workflow PENDING/DEFER分开，不用mock冒充持久等待。迁移保持旧110表schema+rowhash，新2表/health/bootstrap断言同步；幂等/历史恢复不授新权。

主执行已保留原红：初稿架构接线、误用旧helper创建默认新DEV/TEST cluster、B初稿Linux路径/被Policy掩盖的State测试/弱化mypy命令。旧失败不能追改；原B完整报告及修复见 `t17a-b-test-report.md`。费用/Token/底层thinking UNKNOWN，配置回执与实际能力分别判断。

证据分层：本地真实PG及静态结果在阶段交付和专用runtime日志；B原报告是开发者报告，不是独审。审查者fresh检查代码与证据关联；未亲自运行写not rerun/reused，CI按候选精确SHA实时判定，不能以旧绿色替代。没有要求重复运行全库测试。main base合并CI41183206837已被Sol fresh核为completed/success绑定完整base；这不覆盖新候选。

Standards轴：检查文档硬规则、Owner/权限/PIT/事务/兼容/安全与不必要复杂度。附Fowler启发式基线：Mysterious Name（意图不明→清晰命名）；Duplicated Code（重复逻辑→复用共同形状）；Feature Envy（过度访问另一对象数据→移动职责）；Data Clumps（重复成组参数→适当成组）；Primitive Obsession（领域概念只用原语→合适的小类型）；Repeated Switches（同类型反复分支→集中或多态）；Shotgun Surgery（单一变化散落多处→聚合职责）；Divergent Change（一文件因无关理由变化→按职责拆分）；Speculative Generality（无本次需求的抽象→删减）；Message Chains（长链暴露内部→封装实际操作）；Middle Man（只转发无职责→减少层次）；Refused Bequest（大幅拒用继承→组合）。这些仅为判断提示，不是硬规则；仓库规则优先，不强行重构或报告工具已完全约束的风格问题。

Spec轴：分别检查缺失/部分要求、scope creep、实现错误，引用对应用户范围或正式合同具体条款和代码行号；独立计数，不能把测试通过充当实现正确。

报告约400词或相称中文长度，保留重要发现证据；给完整base/HEAD、实际范围、Standards或Spec独立结论、P1/P2/P3发现与最小修复建议、fresh/reused/not-run、未决异议及TEST限制。不要预设PASS。你不负责Merge，不写入父目录或候选。报告以消息返回，由主执行核实并处理。必要受影响修复后另起新审查，不用原会话续开审查。
