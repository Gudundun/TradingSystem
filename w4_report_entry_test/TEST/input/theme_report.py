"""Read two frozen fictional replay collections; publish a new TEST reading report."""
import argparse
from datetime import datetime, timezone
from decimal import Decimal, localcontext
from fractions import Fraction
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import quote
import uuid


HOME = Path(__file__).resolve().parents[1]
SOURCE = HOME.parent / 'w3_theme_replay_test'
PREFIX = 'coordinator_final_19a95c9ec6814cf8a2cf0790a6b6f6fd_'
PINS = {
    'normal': (
        'de749f865579f9922d1bcad62883a1b855683e32afb8a8842cd2aadbd41bb222',
        '9965101c5cd5f2fd54b62916d4fff9b0b50793479a6c4e685bceaee9a768c7a8',
        'TEST/input/v1'),
    'backfilled': (
        'dd2205e6ceafdfb7b10a4510009a442607e0fa1813287b0840325bceb4ec85eb',
        '5627ba016790668cdaea87ac36dd1fe168385326f4a03eef844d4d5da1bd731d',
        'TEST/fixtures/delivery_f6b865d4470c464482b98b2359f41c5c_backfilled'),
}


class ReportError(ValueError):
    pass


def digest(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'), allow_nan=False).encode('utf-8')


def check_plain_path(path):
    """Local static single-writer boundary; reject links/reparse components."""
    for part in (path, *path.parents):
        if part.exists() or part.is_symlink():
            if part.is_symlink() or getattr(part.stat(), 'st_file_attributes', 0) & 1024:
                raise ReportError('链接或 reparse 路径不在本切片范围内')


def read_checked(root, relative, expected, reads):
    path = root / relative
    check_plain_path(path)
    data = path.read_bytes()
    actual = digest(data)
    reads.append({'path': str(path), 'sha256': actual})
    if actual != expected:
        raise ReportError('输入字节已改变：' + relative)
    return data


def load_collection(root, scenario, reads):
    """Only fixed local names are read; JSON path strings are never followed."""
    if scenario not in PINS:
        raise ReportError('仅支持 normal / backfilled TEST')
    index_pin, audit_pin, input_rel = PINS[scenario]
    output_rel = 'TEST/output/' + PREFIX + scenario
    index = json.loads(read_checked(root, output_rel + '/index.json', index_pin, reads))
    audit = json.loads(read_checked(root, 'evidence/' + PREFIX + scenario + '.json',
                                    audit_pin, reads))
    if audit['status'] != 'completed' or index['mode'] != 'TEST':
        raise ReportError('来源没有完成的 TEST 集合')
    names = ['card_C%d.md' % n for n in range(1, 7)] + ['summary.md']
    if [entry['name'] for entry in index['files']] != names:
        raise ReportError('集合成员不完整')
    for entry in index['files']:
        read_checked(root, output_rel + '/' + entry['name'], entry['sha256'], reads)
    inputs = {}
    for entry in index['input_hashes']:
        role = entry['role']
        if role not in ('owner', 'manifest', 'rows') or role in inputs:
            raise ReportError('输入角色不符')
        name = 'rows.jsonl' if role == 'rows' else role + '.json'
        inputs[role] = read_checked(root, input_rel + '/' + name, entry['sha256'], reads)
    if set(inputs) != {'owner', 'manifest', 'rows'}:
        raise ReportError('输入闭包缺件')
    lines = inputs['rows'].splitlines(keepends=True)
    if len(lines) != len(index['input_members']):
        raise ReportError('原始行数量不符')
    raw_rows = {}
    for ref in index['input_members']:
        line = lines[ref['line'] - 1]
        row = json.loads(line)
        if digest(line) != ref['sha256'] or row['row_id'] != ref['row_id']:
            raise ReportError('原始行引用不符')
        raw_rows[ref['row_id']] = row
    cards = audit['cards']
    if len(cards) != 6:
        raise ReportError('回放卡数量不符')
    for card, entry, cutoff in zip(cards, index['files'], index['cutoffs']):
        projection = card['projection']
        if digest(canonical(projection)) != entry['business_fingerprint']:
            raise ReportError('业务指纹不符')
        if projection['cutoff'] != cutoff:
            raise ReportError('cutoff 不符')
        for selected in projection['actual_selected']:
            ref = selected['reference']
            if raw_rows.get(ref['row_id']) != selected['row']:
                raise ReportError('卡与原始行不符')
        calculation = projection['calculation']
        for metric in ('price', 'volume'):
            value = calculation[metric]
            if value is None:
                continue
            previous, current = Fraction(value['previous']), Fraction(value['current'])
            if Fraction(value['delta']['exact']) != current - previous:
                raise ReportError('变化量回算不符')
            if value['rate'] is not None:
                if previous == 0 or Fraction(value['rate']['exact']) != (current - previous) / previous:
                    raise ReportError('变化率回算不符')
    return {'cards': [c['projection'] for c in cards], 'metadata': index['metadata'],
            'output_rel': output_rel, 'input_rel': input_rel, 'scenario': scenario,
            'index_sha256': index_pin}


def four(value):
    with localcontext() as context:
        context.prec = 50
        return format((Decimal(value.numerator) / Decimal(value.denominator))
                      .quantize(Decimal('0.0001')), 'f')


def metric_text(value):
    if value is None:
        return '省略（无合格相邻对）'
    delta = four(Fraction(value['delta']['exact']))
    if value['rate'] is None:
        return delta + '／变化率省略（' + value['reason'] + '）'
    return delta + '／' + four(Fraction(value['rate']['exact']) * 100) + '%'


def render_report(model, links, generated_at):
    """Pure presentation: no I/O, clock, model interpretation or source recomputation."""
    cards = model['cards']
    start = cards[0]['cutoff']['at']['value']
    end = cards[-1]['cutoff']['at']['value']
    body = [
        '# 一页 TEST 主题周报｜虚构青色六边形主题', '',
        '**完全虚构 TEST；不是现实市场研究或投资建议。**', '',
        '演示观察窗：%s 至 %s（六个虚构日槽，非完整交易周）；末期 cutoff：%s（date）。'
        % (start, end, end),
        '本次整理：%s；原回放生成：%s。整理时间不改变观察期，也不证明数据新鲜或历史可得。'
        % (generated_at, model['metadata']['generated_at']['value']), '',
        '## 1. 发生了什么', '',
        '下表只转述原卡的相邻变化，单位为 TEST_POINT／TEST_UNIT；不是周累计收益或市场强弱评分。', '',
        '| 截止日／原卡 | 价格变化／变化率 | 成交量变化／变化率 | 选入／预期槽 |',
        '|---|---|---|---|',
    ]
    for card in cards:
        cutoff = card['cutoff']
        calc = card['calculation']
        label = cutoff['at']['value']
        body.append('| [%s](%s) | %s | %s | %d／%d |' % (
            label, links[cutoff['cutoff_id']], metric_text(calc['price']),
            metric_text(calc['volume']), len(card['actual_selected']), len(card['expected_slots'])))
    refs = []
    backfilled, unknown = set(), set()
    for card in cards:
        calc = card['calculation']
        members = ', '.join('%s（行%d）' % (r['row_id'], r['line']) for r in calc['members'])
        refs.append('%s：%s' % (card['cutoff']['cutoff_id'], members or '无合格算术对'))
        for key, target in [('backfilled_rows', backfilled), ('UNKNOWN_rows', unknown)]:
            target.update(r['row_id'] for r in card['historical_gaps'][key])
    body.extend([
        '', '## 2. 依据在哪里', '',
        '[原始行](%s) · [输入清单](%s) · [集合索引](%s)' %
        (links['rows'], links['manifest'], links['index']),
        '算术行引用：' + '；'.join(refs) + '。',
        '变化量＝当前值−前驱值；变化率＝变化量／前驱值。原卡保留分母、精确分数和行哈希。',
        '', '## 3. 还不知道什么', '',
        '- L UNKNOWN（缺产业证据），主题状态未评估；一个虚构同源不能当作多份独立产业支持。',
        '- 已知 BACKFILLED 行：%s。达到可得 cutoff 后仍保留后补身份，不改写早期卡。' %
        (', '.join(sorted(backfilled)) or '无已知行'),
        '- 历史可得性 UNKNOWN 行：%s；无来源时间的不补成当时已知，不是 Strict PIT。' %
        (', '.join(sorted(unknown)) or '无'),
        '- 缺期、缺值、冲突或零分母按原卡省略；这份报告没有补抓或填数。',
        '', '## 4. 下一步核对什么', '',
        '- 核对来源发布时间、实际取得与 cutoff 的关系；真实使用前另核材料用途。',
    ])
    if backfilled:
        body.append('- 检查后补行早期未选入、晚期选入时仍带 BACKFILLED，不用晚期结果改早期判断。')
    if any(c['calculation']['price'] is None or c['calculation']['volume'] is None for c in cards[1:]):
        body.append('- 核对表中省略期的原卡原因，补齐对应相邻槽证据前保持省略。')
    body.extend([
        '- 如需讨论产业逻辑，先取得独立产业证据；本样本不能回答真实订单、盈利或买卖问题。',
        '', '本次为手动 TEST 整理；没有定时更新、新鲜度判定或真实研究价值验收。', '',
    ])
    return '\n'.join(body)


def make_links(root, model, directory):
    def link(relative):
        return quote(Path(os.path.relpath(root / relative, directory)).as_posix(), safe='/')
    links = {'C%d' % n: link(model['output_rel'] + '/card_C%d.md' % n) for n in range(1, 7)}
    links.update(rows=link(model['input_rel'] + '/rows.jsonl'),
                 manifest=link(model['input_rel'] + '/manifest.json'),
                 index=link(model['output_rel'] + '/index.json'))
    return links


def run(root, home, scenario, run_id):
    """Each invocation owns a fresh attempt directory, including failed attempts."""
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', run_id):
        raise ReportError('run-id 只允许 1–80 位字母、数字、下划线或连字符')
    if scenario not in PINS:
        raise ReportError('仅支持固定 TEST 场景')
    directory = home / 'TEST' / 'output' / run_id
    check_plain_path(directory)
    directory.mkdir(parents=True, exist_ok=False)
    receipt = {'schema': 'test-theme-report-v1', 'mode': 'TEST', 'run_id': run_id,
               'scenario': scenario, 'started_at': datetime.now(timezone.utc).isoformat(),
               'status': 'failed', 'report': None, 'reads': [], 'error': None}
    try:
        model = load_collection(root, scenario, receipt['reads'])
        generated_at = datetime.now(timezone.utc).isoformat(timespec='seconds')
        report = render_report(model, make_links(root, model, directory), generated_at).encode('utf-8')
        with (directory / 'report.md').open('xb') as stream:
            stream.write(report)
        receipt.update(status='completed', report='report.md', report_sha256=digest(report),
                       generated_at=generated_at, source_index_sha256=model['index_sha256'])
    except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
        receipt.update(status='failed', report=None, error='%s: %s' % (type(error).__name__, error))
    receipt['ended_at'] = datetime.now(timezone.utc).isoformat()
    # Completion is established by this receipt plus matching report bytes, not by a lone file.
    with (directory / 'receipt.json').open('x', encoding='utf-8', newline='\n') as stream:
        json.dump(receipt, stream, ensure_ascii=False, sort_keys=True, indent=2)
        stream.write('\n')
    if receipt['status'] != 'completed':
        raise ReportError('本次失败，无成功报告；回执 %s；%s' % (directory / 'receipt.json', receipt['error']))
    return directory / 'report.md'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scenario', choices=tuple(PINS), default='normal')
    parser.add_argument('--run-id', default=None)
    args = parser.parse_args()
    try:
        report = run(SOURCE, HOME, args.scenario, args.run_id or uuid.uuid4().hex)
    except (OSError, ValueError) as error:
        print('FAILED: ' + str(error), file=sys.stderr)
        return 2
    print(str(report))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
