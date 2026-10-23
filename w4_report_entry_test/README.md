# W4｜一条手动命令生成并检查 TEST 周报

本仓库发布候选针对 Issue #5：一条手动命令生成虚构 TEST 周报，检查本次报告和冻结来源，再输出同次 Markdown 总入口。六个日槽为 2026-10-01 至 10-06，非完整交易周。质量状态：执行方隔离验证完成，主调度独立审查待进行；尚未暂存或发布。

在本仓库根目录运行，只需已安装的 Python 3.10+ 标准库，不安装依赖。父子进程均禁用字节码缓存：

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
py -3 -B w4_report_entry_test/src/report_entry.py --scenario normal --as-of 2026-10-19
```

命令不需要指定本机项目目录，也不需要 --run-id。默认使用 UUID（随机唯一标识）保留独立产物；输出本次 TEST/output/<唯一名称>/index.md 的路径。在本次较长工作区路径已实际运行上述默认命令成功。手工指定 --run-id 时，同名拒绝覆盖。

```powershell
# 后补场景，保留 BACKFILLED（后补身份）与部分来源时间未知。
py -3 -B w4_report_entry_test/src/report_entry.py --scenario backfilled --as-of 2026-10-19
# 预期到 10-07；缺期与期间新鲜度独立显示。
py -3 -B w4_report_entry_test/src/report_entry.py --as-of 2026-10-07 --expected-end 2026-10-07
# 负例：先生成，再因检查日期非法而整体失败，退出 2。
py -3 -B w4_report_entry_test/src/report_entry.py --as-of invalid
```

退出 0 只表示本次链路完成。默认结果为覆盖 COMPLETE、期间 STALE（陈旧，lag=13 天）、来源时间 UNKNOWN（未知），整体 COMPLETED_WITH_LIMITATIONS（完成但有限制）。退出 2 时标准输出为空，保留失败现场和已生成部分，无旧成功回退。成功需 entry_receipt.json.status=completed、总入口哈希匹配，以及同次报告、检查回执与内容哈希一致，不能只看文件存在。

默认 TEST 规则：as_of=2026-10-19，预期日槽 10-01 至 --expected-end=2026-10-06，--max-lag-days=1，--coverage-min-selected=1。只按日比较；截止日仅接受 2026 年 10 月的演示日期，不代表现实新鲜度政策。整理时间不提高新鲜度，缺期不等于定时漏跑。

## 仓库输入与最小验证

候选包含 9 个核心文件及 24 个逐项固定哈希的 W3 依赖，没有复制整个 W3 目录。生成器优先读取旧源码；本包未携带旧源码时，使用 TEST/input/theme_report.py 的固定原字节副本，仍校验 SHA-256（文件内容指纹）。现有 fallback（缺少旧源码时的备用读取）行为和业务源码均未改动。冻结 index/audit 中的原项目绝对身份字节保持原样，不按其中路径任意读取文件。

原新鲜度独立入口所需的 8 个旧报告/回执/输入未纳入，因为本次新入口和所选回归实际不需要它们。本包不声称旧入口完整套件可在新目录运行；不改写旧回执、不放宽 receipt_path_outside（回执路径越界）拒绝、不启动 Issue #4 搬迁。

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
# 原入口 15 项测试；保留失败和跳过现场。
py -3 -B -m unittest discover -s w4_report_entry_test/tests -v
# 包含以上测试、6 项精确回归和各个真实命令场景；无需再运行整套旧 39 项。
py -3 -B w4_report_entry_test/evidence/release/validate_release.py
```

验证脚本每次生成新的本地目录并保留 stdout/stderr（标准输出/错误输出）原始字节。运行物和完整本机命令只在 TEST/output 中，不在候选暂存清单内。可提交的派生摘要见 [验证摘要](evidence/release/validation.json)，逐文件版本见 [清单](evidence/release/manifest.json)，历史验收来源见 [历史证据摘要](evidence/release/history.json)。

本次原入口 15 项中 14 项通过，符号链接创建因 Windows 权限不足跳过 1 项；真实 NTFS junction（目录联接）拒绝另有实际通过记录，不将二者等同。6 项直接回归均通过。

## 适用范围

仅两组固定虚构输入、六日窗、可信静止本地单写；不保证并发、跨文件事务或崩溃一致性。没有真实来源、网络、数据库、业务模型 API、定时服务、交易、Strict PIT（严格按当时可得信息回放）或 W4 整体验收结论。人工价值、省时、实际模型用量和费用未验证或 UNKNOWN。发布候选与历史交付的区别见 [交付](交付.md)。

