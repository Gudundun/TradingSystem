"""Run bounded Issue #5 checks; retain raw streams locally, never stage outputs.

From repository root: PYTHONDONTWRITEBYTECODE=1 python -B <this file>.
Uses only stdlib. Each invocation creates a fresh evidence directory.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from datetime import datetime
from urllib.parse import unquote
import uuid

ROOT = Path(__file__).resolve().parents[3]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def now():
    return datetime.now().astimezone().isoformat()


def save(path, obj):
    with path.open('x', encoding='utf-8', newline='\n') as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write('\n')


def main():
    assert sys.dont_write_bytecode and os.environ.get('PYTHONDONTWRITEBYTECODE') == '1'
    token = 'rv_' + uuid.uuid4().hex[:12]
    local = ROOT / 'w4_report_entry_test/TEST/output' / token
    local.mkdir(parents=True)
    records = []
    started = now()

    def run(label, args, expected):
        command = [sys.executable, '-B', *args]
        start = now()
        proc = subprocess.run(command, cwd=ROOT, capture_output=True, env=os.environ.copy())
        end = now()
        for stream in ('stdout', 'stderr'):
            (local / (label + '.' + stream)).write_bytes(getattr(proc, stream))
        record = dict(label=label, command=command, cwd=str(ROOT), started_at=start,
                      ended_at=end, timezone='Australia/Perth (UTC+08:00)',
                      exit_code=proc.returncode, expected_exit_code=expected,
                      environment={'PYTHONDONTWRITEBYTECODE': '1', 'python_flag': '-B'},
                      stdout_sha256=sha(local / (label + '.stdout')),
                      stderr_sha256=sha(local / (label + '.stderr')))
        save(local / (label + '.command.json'), record)
        records.append(record)
        assert proc.returncode == expected, (label, proc.returncode, local)
        return proc

    run('entry_tests', ['-m', 'unittest', 'discover', '-s', 'w4_report_entry_test/tests', '-v'], 0)
    module = 'w4_freshness_test.tests.test_freshness_check'
    run('direct_regression', ['-m', 'unittest', '-v', module + '.Issue5CurrentBoundary',
        module + '.Failures.test_run_id_rejections',
        module + '.Failures.test_invalid_run_id_creates_no_directory',
        module + '.PinnedReports.test_source_time_cells_keep_precision_and_invalid_values'], 0)
    script = 'w4_report_entry_test/src/report_entry.py'
    results = {}
    for scenario in ('normal', 'backfilled'):
        rid = token + '_' + scenario
        run(scenario, [script, '--scenario', scenario, '--run-id', rid, '--as-of', '2026-10-19'], 0)
        results[scenario] = verify(rid)
    # Exercise the README command without --run-id, including long Windows paths.
    proc = run('default_uuid', [script, '--scenario', 'normal', '--as-of', '2026-10-19'], 0)
    default_entry = Path(proc.stdout.decode('utf-8').strip())
    if not default_entry.is_absolute():
        default_entry = ROOT / default_entry
    results['default_uuid'] = verify(default_entry.parent.name)
    rid = token + '_gap'
    run('gap', [script, '--run-id', rid, '--as-of', '2026-10-07', '--expected-end', '2026-10-07'], 0)
    results['gap'] = verify(rid)
    assert results['normal']['results']['coverage'] == 'COMPLETE'
    assert results['normal']['results']['freshness'] == 'STALE'
    assert results['normal']['results']['source_time']['verdict'] == 'UNKNOWN'
    assert results['backfilled']['claims']['backfilled'] == ['TEST-RP2']
    assert results['backfilled']['results']['source_time']['verdict'] == 'PARTIAL_UNKNOWN'
    assert results['gap']['results']['coverage'] == 'INCOMPLETE'
    assert results['gap']['results']['freshness'] == 'SATISFIED'
    assert results['gap']['results']['source_time']['verdict'] == 'UNKNOWN'
    rid = token + '_postfail'
    proc = run('post_generation_failure', [script, '--run-id', rid, '--as-of', 'invalid'], 2)
    assert not proc.stdout
    failed_dir = ROOT / 'w4_report_entry_test/TEST/output' / rid
    failed = json.loads((failed_dir / 'entry_receipt.json').read_bytes())
    assert failed['status'] == 'failed' and failed['overall'] == 'FAILED' and failed['check'] is None
    assert (ROOT / failed['report']['path']).is_file()
    assert json.loads((failed_dir / 'check/receipt.json').read_bytes())['status'] == 'failed'
    rid = token + '_normal'
    old_dir = ROOT / 'w4_report_entry_test/TEST/output' / rid
    before = {p.relative_to(old_dir).as_posix(): sha(p) for p in old_dir.rglob('*') if p.is_file()}
    run('duplicate_refused', [script, '--run-id', rid], 2)
    assert before == {p.relative_to(old_dir).as_posix(): sha(p) for p in old_dir.rglob('*') if p.is_file()}
    # A second CLI attempt has a fresh identity; old successful output remains byte-identical.
    rid = token + '_repeat'
    run('unique_repeat', [script, '--run-id', rid], 0)
    results['repeat'] = verify(rid)
    assert before == {p.relative_to(old_dir).as_posix(): sha(p) for p in old_dir.rglob('*') if p.is_file()}
    summary = dict(schema='issue5-release-validation-v1', started_at=started, ended_at=now(),
                   quality='EXECUTOR_VALIDATED; INDEPENDENT_REVIEW_PENDING',
                   python=sys.version, local_output=local.relative_to(ROOT).as_posix(),
                   commands=records, successful_runs=results,
                   failure_run=failed_dir.relative_to(ROOT).as_posix(),
                   note='Raw streams and command records are local only; no source writes or old suites.')
    save(local / 'validation_raw.json', summary)
    print(local.relative_to(ROOT).as_posix())


def verify(rid):
    directory = ROOT / 'w4_report_entry_test/TEST/output' / rid
    receipt = json.loads((directory / 'entry_receipt.json').read_bytes())
    assert receipt['run_id'] == rid and receipt['mode'] == 'TEST' and receipt['status'] == 'completed'
    assert receipt['index_sha256'] == sha(directory / 'index.md')
    report = ROOT / receipt['report']['path']
    check = ROOT / receipt['check']['path']
    assert rid in str(report) and rid in str(check)
    assert sha(report) == receipt['report']['sha256']
    assert sha(report.with_name('receipt.json')) == receipt['report']['receipt_sha256']
    assert sha(check) == receipt['check']['sha256']
    assert sha(check.with_name('receipt.json')) == receipt['check']['receipt_sha256']
    gen = json.loads(report.with_name('receipt.json').read_bytes())
    chk = json.loads(check.with_name('receipt.json').read_bytes())
    assert gen['run_id'] == chk['run_id'] == rid and chk['source_kind'] == 'current'
    assert chk['report'] == {'path': receipt['report']['path'], 'sha256': receipt['report']['sha256']}
    assert gen['mode'] == 'TEST' and len(gen['reads']) == 12
    for item in gen['reads']:
        path = Path(item['path'])
        assert path.is_relative_to(ROOT) and sha(path) == item['sha256']
    links = 0
    for md in (directory / 'index.md', report, check):
        for link in re.findall(r'\]\(<?([^)>]+)>?\)', md.read_text(encoding='utf-8')):
            assert (md.parent / unquote(link)).resolve().is_file(), link
            links += 1
    return dict(run_id=rid, entry=(directory / 'index.md').relative_to(ROOT).as_posix(),
                entry_receipt_sha256=sha(directory / 'entry_receipt.json'), results=receipt['results'],
                claims=receipt['claims'], frozen_reads=12, verified_markdown_links=links)


if __name__ == '__main__':
    main()
