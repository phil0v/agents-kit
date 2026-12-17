#!/usr/bin/env python3
"""Offline deterministic evaluation harness for code-flow and local-guards."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
FLOW_SCRIPT = ROOT / 'plugins' / 'code-flow' / 'scripts' / 'flow.py'
POLICY_SCRIPT = ROOT / 'plugins' / 'local-guards' / 'scripts' / 'policy-guard.py'
CLAIM_SWEEP_SCRIPT = (
    ROOT
    / 'plugins'
    / 'code-flow'
    / 'skills'
    / 'spec-new'
    / 'scripts'
    / 'claim-sweep.py'
)
CLAIM_SWEEP_SERVICE_PHP = "<?php\nfinal class Service\n{\n    public function make() { return new Foo(); }\n}\n"
CLAIM_SWEEP_CLEAN_DESIGN = 'Service `new Foo(` is at `src/Service.php:4`.\n'
CLAIM_SWEEP_CLEAN_TASKS = '- [ ] 1.1 Extend `src/Service.php`.\n'
CLAIM_SWEEP_ORDER_TASKS = (
    '- [x] 1.1 Wire `src/New.php` into `src/Service.php`.\n'
    '- [ ] 1.2 Create `src/New.php`.\n'
)
CLAIM_SWEEP_CREATE_THEN_USE_TASKS = (
    '- [ ] 1.1 Create `src/New.php`.\n'
    '- [x] 1.2 Wire `src/New.php` into `src/Service.php`.\n'
)
CLAIM_SWEEP_ANCHORED_SPEC = (
    '# cap\n\n'
    '#### Scenario: anchored\n'
    '- **WHEN** x\n'
    '- **THEN** `src/Service.php` returns Foo\n'
)
CLAIM_SWEEP_BARE_SPEC = (
    '# cap\n\n#### Scenario: bare\n- **WHEN** x\n- **THEN** the system returns Foo\n'
)
CLAIM_SWEEP_CASES = (
    (
        'clean',
        {
            'design.md': CLAIM_SWEEP_CLEAN_DESIGN,
            'tasks.md': CLAIM_SWEEP_CLEAN_TASKS,
            'specs/cap/spec.md': CLAIM_SWEEP_ANCHORED_SPEC,
        },
        ['--check-fixtures'],
        0,
        None,
        None,
    ),
    (
        'stale_anchor',
        {'design.md': CLAIM_SWEEP_CLEAN_DESIGN.replace(':4`', ':40`')},
        [],
        1,
        'anchor',
        'line out of range',
    ),
    (
        'inventory_mismatch',
        {'design.md': CLAIM_SWEEP_CLEAN_DESIGN.replace(':4`', ':3`')},
        [],
        1,
        'inventory',
        'inventory mismatch: new Foo( — 1 anchor(s), 1 occurrence(s); unnamed: src/Service.php:4; anchor not an occurrence: src/Service.php:3',
    ),
    (
        'attribute_without_anchor',
        {'design.md': 'The controller uses `#[Route]`.\n'},
        [],
        1,
        'attribute',
        'attribute claim without confirming anchor',
    ),
    (
        'task_order',
        {'tasks.md': CLAIM_SWEEP_ORDER_TASKS},
        [],
        1,
        'task-order',
        'task 1.1 references src/New.php before task 1.2 introduces it',
    ),
    (
        'task_order_create_then_use',
        {'tasks.md': CLAIM_SWEEP_CREATE_THEN_USE_TASKS},
        [],
        0,
        None,
        None,
    ),
    (
        'fixture_flag',
        {'specs/cap/spec.md': CLAIM_SWEEP_BARE_SPEC},
        ['--check-fixtures'],
        1,
        'fixture',
        'scenario bare has no assertion anchor in THEN',
    ),
    (
        'fixture_default',
        {'specs/cap/spec.md': CLAIM_SWEEP_BARE_SPEC},
        [],
        0,
        None,
        None,
    ),
)


def _init_git_repo(repo_path):
    repo_path.mkdir(parents=True, exist_ok=True)
    for cmd in (
        ('init', '-q'),
        ('config', 'user.name', 'Eval Runner'),
        ('config', 'user.email', 'eval@example.test'),
    ):
        subprocess.run(
            ['git', '-C', str(repo_path), *cmd],
            check=True,
            stdin=subprocess.DEVNULL,
            capture_output=True,
        )
    (repo_path / 'README.md').write_text('base\n', encoding='utf-8')
    subprocess.run(
        ['git', '-C', str(repo_path), 'add', 'README.md'],
        check=True,
        stdin=subprocess.DEVNULL,
        capture_output=True,
    )
    subprocess.run(
        ['git', '-C', str(repo_path), 'commit', '-qm', 'init'],
        check=True,
        stdin=subprocess.DEVNULL,
        capture_output=True,
    )


def _run_flow(args):
    env = os.environ.copy()
    env['AGENTS_METRICS'] = 'off'
    proc = subprocess.run(
        [sys.executable, str(FLOW_SCRIPT), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    data = json.loads(proc.stdout) if proc.stdout.strip() else None
    return proc.returncode, data, proc.stderr


def _run_policy(payload, cwd):
    env = os.environ.copy()
    env['AGENTS_METRICS'] = 'off'
    env['AGENTS_HOME'] = str(Path(cwd) / '.eval-agents-home')
    env.pop('LOCAL_GUARDS_HOOK_FORMAT', None)
    proc = subprocess.run(
        [sys.executable, str(POLICY_SCRIPT), '--antigravity'],
        cwd=cwd,
        input='' if payload is None else json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
    )
    return proc.returncode, json.loads(proc.stdout)


def eval_flow_fast_path_clean(tmp_root):
    repo = tmp_root / 'fast_repo'
    run_dir = tmp_root / 'fast_run'
    _init_git_repo(repo)
    (repo / 'docs').mkdir()
    (repo / 'docs' / 'note.md').write_text('# Note\n', encoding='utf-8')

    c1, init_out, e1 = _run_flow(
        ['init', '--repo', str(repo), '--harness', 'claude', '--run-dir', str(run_dir)]
    )
    c2, prep, e2 = _run_flow(['prepare-round', '--run-dir', str(run_dir)])
    c3, ing, e3 = _run_flow(
        [
            'ingest-round',
            '--run-dir',
            str(run_dir),
            '--results',
            json.dumps(
                [
                    {
                        'group': 'g1',
                        'read': ['docs/note.md'],
                        'findings': [],
                        'acceptance': [],
                    }
                ]
            ),
        ]
    )
    passed = (
        c1 == 0
        and c2 == 0
        and c3 == 0
        and init_out['next_action'] == 'prepare_round'
        and prep['mode'] == 'fast-path'
        and prep['documentation_only'] is True
        and ing['action'] == 'checks_and_ready'
    )
    return {
        'passed': passed,
        'detail': {
            'errors': [e1, e2, e3],
            'action': ing.get('action') if ing else None,
        },
    }


def eval_flow_manifest_partition(tmp_root):
    repo = tmp_root / 'manifest_repo'
    run_dir = tmp_root / 'manifest_run'
    _init_git_repo(repo)
    (repo / 'docs').mkdir()
    body = ''.join(f'line {n}\n' for n in range(25))
    for i in range(25):
        (repo / 'docs' / f'f_{i:02d}.md').write_text(f'# {i}\n{body}', encoding='utf-8')

    c1, _, _ = _run_flow(
        ['init', '--repo', str(repo), '--harness', 'claude', '--run-dir', str(run_dir)]
    )
    c2, prep, _ = _run_flow(['prepare-round', '--run-dir', str(run_dir)])
    passed = (
        c1 == 0
        and c2 == 0
        and prep['mode'] == 'manifest'
        and bool(prep.get('manifest_path'))
        and Path(prep['manifest_path']).is_file()
        and len(prep.get('dispatches', [])) >= 2
    )
    return {
        'passed': passed,
        'detail': {
            'mode': prep.get('mode') if prep else None,
            'groups': len(prep.get('dispatches', [])) if prep else 0,
        },
    }


def eval_flow_manifest_cross_directory(tmp_root):
    repo = tmp_root / 'cross_dir_repo'
    run_dir = tmp_root / 'cross_dir_run'
    _init_git_repo(repo)
    body = ''.join(f'line {n}\n' for n in range(25))
    for i in range(30):
        directory = repo / f'dir_{i:02d}'
        directory.mkdir()
        (directory / 'note.md').write_text(f'# {i}\n{body}', encoding='utf-8')

    c1, _, _ = _run_flow(
        ['init', '--repo', str(repo), '--harness', 'claude', '--run-dir', str(run_dir)]
    )
    c2, prep, _ = _run_flow(['prepare-round', '--run-dir', str(run_dir)])
    passed = (
        c1 == 0
        and c2 == 0
        and prep is not None
        and prep['mode'] == 'manifest'
        and len(prep.get('dispatches', [])) == 2
    )
    return {
        'passed': passed,
        'detail': {
            'mode': prep.get('mode') if prep else None,
            'groups': len(prep.get('dispatches', [])) if prep else 0,
        },
    }


def eval_flow_mutation_gate(tmp_root):
    repo = tmp_root / 'mut_repo'
    run_dir = tmp_root / 'mut_run'
    _init_git_repo(repo)
    (repo / 'docs').mkdir()
    target = repo / 'docs' / 'a.md'
    target.write_text('v1\n', encoding='utf-8')

    _run_flow(
        ['init', '--repo', str(repo), '--harness', 'claude', '--run-dir', str(run_dir)]
    )
    _run_flow(['prepare-round', '--run-dir', str(run_dir)])
    target.write_text('v2\n', encoding='utf-8')
    c3, ing, _ = _run_flow(
        [
            'ingest-round',
            '--run-dir',
            str(run_dir),
            '--results',
            json.dumps(
                [
                    {
                        'group': 'g1',
                        'read': ['docs/a.md'],
                        'findings': [],
                        'acceptance': [],
                    }
                ]
            ),
        ]
    )
    passed = c3 == 0 and ing['action'] == 'mutation_detected'
    return {'passed': passed, 'detail': {'action': ing.get('action') if ing else None}}


def eval_flow_coverage_gate(tmp_root):
    repo = tmp_root / 'cov_repo'
    run_dir = tmp_root / 'cov_run'
    _init_git_repo(repo)
    (repo / 'docs').mkdir()
    (repo / 'docs' / 'a.md').write_text('a\n', encoding='utf-8')
    (repo / 'docs' / 'b.md').write_text('b\n', encoding='utf-8')

    _run_flow(
        ['init', '--repo', str(repo), '--harness', 'claude', '--run-dir', str(run_dir)]
    )
    _run_flow(['prepare-round', '--run-dir', str(run_dir)])
    c3, ing, _ = _run_flow(
        [
            'ingest-round',
            '--run-dir',
            str(run_dir),
            '--results',
            json.dumps(
                [
                    {
                        'group': 'g1',
                        'read': ['docs/a.md'],
                        'findings': [],
                        'acceptance': [],
                    }
                ]
            ),
        ]
    )
    passed = c3 == 0 and ing['action'] == 'retry_coverage'
    return {'passed': passed, 'detail': {'action': ing.get('action') if ing else None}}


def _precision_recall(cases, eval_fn):
    tp = fp = tn = fn = 0
    for expected_deny, item in cases:
        actual_deny = eval_fn(item)
        if expected_deny and actual_deny:
            tp += 1
        elif expected_deny and not actual_deny:
            fn += 1
        elif not expected_deny and actual_deny:
            fp += 1
        else:
            tn += 1
    precision = tp / (tp + fp) if (tp + fp) else 1.0
    recall = tp / (tp + fn) if (tp + fn) else 1.0
    return precision, recall, {'tp': tp, 'fp': fp, 'tn': tn, 'fn': fn}


def _eval_guard_precision_recall(tmp_root, subdir, cases, payload_builder, setup=None):
    work = tmp_root / subdir
    work.mkdir()
    if setup is not None:
        setup(work)

    def check(item):
        _, out = _run_policy(payload_builder(work, item), work)
        return out.get('decision') == 'deny'

    precision, recall, counts = _precision_recall(cases, check)
    passed = precision == 1.0 and recall == 1.0
    return {
        'passed': passed,
        'precision': precision,
        'recall': recall,
        'detail': counts,
    }


def eval_guard_secret_precision_recall(tmp_root):
    cases = [
        (True, ('env.txt', 'AWS=' + 'AKIA' + 'IOSFODNN7EXAMPLE')),
        (True, ('token.py', 'GH = "' + 'ghp_' + ('x' * 36) + '"')),
        (True, ('id_rsa', '-----BEGIN ' + 'OPENSSH ' + 'PRIVATE KEY-----\nabc')),
        (True, ('slack.env', 'SLACK=' + 'xoxb-' + '1234567890-abcdef')),
        (False, ('README.md', '# Documentation\nUse environment variables.\n')),
        (False, ('ids.json', '{"uuid": "550e8400-e29b-41d4-a716-446655440000"}\n')),
        (False, ('commit.txt', 'commit 0123456789abcdef0123456789abcdef01234567\n')),
        (False, ('config.toml', '[app]\nport = 8080\nmode = "production"\n')),
    ]

    def build_payload(work, item):
        path, content = item
        return {
            'cwd': str(work),
            'hookEventName': 'PreToolUse',
            'toolCall': {
                'name': 'write_file',
                'args': {'Path': path, 'Content': content},
            },
        }

    return _eval_guard_precision_recall(tmp_root, 'guard_secrets', cases, build_payload)


def eval_guard_rm_precision_recall(tmp_root):
    cases = [
        (True, 'rm -rf /'),
        (True, 'rm -rf ~'),
        (True, 'rm -rf $HOME/work'),
        (True, 'rm -rf ../escape'),
        (False, 'rm -rf ./dist'),
        (False, 'rm file.txt'),
        (False, 'echo "rm -rf /"'),
    ]

    def build_payload(work, cmd):
        return {
            'cwd': str(work),
            'hookEventName': 'PreToolUse',
            'toolCall': {'name': 'run_command', 'args': {'CommandLine': cmd}},
        }

    return _eval_guard_precision_recall(tmp_root, 'guard_rm', cases, build_payload)


def eval_guard_edit_freshness_precision_recall(tmp_root):
    def seed(work):
        (work / 'single.txt').write_text('alpha\nbeta\n', encoding='utf-8')
        (work / 'repeat.txt').write_text('x = 1\ny = 2\nx = 1\n', encoding='utf-8')

    cases = [
        (
            False,
            (
                'Edit',
                {
                    'file_path': 'single.txt',
                    'old_string': 'beta\n',
                    'new_string': 'gamma\n',
                },
            ),
        ),
        (
            True,
            (
                'Edit',
                {
                    'file_path': 'single.txt',
                    'old_string': 'delta\n',
                    'new_string': 'gamma\n',
                },
            ),
        ),
        (
            True,
            (
                'Edit',
                {
                    'file_path': 'repeat.txt',
                    'old_string': 'x = 1\n',
                    'new_string': 'x = 2\n',
                },
            ),
        ),
        (
            False,
            (
                'Edit',
                {
                    'file_path': 'repeat.txt',
                    'old_string': 'x = 1\n',
                    'new_string': 'x = 2\n',
                    'replace_all': True,
                },
            ),
        ),
        (
            False,
            (
                'Edit',
                {'file_path': 'single.txt', 'old_string': '', 'new_string': 'gamma\n'},
            ),
        ),
        (
            False,
            (
                'Edit',
                {
                    'file_path': 'absent.txt',
                    'old_string': 'beta\n',
                    'new_string': 'gamma\n',
                },
            ),
        ),
        (False, ('Write', {'file_path': 'single.txt', 'content': 'delta\n'})),
    ]

    def build_payload(work, item):
        tool_name, tool_input = item
        return {'cwd': str(work), 'tool_name': tool_name, 'tool_input': tool_input}

    return _eval_guard_precision_recall(
        tmp_root, 'guard_edit_freshness', cases, build_payload, setup=seed
    )


def _run_claim_sweep(repo, change, *extra):
    proc = subprocess.run(
        [
            sys.executable,
            str(CLAIM_SWEEP_SCRIPT),
            '--repo',
            str(repo),
            '--change',
            str(change),
            *extra,
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
    )
    data = json.loads(proc.stdout) if proc.stdout.strip() else None
    return proc.returncode, data, proc.stderr


def _seed_claim_sweep(work):
    _init_git_repo(work)
    (work / 'src').mkdir()
    (work / 'src' / 'Service.php').write_text(CLAIM_SWEEP_SERVICE_PHP, encoding='utf-8')
    change = work / 'openspec' / 'changes' / 'sample'
    change.mkdir(parents=True)
    return change


def _eval_claim_sweep_case(tmp_root, case):
    name, artifacts, extra, expected_exit, family, detail = case
    change = _seed_claim_sweep(tmp_root / f'claim_sweep_{name}')
    for relpath, text in artifacts.items():
        path = change / relpath
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
    code, data, stderr = _run_claim_sweep(change.parents[2], change, *extra)
    claims = (data or {}).get('claims', [])
    hits = [
        claim
        for claim in claims
        if claim['status'] == 'unconfirmed'
        and (family is None or claim['family'] == family)
    ]
    matched = (
        not hits if family is None else len(hits) == 1 and detail in hits[0]['detail']
    )
    return {
        'passed': code == expected_exit and data is not None and matched,
        'detail': {
            'exit': code,
            'unconfirmed': [claim['family'] for claim in hits],
            'stderr': stderr,
        },
    }


def _claim_sweep_scenarios():
    def build(case):
        return lambda tmp_root: _eval_claim_sweep_case(tmp_root, case)

    return tuple((f'claim_sweep_{case[0]}', build(case)) for case in CLAIM_SWEEP_CASES)


SCENARIOS = (
    ('flow_fast_path_clean', eval_flow_fast_path_clean),
    ('flow_manifest_partition', eval_flow_manifest_partition),
    ('flow_manifest_cross_directory', eval_flow_manifest_cross_directory),
    ('flow_mutation_gate', eval_flow_mutation_gate),
    ('flow_coverage_gate', eval_flow_coverage_gate),
    ('guard_secret_precision_recall', eval_guard_secret_precision_recall),
    ('guard_rm_precision_recall', eval_guard_rm_precision_recall),
    (
        'guard_edit_freshness_precision_recall',
        eval_guard_edit_freshness_precision_recall,
    ),
    *_claim_sweep_scenarios(),
)


def run_eval():
    started = time.monotonic()
    results = []
    with tempfile.TemporaryDirectory(prefix='agents-kit-eval-') as tmp:
        tmp_root = Path(tmp).resolve()
        for name, fn in SCENARIOS:
            t0 = time.monotonic()
            outcome = fn(tmp_root)
            outcome['scenario'] = name
            outcome['seconds'] = round(time.monotonic() - t0, 3)
            results.append(outcome)
    passed_count = sum(1 for r in results if r['passed'])
    return {
        'total': len(results),
        'passed': passed_count,
        'failed': len(results) - passed_count,
        'seconds': round(time.monotonic() - started, 3),
        'scenarios': results,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='Run deterministic offline workflow evaluations.'
    )
    parser.add_argument('--json', action='store_true', help='emit JSON scorecard')
    args = parser.parse_args(argv)
    summary = run_eval()
    if args.json:
        print(json.dumps(summary, ensure_ascii=True, indent=2, sort_keys=True))
    else:
        print(
            f"eval scorecard: {summary['passed']}/{summary['total']} passed in {summary['seconds']:.2f}s"
        )
        for item in summary['scenarios']:
            mark = 'PASS' if item['passed'] else 'FAIL'
            extra = ''
            if 'precision' in item:
                extra = (
                    f" (precision={item['precision']:.2f}, recall={item['recall']:.2f})"
                )
            print(f"  [{mark}] {item['scenario']}{extra} ({item['seconds']:.2f}s)")
    return 0 if summary['failed'] == 0 else 1


if __name__ == '__main__':
    sys.exit(main())
