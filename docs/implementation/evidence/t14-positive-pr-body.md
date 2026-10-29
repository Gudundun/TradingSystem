T14正向范围：此前PR35只交付计算与拒绝恢复；本PR从已合并main a72ca72de3e726abc2bfb4a96e5b924efd922e13接续，新增显式TEST目标开盘授权、独立开盘PriceObservation与原子Shadow Fill/费用事实/权限消费。无关联Issue，范围来自用户直接采用和开发/测试/CommitPushPR/独审Premerge授权；禁止自动Merge。

用户已采用新版本目标开盘：已知exact日历确定签发日后下一可用交易日，合成09:30 Asia/Shanghai开盘、09:35排他截止。旧authorization@1五分钟与原记录保持；新@2通过显式TEST ApprovalPolicy启用。Candidate/Plan/Action以正式生成时声明的合法期限覆盖目标窗口，不续期历史对象，不在签发时绑定未来价格。

D&E新增独立de.opening-observation@1，不使用事后完整日线open冒充09:30可得。原件/用途/available_at证据及实际system_available_at均可核。Execution在同一事务重验当前权限/撤销/PlanAction/State/Policy/来源/年龄/偏离，末端再次取时，>=09:35不能迟到回填；Fill/消费/outbox原子写，授权和不含HUMAN/AUTO路径的Action身份唯一。Portfolio不写入，历史恢复不能授予新成交。

验证：B纯契约独立复跑81passed；最终受影响PG组合16passed（含新正向、旧5分钟零Fill、空库/重入迁移）、Plan新版本/Policy撤销/来源损坏3passed、HUMAN/AUTO并发1passed、值/边界/架构128passed、既有Approval边界/时间表示34passed，集合有重叠；precommit四项过。0018新增6表，bootstrap/health/table-count同步97。原失败、修复归属及复用证据见docs/implementation/T14-delivery.md；新SHA CI和新base→候选独审另绑，不借用PR35阶段PASS。

模型分工：DeepSeek High只写冻结开盘值契约+测试，1轮格式自修；Sol主导PIT/Authority/事务消费与集成。Sol漏json导入、UTC字面格式断言及静态修正原失败保留，不记零返工。实际底层/Token/费用/可靠总耗时UNKNOWN。

仅SYNTHETIC/TEST SHADOW工程。测试用真实Owner签发后推进合成观测时钟，不回填签发、不开真实账户、不真等跨日；真实来源许可、真实开盘规则、身份/AUTO、Strict PIT、上游全链跨DB时区恢复和投资价值仍UNKNOWN。不实现T15重评或T16入账，不清理归档。

R01独立两轴：新base a72ca72de3e726abc2bfb4a96e5b924efd922e13→37f67a31cfe56e821a29af46f4a0eb6d85380091完整2提交/48文件，Standards PASS / Spec PASS_WITH_LIMITS，各0发现；原简报/报告存evidence/t14-positive-r01-*。两位Sol仅只读未重跑测试，State仅Genesis v0。后续只保存审核文档，主执行单独核对SHA变化与文档适用性；最终HEAD CI独立绑定后再作Premerge，不自动Merge。

CI修正：b1cd760双CI失败，PR CI1076passed/39setup errors，后续health/precommit跳过。0018新增两张D&E表未从旧schema保留测试中单独区分，导致旧结构指纹比较失败；Sol补适配，只精确排除这两张新增表，所有旧表/列/行比较保留，另核新表存在及97表总数。原失败保留；受影响3模块+迁移40passed/73.44s，precommit四项通过。运行代码/迁移/权限价格期限均未改，新测试增量独审及新SHA CI待核。

修正后R03独审已完成，绑定原base→d36939f0327da32b47b16179e13a5c51c857011b：Standards PASS / Spec PASS_WITH_LIMITS，各0发现，R01未变代码覆盖+本次9文件增量共同覆盖。R02曾因用量限制失败，回执保留；同Provider/同模型一次重试后完成，未换路由/付费。原简报报告及限制存evidence/t14-positive-r03-*。后续仅文档保存与主执行适用性核对，最终HEAD CI须独立成功，不自动Merge。
