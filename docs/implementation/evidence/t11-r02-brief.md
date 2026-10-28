Act as the review sub-agent for this task.

你是T11新的独立Sol R02只读复核者，未参与实现/S01修复。自己完成Standards/Spec两轴，不再派Agent；禁止写仓库/Commit/Push/PR评论/Merge/清理/归档/watch。可独立临时环境运行必要检查；禁止真实资金账户/外部服务/额外费用/模型切换或循环重试。

核对实际cwd/branch/HEAD/tree及平台root/公共.git；T10 clone root D:\TradingSystem_Development\T10-20261028-163908，隔离worktree属于该clone允许，不在历史E:\ChatGPT\_Projects\TradingSystem、旧C:\Users\tanghulu\.t3\worktrees\TradingSystem或T09保护目录写/业务测试。固定完整base59414b045a5fdfe2d50caa4b7ca95748f974fccc，新HEAD9a277235665e947f9f3c4b207032aa4dff13f0ac。原R01受审HEAD4dfb361e0726eae9900498cbc1d9e536b13bcfba。确认新head、完整提交范围与差异，不符停止。

先完整读AGENTS、invariants、Git Workflow§5/6.1、ADR005/006与prebuild02遥测条款，docs/implementation/T11-delivery.md；原R01简报evidence/t11-r01-brief.md及完整报告t11-r01-report.md。原R01已完整读base→4dfb361的34文件：Standards FAIL（仅S-01/P2）、Spec PASS_WITH_LIMITS（0finding）。复用该轮未变Owner/账本/PG/DEV范围的全文审核与原始证据，不无故重复全套；你重点全文读4dfb361..9a27723的全部11个变化文件及必要相邻代码和测试，检查没有其他未审实质变化，并判断结论对新HEAD适用。输出两轴针对新HEAD的明确结论与S-01关闭/未关闭，不能把R01改成通过。

直接用户规格保持：Portfolio Owner正式创建SHADOW PortfolioRun，CNY100万元GenesisLedger→StateV0，reducer可重建、一致性、幂等、历史追溯/失败恢复；Fixture不能当正式State，不接真实资金账户；不提前T12Plan/审批/交易。DEV/TEST同Owner路径隔离，DEV实际正式CLI创建与DB重启原证据保留，不等于PROD。无Issue，授权开发/测试/Commit/Push/PR/独审/Premerge，不MergeT11/T12，不清理历史。T10已merge59414b0且自身mainCI成功，限定TEST工程验收与T11分开。

S-01原发现：Genesis受理返回run后Runtime.tick抛错，原代码异常TraceContext('portfolio-cli',args.run_id)导致已知run丢失，未保留Runtime.active_claim，固定trace/duration默认0，stdout无run。标准prebuild02要求可得workflow/request/attempt及duration；R01独立无DB替身复现。不是账本金额/恢复错误。

父Sol最小修复：portfolio_cli.py在try前保存perf_counter起点、UUID trace、run、Runtime|None；受理更新run；保留一个Runtime供循环tick及异常active_claim读取；异常日志使用实际context、elapsed、type(exc).__name__安全类型，保持通用失败类别，不输出异常正文；stdout追加同trace/可得身份，成功结构未变。新tests/test_portfolio_cli.py覆盖受理失败、受理后未Claim、已Claim发布失败3阶段，每种运行两次验证唯一trace、stdout/stderr身份、duration、safe error type、payload/secret不泄露、engine.dispose。red3fail→green58pass（3诊断+25契约+30架构），precommit4项pass；均evidence/t11-s01-*。日志中的synthetic-test-password与canary是测试字面值非实际运行密钥。请检验测试是否真正覆盖原finding且修复无回归，检查多tick复用Runtime是否影响安全/恢复，不引入新框架/扩范围。

R01其余限制复用：55项纯/架构独立重跑；原PG101pass+DEV Owner重启链复用，非独立全量PG复验；仅Genesis/DEV/TEST，Outbox无外部投递，真实投资/PROD/恢复验收未知。原4dfb361 PR/push CI SUCCESS，全套681pass，原CI回执新封存；新9a27723自身CI另核不能借旧绿灯。PR https://github.com/Gudundun/TradingSystem/pull/31 可只读状态不等不轮询，review不替代Premerge。

独立测试优先uv run --offline --locked pytest tests/test_portfolio_cli.py tests/test_portfolio.py tests/test_architecture.py -q及全库src/tests/migrations/scripts静态（按正式范围，不跑历史w4目录）。如空cache离线缺wheel，不循环重试，可只读复制同HEAD实现已有环境到临时目录并PYTHONPATH明确审核src（R01有先例）；准确记录失败和环境，不改源码。无需重跑未变PG/DEV/101套件，若有真正关键疑点先定位。

Standards smell baseline：仓库规范优先/工具已查不重复，判断性查模糊命名、重复代码、越Owner取数、同行字段、缺必要领域类型、重复分支、散落变化、无关职责混合、推测性抽象、过长导航、纯中转、不守继承契约；只有具体收益才建议，不为微小重复造框架。沿code-review两轴但按任务单一独立Sol执行。

输出中文完整可封存报告：实际身份版本/读取完整范围与复用范围、实际重跑命令exit和失败、Standards/Spec分轴PASS/PASS_WITH_LIMITS/FAIL、S-01是否关闭/证据、所有新finding严重度/行/触发输入/影响/最小修正、限制/UNKNOWN。确认新HEAD是否可继续Premerge（CI由主线最终核）。不把本轮修复变新自然包：全Sol3个逻辑开发包，无DS，父Sol审核返工同包、无跨模型接管，审核单列。最后一行：PR https://github.com/Gudundun/TradingSystem/pull/31, head 9a277235665e947f9f3c4b207032aa4dff13f0ac, checks and reviews <实际状态>。
