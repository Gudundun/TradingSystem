# W4｜纯 TEST 新鲜度检查组件｜Issue #5 发布副本

本目录提供 Issue #5 手动统一入口使用的新鲜度检查组件：分开报告覆盖、期间新鲜度、来源时间，并核对本次报告、回执和固定 W3 来源。业务源码和测试保留源文件原字节。契约见 [范围](范围.md)，可运行入口见 [统一入口说明](../w4_report_entry_test/README.md)。

本包只纳入新入口实际需要的 24 个 W3 冻结依赖。旧新鲜度命令使用的 normal/backfilled_20261019.json、sources_normal/backfilled.json 和旧一页报告/回执共 8 项未纳入；不提供缺件的旧独立命令作为当前使用入口，也不声称旧 39 项测试可在此包全部通过。

在仓库根目录运行：

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
py -3 -B w4_report_entry_test/src/report_entry.py --scenario normal --as-of 2026-10-19
# 精确运行 3 项新增边界及 3 项不产生旧目录的原直接回归。
py -3 -B -m unittest -v w4_freshness_test.tests.test_freshness_check.Issue5CurrentBoundary w4_freshness_test.tests.test_freshness_check.Failures.test_run_id_rejections w4_freshness_test.tests.test_freshness_check.Failures.test_invalid_run_id_creates_no_directory w4_freshness_test.tests.test_freshness_check.PinnedReports.test_source_time_cells_keep_precision_and_invalid_values
```

只用已安装 Python 标准库，不安装依赖。默认 UUID（随机唯一标识）保留各次运行；运行物只写统一入口的新 TEST/output 目录。本次 6 项精确回归通过。整合验证入口及 [验证摘要](../w4_report_entry_test/evidence/release/validation.json)记录新测试、实际命令和限制。

旧独立入口的根、固定 pin（规定文件哈希）及派生夹具契约没有放宽。本次 current-run（本次运行）只接受同次路径和身份，复用原算法。成功仍可显示 STALE、INCOMPLETE、UNKNOWN、BACKFILLED；整理时间不提高新鲜度，缺期不等于定时漏跑。旧固定回执中的绝对路径兼容性未扩展，不能将 receipt_path_outside 拒绝称通过。

源 README、范围和历史交付的实际指纹保存在 [逐文件清单](../w4_report_entry_test/evidence/release/manifest.json)及 [历史摘要](../w4_report_entry_test/evidence/release/history.json)。本副本只说明当前可复现范围，不携带旧 evidence 或把历史结果当作本次新运行。