## 保留原字节获取与发布检查

本包依赖文件内容哈希，换行也是原字节的一部分。当前环境共享 core.autocrlf=true（Git 自动转换换行）；新鲜度源码为 1380 个 CRLF，旧测试为 600 个 CRLF 加 23 个单独 LF。默认暂存可能规范化这两份文件；Windows 默认克隆也可能把 24 份 LF 冻结材料转成 CRLF，导致 pin（固定内容哈希）失败。不要为通过校验改写原件或重新指定哈希。

未来分支发布后，新获取工作区须在首次 checkout（检出文件）之前禁用换行转换。例如以下命令仅供未来获取，不表示当前已经发布：

```powershell
git clone -c core.autocrlf=false --branch codex/issue-5-test-report-entry-release https://github.com/Gudundun/TradingSystem.git TradingSystem
```

clone 的 -c 参数将设置写入这个新克隆的本地配置，在首次检出前生效；不改共享或全局配置。已有工作区若字节已被转换，仅事后更改配置不能证明原字节恢复，不在此包执行重置、覆盖或清理。新克隆先与已审候选完整 SHA-256 比较，再运行产品命令。还要验证生成器及 24 项依赖的固定 pin，不能仅凭 Git 提交 ID 或命令退出成功推定字节一致。

发布阶段仍须先通过独立审查和主调度具体放行。届时只能使用以下形式，精确路径必须逐项来自已审 manifest 的 exact_future_stage_paths；不得暂存目录或额外运行物：

```powershell
git -c core.autocrlf=false add -- <精确路径1> <精确路径2> ...
```

上行是命令格式说明，尖括号为待替换参数，本阶段没有执行。禁止改共享 Git 配置、原字节、根 .gitattributes 或其他规则来代替逐文件核对。即使禁用 autocrlf，也必须核对过滤器或属性处理后的实际 blob（Git 保存的文件内容）。

暂存后对全部 38 项 index blob（暂存区文件内容）计算 SHA-256，与独立审查确认的冻结回执 candidate_sha256 逐项比较，暂存清单不得多项或少项。全部匹配才可提交。提交后再从新 commit（提交版本）的 blob 逐项读取并比较；全部匹配才可推送和进入 PR。manifest 自身不递归记录自己的哈希，其已审哈希由外部冻结回执承载。

以下只读核对脚本可用于工作区、暂存区或提交后的全部文件；先把主调度确认的冻结回执以 approved_freeze_receipt.json 提供。最后参数 worktree 读取当前文件，index 读取暂存区，完整提交 SHA 读取指定提交：

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
# 在未来相应阶段，选 worktree / index / 完整提交SHA；不运行 git add。
@'
import hashlib, json, subprocess, sys
from pathlib import Path
approved = json.loads(Path(sys.argv[1]).read_bytes())['candidate_sha256']
manifest = json.loads(Path('w4_report_entry_test/evidence/release/manifest.json').read_bytes())
assert set(manifest['exact_future_stage_paths']) == set(approved)
mode = sys.argv[2]
if mode != 'worktree' and mode != 'index':
    assert len(mode) == 40 and all(c in '0123456789abcdef' for c in mode)
if mode == 'index':
    staged = subprocess.check_output(['git', 'diff', '--cached', '--name-only', '-z'])
    assert set(staged.decode('utf-8').rstrip('\0').split('\0')) == set(approved)
for path, expected in approved.items():
    if mode == 'worktree':
        data = Path(path).read_bytes()
    else:
        spec = ':' + path if mode == 'index' else mode + ':' + path
        data = subprocess.run(['git', 'cat-file', 'blob', spec], check=True, capture_output=True).stdout
    assert hashlib.sha256(data).hexdigest() == expected, path
print('All approved file bytes match:', len(approved), mode)
'@ | py -3 -B - approved_freeze_receipt.json worktree
```

blob 通过 subprocess 的二进制 stdout 读取，不通过 PowerShell 文本管道重新编码文件内容。该方案本轮只做说明和静态核对；暂存后/提交后的真实 blob 比较及新 clone 行为尚未执行，留待对应发布阶段记录实际证据。任何哈希不符立即停止相依提交或发布，不放宽 pin。
