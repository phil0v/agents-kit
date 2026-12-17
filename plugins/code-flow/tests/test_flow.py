from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import load_role, load_script_module

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / 'scripts'
SCRIPT = SCRIPTS_DIR / 'flow.py'
RUN_CHECK_SCRIPT = SCRIPTS_DIR / 'run-check.py'
REPOSITORY_SCRIPT = SCRIPTS_DIR / 'repository.py'
REVIEW_MANIFEST_SCRIPT = SCRIPTS_DIR / 'review-manifest.py'
NS_PER_SECOND = 1_000_000_000
sys.path.insert(0, str(SCRIPTS_DIR))

from _flow.delta_context import bound_fix_delta  # noqa: E402
from _flow.prompts import extract_diff_baseline, render_dispatch_prompt  # noqa: E402


def run_flow(arguments):
    merged = os.environ.copy()
    merged['AGENTS_METRICS'] = 'off'
    process = subprocess.run(
        [sys.executable, str(SCRIPT), *arguments],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=merged,
    )
    payload = None
    if process.stdout.strip():
        payload = json.loads(process.stdout)
    return process.returncode, payload, process.stderr


class FlowEngineTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        self.run_dir = self.root / 'run'
        for git_args in (
            ('init', '-q'),
            ('config', 'user.name', 'Flow Test'),
            ('config', 'user.email', 'flow@example.test'),
        ):
            subprocess.run(
                ['git', '-C', str(self.repo), *git_args],
                check=True,
                capture_output=True,
            )
        self.write('README.md', 'hello\n')
        self.git('add', 'README.md')
        self.git('commit', '-qm', 'init')

    def git(self, *arguments):
        return subprocess.run(
            ['git', '-C', str(self.repo), *arguments],
            check=True,
            capture_output=True,
            text=True,
        ).stdout

    def write(self, relative_path, content):
        target = self.repo / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding='utf-8')
        return target

    def init_run(self, extra_args=(), repo=None, run_dir=None):
        return run_flow(
            [
                'init',
                '--repo',
                str(repo or self.repo),
                '--harness',
                'claude',
                '--run-dir',
                str(run_dir or self.run_dir),
                *extra_args,
            ]
        )

    def test_init_discovers_uncommitted_scope_and_classifies_exclusions(self):
        self.write(
            'AGENTS.md',
            '# Repo\n\n## Generated paths\n\n- `dist/*.js`\n- build/out.txt\n',
        )
        self.write('src/app.py', 'def main():\n    return 1\n')
        self.write('plans/archive/old-plan.md', '# Old\n')
        self.write('package-lock.json', '{"lockfileVersion": 3}\n')
        self.write('dist/bundle.js', 'console.log(1);\n')
        self.write('build/out.txt', 'generated\n')

        code, data, stderr = self.init_run()
        self.assertEqual(code, 0, (data, stderr))
        self.assertEqual(data['next_action'], 'prepare_round')
        self.assertEqual(data['round_scope'], ['AGENTS.md', 'src/app.py'])
        self.assertEqual(data['terminal_evidence'], ['plans/archive/old-plan.md'])
        self.assertEqual(
            data['generated_excluded'],
            ['build/out.txt', 'dist/bundle.js', 'package-lock.json'],
        )
        self.assertEqual(len(data['lockfile_checks']), 1)
        self.assertEqual(data['lockfile_checks'][0]['path'], 'package-lock.json')
        self.assertEqual(data['lockfile_checks'][0]['argv'][0], 'npm')
        self.assertTrue((self.run_dir / 'flow-state.json').is_file())
        self.assertTrue((self.run_dir / 'dispositions.json').is_file())

    def test_help_names_path_form_for_every_json_argument(self):
        cases = (
            ('init', '--scope-from'),
            ('init', '--acceptance'),
            ('init', '--constraints'),
            ('prepare-round', '--added'),
            ('prepare-round', '--changed-since-last'),
            ('result', '--result'),
            ('ingest-round', '--results'),
            ('record-fixes', '--dispositions'),
            ('record-fixes', '--changed-files'),
            ('record-fixes', '--added'),
        )
        environment = os.environ.copy()
        environment['AGENTS_METRICS'] = 'off'
        environment['COLUMNS'] = '1000'
        for subcommand, option in cases:
            with self.subTest(subcommand=subcommand, option=option):
                process = subprocess.run(
                    [sys.executable, str(SCRIPT), subcommand, '--help'],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    env=environment,
                )
                self.assertEqual(process.returncode, 0, process.stderr)
                option_entries = [
                    entry
                    for entry in re.split(r'\n(?=\s+-)', process.stdout)
                    if entry.strip().startswith(f'{option} ')
                ]
                self.assertEqual(len(option_entries), 1, process.stdout)
                self.assertIn('@<path>', option_entries[0])

    def test_init_empty_scope_fails_with_exit_two(self):
        code, data, stderr = self.init_run()
        self.assertEqual(code, 2, (data, stderr))
        self.assertIn('empty_scope', data['error'])

    def test_init_rejects_malformed_acceptance(self):
        self.write('docs/guide.md', '# Guide\n')
        bad_cases = [
            {'id': 'A1', 'text': 'not a list', 'source': 'spec'},
            [{'id': 'A1', 'text': 'missing source'}],
            [{'id': '', 'text': 'empty id', 'source': 'spec'}],
            [
                {'id': 'A1', 'text': 'first', 'source': 'spec'},
                {'id': 'A1', 'text': 'duplicate', 'source': 'spec'},
            ],
            [{'id': 'A1', 'text': 'ok', 'source': 'spec', 'paths': [['docs/a.md']]}],
            [{'id': 'A1', 'text': 'ok', 'source': 'spec', 'paths': 123}],
            [{'id': 'A1', 'text': 'ok', 'source': 'spec', 'paths': 'docs/a.md'}],
            [{'id': 'A1', 'text': 'ok', 'source': 'spec', 'paths': []}],
            [{'id': 'A1', 'text': 'ok', 'source': 'spec', 'paths': ['../outside.md']}],
            [{'id': 'A1', 'text': 'ok', 'source': 'spec', 'group': 123}],
            [{'id': 'A1', 'text': 'ok', 'source': 'spec', 'group': ''}],
            [{'id': 'A1', 'text': 'ok', 'source': 'spec', 'evidence': 'str'}],
            [{'id': 'A1', 'text': 'ok', 'source': 'spec', 'evidence': [123]}],
        ]
        for payload in bad_cases:
            with self.subTest(payload=payload):
                code, data, stderr = self.init_run(
                    extra_args=['--acceptance', json.dumps(payload)]
                )
                self.assertEqual(code, 2, (data, stderr))

    def test_init_vacuous_scope_routes_to_checks_when_all_excluded(self):
        self.write('package-lock.json', '{}\n')
        self.write('plans/archive/done.md', '# Done\n')
        code, data, stderr = run_flow(
            [
                'init',
                '--repo',
                str(self.repo),
                '--harness',
                'codex',
                '--run-dir',
                str(self.run_dir),
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(data['round_scope'], [])
        self.assertEqual(data['next_action'], 'checks')

    def test_prepare_and_ingest_fast_path_clean_documentation_only(self):
        self.write('docs/guide.md', '# Guide\n\nSome text.\n')
        code, _, stderr = self.init_run()
        self.assertEqual(code, 0, stderr)

        code, prepared, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(prepared['action'], 'dispatch')
        self.assertEqual(prepared['mode'], 'fast-path')
        self.assertEqual(prepared['round'], 1)
        self.assertTrue(prepared['documentation_only'])
        self.assertEqual(len(prepared['dispatches']), 1)

        dispatch = prepared['dispatches'][0]
        diff_info = dispatch['diff_artifact']
        self.assertTrue(Path(diff_info['path']).is_file())
        actual_sha = hashlib.sha256(Path(diff_info['path']).read_bytes()).hexdigest()
        self.assertEqual(actual_sha, diff_info['sha256'])
        self.assertTrue(Path(dispatch['context_pack']).is_file())
        self.assertTrue(Path(prepared['opening_snapshot']).is_file())

        packet = json.loads(Path(dispatch['packet_path']).read_text(encoding='utf-8'))
        self.assertFalse(packet['include_style_section'])

        results = [
            {
                'group': 'g1',
                'read': ['docs/guide.md'],
                'verdict': 'clean',
                'findings': [],
                'acceptance': [],
            }
        ]
        code, ingested, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(results),
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(ingested['action'], 'checks_and_ready')

    def write_manifest_doc(self, relative_path, label='Doc'):
        return self.write(
            relative_path,
            ''.join(f'{label} line {n}\n' for n in range(25)),
        )

    def test_prepare_round_manifest_path_over_twenty_four_files(self):
        for index in range(25):
            self.write_manifest_doc(f'docs/file_{index:02d}.md', f'Doc {index}')
        code, _, stderr = self.init_run()
        self.assertEqual(code, 0, stderr)

        code, prepared, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(prepared['action'], 'dispatch')
        self.assertEqual(prepared['mode'], 'manifest')
        self.assertEqual(prepared['wave_size'], 4)
        self.assertEqual(prepared['scope_files'], 25)
        self.assertEqual(prepared['groups'], len(prepared['dispatches']))
        self.assertEqual(prepared['dispatch_count'], len(prepared['dispatches']))
        self.assertIsNotNone(prepared['manifest_path'])
        self.assertTrue(Path(prepared['manifest_path']).is_file())
        self.assertGreaterEqual(len(prepared['dispatches']), 2)

    def test_coverage_retry_and_stop(self):
        self.write('docs/a.md', '# A\n')
        self.write('docs/b.md', '# B\n')
        run_flow(
            [
                'init',
                '--repo',
                str(self.repo),
                '--harness',
                'antigravity',
                '--run-dir',
                str(self.run_dir),
            ]
        )
        run_flow(['prepare-round', '--run-dir', str(self.run_dir)])

        bad_results = json.dumps(
            [{'group': 'g1', 'read': ['docs/a.md'], 'findings': [], 'acceptance': []}]
        )
        code, first_ingest, stderr = run_flow(
            ['ingest-round', '--run-dir', str(self.run_dir), '--results', bad_results]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(first_ingest['action'], 'retry_coverage')
        self.assertEqual(first_ingest['gaps'][0]['missing'], ['docs/b.md'])

        code, second_ingest, stderr = run_flow(
            ['ingest-round', '--run-dir', str(self.run_dir), '--results', bad_results]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(second_ingest['action'], 'stop_coverage_gap')

    def test_mutation_detected_between_prepare_and_ingest(self):
        self.write('docs/a.md', '# A\n')
        self.init_run()
        run_flow(['prepare-round', '--run-dir', str(self.run_dir)])
        self.write('docs/a.md', '# A mutated!\n')

        ok_results = json.dumps(
            [{'group': 'g1', 'read': ['docs/a.md'], 'findings': [], 'acceptance': []}]
        )
        code, ingested, stderr = run_flow(
            ['ingest-round', '--run-dir', str(self.run_dir), '--results', ok_results]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(ingested['action'], 'mutation_detected')
        self.assertEqual(ingested['comparison']['changed_paths'], ['docs/a.md'])

    def ingest_single_group_findings(self, run_dir, read_files, findings):
        init_code, _, init_err = self.init_run(run_dir=run_dir)
        self.assertEqual(init_code, 0, init_err)
        prep_code, _, prep_err = run_flow(['prepare-round', '--run-dir', str(run_dir)])
        self.assertEqual(prep_code, 0, prep_err)
        results = [
            {
                'group': 'g1',
                'read': list(read_files),
                'findings': findings,
                'acceptance': [],
            }
        ]
        return run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(run_dir),
                '--results',
                json.dumps(results),
            ]
        )

    def test_findings_partitioned_by_root_cause_and_file_into_worker_batches(self):
        self.write('docs/a.md', '# A\n')
        self.write('docs/b.md', '# B\n')
        self.write('docs/c.md', '# C\n')

        cases = (
            (
                'different_causes_by_file',
                [
                    {
                        'severity': 'Major',
                        'file': 'docs/b.md',
                        'line': 1,
                        'summary': 'Issue B1',
                        'root_cause': 'cause B',
                    },
                    {
                        'severity': 'Minor',
                        'file': 'docs/a.md',
                        'line': 1,
                        'summary': 'Issue A1',
                        'root_cause': 'cause A',
                    },
                    {
                        'severity': 'Minor',
                        'file': 'docs/a.md',
                        'line': 2,
                        'summary': 'Issue A2',
                        'root_cause': 'cause A2',
                    },
                ],
                [
                    ('b1', ['docs/a.md'], ['Issue A1', 'Issue A2']),
                    ('b2', ['docs/b.md'], ['Issue B1']),
                ],
            ),
            (
                'one_root_cause_on_two_files',
                [
                    {
                        'severity': 'Major',
                        'file': 'docs/b.md',
                        'line': 1,
                        'summary': 'Issue B1',
                        'root_cause': ' shared cause ',
                    },
                    {
                        'severity': 'Minor',
                        'file': 'docs/a.md',
                        'line': 1,
                        'summary': 'Issue A1',
                        'root_cause': 'shared cause',
                    },
                ],
                [
                    ('b1', ['docs/a.md', 'docs/b.md'], ['Issue B1', 'Issue A1']),
                ],
            ),
            (
                'two_root_causes_on_one_file',
                [
                    {
                        'severity': 'Major',
                        'file': 'docs/a.md',
                        'line': 1,
                        'summary': 'Issue A1',
                        'root_cause': 'cause 1',
                    },
                    {
                        'severity': 'Minor',
                        'file': 'docs/a.md',
                        'line': 2,
                        'summary': 'Issue A2',
                        'root_cause': 'cause 2',
                    },
                ],
                [
                    ('b1', ['docs/a.md'], ['Issue A1', 'Issue A2']),
                ],
            ),
            (
                'findings_without_root_cause_by_file',
                [
                    {
                        'severity': 'Major',
                        'file': 'docs/b.md',
                        'line': 1,
                        'summary': 'Issue B1',
                    },
                    {
                        'severity': 'Minor',
                        'file': 'docs/a.md',
                        'line': 1,
                        'summary': 'Issue A1',
                        'root_cause': None,
                    },
                    {
                        'severity': 'Minor',
                        'file': 'docs/a.md',
                        'line': 2,
                        'summary': 'Issue A2',
                        'root_cause': '   ',
                    },
                ],
                [
                    ('b1', ['docs/a.md'], ['Issue A1', 'Issue A2']),
                    ('b2', ['docs/b.md'], ['Issue B1']),
                ],
            ),
            (
                'transitive_cause_and_shared_file',
                [
                    {
                        'severity': 'Major',
                        'file': 'docs/c.md',
                        'line': 1,
                        'summary': 'Issue C1',
                        'root_cause': 'cause 2',
                    },
                    {
                        'severity': 'Minor',
                        'file': 'docs/b.md',
                        'line': 1,
                        'summary': 'Issue B1',
                        'root_cause': 'cause 1',
                    },
                    {
                        'severity': 'Minor',
                        'file': 'docs/b.md',
                        'line': 2,
                        'summary': 'Issue B2',
                        'root_cause': 'cause 2',
                    },
                    {
                        'severity': 'Minor',
                        'file': 'docs/a.md',
                        'line': 1,
                        'summary': 'Issue A1',
                        'root_cause': 'cause 1',
                    },
                ],
                [
                    (
                        'b1',
                        ['docs/a.md', 'docs/b.md', 'docs/c.md'],
                        ['Issue C1', 'Issue B1', 'Issue B2', 'Issue A1'],
                    ),
                ],
            ),
            (
                'unlocated_findings_batched_last',
                [
                    {
                        'severity': 'Major',
                        'file': 'docs/b.md',
                        'line': 1,
                        'summary': 'Issue B1',
                        'root_cause': 'cause B',
                    },
                    {
                        'severity': 'Minor',
                        'file': None,
                        'line': None,
                        'summary': 'Issue U1',
                        'root_cause': 'cause U',
                    },
                    {
                        'severity': 'Minor',
                        'file': None,
                        'line': None,
                        'summary': 'Issue U2',
                    },
                    {
                        'severity': 'Minor',
                        'file': 'docs/a.md',
                        'line': 1,
                        'summary': 'Issue A1',
                        'root_cause': 'cause A',
                    },
                ],
                [
                    ('b1', ['docs/a.md'], ['Issue A1']),
                    ('b2', ['docs/b.md'], ['Issue B1']),
                    ('b3', [], ['Issue U1', 'Issue U2']),
                ],
            ),
        )

        read_files = ['docs/a.md', 'docs/b.md', 'docs/c.md']
        for name, findings, expected in cases:
            with self.subTest(case=name):
                code, ingested, stderr = self.ingest_single_group_findings(
                    self.root / f'run-{name}',
                    read_files,
                    findings,
                )
                self.assertEqual(code, 0, stderr)
                self.assertEqual(ingested['action'], 'fix')
                batches = ingested['worker_batches']
                self.assertEqual(len(batches), len(expected))
                for batch, (expected_id, expected_files, expected_summaries) in zip(
                    batches, expected
                ):
                    self.assertEqual(
                        set(batch.keys()), {'batch_id', 'files', 'findings'}
                    )
                    self.assertEqual(batch['batch_id'], expected_id)
                    self.assertEqual(batch['files'], expected_files)
                    self.assertEqual(
                        [item['summary'] for item in batch['findings']],
                        expected_summaries,
                    )

    def setup_two_findings_round(self):
        self.write('docs/a.md', '# A\n')
        self.write('docs/b.md', '# B\n')
        self.init_run()
        run_flow(['prepare-round', '--run-dir', str(self.run_dir)])
        results = [
            {
                'group': 'g1',
                'read': ['docs/a.md', 'docs/b.md'],
                'findings': [
                    {
                        'severity': 'Major',
                        'file': 'docs/a.md',
                        'line': 1,
                        'summary': 'Issue A1',
                    },
                    {
                        'severity': 'Minor',
                        'file': 'docs/b.md',
                        'line': 1,
                        'summary': 'Issue B1',
                    },
                ],
                'acceptance': [],
            }
        ]
        run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(results),
            ]
        )

    def test_record_fixes_classification_and_validation(self):
        self.setup_two_findings_round()

        code, invalid_id, _ = run_flow(
            [
                'record-fixes',
                '--run-dir',
                str(self.run_dir),
                '--dispositions',
                json.dumps([{'id': 'F999', 'classification': 'mechanical'}]),
            ]
        )
        self.assertEqual(code, 2)
        self.assertIn('unknown finding id', invalid_id['error'])

        for bad_id in (123, ['F1'], '', None):
            with self.subTest(bad_id=bad_id):
                code, non_string_id, _ = run_flow(
                    [
                        'record-fixes',
                        '--run-dir',
                        str(self.run_dir),
                        '--dispositions',
                        json.dumps([{'id': bad_id, 'classification': 'mechanical'}]),
                    ]
                )
                self.assertEqual(code, 2)
                self.assertIn('non-empty string id', non_string_id['error'])

        code, invalid_classification, _ = run_flow(
            [
                'record-fixes',
                '--run-dir',
                str(self.run_dir),
                '--dispositions',
                json.dumps([{'id': 'F1', 'classification': 'trivial'}]),
            ]
        )
        self.assertEqual(code, 2)
        self.assertIn('invalid classification', invalid_classification['error'])

        dispositions_before = (self.run_dir / 'dispositions.json').read_text(
            encoding='utf-8'
        )
        code, _, _ = run_flow(
            [
                'record-fixes',
                '--run-dir',
                str(self.run_dir),
                '--dispositions',
                json.dumps(
                    [
                        {
                            'id': 'F1',
                            'classification': 'mechanical',
                            'disposition': 'fixed',
                        }
                    ]
                ),
                '--added',
                json.dumps({'docs/a.md': 'already in original scope'}),
            ]
        )
        self.assertEqual(code, 2)
        self.assertEqual(
            (self.run_dir / 'dispositions.json').read_text(encoding='utf-8'),
            dispositions_before,
        )

        updates = [
            {'id': 'F1', 'classification': 'mechanical', 'disposition': 'fixed'},
            {'id': 'F2', 'classification': 'semantic', 'disposition': 'fixed'},
        ]
        code, recorded, stderr = run_flow(
            [
                'record-fixes',
                '--run-dir',
                str(self.run_dir),
                '--dispositions',
                json.dumps(updates),
                '--changed-files',
                json.dumps(['docs/a.md', 'docs/b.md']),
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(recorded['action'], 'checks_and_prepare_final')
        self.assertFalse(recorded['all_mechanical'])

    def test_record_fixes_all_mechanical_returns_true(self):
        self.setup_two_findings_round()

        all_mechanical_updates = [
            {'id': 'F1', 'classification': 'mechanical', 'disposition': 'fixed'},
            {'id': 'F2', 'classification': 'mechanical', 'disposition': 'fixed'},
        ]
        code, recorded_mechanical, stderr = run_flow(
            [
                'record-fixes',
                '--run-dir',
                str(self.run_dir),
                '--dispositions',
                json.dumps(all_mechanical_updates),
                '--changed-files',
                json.dumps(['docs/a.md', 'docs/b.md']),
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.assertTrue(recorded_mechanical['all_mechanical'])

    def test_budget_exhaustion_stops_on_major_and_allows_minor_or_final_style(self):
        self.write('docs/a.md', '# A\n')
        self.init_run()

        major_results = [
            {
                'group': 'g1',
                'read': ['docs/a.md'],
                'findings': [
                    {
                        'severity': 'Major',
                        'file': 'docs/a.md',
                        'line': 1,
                        'summary': 'Major issue',
                    }
                ],
                'acceptance': [],
            }
        ]
        for _ in range(3):
            code, _, stderr = run_flow(
                ['prepare-round', '--run-dir', str(self.run_dir)]
            )
            self.assertEqual(code, 0, stderr)
            code, round_ingest, stderr = run_flow(
                [
                    'ingest-round',
                    '--run-dir',
                    str(self.run_dir),
                    '--results',
                    json.dumps(major_results),
                ]
            )
            self.assertEqual(code, 0, stderr)

        self.assertEqual(round_ingest['action'], 'stop_budget_exhausted')

        code, status, stderr = run_flow(['status', '--run-dir', str(self.run_dir)])
        self.assertEqual(code, 0, stderr)
        self.assertEqual(status['round'], 3)
        self.assertEqual(status['correctness_passes'], 3)

        code, exhausted_prep, _ = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 2)
        self.assertIn('pass_budget_exhausted', exhausted_prep['error'])

        code, final_style_prep, stderr = run_flow(
            [
                'prepare-round',
                '--run-dir',
                str(self.run_dir),
                '--round-kind',
                'final-style',
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(final_style_prep['round_kind'], 'final-style')

        minor_results = [
            {
                'group': 'g1',
                'read': ['docs/a.md'],
                'findings': [
                    {
                        'severity': 'Minor',
                        'file': 'docs/a.md',
                        'line': 1,
                        'summary': 'Minor polish',
                    }
                ],
                'acceptance': [],
            }
        ]
        code, final_style_ingest, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(minor_results),
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(final_style_ingest['action'], 'fix_terminal')

        code, after_status, stderr = run_flow(
            ['status', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(after_status['correctness_passes'], 3)

    def test_post_exit_minor_only_at_pass_three_routes_to_fix_terminal(self):
        self.write('docs/a.md', '# A\n')
        self.init_run()

        minor_results = [
            {
                'group': 'g1',
                'read': ['docs/a.md'],
                'findings': [
                    {
                        'severity': 'Minor',
                        'file': 'docs/a.md',
                        'line': 1,
                        'summary': 'Minor issue',
                    }
                ],
                'acceptance': [],
            }
        ]
        for _ in range(3):
            code, _, stderr = run_flow(
                ['prepare-round', '--run-dir', str(self.run_dir)]
            )
            self.assertEqual(code, 0, stderr)
            code, round_ingest, stderr = run_flow(
                [
                    'ingest-round',
                    '--run-dir',
                    str(self.run_dir),
                    '--results',
                    json.dumps(minor_results),
                ]
            )
            self.assertEqual(code, 0, stderr)

        self.assertEqual(round_ingest['action'], 'fix_terminal')

    def test_gate_mode_defers_packs_and_prepares_after_approval(self):
        self.write('docs/a.md', '# A\n')
        self.init_run(extra_args=['--gate'])
        code, prepared, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, stderr)
        self.assertIsNone(prepared['dispatches'][0]['context_pack'])
        packet_path = Path(prepared['dispatches'][0]['packet_path'])
        packet = json.loads(packet_path.read_text(encoding='utf-8'))
        self.assertTrue(packet['include_style_section'])

        style_source = packet['second_contract']['role_source']['path']
        style_instructions = load_role(Path(style_source))['instructions']
        style_line = next(
            line for line in style_instructions.splitlines() if line.strip()
        )
        prompt_text = Path(prepared['dispatches'][0]['prompt_path']).read_text(
            encoding='utf-8'
        )
        self.assertIn('## Style contract', prompt_text)
        self.assertIn(style_line, prompt_text)

        missing_source = self.root / 'missing' / 'style-reviewer.toml'
        packet['second_contract']['role_source']['path'] = str(missing_source)
        fallback_prompt = render_dispatch_prompt(
            packet,
            str(packet_path),
            'd' * 64,
            str(self.repo),
            ['python3', 'role-profile.py'],
            str(self.root / 'result.json'),
        )
        self.assertIn('## Style contract', fallback_prompt)
        self.assertIn(f'- Not inline: read `{missing_source}`', fallback_prompt)

        results = [
            {
                'group': 'g1',
                'read': ['docs/a.md'],
                'findings': [
                    {
                        'severity': 'Minor',
                        'file': 'docs/a.md',
                        'line': 1,
                        'summary': 'typo',
                    }
                ],
                'acceptance': [],
            }
        ]
        code, ingested, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(results),
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(ingested['action'], 'ask_gate_approval')

        code, approved, stderr = run_flow(
            ['approve-gate', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, stderr)
        self.assertTrue(approved['gate_approved'])

        code, post_approval_prep, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(post_approval_prep['action'], 'dispatch')
        self.assertTrue(post_approval_prep['documentation_only'])
        self.assertIsNotNone(post_approval_prep['dispatches'][0]['context_pack'])
        post_packet = json.loads(
            Path(post_approval_prep['dispatches'][0]['packet_path']).read_text(
                encoding='utf-8'
            )
        )
        self.assertFalse(post_packet['include_style_section'])

    @unittest.skipUnless(
        shutil.which('ruff'), 'ruff required for style-gate diagnostic test'
    )
    def test_style_gate_failure_returns_fix_style_gate_without_advancing_round(self):
        self.write('pyproject.toml', '[tool.ruff]\n')
        self.write('src/bad.py', 'import os\n\nx = 1\n')
        self.init_run()
        code, prepared, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(prepared['action'], 'fix_style_gate')
        self.assertTrue(prepared['diagnostics'])
        self.assertEqual(prepared['next']['command'], 'prepare-round')
        self.assertEqual(
            prepared['next']['argv'],
            [
                sys.executable,
                str(SCRIPT),
                'prepare-round',
                '--run-dir',
                str(self.run_dir.resolve()),
            ],
        )

        code, status, stderr = run_flow(['status', '--run-dir', str(self.run_dir)])
        self.assertEqual(code, 0, stderr)
        self.assertEqual(status['round'], 0)

    def test_acceptance_retry_and_missing_criterion_gap(self):
        self.write('docs/a.md', '# A\n')
        acceptance = json.dumps(
            [
                {'id': 'A1', 'text': 'Must work', 'source': 'spec', 'group': 'g1'},
                {
                    'id': 'A2',
                    'text': 'Must also work',
                    'source': 'spec',
                    'group': 'g1',
                },
            ]
        )
        self.init_run(extra_args=['--acceptance', acceptance])
        run_flow(['prepare-round', '--run-dir', str(self.run_dir)])

        missing_a2_results = json.dumps(
            [
                {
                    'group': 'g1',
                    'read': ['docs/a.md'],
                    'findings': [],
                    'acceptance': [
                        {
                            'id': 'A1',
                            'status': 'met, untested',
                            'source': 'docs/a.md:1',
                        }
                    ],
                }
            ]
        )
        code, first_ingest, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                missing_a2_results,
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(first_ingest['action'], 'retry_acceptance')
        self.assertEqual([item['id'] for item in first_ingest['items']], ['A2'])

        not_reached_results = json.dumps(
            [
                {
                    'group': 'g1',
                    'read': ['docs/a.md'],
                    'findings': [],
                    'acceptance': [
                        {'id': 'A1', 'status': 'not reached'},
                        {'id': 'A2', 'status': 'not reached'},
                    ],
                }
            ]
        )
        code, second_ingest, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                not_reached_results,
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(second_ingest['action'], 'stop_acceptance_gap')

        run_flow(
            [
                'prepare-round',
                '--run-dir',
                str(self.run_dir),
                '--round-kind',
                'final-style',
            ]
        )
        final_style_results = json.dumps(
            [
                {
                    'group': 'g1',
                    'read': ['docs/a.md'],
                    'findings': [],
                    'acceptance': [],
                }
            ]
        )
        code, final_ingest, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                final_style_results,
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(final_ingest['action'], 'checks_and_ready')

    def test_acceptance_user_decision_stops_immediately(self):
        self.write('docs/a.md', '# A\n')
        acceptance = json.dumps(
            [{'id': 'A1', 'text': 'Must work', 'source': 'spec', 'group': 'g1'}]
        )
        self.init_run(extra_args=['--acceptance', acceptance])
        run_flow(['prepare-round', '--run-dir', str(self.run_dir)])

        user_decision_results = json.dumps(
            [
                {
                    'group': 'g1',
                    'read': ['docs/a.md'],
                    'findings': [],
                    'acceptance': [
                        {'id': 'A1', 'status': 'blocked', 'user_decision': True}
                    ],
                }
            ]
        )
        code, ingested, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                user_decision_results,
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(ingested['action'], 'stop_user_decision')
        state = json.loads(
            (self.run_dir / 'flow-state.json').read_text(encoding='utf-8')
        )
        self.assertEqual(state['rounds']['1']['acceptance_retries'], 0)

    def test_added_paths_and_changed_since_last_narrowing(self):
        self.write('src/app.py', 'def main():\n    return 1\n')
        self.write('docs/guide.md', '# Guide\n')
        self.write('package-lock.json', '{}\n')
        self.init_run()

        code, initial_narrow, _ = run_flow(
            [
                'prepare-round',
                '--run-dir',
                str(self.run_dir),
                '--changed-since-last',
                json.dumps(['docs/guide.md']),
            ]
        )
        self.assertEqual(code, 2)
        self.assertIn('initial-correctness', initial_narrow['error'])

        code, duplicate_original, _ = run_flow(
            [
                'prepare-round',
                '--run-dir',
                str(self.run_dir),
                '--added',
                json.dumps({'docs/guide.md': 'duplicate'}),
            ]
        )
        self.assertEqual(code, 2)
        self.assertIn('original_scope', duplicate_original['error'])

        code, excluded_add, _ = run_flow(
            [
                'prepare-round',
                '--run-dir',
                str(self.run_dir),
                '--added',
                json.dumps({'package-lock.json': 'excluded'}),
            ]
        )
        self.assertEqual(code, 2)
        self.assertIn('excluded', excluded_add['error'])

        code, round_one, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, stderr)
        self.assertFalse(round_one['documentation_only'])

        self.write('docs/extra.md', '# Extra\n')
        code, outside_narrow, _ = run_flow(
            [
                'prepare-round',
                '--run-dir',
                str(self.run_dir),
                '--changed-since-last',
                json.dumps(['docs/unknown.md']),
            ]
        )
        self.assertEqual(code, 2)
        self.assertIn('outside eligible scope', outside_narrow['error'])
        self.assertIn('--full-scope', outside_narrow['error'])

        code, round_two, stderr = run_flow(
            [
                'prepare-round',
                '--run-dir',
                str(self.run_dir),
                '--added',
                json.dumps({'docs/extra.md': 'added doc'}),
                '--changed-since-last',
                json.dumps(['docs/guide.md', 'docs/extra.md']),
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.assertTrue(round_two['documentation_only'])
        packet = json.loads(
            Path(round_two['dispatches'][0]['packet_path']).read_text(encoding='utf-8')
        )
        self.assertEqual(packet['assigned_paths'], ['docs/extra.md', 'docs/guide.md'])
        self.assertFalse(packet['include_style_section'])

    def test_deleted_file_invalidates_style_gate_reuse(self):
        self.write('src/app.py', 'def main():\n    return 1\n')
        self.write('docs/guide.md', '# Guide\n')
        self.init_run()

        code, round_one, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, stderr)
        gate_before = json.loads(
            (self.run_dir / 'style-gate.json').read_text(encoding='utf-8')
        )
        self.assertEqual(
            {record['path'] for record in gate_before['files']},
            {'docs/guide.md', 'src/app.py'},
        )

        (self.repo / 'src/app.py').unlink()
        code, round_two, stderr = run_flow(
            [
                'prepare-round',
                '--run-dir',
                str(self.run_dir),
                '--changed-since-last',
                json.dumps(['docs/guide.md']),
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.assertTrue(round_two['documentation_only'])
        gate_after = json.loads(
            (self.run_dir / 'style-gate.json').read_text(encoding='utf-8')
        )
        self.assertEqual(
            {record['path'] for record in gate_after['files']},
            {'docs/guide.md'},
        )

    def test_unchanged_second_prepare_round_reuses_style_gate(self):
        self.write('src/app.py', 'def main():\n    return 1\n')
        self.write('docs/guide.md', '# Guide\n')
        code, _, stderr = self.init_run()
        self.assertEqual(code, 0, stderr)

        code, round_one, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(round_one['action'], 'dispatch')

        gate_path = self.run_dir / 'style-gate.json'
        files_path = self.run_dir / 'style-gate-files.json'
        self.assertTrue(gate_path.is_file())
        self.assertTrue(files_path.is_file())

        gate_payload = json.loads(gate_path.read_text(encoding='utf-8'))
        gate_payload['sentinel'] = 'reused'
        gate_path.write_text(json.dumps(gate_payload), encoding='utf-8')
        files_path.unlink()

        code, round_two, stderr = run_flow(
            [
                'prepare-round',
                '--run-dir',
                str(self.run_dir),
                '--round-kind',
                'post-exit-correctness',
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(round_two['action'], 'dispatch')
        self.assertFalse(files_path.exists())
        reused_gate = json.loads(gate_path.read_text(encoding='utf-8'))
        self.assertEqual(reused_gate.get('sentinel'), 'reused')

    def test_init_scope_and_scope_from_override_uncommitted_discovery(self):
        self.write('docs/a.md', '# A\n')
        self.write('docs/b.md', '# B\n')
        self.write('docs/c.md', '# C\n')

        code, scoped, stderr = self.init_run(
            extra_args=['--scope', 'docs/a.md'],
            run_dir=self.root / 'run-scope',
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(scoped['original_scope'], ['docs/a.md'])
        self.assertEqual(scoped['round_scope'], ['docs/a.md'])

        scope_file = self.root / 'scope.json'
        scope_file.write_text(json.dumps(['docs/b.md']), encoding='utf-8')
        code, from_file, stderr = self.init_run(
            extra_args=['--scope-from', f'@{scope_file}'],
            run_dir=self.root / 'run-scope-from',
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(from_file['original_scope'], ['docs/b.md'])

        code, non_list, _ = self.init_run(
            extra_args=['--scope-from', json.dumps({'path': 'docs/b.md'})],
            run_dir=self.root / 'run-scope-bad',
        )
        self.assertEqual(code, 2)
        self.assertIn('--scope-from must be a JSON list', non_list['error'])

    def test_init_constraints_persisted_and_rejects_non_list(self):
        self.write('docs/a.md', '# A\n')
        code, data, stderr = self.init_run(
            extra_args=['--constraints', json.dumps(['docs/a.md'])]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(data['next_action'], 'prepare_round')
        state = json.loads(
            (self.run_dir / 'flow-state.json').read_text(encoding='utf-8')
        )
        self.assertEqual(state['constraints'], ['docs/a.md'])

        code, prepared, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, stderr)
        packet = json.loads(
            Path(prepared['dispatches'][0]['packet_path']).read_text(encoding='utf-8')
        )
        self.assertEqual(packet['constraints'], ['docs/a.md'])

        code, non_list, _ = self.init_run(
            extra_args=['--constraints', json.dumps({'path': 'docs/a.md'})],
            run_dir=self.root / 'run-constraints-bad',
        )
        self.assertEqual(code, 2)
        self.assertIn('--constraints must be a JSON list', non_list['error'])

    def test_init_baseline_and_current_baseline_drive_diff_argv(self):
        self.write('docs/a.md', '# A v1\n')
        self.git('add', 'docs/a.md')
        self.git('commit', '-qm', 'add a v1')
        self.write('docs/a.md', '# A v2\n')
        self.git('add', 'docs/a.md')
        self.git('commit', '-qm', 'update a v2')
        self.write('docs/a.md', '# A v3\n')

        run_baseline = self.root / 'run-baseline'
        code, init_base, stderr = self.init_run(
            extra_args=['--baseline', 'HEAD~1', '--scope', 'docs/a.md'],
            run_dir=run_baseline,
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(init_base['baseline'], 'HEAD~1')
        self.assertIsNone(init_base['current_baseline'])
        code, prep_base, stderr = run_flow(
            ['prepare-round', '--run-dir', str(run_baseline)]
        )
        self.assertEqual(code, 0, stderr)
        packet_base = json.loads(
            Path(prep_base['dispatches'][0]['packet_path']).read_text(encoding='utf-8')
        )
        self.assertEqual(packet_base['diff_argv'][-3:], ['HEAD~1', '--', 'docs/a.md'])
        diff_base = Path(prep_base['dispatches'][0]['diff_artifact']['path']).read_text(
            encoding='utf-8'
        )
        self.assertIn('-# A v1', diff_base)
        self.assertIn('+# A v3', diff_base)

        run_current = self.root / 'run-current-baseline'
        code, init_current, stderr = self.init_run(
            extra_args=[
                '--baseline',
                'HEAD~1',
                '--current-baseline',
                'HEAD',
                '--scope',
                'docs/a.md',
            ],
            run_dir=run_current,
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(init_current['baseline'], 'HEAD~1')
        self.assertEqual(init_current['current_baseline'], 'HEAD')
        code, prep_current, stderr = run_flow(
            ['prepare-round', '--run-dir', str(run_current)]
        )
        self.assertEqual(code, 0, stderr)
        packet_current = json.loads(
            Path(prep_current['dispatches'][0]['packet_path']).read_text(
                encoding='utf-8'
            )
        )
        self.assertEqual(packet_current['diff_argv'][-3:], ['HEAD', '--', 'docs/a.md'])
        diff_current = Path(
            prep_current['dispatches'][0]['diff_artifact']['path']
        ).read_text(encoding='utf-8')
        self.assertIn('-# A v2', diff_current)
        self.assertIn('+# A v3', diff_current)

    def test_init_no_commit_reflected_in_checks_and_ready(self):
        self.write('docs/a.md', '# A\n')
        code, init_data, stderr = self.init_run(extra_args=['--no-commit'])
        self.assertEqual(code, 0, stderr)
        self.assertTrue(init_data['no_commit'])

        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(self.run_dir)])
        self.assertEqual(code, 0, stderr)

        results = [
            {
                'group': 'g1',
                'read': ['docs/a.md'],
                'findings': [],
                'acceptance': [],
            }
        ]
        code, ingested, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(results),
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(ingested['action'], 'checks_and_ready')
        self.assertTrue(ingested['no_commit'])

    def test_init_provider_valid_and_unknown(self):
        self.write('docs/a.md', '# A\n')

        valid_run = self.root / 'run-provider-valid'
        code, _, stderr = run_flow(
            [
                'init',
                '--repo',
                str(self.repo),
                '--harness',
                'antigravity',
                '--provider',
                'tiers',
                '--run-dir',
                str(valid_run),
            ]
        )
        self.assertEqual(code, 0, stderr)
        code, prepared, stderr = run_flow(
            ['prepare-round', '--run-dir', str(valid_run)]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(prepared['dispatches'][0]['model'], 'pro')

        unknown_run = self.root / 'run-provider-unknown'
        code, _, stderr = run_flow(
            [
                'init',
                '--repo',
                str(self.repo),
                '--harness',
                'antigravity',
                '--provider',
                'unknown-provider',
                '--run-dir',
                str(unknown_run),
            ]
        )
        self.assertEqual(code, 0, stderr)
        code, bad_provider, _ = run_flow(
            ['prepare-round', '--run-dir', str(unknown_run)]
        )
        self.assertEqual(code, 2)
        self.assertIn('unknown provider', bad_provider['error'])

    def test_ingest_round_rejects_malformed_results(self):
        self.write('docs/a.md', '# A\n')
        self.init_run()
        run_flow(['prepare-round', '--run-dir', str(self.run_dir)])

        invalid_payloads = [
            [{'group': 'unknown', 'read': ['docs/a.md'], 'findings': []}],
            [
                {'group': 'g1', 'read': ['docs/a.md'], 'findings': []},
                {'group': 'g1', 'read': ['docs/a.md'], 'findings': []},
            ],
            [{'group': 'g1', 'read': ['docs/a.md'], 'findings': ['not-a-dict']}],
            [
                {
                    'group': 'g1',
                    'read': ['docs/a.md'],
                    'findings': [{'severity': 'Minor', 'file': 123, 'summary': 'bad'}],
                }
            ],
            [
                {
                    'group': 'g1',
                    'read': ['docs/a.md'],
                    'findings': [
                        {'severity': 'Minor', 'file': ['docs/a.md'], 'summary': 'bad'}
                    ],
                }
            ],
            [
                {
                    'group': 'g1',
                    'read': ['docs/a.md'],
                    'findings': [],
                    'acceptance': [{'id': 123, 'status': 'unmet'}],
                }
            ],
            [
                {
                    'group': 'g1',
                    'read': ['docs/a.md'],
                    'findings': [],
                    'acceptance': [{'id': ['A1'], 'status': 'met, untested'}],
                }
            ],
            [
                {
                    'group': 'g1',
                    'read': ['docs/a.md'],
                    'findings': [],
                    'acceptance': [{'id': '', 'status': 'unmet'}],
                }
            ],
            [
                {
                    'group': 'g1',
                    'read': ['docs/a.md'],
                    'findings': [],
                    'acceptance': [{'id': None, 'status': 'unmet'}],
                }
            ],
        ]
        for payload in invalid_payloads:
            with self.subTest(payload=payload):
                code, data, stderr = run_flow(
                    [
                        'ingest-round',
                        '--run-dir',
                        str(self.run_dir),
                        '--results',
                        json.dumps(payload),
                    ]
                )
                self.assertEqual(code, 2, (data, stderr))

    def test_unborn_branch_defaults_to_cached_baseline_in_fast_and_manifest_modes(self):
        for label, count, expected_mode in (
            ('fast', 1, 'fast-path'),
            ('manifest', 25, 'manifest'),
        ):
            with self.subTest(mode=label):
                unborn = self.root / f'unborn-{label}'
                unborn.mkdir()
                subprocess.run(
                    ['git', '-C', str(unborn), 'init', '-q'],
                    check=True,
                    capture_output=True,
                )
                for index in range(count):
                    content = (
                        ''.join(f'line {n}\n' for n in range(25))
                        if count > 1
                        else f'# Notes {index}\n'
                    )
                    (unborn / f'notes_{index:02d}.md').write_text(
                        content, encoding='utf-8'
                    )
                subprocess.run(
                    ['git', '-C', str(unborn), 'add', '.'],
                    check=True,
                    capture_output=True,
                )
                unborn_run_dir = self.root / f'unborn-run-{label}'
                code, data, stderr = self.init_run(repo=unborn, run_dir=unborn_run_dir)
                self.assertEqual(code, 0, (data, stderr))
                self.assertEqual(data['baseline'], '--cached')

                code, prepared, stderr = run_flow(
                    ['prepare-round', '--run-dir', str(unborn_run_dir)]
                )
                self.assertEqual(code, 0, (prepared, stderr))
                self.assertEqual(prepared['action'], 'dispatch')
                self.assertEqual(prepared['mode'], expected_mode)

    def test_unmet_acceptance_routes_to_fix_then_stops_at_budget(self):
        self.write('docs/a.md', '# A\n')
        acceptance = json.dumps(
            [{'id': 'A1', 'text': 'Must work', 'source': 'spec', 'group': 'g1'}]
        )
        self.init_run(extra_args=['--acceptance', acceptance])

        unmet_results = json.dumps(
            [
                {
                    'group': 'g1',
                    'read': ['docs/a.md'],
                    'findings': [],
                    'acceptance': [
                        {'id': 'A1', 'status': 'unmet', 'source': 'docs/a.md:1'}
                    ],
                }
            ]
        )
        for pass_index, expected_action in (
            (1, 'fix'),
            (2, 'fix'),
            (3, 'stop_budget_exhausted'),
        ):
            with self.subTest(pass_index=pass_index):
                code, _, stderr = run_flow(
                    ['prepare-round', '--run-dir', str(self.run_dir)]
                )
                self.assertEqual(code, 0, stderr)
                code, ingested, stderr = run_flow(
                    [
                        'ingest-round',
                        '--run-dir',
                        str(self.run_dir),
                        '--results',
                        unmet_results,
                    ]
                )
                self.assertEqual(code, 0, stderr)
                self.assertEqual(ingested['action'], expected_action)
                self.assertEqual([item['id'] for item in ingested['unmet']], ['A1'])

    def _render_manifest_group(self, manifest_path, group_id):
        manifest_script = SCRIPT.with_name('review-manifest.py')
        process = subprocess.run(
            [
                sys.executable,
                str(manifest_script),
                'render',
                '--manifest',
                str(manifest_path),
                '--group',
                group_id,
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(process.stdout)

    def test_blocked_part_of_spanning_criterion_retries_when_other_group_met_it(self):
        for index in range(25):
            self.write_manifest_doc(f'docs/file_{index:02d}.md', f'Doc {index}')
        acceptance = [
            {
                'id': 'A1',
                'text': 'Check both ends',
                'source': 'spec',
                'paths': ['docs/file_00.md', 'docs/file_24.md'],
            }
        ]
        code, _, stderr = self.init_run(
            extra_args=['--acceptance', json.dumps(acceptance)]
        )
        self.assertEqual(code, 0, stderr)
        code, prepared, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (prepared, stderr))
        packets = {
            dispatch['group']: self._render_manifest_group(
                prepared['manifest_path'], dispatch['group']
            )
            for dispatch in prepared['dispatches']
        }
        owners = [
            gid
            for gid, packet in packets.items()
            if 'A1' in [criterion['id'] for criterion in packet['criteria']]
        ]
        self.assertEqual(len(owners), 2)
        statuses = {
            owners[0]: {'id': 'A1', 'status': 'proven by test'},
            owners[1]: {'id': 'A1', 'status': 'blocked', 'reason': 'log unreadable'},
        }
        results = [
            {
                'group': gid,
                'read': packet['assigned_paths'],
                'findings': [],
                'acceptance': [statuses[gid]] if gid in statuses else [],
            }
            for gid, packet in packets.items()
        ]
        code, ingested, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(results),
            ]
        )
        self.assertEqual(code, 0, (ingested, stderr))
        self.assertEqual(ingested['action'], 'retry_acceptance')

    def test_manifest_acceptance_bindings_and_carried_evidence_across_rounds(self):
        for index in range(25):
            self.write_manifest_doc(f'docs/file_{index:02d}.md', f'Doc {index}')
        acceptance = json.dumps(
            [
                {'id': 'A1', 'text': 'Check g1', 'source': 'spec', 'group': 'g1'},
                {
                    'id': 'A2',
                    'text': 'Check file 24',
                    'source': 'spec',
                    'paths': ['docs/file_24.md'],
                },
                {
                    'id': 'A3',
                    'text': 'Check carried',
                    'source': 'spec',
                    'evidence': ['tests/test_a.py::test_ok'],
                },
            ]
        )
        code, init_data, stderr = self.init_run(extra_args=['--acceptance', acceptance])
        self.assertEqual(code, 0, (init_data, stderr))

        code, round_one, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (round_one, stderr))
        self.assertEqual(round_one['mode'], 'manifest')
        rendered_one = {
            dispatch['group']: self._render_manifest_group(
                round_one['manifest_path'], dispatch['group']
            )
            for dispatch in round_one['dispatches']
        }
        owner_of_a2 = next(
            gid
            for gid, pkt in rendered_one.items()
            if 'docs/file_24.md' in pkt['assigned_paths']
        )
        self.assertIn('A1', [c['id'] for c in rendered_one['g1']['criteria']])
        self.assertIn('A2', [c['id'] for c in rendered_one[owner_of_a2]['criteria']])
        self.assertIn('A3', [c['id'] for c in rendered_one['g1']['criteria']])
        self.assertTrue(
            all(not pkt['carried_evidence'] for pkt in rendered_one.values())
        )

        round_one_results = []
        for dispatch in round_one['dispatches']:
            gid = dispatch['group']
            pkt = rendered_one[gid]
            round_one_results.append(
                {
                    'group': gid,
                    'read': pkt['assigned_paths'],
                    'findings': [],
                    'acceptance': [
                        {'id': c['id'], 'status': 'proven by test'}
                        for c in pkt['criteria']
                    ],
                }
            )
        code, ingest_one, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(round_one_results),
            ]
        )
        self.assertEqual(code, 0, (ingest_one, stderr))
        self.assertEqual(ingest_one['action'], 'checks_and_ready')

        code, round_two, stderr = run_flow(
            [
                'prepare-round',
                '--run-dir',
                str(self.run_dir),
                '--round-kind',
                'post-exit-correctness',
            ]
        )
        self.assertEqual(code, 0, (round_two, stderr))
        rendered_two = {
            dispatch['group']: self._render_manifest_group(
                round_two['manifest_path'], dispatch['group']
            )
            for dispatch in round_two['dispatches']
        }
        for dispatch in round_two['dispatches']:
            gid = dispatch['group']
            pkt = rendered_two[gid]
            self.assertEqual([c['id'] for c in pkt['carried_evidence']], ['A3'])
            self.assertNotIn('A3', [c['id'] for c in pkt['criteria']])
            flow_pkt = json.loads(
                Path(dispatch['packet_path']).read_text(encoding='utf-8')
            )
            self.assertEqual([c['id'] for c in flow_pkt['carried_evidence']], ['A3'])
            self.assertEqual(
                [c['id'] for c in flow_pkt['acceptance']],
                [c['id'] for c in pkt['criteria']],
            )

        round_two_results = [
            {
                'group': dispatch['group'],
                'read': rendered_two[dispatch['group']]['assigned_paths'],
                'findings': [],
                'acceptance': [
                    {'id': c['id'], 'status': 'met, untested'}
                    for c in rendered_two[dispatch['group']]['criteria']
                ],
            }
            for dispatch in round_two['dispatches']
        ]
        code, ingest_two, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(round_two_results),
            ]
        )
        self.assertEqual(code, 0, (ingest_two, stderr))
        self.assertEqual(ingest_two['action'], 'checks_and_ready')

        code, round_three, stderr = run_flow(
            [
                'prepare-round',
                '--run-dir',
                str(self.run_dir),
                '--round-kind',
                'final-style',
            ]
        )
        self.assertEqual(code, 0, (round_three, stderr))
        rendered_three = self._render_manifest_group(
            round_three['manifest_path'], round_three['dispatches'][0]['group']
        )
        self.assertEqual(rendered_three['criteria'], [])
        evidence_by_id = {
            c['id']: c['evidence'] for c in rendered_three['carried_evidence']
        }
        self.assertEqual(
            evidence_by_id,
            {
                'A1': ['prior: A1'],
                'A2': ['prior: A2'],
                'A3': ['tests/test_a.py::test_ok'],
            },
        )
        round_three_results = [
            {
                'group': dispatch['group'],
                'read': self._render_manifest_group(
                    round_three['manifest_path'], dispatch['group']
                )['assigned_paths'],
                'findings': [],
                'acceptance': [],
            }
            for dispatch in round_three['dispatches']
        ]
        code, ingest_three, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(round_three_results),
            ]
        )
        self.assertEqual(code, 0, (ingest_three, stderr))
        self.assertEqual(ingest_three['action'], 'checks_and_ready')

    def prepare_first_round(self, paths=(), acceptance=(), lines_per_file=1):
        body_suffix = ''.join(f'line {n}\n' for n in range(lines_per_file))
        for path in paths:
            self.write(path, f'# {path}\n{body_suffix}')
        code, data, stderr = self.init_run(
            extra_args=['--acceptance', json.dumps(list(acceptance))]
        )
        self.assertEqual(code, 0, (data, stderr))
        return run_flow(['prepare-round', '--run-dir', str(self.run_dir)])

    def test_prepare_round_fans_out_criterion_spanning_groups(self):
        for index in range(25):
            self.write_manifest_doc(f'docs/file_{index:02d}.md', f'Doc {index}')
        code, data, stderr = self.prepare_first_round(
            acceptance=[
                {
                    'id': 'A7',
                    'text': 'Spans groups',
                    'source': 'spec',
                    'paths': ['docs/file_00.md', 'docs/file_24.md'],
                }
            ]
        )
        self.assertEqual(code, 0, (data, stderr))
        packets = self.dispatched_packets(data)
        self.assertEqual(len(packets), 2)
        for pkt in packets:
            self.assertEqual([c['id'] for c in pkt['acceptance']], ['A7'])

        # Cross-group consolidation: one group proves it while the other marks not reached -> met!
        ingest_code, ingested, ingest_err = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': packets[0]['assigned_paths'],
                            'findings': [],
                            'acceptance': [
                                {
                                    'id': 'A7',
                                    'status': 'proven by test',
                                    'method': 'test-inspection',
                                    'source': 'tests/a.py:1',
                                }
                            ],
                        },
                        {
                            'group': 'g2',
                            'read': packets[1]['assigned_paths'],
                            'findings': [],
                            'acceptance': [
                                {
                                    'id': 'A7',
                                    'status': 'not reached',
                                    'method': 'manual',
                                    'source': 'outside g2',
                                }
                            ],
                        },
                    ]
                ),
            ]
        )
        self.assertEqual(ingest_code, 0, (ingested, ingest_err))
        self.assertEqual(ingested['action'], 'checks_and_ready')

    def test_prepare_round_binds_unmatched_paths_and_unbound_criteria_to_active_groups(
        self,
    ):
        self.write('docs/a.md', '# A\n')
        for name, binding in {
            'paths': {'paths': ['docs/missing.md']},
            'group': {'group': 'g9'},
            'unbound': {},
        }.items():
            with self.subTest(binding=name):
                shutil.rmtree(self.run_dir, ignore_errors=True)
                code, data, stderr = self.prepare_first_round(
                    acceptance=[
                        {
                            'id': 'A8',
                            'text': 'Fallback bound',
                            'source': 'spec',
                            **binding,
                        }
                    ]
                )
                self.assertEqual(code, 0, (data, stderr))
                packets = self.dispatched_packets(data)
                self.assertEqual([c['id'] for c in packets[0]['acceptance']], ['A8'])

    def test_fast_path_carried_evidence_on_post_exit_correctness(self):
        self.write('docs/a.md', '# A\n')
        acceptance = json.dumps(
            [
                {'id': 'A1', 'text': 'Must work', 'source': 'spec', 'group': 'g1'},
                {
                    'id': 'A2',
                    'text': 'Already proven',
                    'source': 'spec',
                    'evidence': ['prior: A2'],
                },
            ]
        )
        self.init_run(extra_args=['--acceptance', acceptance])

        code, round_one, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, stderr)
        pkt_one = json.loads(
            Path(round_one['dispatches'][0]['packet_path']).read_text(encoding='utf-8')
        )
        self.assertEqual([c['id'] for c in pkt_one['acceptance']], ['A1', 'A2'])
        self.assertEqual(pkt_one['carried_evidence'], [])

        code, ingest_one, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': ['docs/a.md'],
                            'findings': [],
                            'acceptance': [
                                {'id': 'A1', 'status': 'met, untested'},
                                {'id': 'A2', 'status': 'proven by test'},
                            ],
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(ingest_one['action'], 'checks_and_ready')

        code, round_two, stderr = run_flow(
            [
                'prepare-round',
                '--run-dir',
                str(self.run_dir),
                '--round-kind',
                'post-exit-correctness',
            ]
        )
        self.assertEqual(code, 0, stderr)
        pkt_two = json.loads(
            Path(round_two['dispatches'][0]['packet_path']).read_text(encoding='utf-8')
        )
        self.assertEqual([c['id'] for c in pkt_two['acceptance']], ['A1'])
        self.assertEqual([c['id'] for c in pkt_two['carried_evidence']], ['A2'])

        code, ingest_two, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': ['docs/a.md'],
                            'findings': [],
                            'acceptance': [{'id': 'A1', 'status': 'met, untested'}],
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(ingest_two['action'], 'checks_and_ready')

    def start_fix_rounds(self, paths, acceptance=(), lines_per_file=1):
        code, data, stderr = self.prepare_first_round(
            paths, acceptance, lines_per_file=lines_per_file
        )
        self.assertEqual(code, 0, (data, stderr))
        return data

    def record_fix(self, *extra_args):
        code, data, stderr = run_flow(
            ['record-fixes', '--run-dir', str(self.run_dir), *extra_args]
        )
        self.assertEqual(code, 0, (data, stderr))

    def prepare_follow_up(self, *extra_args):
        return run_flow(
            [
                'prepare-round',
                '--run-dir',
                str(self.run_dir),
                '--round-kind',
                'post-exit-correctness',
                *extra_args,
            ]
        )

    def dispatched_packets(self, prepared):
        return [
            json.loads(Path(dispatch['packet_path']).read_text(encoding='utf-8'))
            for dispatch in prepared['dispatches']
        ]

    def dispatched_paths(self, prepared):
        return sorted(
            path
            for packet in self.dispatched_packets(prepared)
            for path in packet['assigned_paths']
        )

    def test_follow_up_round_scopes_to_cumulative_fix_changed_files(self):
        self.start_fix_rounds(['docs/a.md', 'docs/b.md', 'docs/c.md', 'docs/d.md'])
        self.record_fix('--changed-files', json.dumps(['docs/a.md']))
        code, round_two, stderr = self.prepare_follow_up()
        self.assertEqual(code, 0, (round_two, stderr))
        self.assertEqual(round_two['scope_source'], 'fix-changed')
        self.assertEqual(self.dispatched_paths(round_two), ['docs/a.md'])

        self.write('docs/e.md', '# E\n')
        self.record_fix(
            '--changed-files',
            json.dumps(['docs/b.md']),
            '--added',
            json.dumps({'docs/e.md': 'added during fix'}),
        )
        code, round_three, stderr = self.prepare_follow_up()
        self.assertEqual(code, 0, (round_three, stderr))
        self.assertEqual(round_three['scope_source'], 'fix-changed')
        self.assertEqual(
            self.dispatched_paths(round_three),
            ['docs/a.md', 'docs/b.md', 'docs/e.md'],
        )

    def test_follow_up_round_full_scope_flag_restores_full_scope(self):
        self.start_fix_rounds(['docs/a.md', 'docs/b.md', 'docs/c.md'])
        self.record_fix('--changed-files', json.dumps(['docs/a.md']))
        code, prepared, stderr = self.prepare_follow_up('--full-scope')
        self.assertEqual(code, 0, (prepared, stderr))
        self.assertEqual(prepared['scope_source'], 'full-scope')
        self.assertEqual(
            self.dispatched_paths(prepared), ['docs/a.md', 'docs/b.md', 'docs/c.md']
        )

    def test_follow_up_round_without_fix_record_keeps_full_scope(self):
        self.start_fix_rounds(['docs/a.md', 'docs/b.md'])
        self.record_fix()
        code, prepared, stderr = self.prepare_follow_up()
        self.assertEqual(code, 0, (prepared, stderr))
        self.assertEqual(prepared['scope_source'], 'empty-fix-record')
        self.assertEqual(self.dispatched_paths(prepared), ['docs/a.md', 'docs/b.md'])

    def test_changed_since_last_replaces_fix_scope_and_carries_outside_criteria(self):
        self.start_fix_rounds(
            ['docs/a.md', 'docs/b.md', 'docs/c.md'],
            [{'id': 'A1', 'text': 'A', 'source': 'spec', 'paths': ['docs/a.md']}],
        )
        self.record_fix('--changed-files', json.dumps(['docs/a.md']))
        code, prepared, stderr = self.prepare_follow_up(
            '--changed-since-last', json.dumps(['docs/c.md'])
        )
        self.assertEqual(code, 0, (prepared, stderr))
        self.assertEqual(prepared['scope_source'], 'changed-since-last')
        self.assertEqual(self.dispatched_paths(prepared), ['docs/c.md'])
        packet = self.dispatched_packets(prepared)[0]
        self.assertEqual(packet['acceptance'], [])
        self.assertEqual(
            [(c['id'], c['evidence']) for c in packet['carried_evidence']],
            [('A1', ['prior: A1'])],
        )

    def test_changed_since_last_with_full_scope_errors(self):
        self.start_fix_rounds(['docs/a.md', 'docs/b.md'])
        self.record_fix('--changed-files', json.dumps(['docs/a.md']))
        code, data, stderr = self.prepare_follow_up(
            '--full-scope', '--changed-since-last', json.dumps(['docs/a.md'])
        )
        self.assertEqual(code, 2, (data, stderr))
        self.assertIn('--full-scope', data['error'])
        self.assertIn('--changed-since-last', data['error'])

    def test_narrowed_round_carries_criteria_outside_its_scope_as_evidence(self):
        paths = [f'docs/file_{index:02d}.md' for index in range(25)]
        round_one = self.start_fix_rounds(
            paths,
            [
                {'id': 'A1', 'text': 'Paths', 'source': 'spec', 'paths': [paths[24]]},
                {'id': 'A2', 'text': 'Group', 'source': 'spec', 'group': 'g2'},
                {
                    'id': 'A3',
                    'text': 'Recorded',
                    'source': 'spec',
                    'evidence': ['tests/test_a.py::test_ok'],
                },
                {'id': 'A4', 'text': 'Inside', 'source': 'spec', 'paths': [paths[0]]},
            ],
            lines_per_file=25,
        )
        self.assertEqual(
            [dispatch['group'] for dispatch in round_one['dispatches']], ['g1', 'g2']
        )
        self.record_fix('--changed-files', json.dumps([paths[0]]))
        code, prepared, stderr = self.prepare_follow_up()
        self.assertEqual(code, 0, (prepared, stderr))
        self.assertEqual(self.dispatched_paths(prepared), [paths[0]])
        packet = self.dispatched_packets(prepared)[0]
        self.assertEqual([c['id'] for c in packet['acceptance']], ['A4'])
        self.assertEqual(
            {c['id']: c['evidence'] for c in packet['carried_evidence']},
            {
                'A1': ['prior: A1'],
                'A2': ['prior: A2'],
                'A3': ['tests/test_a.py::test_ok'],
            },
        )

    def test_narrowed_round_resolves_group_binding_by_its_recorded_paths(self):
        paths = [f'docs/file_{index:02d}.md' for index in range(25)]
        round_one = self.start_fix_rounds(
            paths,
            [
                {'id': 'A1', 'text': 'Outside', 'source': 'spec', 'group': 'g1'},
                {'id': 'A2', 'text': 'Inside', 'source': 'spec', 'group': 'g2'},
            ],
            lines_per_file=25,
        )
        self.assertEqual(
            [dispatch['group'] for dispatch in round_one['dispatches']], ['g1', 'g2']
        )
        self.record_fix('--changed-files', json.dumps([paths[24]]))
        code, prepared, stderr = self.prepare_follow_up()
        self.assertEqual(code, 0, (prepared, stderr))
        self.assertEqual(
            [dispatch['group'] for dispatch in prepared['dispatches']], ['g1']
        )
        self.assertEqual(self.dispatched_paths(prepared), [paths[24]])
        packet = self.dispatched_packets(prepared)[0]
        self.assertEqual([c['id'] for c in packet['acceptance']], ['A2'])
        self.assertEqual(
            [(c['id'], c['evidence']) for c in packet['carried_evidence']],
            [('A1', ['prior: A1'])],
        )

    def test_follow_up_round_scopes_to_every_record_fixes_call(self):
        self.start_fix_rounds(['docs/a.md', 'docs/b.md', 'docs/c.md'])
        self.record_fix('--changed-files', json.dumps(['docs/a.md']))
        self.record_fix('--changed-files', json.dumps(['docs/b.md']))
        self.record_fix('--dispositions', '[]')
        code, prepared, stderr = self.prepare_follow_up()
        self.assertEqual(code, 0, (prepared, stderr))
        self.assertEqual(prepared['scope_source'], 'fix-changed')
        self.assertEqual(self.dispatched_paths(prepared), ['docs/a.md', 'docs/b.md'])

    def test_final_style_round_scopes_to_fix_changed_files(self):
        self.start_fix_rounds(['docs/a.md', 'docs/b.md', 'docs/c.md'])
        self.record_fix('--changed-files', json.dumps(['docs/a.md', 'docs/c.md']))
        code, prepared, stderr = run_flow(
            [
                'prepare-round',
                '--run-dir',
                str(self.run_dir),
                '--round-kind',
                'final-style',
            ]
        )
        self.assertEqual(code, 0, (prepared, stderr))
        self.assertEqual(prepared['scope_source'], 'fix-changed')
        self.assertEqual(self.dispatched_paths(prepared), ['docs/a.md', 'docs/c.md'])

    def test_narrowed_round_fans_out_criterion_spanning_its_groups(self):
        self.start_fix_rounds(
            ['docs/a.md', 'notes/b.md', 'notes/c.md'],
            [
                {
                    'id': 'A1',
                    'text': 'Spans',
                    'source': 'spec',
                    'paths': ['docs/a.md', 'notes/b.md'],
                }
            ],
        )
        self.write('docs/a.md', ''.join(f'line {n}\n' for n in range(3100)))
        self.record_fix('--changed-files', json.dumps(['docs/a.md', 'notes/b.md']))
        code, data, stderr = self.prepare_follow_up()
        self.assertEqual(code, 0, (data, stderr))
        packets = self.dispatched_packets(data)
        self.assertEqual(len(packets), 2)
        for pkt in packets:
            self.assertEqual([c['id'] for c in pkt['acceptance']], ['A1'])

    def test_narrowed_round_regrouped_group_binding_still_dispatches(self):
        self.start_fix_rounds(
            ['docs/a.md', 'docs/b.md'],
            [{'id': 'A1', 'text': 'Group', 'source': 'spec', 'group': 'g1'}],
        )
        self.write('docs/a.md', ''.join(f'line {n}\n' for n in range(3100)))
        self.record_fix('--changed-files', json.dumps(['docs/a.md', 'docs/b.md']))
        code, data, stderr = self.prepare_follow_up()
        self.assertEqual(code, 0, (data, stderr))
        packets = self.dispatched_packets(data)
        self.assertEqual(len(packets), 2)
        for pkt in packets:
            self.assertEqual([c['id'] for c in pkt['acceptance']], ['A1'])

        code, full_scope, stderr = self.prepare_follow_up('--full-scope')
        self.assertEqual(code, 0, (full_scope, stderr))
        self.assertEqual(
            [dispatch['group'] for dispatch in full_scope['dispatches']], ['g1', 'g2']
        )

    def test_narrowed_round_skips_group_paths_of_invalidated_round(self):
        self.start_fix_rounds(
            ['docs/a.md', 'docs/b.md'],
            [{'id': 'A1', 'text': 'Group', 'source': 'spec', 'group': 'g1'}],
        )
        self.write('docs/a.md', ''.join(f'line {n}\n' for n in range(3100)))
        ok_results = json.dumps(
            [
                {
                    'group': 'g1',
                    'read': ['docs/a.md', 'docs/b.md'],
                    'findings': [],
                    'acceptance': [],
                }
            ]
        )
        code, ingested, stderr = run_flow(
            ['ingest-round', '--run-dir', str(self.run_dir), '--results', ok_results]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(ingested['action'], 'mutation_detected')

        code, rerun, stderr = run_flow(
            [
                'prepare-round',
                '--run-dir',
                str(self.run_dir),
                '--round-kind',
                'initial-correctness',
            ]
        )
        self.assertEqual(code, 0, (rerun, stderr))
        self.assertEqual(
            [dispatch['group'] for dispatch in rerun['dispatches']], ['g1', 'g2']
        )
        self.record_fix('--changed-files', json.dumps(['docs/a.md', 'docs/b.md']))
        code, prepared, stderr = self.prepare_follow_up()
        self.assertEqual(code, 0, (prepared, stderr))
        self.assertEqual(prepared['scope_source'], 'fix-changed')
        self.assertEqual(
            {
                packet['assigned_paths'][0]: [c['id'] for c in packet['acceptance']]
                for packet in self.dispatched_packets(prepared)
            },
            {'docs/a.md': ['A1'], 'docs/b.md': []},
        )

    def test_narrowed_round_binds_group_of_round_invalidated_without_rerun(self):
        self.start_fix_rounds(
            ['docs/a.md', 'docs/b.md'],
            [{'id': 'A1', 'text': 'Group', 'source': 'spec', 'group': 'g1'}],
        )
        self.write('docs/a.md', 'changed\n')
        ok_results = json.dumps(
            [
                {
                    'group': 'g1',
                    'read': ['docs/a.md', 'docs/b.md'],
                    'findings': [],
                    'acceptance': [],
                }
            ]
        )
        code, ingested, stderr = run_flow(
            ['ingest-round', '--run-dir', str(self.run_dir), '--results', ok_results]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(ingested['action'], 'mutation_detected')

        code, prepared, stderr = self.prepare_follow_up(
            '--changed-since-last', json.dumps(['docs/a.md', 'docs/b.md'])
        )
        self.assertEqual(code, 0, (prepared, stderr))
        self.assertEqual(prepared['scope_source'], 'changed-since-last')
        self.assertEqual(
            [dispatch['group'] for dispatch in prepared['dispatches']], ['g1']
        )
        packet = self.dispatched_packets(prepared)[0]
        self.assertEqual([c['id'] for c in packet['acceptance']], ['A1'])
        self.assertEqual(packet['carried_evidence'], [])

    def test_narrowed_round_handles_regrouped_and_spanning_criteria(self):
        self.start_fix_rounds(
            ['docs/a.md', 'docs/b.md'],
            [
                {'id': 'A1', 'text': 'Group', 'source': 'spec', 'group': 'g1'},
                {
                    'id': 'A2',
                    'text': 'Paths',
                    'source': 'spec',
                    'paths': ['docs/a.md', 'docs/b.md'],
                },
            ],
        )
        self.write('docs/a.md', ''.join(f'line {n}\n' for n in range(3100)))
        self.record_fix('--changed-files', json.dumps(['docs/a.md', 'docs/b.md']))
        code, data, stderr = self.prepare_follow_up()
        self.assertEqual(code, 0, (data, stderr))
        packets = self.dispatched_packets(data)
        self.assertEqual(len(packets), 2)
        for pkt in packets:
            self.assertEqual([c['id'] for c in pkt['acceptance']], ['A1', 'A2'])

    def test_follow_up_round_narrows_state_written_before_fix_changed_files(self):
        paths = [f'docs/file_{index:02d}.md' for index in range(25)]
        self.start_fix_rounds(
            paths,
            [{'id': 'A1', 'text': 'Group', 'source': 'spec', 'group': 'g2'}],
            lines_per_file=25,
        )
        self.record_fix('--changed-files', json.dumps([paths[24]]))
        state_path = self.run_dir / 'flow-state.json'
        state = json.loads(state_path.read_text(encoding='utf-8'))
        del state['fix_changed_files']
        self.assertEqual(state['last_fix_changed_files'], [paths[24]])
        for record in state['rounds'].values():
            del record['scope_source']
        state_path.write_text(json.dumps(state), encoding='utf-8')

        code, prepared, stderr = self.prepare_follow_up()
        self.assertEqual(code, 0, (prepared, stderr))
        self.assertEqual(prepared['scope_source'], 'fix-changed')
        self.assertEqual(self.dispatched_paths(prepared), [paths[24]])
        packet = self.dispatched_packets(prepared)[0]
        self.assertEqual([c['id'] for c in packet['acceptance']], ['A1'])

    def test_narrowed_round_carries_unbound_criterion_as_evidence(self):
        self.write('docs/a.md', '# A\n')
        self.write('docs/b.md', '# B\n')
        code, data, stderr = self.init_run(
            extra_args=[
                '--acceptance',
                json.dumps([{'id': 'A1', 'text': 'Unbound', 'source': 'spec'}]),
            ]
        )
        self.assertEqual(code, 0, (data, stderr))
        self.record_fix('--changed-files', json.dumps(['docs/a.md']))
        code, data, stderr = self.prepare_follow_up()
        self.assertEqual(code, 0, (data, stderr))
        packet = self.dispatched_packets(data)[0]
        self.assertEqual([c['id'] for c in packet['carried_evidence']], ['A1'])

    def test_fix_changed_path_outside_eligible_scope_errors(self):
        self.start_fix_rounds(['docs/a.md', 'docs/b.md'])
        self.record_fix('--changed-files', json.dumps(['docs/a.md', 'docs/zz.md']))
        code, data, stderr = self.prepare_follow_up()
        self.assertEqual(code, 2, (data, stderr))
        self.assertIn('outside eligible scope', data['error'])
        self.assertIn('docs/zz.md', data['error'])
        self.assertIn('--added', data['error'])
        self.assertIn('--full-scope', data['error'])
        state = json.loads(
            (self.run_dir / 'flow-state.json').read_text(encoding='utf-8')
        )
        self.assertEqual(state['round'], 1)

    def test_initial_correctness_round_ignores_fix_record(self):
        self.start_fix_rounds(['docs/a.md', 'docs/b.md'])
        self.record_fix('--changed-files', json.dumps(['docs/a.md']))
        code, prepared, stderr = run_flow(
            [
                'prepare-round',
                '--run-dir',
                str(self.run_dir),
                '--round-kind',
                'initial-correctness',
            ]
        )
        self.assertEqual(code, 0, (prepared, stderr))
        self.assertEqual(prepared['scope_source'], 'full-scope')
        self.assertEqual(self.dispatched_paths(prepared), ['docs/a.md', 'docs/b.md'])

    def test_skipped_style_gate_tool_proceeds_to_dispatch(self):
        unborn = self.root / 'unborn-go'
        unborn.mkdir()
        subprocess.run(
            ['git', '-C', str(unborn), 'init', '-q'],
            check=True,
            capture_output=True,
        )
        (unborn / 'main.go').write_text('package main\n', encoding='utf-8')
        (unborn / '.golangci.yml').write_text('version: "2"\n', encoding='utf-8')
        vendor_bin = unborn / 'vendor' / 'bin'
        vendor_bin.mkdir(parents=True)
        for binary in ('goimports', 'golangci-lint'):
            tool_path = vendor_bin / binary
            tool_path.write_text('#!/bin/sh\nexit 0\n', encoding='utf-8')
            os.chmod(tool_path, 0o755)
        subprocess.run(
            ['git', '-C', str(unborn), 'add', 'main.go'],
            check=True,
            capture_output=True,
        )

        code, init_data, stderr = self.init_run(
            extra_args=['--scope', 'main.go'], repo=unborn
        )
        self.assertEqual(code, 0, (init_data, stderr))

        code, prepared, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (prepared, stderr))
        self.assertEqual(prepared['action'], 'dispatch')
        gate_report = json.loads(
            (self.run_dir / 'style-gate.json').read_text(encoding='utf-8')
        )
        tools = {
            t['tool']: t for rec in gate_report['files'] for t in rec.get('tools', [])
        }
        self.assertIn('golangci-lint', tools)
        self.assertTrue(tools['golangci-lint']['skipped'])
        self.assertIsNone(tools['golangci-lint']['exit_status'])
        self.assertIsNone(tools['golangci-lint']['diagnostics'])

    def test_unhashable_and_invalid_json_boundaries_exit_two(self):
        self.setup_two_findings_round()

        bad_ingest_cases = [
            {
                'group': 'g1',
                'read': ['docs/a.md', 'docs/b.md'],
                'findings': [],
                'acceptance': [{'id': 'A1', 'status': ['unmet']}],
            },
            {
                'group': 'g1',
                'read': ['docs/a.md', 'docs/b.md'],
                'findings': [],
                'acceptance': [{'id': 'A1', 'status': {'status': 'unmet'}}],
            },
            {
                'group': 'g1',
                'read': ['docs/a.md', 'docs/b.md'],
                'findings': [{'id': ['F1'], 'severity': 'Minor', 'summary': 'bad'}],
                'acceptance': [],
            },
            {
                'group': 'g1',
                'read': ['docs/a.md', 'docs/b.md'],
                'findings': [
                    {'id': {'id': 'F1'}, 'severity': 'Minor', 'summary': 'bad'}
                ],
                'acceptance': [],
            },
            {
                'group': 'g1',
                'read': ['docs/a.md', 'docs/b.md'],
                'findings': [{'id': 1.5, 'severity': 'Minor', 'summary': 'bad'}],
                'acceptance': [],
            },
        ]
        for case in bad_ingest_cases:
            with self.subTest(ingest_case=case):
                code, data, stderr = run_flow(
                    [
                        'ingest-round',
                        '--run-dir',
                        str(self.run_dir),
                        '--results',
                        json.dumps([case]),
                    ]
                )
                self.assertEqual(code, 2, (data, stderr))
                self.assertNotIn('Traceback', stderr)
                self.assertIn('error', data)

        for bad_classification in (['mechanical'], {'kind': 'mechanical'}):
            with self.subTest(classification=bad_classification):
                code, data, stderr = run_flow(
                    [
                        'record-fixes',
                        '--run-dir',
                        str(self.run_dir),
                        '--dispositions',
                        json.dumps(
                            [{'id': 'F1', 'classification': bad_classification}]
                        ),
                    ]
                )
                self.assertEqual(code, 2, (data, stderr))
                self.assertNotIn('Traceback', stderr)
                self.assertIn('error', data)

    def test_init_rejects_unknown_harness(self):
        self.write('docs/a.md', '# A\n')
        code, bad_harness, stderr = run_flow(
            [
                'init',
                '--repo',
                str(self.repo),
                '--harness',
                'unknown-harness',
                '--run-dir',
                str(self.root / 'run-bad-harness'),
            ]
        )
        self.assertEqual(code, 2, (bad_harness, stderr))
        self.assertIn('unknown harness', bad_harness['error'])

    def test_init_excludes_openspec_archive(self):
        self.write('docs/a.md', '# A\n')
        self.write('openspec/changes/archive/2026-01-01-old/proposal.md', '# Old\n')

        code, data, stderr = self.init_run()
        self.assertEqual(code, 0, (data, stderr))
        self.assertEqual(data['round_scope'], ['docs/a.md'])
        self.assertEqual(
            data['terminal_evidence'],
            ['openspec/changes/archive/2026-01-01-old/proposal.md'],
        )
        self.assertEqual(
            data['excluded'],
            ['openspec/changes/archive/2026-01-01-old/proposal.md'],
        )

    def test_ingest_round_explicit_finding_id_avoids_duplicate_auto_ids(self):
        self.write('docs/a.md', '# A\n')
        self.init_run()
        run_flow(['prepare-round', '--run-dir', str(self.run_dir)])

        results = [
            {
                'group': 'g1',
                'read': ['docs/a.md'],
                'findings': [
                    {
                        'severity': 'Minor',
                        'file': 'docs/a.md',
                        'line': 1,
                        'summary': 'First omitted id',
                    },
                    {
                        'severity': 'Minor',
                        'file': 'docs/a.md',
                        'line': 2,
                        'summary': 'Second omitted id',
                    },
                    {
                        'id': 'F2',
                        'severity': 'Major',
                        'file': 'docs/a.md',
                        'line': 3,
                        'summary': 'Explicit F2',
                    },
                ],
                'acceptance': [],
            }
        ]
        code, ingested, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(results),
            ]
        )
        self.assertEqual(code, 0, (ingested, stderr))
        dispositions = json.loads(
            (self.run_dir / 'dispositions.json').read_text(encoding='utf-8')
        )
        recorded_ids = [finding['id'] for finding in dispositions['findings']]
        self.assertEqual(recorded_ids, ['F1', 'F3', 'F2'])
        self.assertEqual(len(set(recorded_ids)), 3)

    def test_ingest_round_rejects_duplicate_explicit_finding_ids(self):
        self.write('docs/a.md', '# A\n')
        self.init_run()
        run_flow(['prepare-round', '--run-dir', str(self.run_dir)])

        same_round_duplicate = [
            {
                'group': 'g1',
                'read': ['docs/a.md'],
                'findings': [
                    {
                        'id': 'F1',
                        'severity': 'Minor',
                        'file': 'docs/a.md',
                        'line': 1,
                        'summary': 'First F1',
                    },
                    {
                        'id': 'F1',
                        'severity': 'Minor',
                        'file': 'docs/a.md',
                        'line': 2,
                        'summary': 'Duplicate F1',
                    },
                ],
                'acceptance': [],
            }
        ]
        code, same_round_error, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(same_round_duplicate),
            ]
        )
        self.assertEqual(code, 2, (same_round_error, stderr))
        self.assertIn('duplicate finding id', same_round_error['error'])

        round_one_results = [
            {
                'group': 'g1',
                'read': ['docs/a.md'],
                'findings': [
                    {
                        'id': 'F2',
                        'severity': 'Minor',
                        'file': 'docs/a.md',
                        'line': 1,
                        'summary': 'Explicit F2',
                    },
                ],
                'acceptance': [],
            }
        ]
        code, round_one_ingest, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(round_one_results),
            ]
        )
        self.assertEqual(code, 0, (round_one_ingest, stderr))

        code, round_two_prep, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (round_two_prep, stderr))
        code, cross_round_error, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(round_one_results),
            ]
        )
        self.assertEqual(code, 2, (cross_round_error, stderr))
        self.assertIn('already exists', cross_round_error['error'])

    def test_ingest_round_at_round_zero_exits_two(self):
        self.write('docs/a.md', '# A\n')
        self.init_run()
        code, data, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                '[]',
            ]
        )
        self.assertEqual(code, 2, (data, stderr))
        self.assertIn('no active round', data['error'])

    def test_record_fixes_added_path_advances_into_next_prepare_round(self):
        self.setup_two_findings_round()
        self.write('docs/c.md', '# C\n')

        updates = [
            {'id': 'F1', 'classification': 'mechanical', 'disposition': 'fixed'},
            {'id': 'F2', 'classification': 'mechanical', 'disposition': 'fixed'},
        ]
        code, recorded, stderr = run_flow(
            [
                'record-fixes',
                '--run-dir',
                str(self.run_dir),
                '--dispositions',
                json.dumps(updates),
                '--added',
                json.dumps({'docs/c.md': 'added during fix'}),
                '--changed-files',
                json.dumps(['docs/a.md', 'docs/b.md', 'docs/c.md']),
            ]
        )
        self.assertEqual(code, 0, (recorded, stderr))
        self.assertEqual(recorded['action'], 'checks_and_prepare_final')

        code, prepared, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (prepared, stderr))
        self.assertEqual(prepared['round'], 2)
        packet = json.loads(
            Path(prepared['dispatches'][0]['packet_path']).read_text(encoding='utf-8')
        )
        self.assertIn('docs/c.md', packet['assigned_paths'])
        self.assertIn('docs/c.md', packet['complete_scope'])

        code, ingested, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': ['docs/a.md', 'docs/b.md', 'docs/c.md'],
                            'findings': [],
                            'acceptance': [],
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (ingested, stderr))
        self.assertEqual(ingested['action'], 'checks_and_ready')

    def test_record_fixes_added_tracked_path_joins_scope_without_full_scope(self):
        self.write('docs/keep.md', '# Keep\n')
        self.git('add', 'docs/keep.md')
        self.git('commit', '-qm', 'keep')
        self.setup_two_findings_round()
        self.write('docs/keep.md', '# Keep, reconciled\n')

        updates = [
            {'id': 'F1', 'classification': 'mechanical', 'disposition': 'fixed'},
            {'id': 'F2', 'classification': 'mechanical', 'disposition': 'fixed'},
        ]
        code, recorded, stderr = run_flow(
            [
                'record-fixes',
                '--run-dir',
                str(self.run_dir),
                '--dispositions',
                json.dumps(updates),
                '--added',
                json.dumps({'docs/keep.md': 'artifact reconciliation'}),
            ]
        )
        self.assertEqual(code, 0, (recorded, stderr))
        self.assertEqual(recorded['action'], 'checks_and_prepare_final')

        code, prepared, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (prepared, stderr))
        self.assertEqual(prepared['round'], 2)
        self.assertEqual(prepared['scope_source'], 'fix-changed')
        packet = json.loads(
            Path(prepared['dispatches'][0]['packet_path']).read_text(encoding='utf-8')
        )
        self.assertEqual(packet['assigned_paths'], ['docs/keep.md'])
        self.assertIn('docs/keep.md', packet['complete_scope'])

        code, ingested, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': ['docs/keep.md'],
                            'findings': [],
                            'acceptance': [],
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (ingested, stderr))
        self.assertEqual(ingested['action'], 'checks_and_ready')

    def test_clean_git_env_strips_git_and_caller_vars_and_resolves_identity(self):
        other_repo = self.root / 'other-repo'
        other_repo.mkdir()
        subprocess.run(
            ['git', '-C', str(other_repo), 'init', '-q'],
            check=True,
            capture_output=True,
        )
        repository = load_script_module(REPOSITORY_SCRIPT, 'flow_test_repository')
        polluted = {
            'GIT_DIR': str(other_repo / '.git'),
            'GIT_WORK_TREE': str(other_repo),
            'GIT_INDEX_FILE': str(other_repo / '.git' / 'index'),
            'GIT_OBJECT_DIRECTORY': str(other_repo / '.git' / 'objects'),
            'GIT_ALTERNATE_OBJECT_DIRECTORIES': str(other_repo / '.git' / 'objects'),
            'GIT_COMMON_DIR': str(other_repo / '.git'),
            'GIT_EXTERNAL_DIFF': '/nonexistent/ext-diff',
            'GIT_DIFF_OPTS': '-U0',
            'GIT_OPTIONAL_LOCKS': '1',
            'FLOW_KEEP_VAR': 'keep',
        }
        expected_stripped = frozenset(
            {
                'GIT_DIR',
                'GIT_WORK_TREE',
                'GIT_INDEX_FILE',
                'GIT_OBJECT_DIRECTORY',
                'GIT_ALTERNATE_OBJECT_DIRECTORIES',
                'GIT_COMMON_DIR',
            }
        )
        with patch.dict(os.environ, polluted):
            cleaned = repository.clean_git_env(
                strip=('GIT_EXTERNAL_DIFF', 'GIT_DIFF_OPTS')
            )
            self.assertTrue(expected_stripped.isdisjoint(cleaned))
            self.assertNotIn('GIT_EXTERNAL_DIFF', cleaned)
            self.assertNotIn('GIT_DIFF_OPTS', cleaned)
            self.assertEqual(cleaned['GIT_OPTIONAL_LOCKS'], '0')
            self.assertEqual(cleaned['FLOW_KEEP_VAR'], 'keep')

            identity = repository.repository_identity(self.repo)
            self.assertEqual(identity['root'], str(self.repo.resolve()))
            self.assertEqual(identity['git_dir'], str((self.repo / '.git').resolve()))

    def test_prepare_round_diff_artifact_ignores_git_diff_opts(self):
        original = ''.join(f'line {number}\n' for number in range(1, 11))
        edited = (
            ''.join(f'line {number}\n' for number in range(1, 10)) + 'line 10 edited\n'
        )
        self.write('docs/notes.md', original)
        self.git('add', 'docs/notes.md')
        self.git('commit', '-qm', 'add notes')
        self.write('docs/notes.md', edited)

        code, init_out, stderr = self.init_run()
        self.assertEqual(code, 0, (init_out, stderr))
        code, clean_prep, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (clean_prep, stderr))
        clean_patch = Path(
            clean_prep['dispatches'][0]['diff_artifact']['path']
        ).read_text(encoding='utf-8')

        dirty_run_dir = self.root / 'run-dirty'
        dirty_env = {
            'GIT_DIFF_OPTS': '-U0',
            'GIT_EXTERNAL_DIFF': '/nonexistent/ext-diff',
            'GIT_LITERAL_PATHSPECS': '0',
            'GIT_GLOB_PATHSPECS': '1',
            'GIT_NOGLOB_PATHSPECS': '0',
            'GIT_ICASE_PATHSPECS': '1',
        }
        with patch.dict(os.environ, dirty_env):
            code, dirty_init, stderr = self.init_run(run_dir=dirty_run_dir)
            self.assertEqual(code, 0, (dirty_init, stderr))
            code, dirty_prep, stderr = run_flow(
                ['prepare-round', '--run-dir', str(dirty_run_dir)]
            )
            self.assertEqual(code, 0, (dirty_prep, stderr))
            dirty_patch = Path(
                dirty_prep['dispatches'][0]['diff_artifact']['path']
            ).read_text(encoding='utf-8')

        self.assertEqual(dirty_patch, clean_patch)
        self.assertIn('@@ -7,4 +7,4 @@', dirty_patch)

    def test_init_deduplicates_normalized_constraints_for_manifest_round(self):
        self.write('AGENTS.md', '# Rules\n')
        for index in range(25):
            self.write_manifest_doc(f'docs/item_{index:02d}.md', f'Item {index}')

        code, init_out, stderr = self.init_run(
            extra_args=['--constraints', json.dumps(['AGENTS.md', './AGENTS.md'])]
        )
        self.assertEqual(code, 0, (init_out, stderr))
        state = json.loads(
            (self.run_dir / 'flow-state.json').read_text(encoding='utf-8')
        )
        self.assertEqual(state['constraints'], ['AGENTS.md'])

        code, prepared, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (prepared, stderr))
        self.assertEqual(prepared['mode'], 'manifest')
        packet = json.loads(
            Path(prepared['dispatches'][0]['packet_path']).read_text(encoding='utf-8')
        )
        self.assertEqual(packet['constraints'], ['AGENTS.md'])

    def test_manifest_core_resolves_subdirectory_repo_for_diff_and_untracked(self):
        self.write('docs/a.md', 'base\n')
        self.write('docs/b.md', 'base\n')
        self.git('add', 'docs/a.md', 'docs/b.md')
        self.git('commit', '-qm', 'add docs')
        self.write('docs/a.md', ''.join(f'a {i}\n' for i in range(1800)))
        self.write('docs/b.md', ''.join(f'b {i}\n' for i in range(1800)))
        self.write('docs/new.md', 'untracked\n')
        subdir = self.repo / 'sub'
        subdir.mkdir()

        env = os.environ.copy()
        env['AGENTS_METRICS'] = 'off'
        scope = ['docs/a.md', 'docs/b.md', 'docs/new.md']
        init_proc = subprocess.run(
            [
                sys.executable,
                str(REVIEW_MANIFEST_SCRIPT),
                'init',
                '--repo',
                str(subdir),
                '--scope-from',
                json.dumps(scope),
                '--round-kind',
                'initial-correctness',
                '--auto-groups',
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(init_proc.returncode, 0, (init_proc.stdout, init_proc.stderr))
        manifest = json.loads(init_proc.stdout)
        self.assertEqual(manifest['repository']['root'], str(self.repo.resolve()))
        self.assertEqual(manifest['scoped_untracked'], ['docs/new.md'])
        self.assertGreaterEqual(len(manifest['groups']), 2)

        oversized = dict(manifest)
        oversized['groups'] = [
            {
                'id': 'g1',
                'paths': scope,
                'original_diff': ['git', 'diff', 'HEAD', '--', *scope],
                'current_diff': ['git', 'diff', 'HEAD', '--', *scope],
            }
        ]
        manifest_path = self.root / 'oversized-manifest.json'
        manifest_path.write_text(json.dumps(oversized), encoding='utf-8')
        validate_proc = subprocess.run(
            [
                sys.executable,
                str(REVIEW_MANIFEST_SCRIPT),
                'validate',
                '--repo',
                str(subdir),
                '--manifest',
                str(manifest_path),
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(
            validate_proc.returncode, 2, (validate_proc.stdout, validate_proc.stderr)
        )
        error_payload = json.loads(validate_proc.stdout)
        self.assertIn('exceed', error_payload['error'])

    def test_changed_line_details_passes_timeout_and_wraps_timeout_expired(self):
        with patch.object(sys, 'path', [str(SCRIPTS_DIR), *sys.path]):
            import _flow.manifest_core as manifest_core

        recorded = {}

        def fake_run(argv, **kwargs):
            recorded['argv'] = argv
            recorded['kwargs'] = kwargs
            raise subprocess.TimeoutExpired(cmd=argv, timeout=kwargs.get('timeout', 30))

        with patch.object(manifest_core.subprocess, 'run', side_effect=fake_run):
            with self.assertRaises(ValueError) as ctx:
                manifest_core.changed_line_details(
                    str(self.repo), ['git', 'diff', '--', 'README.md'], ['README.md']
                )

        self.assertEqual(recorded['kwargs'].get('cwd'), str(self.repo))
        self.assertEqual(recorded['kwargs'].get('timeout'), 30)
        self.assertIn('timed out', str(ctx.exception))
        self.assertIsInstance(ctx.exception.__cause__, subprocess.TimeoutExpired)

    def test_execute_diff_artifact_passes_timeout_and_wraps_timeout_expired(self):
        with patch.object(sys, 'path', [str(SCRIPTS_DIR), *sys.path]):
            import _flow.rounds as rounds

        recorded = {}

        def fake_run(argv, **kwargs):
            recorded['argv'] = argv
            recorded['kwargs'] = kwargs
            raise subprocess.TimeoutExpired(cmd=argv, timeout=kwargs.get('timeout', 30))

        with patch.object(rounds.subprocess, 'run', side_effect=fake_run):
            with self.assertRaises(ValueError) as ctx:
                rounds._execute_diff_artifact(
                    str(self.repo),
                    self.run_dir,
                    1,
                    'group-a',
                    'HEAD',
                    ['README.md'],
                )

        self.assertEqual(recorded['kwargs'].get('cwd'), str(self.repo))
        self.assertEqual(recorded['kwargs'].get('timeout'), 30)
        self.assertEqual(str(ctx.exception), 'git diff: timed out after 30s')
        self.assertIsInstance(ctx.exception.__cause__, subprocess.TimeoutExpired)

    def test_run_git_passes_timeout_and_wraps_timeout_expired(self):
        repository = load_script_module(
            REPOSITORY_SCRIPT, 'flow_test_repository_timeout'
        )

        with self.subTest('default timeout passed'):
            recorded = {}

            def fake_ok(argv, **kwargs):
                recorded['argv'] = argv
                recorded['kwargs'] = kwargs
                return subprocess.CompletedProcess(argv, 0, stdout='ok\n', stderr='')

            with patch.object(repository.subprocess, 'run', side_effect=fake_ok):
                output = repository.run_git(self.repo, 'status')
            self.assertEqual(output, 'ok\n')
            self.assertEqual(recorded['kwargs'].get('timeout'), 30)

        with self.subTest('default timeout expiration'):

            def fake_timeout(argv, **kwargs):
                raise subprocess.TimeoutExpired(
                    cmd=argv, timeout=kwargs.get('timeout', 30)
                )

            with patch.object(repository.subprocess, 'run', side_effect=fake_timeout):
                with self.assertRaises(ValueError) as ctx:
                    repository.run_git(self.repo, 'status')
            self.assertEqual(str(ctx.exception), 'git status: timed out after 30s')
            self.assertIsInstance(ctx.exception.__cause__, subprocess.TimeoutExpired)

        with self.subTest('custom timeout override expiration'):
            recorded = {}

            def fake_custom_timeout(argv, **kwargs):
                recorded['kwargs'] = kwargs
                raise subprocess.TimeoutExpired(
                    cmd=argv, timeout=kwargs.get('timeout', 5)
                )

            with patch.object(
                repository.subprocess, 'run', side_effect=fake_custom_timeout
            ):
                with self.assertRaises(ValueError) as ctx:
                    repository.run_git(self.repo, 'rev-parse', 'HEAD', timeout=5)
            self.assertEqual(recorded['kwargs'].get('timeout'), 5)
            self.assertEqual(str(ctx.exception), 'git rev-parse: timed out after 5s')
            self.assertIsInstance(ctx.exception.__cause__, subprocess.TimeoutExpired)

    def test_fix_terminal_routing_standard_storage_and_unknown_id_remedy(self):
        self.write('docs/a.md', '# A\n')
        cases = (
            (
                'minor_only',
                [],
                [
                    {
                        'id': 'F1',
                        'severity': 'Minor',
                        'file': 'docs/a.md',
                        'line': 1,
                        'summary': 'Small polish',
                        'standard': 'code-style.md',
                    }
                ],
                [],
                'fix_terminal',
                (0, 0, 0),
                'checks_and_ready',
                None,
            ),
            (
                'code_design_standard',
                [],
                [
                    {
                        'id': 'F2',
                        'severity': 'Minor',
                        'file': 'docs/a.md',
                        'line': 1,
                        'summary': 'Design coupling',
                        'standard': 'standards/code-design.md',
                    }
                ],
                [],
                'fix',
                (0, 0, 0),
                'checks_and_prepare_final',
                'prepare-round',
            ),
            (
                'major_finding',
                [],
                [
                    {
                        'id': 'F3',
                        'severity': 'major',
                        'file': 'docs/a.md',
                        'line': 1,
                        'summary': 'Major defect',
                    }
                ],
                [],
                'fix',
                (0, 1, 0),
                'checks_and_prepare_final',
                'prepare-round',
            ),
            (
                'unmet_criterion',
                [{'id': 'A1', 'text': 'Must pass', 'source': 'spec', 'group': 'g1'}],
                [
                    {
                        'id': 'F4',
                        'severity': 'Minor',
                        'file': 'docs/a.md',
                        'line': 1,
                        'summary': 'Minor note',
                    }
                ],
                [{'id': 'A1', 'status': 'unmet'}],
                'fix',
                (0, 0, 1),
                'checks_and_prepare_final',
                'prepare-round',
            ),
        )
        for (
            label,
            acceptance,
            findings,
            acc_results,
            expected_action,
            expected_counts,
            expected_record_action,
            expected_then_command,
        ) in cases:
            with self.subTest(case=label):
                run_dir = self.root / f'run-{label}'
                extra = ['--acceptance', json.dumps(acceptance)] if acceptance else []
                code, _, stderr = self.init_run(run_dir=run_dir, extra_args=extra)
                self.assertEqual(code, 0, stderr)
                code, _, stderr = run_flow(['prepare-round', '--run-dir', str(run_dir)])
                self.assertEqual(code, 0, stderr)
                code, ingested, stderr = run_flow(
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
                                    'findings': findings,
                                    'acceptance': acc_results,
                                }
                            ]
                        ),
                    ]
                )
                self.assertEqual(code, 0, (ingested, stderr))
                self.assertEqual(ingested['action'], expected_action)
                self.assertEqual(ingested['round'], 1)
                self.assertIn('worker_batches', ingested)
                self.assertIn('dispositions_path', ingested)
                self.assertIn('dispositions_sha256', ingested)
                stored_state = json.loads(
                    (run_dir / 'flow-state.json').read_text(encoding='utf-8')
                )
                round_record = stored_state['rounds']['1']
                self.assertEqual(round_record['action'], expected_action)
                self.assertEqual(
                    (
                        round_record['critical_count'],
                        round_record['major_count'],
                        round_record['unmet_count'],
                    ),
                    expected_counts,
                )
                ledger = json.loads(
                    Path(ingested['dispositions_path']).read_text(encoding='utf-8')
                )
                self.assertEqual(
                    ledger['findings'][0]['standard'], findings[0].get('standard')
                )
                code, recorded, stderr = run_flow(
                    [
                        'record-fixes',
                        '--run-dir',
                        str(run_dir),
                        '--dispositions',
                        json.dumps(
                            [
                                {
                                    'id': findings[0]['id'],
                                    'classification': 'mechanical',
                                    'disposition': 'fixed',
                                }
                            ]
                        ),
                    ]
                )
                self.assertEqual(code, 0, (recorded, stderr))
                self.assertEqual(recorded['action'], expected_record_action)
                self.assertEqual(recorded['next']['command'], 'run-check')
                self.assertEqual(
                    'then' in recorded['next'], expected_then_command is not None
                )
                self.assertEqual(
                    (recorded['next'].get('then') or {}).get('command'),
                    expected_then_command,
                )

        run_dir = self.root / 'run-minor_only'
        code, err_data, _ = run_flow(
            [
                'record-fixes',
                '--run-dir',
                str(run_dir),
                '--dispositions',
                json.dumps([{'id': 'F999'}]),
            ]
        )
        self.assertEqual(code, 2)
        self.assertIn('unknown finding id: F999; valid ids: F1', err_data['error'])

    def test_dispatch_seconds_accepted_stored_and_rejected_when_invalid(self):
        for index in range(25):
            self.write_manifest_doc(f'docs/file_{index:02d}.md', f'Doc {index}')
        code, _, stderr = self.init_run()
        self.assertEqual(code, 0, stderr)
        code, prepared, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, stderr)
        manifest = json.loads(
            Path(prepared['manifest_path']).read_text(encoding='utf-8')
        )
        groups = manifest['groups']
        self.assertEqual(len(groups), 2)

        with patch.object(sys, 'path', [str(SCRIPTS_DIR), *sys.path]):
            import _flow.rounds as rounds

        for bad in (True, False, -0.5, float('nan'), float('inf'), '12', None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError) as ctx:
                    rounds._validate_round_results(
                        [{'group': 'g1', 'dispatch_seconds': bad}], {'g1'}
                    )
                self.assertIn('g1', str(ctx.exception))

        results = [
            {
                'group': groups[0]['id'],
                'read': groups[0]['paths'],
                'findings': [],
                'acceptance': [],
                'dispatch_seconds': 10,
            },
            {
                'group': groups[1]['id'],
                'read': groups[1]['paths'],
                'findings': [],
                'acceptance': [],
                'dispatch_seconds': 24.5,
            },
        ]
        code, ingested, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(results),
            ]
        )
        self.assertEqual(code, 0, (ingested, stderr))
        self.assertEqual(ingested['dispatch_count'], 2)
        self.assertEqual(ingested['dispatch_seconds'], 34.5)
        self.assertEqual(ingested['dispatch_seconds_max'], 24.5)

        state = json.loads(
            (self.run_dir / 'flow-state.json').read_text(encoding='utf-8')
        )
        self.assertEqual(state['rounds']['1']['groups']['g1']['dispatch_seconds'], 10.0)
        self.assertEqual(state['rounds']['1']['groups']['g2']['dispatch_seconds'], 24.5)

    def test_in_process_manifest_matches_cli_and_validates(self):
        paths = [f'docs/item_{index:02d}.md' for index in range(25)]
        for path in paths:
            self.write_manifest_doc(path, path)
        code, _, stderr = self.init_run()
        self.assertEqual(code, 0, stderr)
        code, prepared, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (prepared, stderr))
        self.assertEqual(prepared['mode'], 'manifest')
        in_process = json.loads(
            Path(prepared['manifest_path']).read_text(encoding='utf-8')
        )

        env = os.environ.copy()
        env['AGENTS_METRICS'] = 'off'
        cli_init = subprocess.run(
            [
                sys.executable,
                str(REVIEW_MANIFEST_SCRIPT),
                'init',
                '--repo',
                str(self.repo),
                '--scope-from',
                json.dumps(paths),
                '--round-kind',
                'initial-correctness',
                '--auto-groups',
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
        )
        self.assertEqual(cli_init.returncode, 0, cli_init.stdout + cli_init.stderr)
        cli_manifest = json.loads(cli_init.stdout)

        self.assertEqual(
            [
                (g['id'], g['paths'], g['original_diff'], g['current_diff'])
                for g in in_process['groups']
            ],
            [
                (g['id'], g['paths'], g['original_diff'], g['current_diff'])
                for g in cli_manifest['groups']
            ],
        )
        validate = subprocess.run(
            [
                sys.executable,
                str(REVIEW_MANIFEST_SCRIPT),
                'validate',
                '--repo',
                str(self.repo),
                '--manifest',
                prepared['manifest_path'],
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
        )
        self.assertEqual(validate.returncode, 0, validate.stdout + validate.stderr)
        self.assertTrue(json.loads(validate.stdout)['valid'])

    def test_concurrent_group_packs_produce_every_pack_deterministically(self):
        groups = []
        for idx in range(1, 6):
            path = f'docs/g{idx}.md'
            self.write(path, f'# Group {idx}\n')
            groups.append({'id': f'g{idx}', 'paths': [path]})
        self.run_dir.mkdir(parents=True, exist_ok=True)
        with patch.object(sys, 'path', [str(SCRIPTS_DIR), *sys.path]):
            import _flow.rounds as rounds

        packs_by_group, pack_args = rounds._build_group_packs(
            self.run_dir,
            1,
            groups,
            str(self.repo),
            {'name': 'reviewer', 'model': 'runtime-default'},
            {'AGENTS_METRICS': 'off'},
        )
        expected_ids = [group['id'] for group in groups]
        self.assertEqual(list(packs_by_group.keys()), expected_ids)
        self.assertEqual(
            pack_args,
            [
                token
                for gid in expected_ids
                for token in ('--context-pack', f'{gid}={packs_by_group[gid]}')
            ],
        )
        for gid in expected_ids:
            self.assertTrue(Path(packs_by_group[gid]).is_file())

    def test_next_command_shapes_for_every_action_and_stop_absence(self):
        self.write('docs/a.md', '# A\n')
        self.write('docs/b.md', '# B\n')
        acceptance = [
            {'id': 'A1', 'text': 'Check A', 'source': 'spec', 'group': 'g1'},
        ]
        code, init_out, stderr = self.init_run(
            extra_args=['--acceptance', json.dumps(acceptance)]
        )
        self.assertEqual(code, 0, (init_out, stderr))
        resolved_dir = str(self.run_dir.resolve())
        resolved_repo = init_out['repo']
        run_id = init_out['run_id']

        code, prepared, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (prepared, stderr))
        self.assertEqual(prepared['action'], 'dispatch')
        dispatch_next = prepared['next']
        self.assertEqual(dispatch_next['command'], 'result')
        self.assertEqual(len(dispatch_next['commands']), 1)
        g1_cmd = dispatch_next['commands'][0]
        self.assertEqual(g1_cmd['group'], 'g1')
        self.assertEqual(
            g1_cmd['argv'],
            [
                sys.executable,
                str(SCRIPT),
                'result',
                '--run-dir',
                resolved_dir,
                '--result',
                f'@{resolved_dir}/round-1-g1-result.json',
            ],
        )
        self.assertEqual(
            g1_cmd['template'],
            {
                'group': 'g1',
                'read': ['docs/a.md', 'docs/b.md'],
                'findings': [],
                'acceptance': [
                    {
                        'id': 'A1',
                        'text': 'Check A',
                        'status': 'met, untested',
                        'method': 'mechanical',
                        'source': '',
                    }
                ],
                'dispatch_seconds': 0,
                'model': None,
                'effort': None,
                'tool_calls': None,
            },
        )
        self.assertEqual(
            dispatch_next['then'],
            {
                'command': 'ingest-round',
                'argv': [
                    sys.executable,
                    str(SCRIPT),
                    'ingest-round',
                    '--run-dir',
                    resolved_dir,
                ],
            },
        )

        code, retry_cov, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': ['docs/a.md'],
                            'findings': [],
                            'acceptance': [{'id': 'A1', 'status': 'met, untested'}],
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (retry_cov, stderr))
        self.assertEqual(retry_cov['action'], 'retry_coverage')
        self.assertEqual([c['group'] for c in retry_cov['next']['commands']], ['g1'])
        self.assertEqual(retry_cov['next']['commands'][0]['argv'][0], sys.executable)
        self.assertEqual(retry_cov['next']['commands'][0]['argv'][1], str(SCRIPT))
        self.assertEqual(retry_cov['next']['then']['command'], 'ingest-round')

        code, stop_cov, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': ['docs/a.md'],
                            'findings': [],
                            'acceptance': [{'id': 'A1', 'status': 'met, untested'}],
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (stop_cov, stderr))
        self.assertEqual(stop_cov['action'], 'stop_coverage_gap')
        self.assertNotIn('next', stop_cov)

        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(self.run_dir)])
        self.assertEqual(code, 0, stderr)
        code, fix_out, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': ['docs/a.md', 'docs/b.md'],
                            'findings': [
                                {
                                    'id': 'F1',
                                    'severity': 'Major',
                                    'file': 'docs/a.md',
                                    'line': 1,
                                    'summary': 'Broken link',
                                }
                            ],
                            'acceptance': [{'id': 'A1', 'status': 'met, untested'}],
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (fix_out, stderr))
        self.assertEqual(fix_out['action'], 'fix')
        self.assertEqual(
            fix_out['next'],
            {
                'command': 'record-fixes',
                'argv': [
                    sys.executable,
                    str(SCRIPT),
                    'record-fixes',
                    '--run-dir',
                    resolved_dir,
                    '--dispositions',
                    f'@{resolved_dir}/round-2-dispositions.json',
                ],
                'template': {
                    'dispositions': [
                        {
                            'id': 'F1',
                            'root_cause': '',
                            'classification': 'mechanical',
                            'disposition': 'fixed',
                        }
                    ],
                },
            },
        )

        expected_check_cache = str(self.root / 'check-cache')
        with patch.dict(os.environ, {'AGENTS_CHECK_CACHE_DIR': expected_check_cache}):
            code, recorded, stderr = run_flow(
                [
                    'record-fixes',
                    '--run-dir',
                    str(self.run_dir),
                    '--dispositions',
                    json.dumps(
                        [
                            {
                                'id': 'F1',
                                'root_cause': 'stale ref',
                                'classification': 'mechanical',
                                'disposition': 'fixed',
                            }
                        ]
                    ),
                    '--changed-files',
                    json.dumps(['docs/a.md']),
                ]
            )
            self.assertEqual(code, 0, (recorded, stderr))
            self.assertEqual(recorded['action'], 'checks_and_prepare_final')
            self.assertEqual(
                recorded['next'],
                {
                    'command': 'run-check',
                    'argv': [
                        sys.executable,
                        str(RUN_CHECK_SCRIPT),
                        '--cwd',
                        resolved_repo,
                        '--run-id',
                        run_id,
                        '--cache-dir',
                        expected_check_cache,
                        '--',
                        '<check argv>',
                    ],
                    'then': {
                        'command': 'prepare-round',
                        'argv': [
                            sys.executable,
                            str(SCRIPT),
                            'prepare-round',
                            '--run-dir',
                            resolved_dir,
                        ],
                    },
                },
            )

            code, _, stderr = run_flow(
                ['prepare-round', '--run-dir', str(self.run_dir)]
            )
            self.assertEqual(code, 0, stderr)
            code, fix_term, stderr = run_flow(
                [
                    'ingest-round',
                    '--run-dir',
                    str(self.run_dir),
                    '--results',
                    json.dumps(
                        [
                            {
                                'group': 'g1',
                                'read': ['docs/a.md'],
                                'findings': [
                                    {
                                        'id': 'F2',
                                        'severity': 'Minor',
                                        'file': 'docs/a.md',
                                        'line': 1,
                                        'summary': 'Wording',
                                    }
                                ],
                                'acceptance': [],
                            }
                        ]
                    ),
                ]
            )
            self.assertEqual(code, 0, (fix_term, stderr))
            self.assertEqual(fix_term['action'], 'fix_terminal')
            self.assertEqual(fix_term['next']['command'], 'record-fixes')
            self.assertEqual(fix_term['next']['argv'][0], sys.executable)
            self.assertEqual(fix_term['next']['argv'][1], str(SCRIPT))
            self.assertEqual(
                [d['id'] for d in fix_term['next']['template']['dispositions']], ['F2']
            )

            code, _, stderr = run_flow(
                [
                    'prepare-round',
                    '--run-dir',
                    str(self.run_dir),
                    '--round-kind',
                    'final-style',
                ]
            )
            self.assertEqual(code, 0, stderr)
            code, ready, stderr = run_flow(
                [
                    'ingest-round',
                    '--run-dir',
                    str(self.run_dir),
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
            self.assertEqual(code, 0, (ready, stderr))
            self.assertEqual(ready['action'], 'checks_and_ready')
            self.assertEqual(
                ready['next'],
                {
                    'command': 'run-check',
                    'argv': [
                        sys.executable,
                        str(RUN_CHECK_SCRIPT),
                        '--cwd',
                        resolved_repo,
                        '--run-id',
                        run_id,
                        '--cache-dir',
                        expected_check_cache,
                        '--',
                        '<check argv>',
                    ],
                },
            )

        gate_dir = self.root / 'run-gate'
        code, _, stderr = self.init_run(
            extra_args=['--gate', '--no-reuse-prior-verdicts'], run_dir=gate_dir
        )
        self.assertEqual(code, 0, stderr)
        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(gate_dir)])
        self.assertEqual(code, 0, stderr)
        code, gate_out, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(gate_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': ['docs/a.md', 'docs/b.md'],
                            'findings': [],
                            'acceptance': [],
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (gate_out, stderr))
        self.assertEqual(gate_out['action'], 'ask_gate_approval')
        self.assertEqual(
            gate_out['next'],
            {
                'command': 'approve-gate',
                'argv': [
                    sys.executable,
                    str(SCRIPT),
                    'approve-gate',
                    '--run-dir',
                    str(gate_dir.resolve()),
                ],
            },
        )

        stop_dir = self.root / 'run-stops'
        code, _, stderr = self.init_run(
            extra_args=['--acceptance', json.dumps(acceptance)], run_dir=stop_dir
        )
        self.assertEqual(code, 0, stderr)
        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(stop_dir)])
        self.assertEqual(code, 0, stderr)
        code, user_stop, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(stop_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': ['docs/a.md', 'docs/b.md'],
                            'findings': [],
                            'acceptance': [
                                {'id': 'A1', 'status': 'blocked', 'user_decision': True}
                            ],
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (user_stop, stderr))
        self.assertEqual(user_stop['action'], 'stop_user_decision')
        self.assertNotIn('next', user_stop)

        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(stop_dir)])
        self.assertEqual(code, 0, stderr)
        self.write('docs/a.md', '# A mutated\n')
        code, mut_stop, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(stop_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': ['docs/a.md', 'docs/b.md'],
                            'findings': [],
                            'acceptance': [{'id': 'A1', 'status': 'met, untested'}],
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (mut_stop, stderr))
        self.assertEqual(mut_stop['action'], 'mutation_detected')
        self.assertNotIn('next', mut_stop)

        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(stop_dir)])
        self.assertEqual(code, 0, stderr)
        code, budget_stop, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(stop_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': ['docs/a.md', 'docs/b.md'],
                            'findings': [
                                {
                                    'severity': 'Major',
                                    'file': 'docs/a.md',
                                    'line': 1,
                                    'summary': 'Unresolved',
                                }
                            ],
                            'acceptance': [{'id': 'A1', 'status': 'met, untested'}],
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (budget_stop, stderr))
        self.assertEqual(budget_stop['action'], 'stop_budget_exhausted')
        self.assertNotIn('next', budget_stop)

    def test_incremental_result_pending_replace_ingest_and_closed_round_refusal(self):
        for idx in range(25):
            self.write_manifest_doc(f'docs/f_{idx:02d}.md', f'Doc {idx}')
        code, _, stderr = self.init_run()
        self.assertEqual(code, 0, stderr)

        code, r0_err, _ = run_flow(
            [
                'result',
                '--run-dir',
                str(self.run_dir),
                '--result',
                json.dumps({'group': 'g1', 'read': []}),
            ]
        )
        self.assertEqual(code, 2)
        self.assertIn('prepare-round', r0_err['error'])

        code, prepared, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (prepared, stderr))
        manifest = json.loads(
            Path(prepared['manifest_path']).read_text(encoding='utf-8')
        )
        groups = manifest['groups']
        self.assertEqual([g['id'] for g in groups], ['g1', 'g2'])

        code, pending_err, _ = run_flow(
            ['ingest-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 2)
        self.assertIn('g1', pending_err['error'])
        self.assertIn('g2', pending_err['error'])
        self.assertIn('flow.py result --result', pending_err['error'])

        g1_first = {
            'group': 'g1',
            'read': groups[0]['paths'],
            'findings': [
                {
                    'id': 'F1',
                    'severity': 'Major',
                    'file': groups[0]['paths'][0],
                    'line': 1,
                    'summary': 'Initial',
                }
            ],
            'acceptance': [],
            'dispatch_seconds': 5.0,
        }
        code, res1, stderr = run_flow(
            [
                'result',
                '--run-dir',
                str(self.run_dir),
                '--result',
                json.dumps(g1_first),
            ]
        )
        self.assertEqual(code, 0, (res1, stderr))
        self.assertEqual(res1['action'], 'result')
        self.assertEqual(res1['round'], 1)
        self.assertEqual(res1['received'], 'g1')
        self.assertEqual(res1['pending'], ['g2'])
        self.assertEqual(res1['next']['command'], 'result')
        self.assertEqual([c['group'] for c in res1['next']['commands']], ['g2'])
        self.assertEqual(res1['next']['then']['command'], 'ingest-round')

        code, still_pending_err, _ = run_flow(
            ['ingest-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 2)
        self.assertIn('g2', still_pending_err['error'])

        g1_replacement = {
            'group': 'g1',
            'read': groups[0]['paths'],
            'findings': [],
            'acceptance': [],
            'dispatch_seconds': 7.5,
        }
        code, res1_replace, stderr = run_flow(
            [
                'result',
                '--run-dir',
                str(self.run_dir),
                '--result',
                json.dumps(g1_replacement),
            ]
        )
        self.assertEqual(code, 0, (res1_replace, stderr))
        self.assertEqual(res1_replace['pending'], ['g2'])

        g2_result_file = self.run_dir / 'round-1-g2-result.json'
        g2_result_file.write_text(
            json.dumps(
                {
                    'group': 'g2',
                    'read': groups[1]['paths'],
                    'findings': [],
                    'acceptance': [],
                    'dispatch_seconds': 4.5,
                }
            ),
            encoding='utf-8',
        )
        code, res2, stderr = run_flow(
            [
                'result',
                '--run-dir',
                str(self.run_dir),
                '--result',
                f'@{g2_result_file}',
            ]
        )
        self.assertEqual(code, 0, (res2, stderr))
        self.assertEqual(res2['pending'], [])
        self.assertEqual(
            res2['next'],
            {
                'command': 'ingest-round',
                'argv': [
                    sys.executable,
                    str(SCRIPT),
                    'ingest-round',
                    '--run-dir',
                    str(self.run_dir.resolve()),
                ],
            },
        )

        state = json.loads(
            (self.run_dir / 'flow-state.json').read_text(encoding='utf-8')
        )
        round_rec = state['rounds']['1']
        self.assertIn('received_at', round_rec['results']['g1'])
        self.assertIn('received_at', round_rec['results']['g2'])
        self.assertEqual(round_rec['results']['g1']['findings'], [])

        code, ingested, stderr = run_flow(
            ['ingest-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (ingested, stderr))
        self.assertEqual(ingested['action'], 'checks_and_ready')
        self.assertEqual(ingested['dispatch_count'], 2)
        self.assertEqual(ingested['dispatch_seconds'], 12.0)
        self.assertEqual(ingested['dispatch_seconds_max'], 7.5)

        state = json.loads(
            (self.run_dir / 'flow-state.json').read_text(encoding='utf-8')
        )
        self.assertTrue(state['rounds']['1']['closed'])

        code, closed_err, _ = run_flow(
            [
                'result',
                '--run-dir',
                str(self.run_dir),
                '--result',
                json.dumps(g1_replacement),
            ]
        )
        self.assertEqual(code, 2)
        self.assertIn('prepare-round', closed_err['error'])

        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(self.run_dir)])
        self.assertEqual(code, 0, stderr)
        self.write('docs/f_00.md', '# Mutated\n')
        code, mut_out, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': groups[0]['paths'],
                            'findings': [],
                            'acceptance': [],
                        },
                        {
                            'group': 'g2',
                            'read': groups[1]['paths'],
                            'findings': [],
                            'acceptance': [],
                        },
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (mut_out, stderr))
        self.assertEqual(mut_out['action'], 'mutation_detected')
        code, inv_err, _ = run_flow(
            [
                'result',
                '--run-dir',
                str(self.run_dir),
                '--result',
                json.dumps(g1_replacement),
            ]
        )
        self.assertEqual(code, 2)
        self.assertIn('prepare-round', inv_err['error'])

    def test_result_merge_updates_acceptance_unions_read_keeps_findings_and_adds_seconds(
        self,
    ):
        self.write('docs/a.md', '# A\n')
        self.write('docs/b.md', '# B\n')
        acceptance = [
            {'id': 'A1', 'text': 'One', 'source': 'spec', 'group': 'g1'},
            {'id': 'A2', 'text': 'Two', 'source': 'spec', 'group': 'g1'},
            {'id': 'A3', 'text': 'Three', 'source': 'spec', 'group': 'g1'},
        ]
        code, _, stderr = self.init_run(
            extra_args=['--acceptance', json.dumps(acceptance)]
        )
        self.assertEqual(code, 0, stderr)
        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(self.run_dir)])
        self.assertEqual(code, 0, stderr)

        code, missing_merge_err, _ = run_flow(
            [
                'result',
                '--run-dir',
                str(self.run_dir),
                '--merge',
                '--result',
                json.dumps({'group': 'g1', 'read': ['docs/a.md']}),
            ]
        )
        self.assertEqual(code, 2)
        self.assertIn('--merge', missing_merge_err['error'])

        initial = {
            'group': 'g1',
            'read': ['docs/a.md'],
            'findings': [
                {
                    'id': 'F1',
                    'severity': 'Minor',
                    'file': 'docs/a.md',
                    'line': 1,
                    'summary': 'Keep original finding',
                }
            ],
            'acceptance': [
                {'id': 'A1', 'status': 'met, untested', 'source': 'docs/a.md:1'},
                {'id': 'A2', 'status': 'blocked', 'reason': 'missing context'},
            ],
            'dispatch_seconds': 10.0,
        }
        code, _, stderr = run_flow(
            ['result', '--run-dir', str(self.run_dir), '--result', json.dumps(initial)]
        )
        self.assertEqual(code, 0, stderr)

        retry_payload = {
            'group': 'g1',
            'read': ['docs/a.md', 'docs/b.md'],
            'findings': [
                {
                    'id': 'F99',
                    'severity': 'Major',
                    'file': 'docs/b.md',
                    'line': 1,
                    'summary': 'Must be ignored on merge',
                }
            ],
            'acceptance': [
                {'id': 'A2', 'status': 'proven by test', 'source': 'tests/t.py:10'},
                {'id': 'A3', 'status': 'met, untested', 'source': 'docs/b.md:1'},
            ],
            'dispatch_seconds': 4.5,
        }
        code, merged_out, stderr = run_flow(
            [
                'result',
                '--run-dir',
                str(self.run_dir),
                '--merge',
                '--result',
                json.dumps(retry_payload),
            ]
        )
        self.assertEqual(code, 0, (merged_out, stderr))
        self.assertEqual(merged_out['pending'], [])

        state = json.loads(
            (self.run_dir / 'flow-state.json').read_text(encoding='utf-8')
        )
        stored = state['rounds']['1']['results']['g1']
        self.assertEqual(stored['read'], ['docs/a.md', 'docs/b.md'])
        self.assertEqual([f['id'] for f in stored['findings']], ['F1'])
        self.assertEqual(
            stored['acceptance'],
            [
                {'id': 'A1', 'status': 'met, untested', 'source': 'docs/a.md:1'},
                {'id': 'A2', 'status': 'proven by test', 'source': 'tests/t.py:10'},
                {'id': 'A3', 'status': 'met, untested', 'source': 'docs/b.md:1'},
            ],
        )
        self.assertEqual(stored['dispatch_seconds'], 14.5)

        code, ingested, stderr = run_flow(
            ['ingest-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (ingested, stderr))
        self.assertEqual(ingested['action'], 'fix_terminal')
        self.assertEqual(ingested['dispatch_seconds'], 14.5)
        dispositions = json.loads(
            Path(ingested['dispositions_path']).read_text(encoding='utf-8')
        )
        self.assertEqual([f['id'] for f in dispositions['findings']], ['F1'])

    def test_dispatch_timing_fallback_from_dispatched_at_and_explicit_override(self):
        for idx in range(25):
            self.write_manifest_doc(f'docs/t_{idx:02d}.md', f'T {idx}')
        code, _, stderr = self.init_run()
        self.assertEqual(code, 0, stderr)
        code, prepared, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (prepared, stderr))
        manifest = json.loads(
            Path(prepared['manifest_path']).read_text(encoding='utf-8')
        )
        groups = manifest['groups']

        state_path = self.run_dir / 'flow-state.json'
        state = json.loads(state_path.read_text(encoding='utf-8'))
        raw_dispatched = state['rounds']['1']['dispatched_at']
        self.assertIsInstance(raw_dispatched, str)
        self.assertRegex(raw_dispatched, r'^\d{4}-\d{2}-\d{2}T')

        backdated = (
            (datetime.now(timezone.utc) - timedelta(seconds=20))
            .isoformat()
            .replace('+00:00', 'Z')
        )
        state['rounds']['1']['dispatched_at'] = backdated
        state_path.write_text(json.dumps(state), encoding='utf-8')

        code, _, stderr = run_flow(
            [
                'result',
                '--run-dir',
                str(self.run_dir),
                '--result',
                json.dumps(
                    {
                        'group': 'g1',
                        'read': groups[0]['paths'],
                        'findings': [],
                        'acceptance': [],
                    }
                ),
            ]
        )
        self.assertEqual(code, 0, stderr)

        code, _, stderr = run_flow(
            [
                'result',
                '--run-dir',
                str(self.run_dir),
                '--result',
                json.dumps(
                    {
                        'group': 'g2',
                        'read': groups[1]['paths'],
                        'findings': [],
                        'acceptance': [],
                        'dispatch_seconds': 7.5,
                    }
                ),
            ]
        )
        self.assertEqual(code, 0, stderr)

        updated = json.loads(state_path.read_text(encoding='utf-8'))
        g1_seconds = updated['rounds']['1']['results']['g1']['dispatch_seconds']
        g2_seconds = updated['rounds']['1']['results']['g2']['dispatch_seconds']
        self.assertIsInstance(g1_seconds, float)
        self.assertGreaterEqual(g1_seconds, 15.0)
        self.assertEqual(g2_seconds, 7.5)

        code, ingested, stderr = run_flow(
            ['ingest-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (ingested, stderr))
        self.assertEqual(ingested['dispatch_count'], 2)
        self.assertAlmostEqual(ingested['dispatch_seconds'], g1_seconds + 7.5, places=4)
        self.assertAlmostEqual(
            ingested['dispatch_seconds_max'], max(g1_seconds, 7.5), places=4
        )

        clamp_dir = self.root / 'run-clamp'
        code, _, stderr = self.init_run(
            extra_args=['--scope', 'docs/t_00.md', '--no-reuse-prior-verdicts'],
            run_dir=clamp_dir,
        )
        self.assertEqual(code, 0, stderr)
        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(clamp_dir)])
        self.assertEqual(code, 0, stderr)
        clamp_state_path = clamp_dir / 'flow-state.json'
        clamp_state = json.loads(clamp_state_path.read_text(encoding='utf-8'))
        clamp_state['rounds']['1']['dispatched_at'] = (
            (datetime.now(timezone.utc) + timedelta(minutes=5))
            .isoformat()
            .replace('+00:00', 'Z')
        )
        clamp_state_path.write_text(json.dumps(clamp_state), encoding='utf-8')
        code, _, stderr = run_flow(
            [
                'result',
                '--run-dir',
                str(clamp_dir),
                '--result',
                json.dumps(
                    {
                        'group': 'g1',
                        'read': ['docs/t_00.md'],
                        'findings': [],
                        'acceptance': [],
                    }
                ),
            ]
        )
        self.assertEqual(code, 0, stderr)
        clamp_after = json.loads(clamp_state_path.read_text(encoding='utf-8'))
        self.assertEqual(
            clamp_after['rounds']['1']['results']['g1']['dispatch_seconds'], 0.0
        )

    def test_targeted_acceptance_retry_packets_mapping_merge_and_stop_after_one_retry(
        self,
    ):
        for idx in range(25):
            self.write_manifest_doc(f'docs/r_{idx:02d}.md', f'R {idx}')
        acceptance = [
            {
                'id': 'A1',
                'text': 'G1 clean',
                'source': 'spec#1',
                'group': 'g1',
                'evidence': ['prior: A1'],
            },
            {
                'id': 'A2',
                'text': 'G1 blocked',
                'source': 'spec#2',
                'group': 'g1',
                'evidence': ['prior: A2'],
            },
            {'id': 'A3', 'text': 'G2 not reached', 'source': 'spec#3', 'group': 'g2'},
            {'id': 'A4', 'text': 'G2 missing', 'source': 'spec#4', 'group': 'g2'},
        ]
        code, init_out, stderr = self.init_run(
            extra_args=['--acceptance', json.dumps(acceptance)]
        )
        self.assertEqual(code, 0, (init_out, stderr))
        code, prepared, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (prepared, stderr))
        manifest = json.loads(
            Path(prepared['manifest_path']).read_text(encoding='utf-8')
        )
        groups = {g['id']: g['paths'] for g in manifest['groups']}
        orig_packets = {
            d['group']: Path(d['packet_path']) for d in prepared['dispatches']
        }

        for payload in (
            {
                'group': 'g1',
                'read': groups['g1'],
                'findings': [],
                'acceptance': [
                    {'id': 'A1', 'status': 'met, untested', 'source': 'docs/r_00.md:1'},
                    {'id': 'A2', 'status': 'blocked', 'reason': 'missing test fixture'},
                ],
                'dispatch_seconds': 5.0,
            },
            {
                'group': 'g2',
                'read': groups['g2'],
                'findings': [],
                'acceptance': [
                    {
                        'id': 'A3',
                        'status': 'not reached',
                        'source': 'out of group diff',
                    }
                ],
                'dispatch_seconds': 6.0,
            },
        ):
            code, _, stderr = run_flow(
                [
                    'result',
                    '--run-dir',
                    str(self.run_dir),
                    '--result',
                    json.dumps(payload),
                ]
            )
            self.assertEqual(code, 0, stderr)

        code, retry_out, stderr = run_flow(
            ['ingest-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (retry_out, stderr))
        self.assertEqual(retry_out['action'], 'retry_acceptance')
        self.assertEqual(
            [d['group'] for d in retry_out['retry_dispatches']], ['g1', 'g2']
        )

        role_proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS_DIR / 'role-profile.py'),
                '--harness',
                'claude',
                '--role',
                'reviewer',
                '--round-kind',
                'targeted-correctness',
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=True,
            env={**os.environ, 'AGENTS_METRICS': 'off'},
            timeout=30,
        )
        expected_profile = json.loads(role_proc.stdout)

        dispatches_by_group = {d['group']: d for d in retry_out['retry_dispatches']}
        self.assertEqual(dispatches_by_group['g1']['criteria_ids'], ['A2'])
        self.assertEqual(dispatches_by_group['g2']['criteria_ids'], ['A3', 'A4'])

        for gid, expected_ids in (('g1', ['A2']), ('g2', ['A3', 'A4'])):
            entry = dispatches_by_group[gid]
            self.assertEqual(entry['round_kind'], 'targeted-correctness')
            self.assertEqual(
                entry['role_profile'],
                {
                    'name': expected_profile['name'],
                    'model': expected_profile['model'],
                    'effort': expected_profile['effort'],
                },
            )
            retry_path = Path(entry['packet_path'])
            self.assertEqual(retry_path.name, f'round-1-{gid}-retry-1.json')
            self.assertTrue(retry_path.is_file())
            packet = json.loads(retry_path.read_text(encoding='utf-8'))
            orig_packet = json.loads(orig_packets[gid].read_text(encoding='utf-8'))
            self.assertEqual(packet['round'], 1)
            self.assertEqual(packet['round_kind'], 'targeted-correctness')
            self.assertEqual(packet['group_id'], gid)
            self.assertEqual(packet['packet_path'], str(orig_packets[gid]))
            self.assertEqual(
                packet['packet_sha256'],
                hashlib.sha256(orig_packets[gid].read_bytes()).hexdigest(),
            )
            self.assertEqual([c['id'] for c in packet['criteria']], expected_ids)
            self.assertEqual(packet['role_profile'], expected_profile)
            self.assertEqual(packet['budget'], 20)
            self.assertEqual(packet['diff_artifact'], orig_packet['diff_artifact'])
            self.assertEqual(
                packet['dispositions_path'],
                str((self.run_dir / 'dispositions.json').resolve()),
            )
            self.assertEqual(
                packet['dispositions_sha256'],
                hashlib.sha256(
                    (self.run_dir / 'dispositions.json').read_bytes()
                ).hexdigest(),
            )
            self.assertEqual(packet['repository'], init_out['repo'])

        g1_retry_packet = json.loads(
            Path(dispatches_by_group['g1']['packet_path']).read_text(encoding='utf-8')
        )
        self.assertEqual(g1_retry_packet['criteria'][0]['evidence'], ['prior: A2'])
        self.assertEqual(
            g1_retry_packet['criteria'][0]['reason'], 'missing test fixture'
        )
        g2_retry_packet = json.loads(
            Path(dispatches_by_group['g2']['packet_path']).read_text(encoding='utf-8')
        )
        self.assertEqual(g2_retry_packet['criteria'][0]['reason'], 'out of group diff')
        self.assertEqual(
            g2_retry_packet['criteria'][1]['reason'], 'omitted from inspector results'
        )

        retry_next = retry_out['next']
        self.assertEqual(retry_next['command'], 'result')
        self.assertEqual([c['group'] for c in retry_next['commands']], ['g1', 'g2'])
        for cmd_entry, expected_ids in zip(
            retry_next['commands'], (['A2'], ['A3', 'A4'])
        ):
            self.assertEqual(cmd_entry['argv'][0], sys.executable)
            self.assertEqual(cmd_entry['argv'][1], str(SCRIPT))
            self.assertIn('--merge', cmd_entry['argv'])
            self.assertEqual(
                [a['id'] for a in cmd_entry['template']['acceptance']], expected_ids
            )
        self.assertEqual(retry_next['then']['command'], 'ingest-round')

        code, m1, stderr = run_flow(
            [
                'result',
                '--run-dir',
                str(self.run_dir),
                '--merge',
                '--result',
                json.dumps(
                    {
                        'group': 'g1',
                        'read': groups['g1'],
                        'findings': [],
                        'acceptance': [
                            {
                                'id': 'A2',
                                'status': 'met, untested',
                                'source': 'docs/r_01.md:1',
                            }
                        ],
                        'dispatch_seconds': 2.0,
                    }
                ),
            ]
        )
        self.assertEqual(code, 0, (m1, stderr))
        self.assertEqual(m1['pending'], ['g2'])
        self.assertIn('--merge', m1['next']['commands'][0]['argv'])

        code, m2, stderr = run_flow(
            [
                'result',
                '--run-dir',
                str(self.run_dir),
                '--merge',
                '--result',
                json.dumps(
                    {
                        'group': 'g2',
                        'read': groups['g2'],
                        'findings': [],
                        'acceptance': [
                            {
                                'id': 'A3',
                                'status': 'blocked',
                                'reason': 'still missing',
                            },
                            {
                                'id': 'A4',
                                'status': 'met, untested',
                                'source': 'docs/r_24.md:1',
                            },
                        ],
                        'dispatch_seconds': 3.0,
                    }
                ),
            ]
        )
        self.assertEqual(code, 0, (m2, stderr))
        self.assertEqual(m2['pending'], [])
        self.assertEqual(m2['next']['command'], 'ingest-round')

        code, stop_out, stderr = run_flow(
            ['ingest-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (stop_out, stderr))
        self.assertEqual(stop_out['action'], 'stop_acceptance_gap')
        self.assertNotIn('next', stop_out)
        self.assertNotIn('retry_dispatches', stop_out)
        self.assertEqual([item['id'] for item in stop_out['items']], ['A3'])

        code, closed_err, _ = run_flow(
            [
                'result',
                '--run-dir',
                str(self.run_dir),
                '--merge',
                '--result',
                json.dumps({'group': 'g2', 'read': groups['g2'], 'acceptance': []}),
            ]
        )
        self.assertEqual(code, 2)
        self.assertIn('prepare-round', closed_err['error'])

        clean_dir = self.root / 'run-clean-retry'
        code, _, stderr = self.init_run(
            extra_args=['--acceptance', json.dumps(acceptance)], run_dir=clean_dir
        )
        self.assertEqual(code, 0, stderr)
        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(clean_dir)])
        self.assertEqual(code, 0, stderr)
        code, retry_only_g2, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(clean_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': groups['g1'],
                            'findings': [],
                            'acceptance': [
                                {'id': 'A1', 'status': 'met, untested'},
                                {'id': 'A2', 'status': 'met, untested'},
                            ],
                        },
                        {
                            'group': 'g2',
                            'read': groups['g2'],
                            'findings': [],
                            'acceptance': [
                                {'id': 'A3', 'status': 'met, untested'},
                            ],
                        },
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (retry_only_g2, stderr))
        self.assertEqual(retry_only_g2['action'], 'retry_acceptance')
        self.assertEqual(
            [d['group'] for d in retry_only_g2['retry_dispatches']], ['g2']
        )
        self.assertFalse((clean_dir / 'round-1-g1-retry-1.json').exists())
        self.assertTrue((clean_dir / 'round-1-g2-retry-1.json').is_file())
        self.assertEqual(
            [c['group'] for c in retry_only_g2['next']['commands']], ['g2']
        )

        code, _, stderr = run_flow(
            [
                'result',
                '--run-dir',
                str(clean_dir),
                '--merge',
                '--result',
                json.dumps(
                    {
                        'group': 'g2',
                        'read': groups['g2'],
                        'findings': [],
                        'acceptance': [
                            {'id': 'A4', 'status': 'met, untested', 'source': 'r_24:1'}
                        ],
                    }
                ),
            ]
        )
        self.assertEqual(code, 0, stderr)
        code, final_ready, stderr = run_flow(
            ['ingest-round', '--run-dir', str(clean_dir)]
        )
        self.assertEqual(code, 0, (final_ready, stderr))
        self.assertEqual(final_ready['action'], 'checks_and_ready')

    def test_dispatch_prompt_files_regular_doc_only_and_retry(self):
        self.write('src/app.py', 'def main():\n    return 1\n')
        self.write('docs/spec.md', '# Spec\n')
        acceptance = [
            {
                'id': 'A1',
                'text': 'Main returns one',
                'source': 'docs/spec.md#1',
                'group': 'g1',
                'evidence': ['prior: A1'],
            },
            {
                'id': 'A2',
                'text': 'Edge case handled',
                'source': 'docs/spec.md#2',
                'group': 'g1',
                'evidence': ['prior: A2'],
            },
        ]
        code, init_out, stderr = self.init_run(
            extra_args=[
                '--acceptance',
                json.dumps(acceptance),
                '--constraints',
                json.dumps(['docs/spec.md']),
                '--scope',
                'src/app.py',
            ]
        )
        self.assertEqual(code, 0, (init_out, stderr))

        code, prepared, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (prepared, stderr))
        dispatch = prepared['dispatches'][0]
        prompt_path = Path(dispatch['prompt_path'])
        packet_path = Path(dispatch['packet_path'])
        self.assertEqual(prompt_path.name, 'round-1-g1-prompt.md')
        self.assertTrue(prompt_path.is_file())
        self.assertEqual(
            dispatch['prompt_sha256'],
            hashlib.sha256(prompt_path.read_bytes()).hexdigest(),
        )
        packet = json.loads(packet_path.read_text(encoding='utf-8'))
        prompt_text = prompt_path.read_text(encoding='utf-8')
        packet_sha = hashlib.sha256(packet_path.read_bytes()).hexdigest()
        result_arg = prepared['next']['commands'][0]['argv'][-1]
        self.assertTrue(result_arg.startswith('@'))
        result_path = result_arg[1:]

        self.assertIn(str(packet_path), prompt_text)
        self.assertIn(packet_sha, prompt_text)
        self.assertIn(packet['role_profile']['role_source']['path'], prompt_text)
        self.assertIn(packet['role_profile']['role_source']['sha256'], prompt_text)
        self.assertIn(prepared['round_kind'], prompt_text)
        self.assertIn(result_path, prompt_text)
        self.assertIn('Budget: 60 tool calls', prompt_text)
        self.assertIn('tool calls', prompt_text.split('## Return', 1)[1])
        self.assertIn(packet['dispositions_path'], prompt_text)
        self.assertIn(packet['dispositions_sha256'], prompt_text)
        self.assertIn(packet['diff_artifact']['path'], prompt_text)
        self.assertIn(packet['diff_artifact']['sha256'], prompt_text)
        self.assertIn(init_out['repo'], prompt_text)
        self.assertIn(str(SCRIPTS_DIR.parent), prompt_text)
        self.assertIn('docs/spec.md', prompt_text)
        self.assertIn('--harness claude', prompt_text)
        self.assertIn('--round-kind initial-correctness', prompt_text)
        if packet['gate_report']:
            self.assertIn(packet['gate_report'], prompt_text)
            self.assertIn('--gate-report', prompt_text)
        self.assertTrue(packet['context_pack'])
        self.assertIn(packet['context_pack'], prompt_text)
        self.assertIn('pre_verified_by_engine: true', prompt_text)
        self.assertIn('## Inline diff', prompt_text)
        self.assertIn('## Inline context pack', prompt_text)
        self.assertIn('| `proven by test` |', prompt_text)
        closeout_text = (SCRIPTS_DIR.parent / 'references' / 'closeout.md').read_text(
            encoding='utf-8'
        )
        status_table = closeout_text[closeout_text.index('| status |') :].split(
            '\n\n', 1
        )[0]
        self.assertIn(status_table, prompt_text)
        self.assertIn('Main returns one', prompt_text)
        self.assertIn('Result schema example:', prompt_text)
        section_positions = [
            prompt_text.index(heading)
            for heading in ('## Role', '## Inputs', '## Routing', '## Return')
        ]
        self.assertEqual(section_positions, sorted(section_positions))

        code, retry_out, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': ['src/app.py'],
                            'findings': [],
                            'acceptance': [
                                {
                                    'id': 'A1',
                                    'status': 'met, untested',
                                    'source': 'src/app.py:1',
                                },
                                {
                                    'id': 'A2',
                                    'status': 'blocked',
                                    'reason': 'needs trace',
                                },
                            ],
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (retry_out, stderr))
        self.assertEqual(retry_out['action'], 'retry_acceptance')
        retry_dispatch = retry_out['retry_dispatches'][0]
        retry_prompt_path = Path(retry_dispatch['prompt_path'])
        retry_packet_path = Path(retry_dispatch['packet_path'])
        self.assertEqual(retry_prompt_path.name, 'round-1-g1-retry-1-prompt.md')
        self.assertTrue(retry_prompt_path.is_file())
        self.assertEqual(
            retry_dispatch['prompt_sha256'],
            hashlib.sha256(retry_prompt_path.read_bytes()).hexdigest(),
        )
        retry_packet = json.loads(retry_packet_path.read_text(encoding='utf-8'))
        retry_prompt_text = retry_prompt_path.read_text(encoding='utf-8')
        retry_result_arg = retry_out['next']['commands'][0]['argv'][-1]
        self.assertTrue(retry_result_arg.startswith('@'))
        retry_result_path = retry_result_arg[1:]

        self.assertIn(str(retry_packet_path), retry_prompt_text)
        self.assertIn(
            hashlib.sha256(retry_packet_path.read_bytes()).hexdigest(),
            retry_prompt_text,
        )
        self.assertIn(
            retry_packet['role_profile']['role_source']['path'], retry_prompt_text
        )
        self.assertIn(
            retry_packet['role_profile']['role_source']['sha256'], retry_prompt_text
        )
        self.assertIn('targeted-correctness', retry_prompt_text)
        self.assertIn(retry_result_path, retry_prompt_text)
        self.assertIn('Budget: 20 tool calls', retry_prompt_text)
        self.assertIn('tool calls', retry_prompt_text.split('## Return', 1)[1])
        self.assertIn('A2', retry_prompt_text)
        self.assertIn('Edge case handled', retry_prompt_text)
        self.assertIn('needs trace', retry_prompt_text)
        self.assertNotIn('Main returns one', retry_prompt_text)

        doc_dir = self.root / 'run-doc-only'
        code, _, stderr = run_flow(
            [
                'init',
                '--repo',
                str(self.repo),
                '--harness',
                'agentic',
                '--run-dir',
                str(doc_dir),
                '--scope',
                'docs/spec.md',
            ]
        )
        self.assertEqual(code, 0, stderr)
        code, doc_prep, stderr = run_flow(['prepare-round', '--run-dir', str(doc_dir)])
        self.assertEqual(code, 0, (doc_prep, stderr))
        self.assertTrue(doc_prep['documentation_only'])
        doc_prompt_path = Path(doc_prep['dispatches'][0]['prompt_path'])
        self.assertEqual(
            doc_prep['dispatches'][0]['prompt_sha256'],
            hashlib.sha256(doc_prompt_path.read_bytes()).hexdigest(),
        )
        doc_prompt = doc_prompt_path.read_text(encoding='utf-8')
        self.assertIn('runtime default', doc_prompt)
        self.assertIn('include_style_section=false', doc_prompt)
        self.assertIn('style section omitted', doc_prompt)

        verify_dir = self.root / 'run-verify-prompt'
        code, _, stderr = self.init_run(
            extra_args=['--scope', 'src/app.py'],
            run_dir=verify_dir,
        )
        self.assertEqual(code, 0, stderr)
        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(verify_dir)])
        self.assertEqual(code, 0, stderr)
        code, _, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(verify_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': ['src/app.py'],
                            'findings': [
                                {
                                    'severity': 'Major',
                                    'file': 'src/app.py',
                                    'line': 2,
                                    'summary': 'Return two',
                                }
                            ],
                            'acceptance': [],
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.write('src/app.py', 'def main():\n    return 2\n')
        code, _, stderr = run_flow(['record-fixes', '--run-dir', str(verify_dir)])
        self.assertEqual(code, 0, stderr)
        code, verify_prep, stderr = run_flow(
            ['prepare-round', '--run-dir', str(verify_dir)]
        )
        self.assertEqual(code, 0, (verify_prep, stderr))
        verify_packet = json.loads(
            Path(verify_prep['dispatches'][0]['packet_path']).read_text(
                encoding='utf-8'
            )
        )
        verify_prompt = Path(verify_prep['dispatches'][0]['prompt_path']).read_text(
            encoding='utf-8'
        )
        self.assertEqual(verify_packet['diff_kind'], 'fix-delta')
        self.assertEqual(verify_packet['diff_base_round'], 1)
        self.assertFalse(verify_packet['include_style_section'])
        self.assertIn('fix-delta', verify_prompt)
        self.assertIn('round 1', verify_prompt)
        self.assertIn('context only', verify_prompt)
        self.assertIn('include_style_section=false', verify_prompt)

    def test_compiled_prompt_omits_inline_diff_when_exceeding_line_limit(self):
        self.write('src/big.py', 'line_0 = 0\n')
        self.git('add', 'src/big.py')
        self.git('commit', '-qm', 'add big.py')
        large_lines = ''.join(f'line_{i} = {i}\n' for i in range(650))
        self.write('src/big.py', large_lines)
        code, _, stderr = self.init_run()
        self.assertEqual(code, 0, stderr)
        code, prepared, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, stderr)
        prompt_text = Path(prepared['dispatches'][0]['prompt_path']).read_text(
            encoding='utf-8'
        )
        self.assertIn('pre_verified_by_engine: true', prompt_text)
        self.assertNotIn('## Inline diff', prompt_text)
        self.assertIn(prepared['dispatches'][0]['diff_artifact']['path'], prompt_text)

    def test_status_gate_summary_open_retry_closed_and_invalidated(self):
        for idx in range(25):
            self.write_manifest_doc(f'docs/s_{idx:02d}.md', f'S {idx}')
        acceptance = [
            {'id': 'A1', 'text': 'G1 criterion', 'source': 'spec#1', 'group': 'g1'},
            {'id': 'A2', 'text': 'G2 criterion', 'source': 'spec#2', 'group': 'g2'},
        ]
        code, _, stderr = self.init_run(
            extra_args=['--acceptance', json.dumps(acceptance)]
        )
        self.assertEqual(code, 0, stderr)

        code, s0, stderr = run_flow(['status', '--run-dir', str(self.run_dir)])
        self.assertEqual(code, 0, (s0, stderr))
        self.assertFalse(s0['round_open'])
        self.assertFalse(s0['invalidated'])
        self.assertIsNone(s0['round_kind'])
        self.assertIsNone(s0['mode'])
        self.assertEqual(s0['pending_results'], [])
        self.assertEqual(s0['pending_retries'], [])
        self.assertIsNone(s0['retry_mode'])
        self.assertEqual(s0['coverage_retries'], 0)
        self.assertEqual(s0['acceptance_retries'], 0)
        self.assertEqual(s0['passes_left'], 3)
        self.assertEqual(s0['findings_open'], 0)
        self.assertEqual(s0['fix_changed_files'], [])
        self.assertEqual(s0['next']['command'], 'prepare-round')
        self.assertNotIn('\n', s0['summary'])
        self.assertTrue(s0['summary'].endswith('next=prepare-round'))

        code, prepared, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (prepared, stderr))
        manifest = json.loads(
            Path(prepared['manifest_path']).read_text(encoding='utf-8')
        )
        groups = {g['id']: g['paths'] for g in manifest['groups']}

        code, s_open, stderr = run_flow(['status', '--run-dir', str(self.run_dir)])
        self.assertEqual(code, 0, (s_open, stderr))
        self.assertEqual(s_open['round'], 1)
        self.assertEqual(s_open['round_kind'], 'initial-correctness')
        self.assertEqual(s_open['mode'], 'manifest')
        self.assertTrue(s_open['round_open'])
        self.assertFalse(s_open['invalidated'])
        self.assertEqual(s_open['pending_results'], ['g1', 'g2'])
        self.assertEqual(s_open['pending_retries'], [])
        self.assertIsNone(s_open['retry_mode'])
        self.assertEqual(s_open['passes_left'], 2)
        self.assertEqual(s_open['findings_open'], 0)
        self.assertEqual(s_open['next'], prepared['next'])
        self.assertNotIn('\n', s_open['summary'])
        self.assertTrue(s_open['summary'].endswith('next=result'))

        code, r1, stderr = run_flow(
            [
                'result',
                '--run-dir',
                str(self.run_dir),
                '--result',
                json.dumps(
                    {
                        'group': 'g1',
                        'read': groups['g1'],
                        'findings': [
                            {
                                'id': 'F1',
                                'severity': 'Major',
                                'file': groups['g1'][0],
                                'line': 1,
                                'summary': 'Fix required',
                            }
                        ],
                        'acceptance': [
                            {
                                'id': 'A1',
                                'status': 'met, untested',
                                'source': f'{groups["g1"][0]}:1',
                            }
                        ],
                    }
                ),
            ]
        )
        self.assertEqual(code, 0, (r1, stderr))
        code, s_partial, stderr = run_flow(['status', '--run-dir', str(self.run_dir)])
        self.assertEqual(code, 0, (s_partial, stderr))
        self.assertTrue(s_partial['round_open'])
        self.assertEqual(s_partial['pending_results'], ['g2'])
        self.assertEqual(s_partial['next'], r1['next'])
        self.assertTrue(s_partial['summary'].endswith('next=result'))

        code, r2, stderr = run_flow(
            [
                'result',
                '--run-dir',
                str(self.run_dir),
                '--result',
                json.dumps(
                    {
                        'group': 'g2',
                        'read': groups['g2'],
                        'findings': [],
                        'acceptance': [
                            {
                                'id': 'A2',
                                'status': 'blocked',
                                'reason': 'missing context',
                            }
                        ],
                    }
                ),
            ]
        )
        self.assertEqual(code, 0, (r2, stderr))
        code, s_ready_ingest, stderr = run_flow(
            ['status', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (s_ready_ingest, stderr))
        self.assertTrue(s_ready_ingest['round_open'])
        self.assertEqual(s_ready_ingest['pending_results'], [])
        self.assertEqual(s_ready_ingest['next'], r2['next'])
        self.assertTrue(s_ready_ingest['summary'].endswith('next=ingest-round'))

        code, retry_out, stderr = run_flow(
            ['ingest-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (retry_out, stderr))
        self.assertEqual(retry_out['action'], 'retry_acceptance')

        code, s_retry, stderr = run_flow(['status', '--run-dir', str(self.run_dir)])
        self.assertEqual(code, 0, (s_retry, stderr))
        self.assertTrue(s_retry['round_open'])
        self.assertEqual(s_retry['pending_results'], ['g2'])
        self.assertEqual(s_retry['pending_retries'], ['g2'])
        self.assertEqual(s_retry['retry_mode'], 'acceptance')
        self.assertEqual(s_retry['coverage_retries'], 0)
        self.assertEqual(s_retry['acceptance_retries'], 1)
        self.assertEqual(s_retry['next'], retry_out['next'])
        self.assertTrue(s_retry['summary'].endswith('next=result'))

        code, _, stderr = run_flow(
            [
                'result',
                '--run-dir',
                str(self.run_dir),
                '--merge',
                '--result',
                json.dumps(
                    {
                        'group': 'g2',
                        'read': groups['g2'],
                        'findings': [],
                        'acceptance': [
                            {
                                'id': 'A2',
                                'status': 'met, untested',
                                'source': f'{groups["g2"][0]}:1',
                            }
                        ],
                    }
                ),
            ]
        )
        self.assertEqual(code, 0, stderr)

        code, fix_out, stderr = run_flow(
            ['ingest-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (fix_out, stderr))
        self.assertEqual(fix_out['action'], 'fix')

        code, s_closed_open, stderr = run_flow(
            ['status', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (s_closed_open, stderr))
        self.assertFalse(s_closed_open['round_open'])
        self.assertFalse(s_closed_open['invalidated'])
        self.assertEqual(s_closed_open['pending_results'], [])
        self.assertEqual(s_closed_open['pending_retries'], [])
        self.assertIsNone(s_closed_open['retry_mode'])
        self.assertEqual(s_closed_open['acceptance_retries'], 1)
        self.assertEqual(s_closed_open['findings_open'], 1)
        self.assertEqual(s_closed_open['next'], fix_out['next'])
        self.assertTrue(s_closed_open['summary'].endswith('next=record-fixes'))

        code, _, stderr = run_flow(
            [
                'record-fixes',
                '--run-dir',
                str(self.run_dir),
                '--dispositions',
                json.dumps(
                    [
                        {
                            'id': 'F1',
                            'root_cause': 'missing detail',
                            'classification': 'mechanical',
                            'disposition': 'fixed',
                        }
                    ]
                ),
                '--changed-files',
                json.dumps([groups['g1'][0]]),
            ]
        )
        self.assertEqual(code, 0, stderr)

        code, s_fixed, stderr = run_flow(['status', '--run-dir', str(self.run_dir)])
        self.assertEqual(code, 0, (s_fixed, stderr))
        self.assertFalse(s_fixed['round_open'])
        self.assertEqual(s_fixed['findings_open'], 0)
        self.assertEqual(s_fixed['fix_changed_files'], [groups['g1'][0]])
        self.assertEqual(s_fixed['next']['command'], 'prepare-round')
        self.assertTrue(s_fixed['summary'].endswith('next=prepare-round'))

        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(self.run_dir)])
        self.assertEqual(code, 0, stderr)
        self.write(groups['g1'][0], '# Mutated\n')
        code, mut_out, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': [groups['g1'][0]],
                            'findings': [],
                            'acceptance': [],
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (mut_out, stderr))
        self.assertEqual(mut_out['action'], 'mutation_detected')

        code, s_inv, stderr = run_flow(['status', '--run-dir', str(self.run_dir)])
        self.assertEqual(code, 0, (s_inv, stderr))
        self.assertFalse(s_inv['round_open'])
        self.assertTrue(s_inv['invalidated'])
        self.assertEqual(s_inv['pending_results'], [])
        self.assertEqual(s_inv['next']['command'], 'prepare-round')
        self.assertIn('invalidated', s_inv['summary'])
        self.assertTrue(s_inv['summary'].endswith('next=prepare-round'))

    def test_retry_dispatched_at_prevents_double_counting_merge_duration(self):
        self.write('docs/a.md', '# A\n')
        acceptance = [
            {'id': 'A1', 'text': 'Check A', 'source': 'spec#1', 'group': 'g1'}
        ]
        code, _, stderr = self.init_run(
            extra_args=['--acceptance', json.dumps(acceptance)]
        )
        self.assertEqual(code, 0, stderr)
        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(self.run_dir)])
        self.assertEqual(code, 0, stderr)

        state_path = self.run_dir / 'flow-state.json'
        state = json.loads(state_path.read_text(encoding='utf-8'))
        state['rounds']['1']['dispatched_at'] = (
            (datetime.now(timezone.utc) - timedelta(seconds=60))
            .isoformat()
            .replace('+00:00', 'Z')
        )
        state_path.write_text(json.dumps(state), encoding='utf-8')

        code, _, stderr = run_flow(
            [
                'result',
                '--run-dir',
                str(self.run_dir),
                '--result',
                json.dumps(
                    {
                        'group': 'g1',
                        'read': ['docs/a.md'],
                        'findings': [],
                        'acceptance': [
                            {'id': 'A1', 'status': 'blocked', 'reason': 'retry needed'}
                        ],
                        'dispatch_seconds': 10.0,
                    }
                ),
            ]
        )
        self.assertEqual(code, 0, stderr)

        code, retry_out, stderr = run_flow(
            ['ingest-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (retry_out, stderr))
        self.assertEqual(retry_out['action'], 'retry_acceptance')

        after_retry = json.loads(state_path.read_text(encoding='utf-8'))
        retry_dispatched_at = after_retry['rounds']['1'].get('retry_dispatched_at')
        self.assertIsInstance(retry_dispatched_at, str)
        self.assertRegex(retry_dispatched_at, r'^\d{4}-\d{2}-\d{2}T.*Z$')

        code, merged_out, stderr = run_flow(
            [
                'result',
                '--run-dir',
                str(self.run_dir),
                '--merge',
                '--result',
                json.dumps(
                    {
                        'group': 'g1',
                        'read': ['docs/a.md'],
                        'findings': [],
                        'acceptance': [
                            {
                                'id': 'A1',
                                'status': 'met, untested',
                                'source': 'docs/a.md:1',
                            }
                        ],
                    }
                ),
            ]
        )
        self.assertEqual(code, 0, (merged_out, stderr))

        after_merge = json.loads(state_path.read_text(encoding='utf-8'))
        merged_seconds = after_merge['rounds']['1']['results']['g1']['dispatch_seconds']
        self.assertGreaterEqual(merged_seconds, 10.0)
        self.assertLess(merged_seconds, 30.0)

        cov_dir = self.root / 'run-cov-retry'
        code, _, stderr = self.init_run(
            extra_args=['--scope', 'docs/a.md'], run_dir=cov_dir
        )
        self.assertEqual(code, 0, stderr)
        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(cov_dir)])
        self.assertEqual(code, 0, stderr)
        code, cov_out, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(cov_dir),
                '--results',
                json.dumps(
                    [{'group': 'g1', 'read': [], 'findings': [], 'acceptance': []}]
                ),
            ]
        )
        self.assertEqual(code, 0, (cov_out, stderr))
        self.assertEqual(cov_out['action'], 'retry_coverage')
        cov_state = json.loads(
            (cov_dir / 'flow-state.json').read_text(encoding='utf-8')
        )
        cov_retry_at = cov_state['rounds']['1'].get('retry_dispatched_at')
        self.assertIsInstance(cov_retry_at, str)
        self.assertRegex(cov_retry_at, r'^\d{4}-\d{2}-\d{2}T.*Z$')

    def test_init_mode_stores_echoes_and_reports_closeout_mode_in_status(self):
        self.write('docs/mode.md', '# Mode\n')
        cases = (
            ('default', (), 'standard'),
            ('fast', ('--mode', 'fast'), 'fast'),
            ('standard', ('--mode', 'standard'), 'standard'),
            ('thorough', ('--mode', 'thorough'), 'thorough'),
        )
        for label, extra_args, expected_mode in cases:
            with self.subTest(case=label):
                run_dir = self.root / f'run-mode-{label}'
                code, init_out, stderr = self.init_run(
                    extra_args=extra_args, run_dir=run_dir
                )
                self.assertEqual(code, 0, (init_out, stderr))
                self.assertEqual(init_out['mode'], expected_mode)

                stored_state = json.loads(
                    (run_dir / 'flow-state.json').read_text(encoding='utf-8')
                )
                self.assertEqual(stored_state['mode'], expected_mode)

                code, status_out, stderr = run_flow(
                    ['status', '--run-dir', str(run_dir)]
                )
                self.assertEqual(code, 0, (status_out, stderr))
                self.assertEqual(status_out['closeout_mode'], expected_mode)
                self.assertIsNone(status_out['mode'])

        code, bad_out, stderr = self.init_run(
            extra_args=['--mode', 'invalid'],
            run_dir=self.root / 'run-mode-invalid',
        )
        self.assertEqual(code, 2, (bad_out, stderr))
        self.assertIn('mode', bad_out['error'])

    def test_status_defaults_closeout_mode_to_standard_when_state_omits_mode(self):
        self.write('docs/legacy.md', '# Legacy\n')
        code, init_out, stderr = self.init_run(extra_args=['--mode', 'fast'])
        self.assertEqual(code, 0, (init_out, stderr))

        state_path = self.run_dir / 'flow-state.json'
        stored_state = json.loads(state_path.read_text(encoding='utf-8'))
        stored_state.pop('mode', None)
        state_path.write_text(
            json.dumps(stored_state, ensure_ascii=True, indent=2, sort_keys=True)
            + '\n',
            encoding='utf-8',
        )

        code, status_out, stderr = run_flow(['status', '--run-dir', str(self.run_dir)])
        self.assertEqual(code, 0, (status_out, stderr))
        self.assertEqual(status_out['closeout_mode'], 'standard')
        self.assertIsNone(status_out['mode'])

    def test_record_fixes_derives_changed_files_from_pre_copy_without_flag(self):
        self.write('docs/a.md', '# A\n')
        self.write('docs/b.md', '# B\n')
        self.write('docs/c.md', '# C\n')
        os.symlink('a.md', self.repo / 'docs' / 'link-changed.md')
        os.symlink('b.md', self.repo / 'docs' / 'link-same.md')
        code, _, stderr = self.init_run()
        self.assertEqual(code, 0, stderr)
        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(self.run_dir)])
        self.assertEqual(code, 0, stderr)

        results = [
            {
                'group': 'g1',
                'read': [
                    'docs/a.md',
                    'docs/b.md',
                    'docs/c.md',
                    'docs/link-changed.md',
                    'docs/link-same.md',
                ],
                'findings': [
                    {
                        'severity': 'Major',
                        'file': 'docs/a.md',
                        'line': 1,
                        'summary': 'Fix A',
                    }
                ],
                'acceptance': [],
            }
        ]
        code, ingested, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(results),
            ]
        )
        self.assertEqual(code, 0, (ingested, stderr))
        self.assertEqual(ingested['action'], 'fix')
        self.assertNotIn('--changed-files', ingested['next']['argv'])
        self.assertNotIn('changed_files', ingested['next']['template'])

        state_after_ingest = json.loads(
            (self.run_dir / 'flow-state.json').read_text(encoding='utf-8')
        )
        base_dir = self.run_dir / 'round-1-pre'
        self.assertEqual(
            state_after_ingest['rounds']['1']['fix_base_dir'], str(base_dir.resolve())
        )
        self.assertEqual((base_dir / 'docs' / 'a.md').read_bytes(), b'# A\n')
        links_file = self.run_dir / 'round-1-pre-links.json'
        self.assertEqual(
            json.loads(links_file.read_text(encoding='utf-8')),
            {'docs/link-changed.md': 'a.md', 'docs/link-same.md': 'b.md'},
        )

        self.write('docs/a.md', '# A fixed\n')
        (self.repo / 'docs' / 'c.md').unlink()
        (self.repo / 'docs' / 'link-changed.md').unlink()
        os.symlink('b.md', self.repo / 'docs' / 'link-changed.md')

        code, recorded, stderr = run_flow(
            [
                'record-fixes',
                '--run-dir',
                str(self.run_dir),
                '--dispositions',
                json.dumps(
                    [
                        {
                            'id': 'F1',
                            'classification': 'semantic',
                            'disposition': 'fixed',
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (recorded, stderr))
        expected = ['docs/a.md', 'docs/c.md', 'docs/link-changed.md']
        self.assertEqual(recorded['changed_files'], expected)
        state_after_record = json.loads(
            (self.run_dir / 'flow-state.json').read_text(encoding='utf-8')
        )
        self.assertEqual(state_after_record['last_fix_changed_files'], expected)
        self.assertEqual(state_after_record['fix_changed_files'], expected)

    def test_record_fixes_added_path_and_explicit_list_union_with_derived_set(self):
        self.setup_two_findings_round()
        self.write('docs/a.md', '# A fixed\n')
        self.write('docs/added.md', '# Added\n')

        code, with_added, stderr = run_flow(
            [
                'record-fixes',
                '--run-dir',
                str(self.run_dir),
                '--added',
                json.dumps({'docs/added.md': 'helper extracted during fix'}),
            ]
        )
        self.assertEqual(code, 0, (with_added, stderr))
        self.assertEqual(with_added['changed_files'], ['docs/a.md', 'docs/added.md'])

        code, with_explicit, stderr = run_flow(
            [
                'record-fixes',
                '--run-dir',
                str(self.run_dir),
                '--changed-files',
                json.dumps(['docs/b.md']),
            ]
        )
        self.assertEqual(code, 0, (with_explicit, stderr))
        self.assertEqual(with_explicit['changed_files'], ['docs/a.md', 'docs/b.md'])
        stored = json.loads(
            (self.run_dir / 'flow-state.json').read_text(encoding='utf-8')
        )
        self.assertEqual(stored['last_fix_changed_files'], ['docs/a.md', 'docs/b.md'])
        self.assertEqual(
            stored['fix_changed_files'], ['docs/a.md', 'docs/added.md', 'docs/b.md']
        )

    def test_ingest_round_copy_respects_action_and_skips_invalidated_round(self):
        self.write('docs/a.md', '# A\n')

        invalidated_dir = self.root / 'run-invalidated'
        code, _, stderr = self.init_run(run_dir=invalidated_dir)
        self.assertEqual(code, 0, stderr)
        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(invalidated_dir)])
        self.assertEqual(code, 0, stderr)
        self.write('docs/a.md', '# A mutated\n')
        code, invalidated, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(invalidated_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': ['docs/a.md'],
                            'findings': [
                                {
                                    'severity': 'Major',
                                    'file': 'docs/a.md',
                                    'line': 1,
                                    'summary': 'Issue',
                                }
                            ],
                            'acceptance': [],
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (invalidated, stderr))
        self.assertEqual(invalidated['action'], 'mutation_detected')
        self.assertFalse((invalidated_dir / 'round-1-pre').exists())
        self.assertFalse((invalidated_dir / 'round-1-pre-links.json').exists())
        invalidated_state = json.loads(
            (invalidated_dir / 'flow-state.json').read_text(encoding='utf-8')
        )
        self.assertNotIn('fix_base_dir', invalidated_state['rounds']['1'])

        gate_dir = self.root / 'run-gate-copy'
        code, _, stderr = self.init_run(extra_args=['--gate'], run_dir=gate_dir)
        self.assertEqual(code, 0, stderr)
        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(gate_dir)])
        self.assertEqual(code, 0, stderr)
        code, gate_out, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(gate_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': ['docs/a.md'],
                            'findings': [
                                {
                                    'severity': 'Major',
                                    'file': 'docs/a.md',
                                    'line': 1,
                                    'summary': 'Gate issue',
                                }
                            ],
                            'acceptance': [],
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (gate_out, stderr))
        self.assertEqual(gate_out['action'], 'ask_gate_approval')
        self.assertTrue((gate_dir / 'round-1-pre' / 'docs' / 'a.md').is_file())
        gate_state = json.loads(
            (gate_dir / 'flow-state.json').read_text(encoding='utf-8')
        )
        self.assertEqual(
            gate_state['rounds']['1']['fix_base_dir'],
            str((gate_dir / 'round-1-pre').resolve()),
        )

        term_dir = self.root / 'run-terminal-copy'
        code, _, stderr = self.init_run(run_dir=term_dir)
        self.assertEqual(code, 0, stderr)
        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(term_dir)])
        self.assertEqual(code, 0, stderr)
        code, term_out, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(term_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': ['docs/a.md'],
                            'findings': [
                                {
                                    'severity': 'Minor',
                                    'file': 'docs/a.md',
                                    'line': 1,
                                    'summary': 'Small issue',
                                }
                            ],
                            'acceptance': [],
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (term_out, stderr))
        self.assertEqual(term_out['action'], 'fix_terminal')
        self.assertTrue((term_dir / 'round-1-pre' / 'docs' / 'a.md').is_file())
        term_state = json.loads(
            (term_dir / 'flow-state.json').read_text(encoding='utf-8')
        )
        self.assertEqual(
            term_state['rounds']['1']['fix_base_dir'],
            str((term_dir / 'round-1-pre').resolve()),
        )

    def test_verification_round_fix_delta_modes_and_diff_entries(self):
        self.write(
            'src/app.py',
            'def main():\n    a = 0\n    b = 2\n    c = 3\n    d = 4\n    return a + b + c + d\n',
        )
        self.write('src/removed.py', 'def old():\n    return 0\n')
        (self.repo / 'assets').mkdir(parents=True, exist_ok=True)
        (self.repo / 'assets' / 'blob.bin').write_bytes(b'\x00\x01\x02\x00')
        self.git('add', 'src/app.py', 'src/removed.py', 'assets/blob.bin')
        self.git('commit', '-qm', 'base app')

        self.write(
            'src/app.py',
            'def main():\n    a = 1\n    b = 2\n    c = 3\n    d = 4\n    return a + b + c + d\n',
        )
        (self.repo / 'assets' / 'blob.bin').write_bytes(b'\x00\x01\x02\x03')

        standard_dir = self.root / 'run-standard-delta'
        code, _, stderr = self.init_run(
            extra_args=[
                '--scope-from',
                json.dumps(['assets/blob.bin', 'src/app.py', 'src/removed.py']),
            ],
            run_dir=standard_dir,
        )
        self.assertEqual(code, 0, stderr)
        code, r1_prep, stderr = run_flow(
            ['prepare-round', '--run-dir', str(standard_dir)]
        )
        self.assertEqual(code, 0, (r1_prep, stderr))
        r1_packet = json.loads(
            Path(r1_prep['dispatches'][0]['packet_path']).read_text(encoding='utf-8')
        )
        self.assertTrue(r1_packet['include_style_section'])
        self.assertNotIn('diff_kind', r1_packet)

        r1_results = [
            {
                'group': 'g1',
                'read': ['assets/blob.bin', 'src/app.py', 'src/removed.py'],
                'findings': [
                    {
                        'severity': 'Major',
                        'file': 'src/app.py',
                        'line': 6,
                        'summary': 'Update return value',
                    }
                ],
                'acceptance': [],
            }
        ]
        code, _, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(standard_dir),
                '--results',
                json.dumps(r1_results),
            ]
        )
        self.assertEqual(code, 0, stderr)

        self.write(
            'src/app.py',
            'def main():\n    a = 1\n    b = 2\n    c = 3\n    d = 4\n    return a + b + c + d + 1\n',
        )
        self.write('src/added.py', 'def extra():\n    return 7\n')
        (self.repo / 'src' / 'removed.py').unlink()
        (self.repo / 'assets' / 'blob.bin').write_bytes(b'\x00\x01\x02\x04')

        code, _, stderr = run_flow(
            [
                'record-fixes',
                '--run-dir',
                str(standard_dir),
                '--added',
                json.dumps({'src/added.py': 'extracted helper'}),
            ]
        )
        self.assertEqual(code, 0, stderr)

        code, r2_prep, stderr = run_flow(
            ['prepare-round', '--run-dir', str(standard_dir)]
        )
        self.assertEqual(code, 0, (r2_prep, stderr))
        self.assertEqual(r2_prep['round_kind'], 'post-exit-correctness')
        r2_packet = json.loads(
            Path(r2_prep['dispatches'][0]['packet_path']).read_text(encoding='utf-8')
        )
        fix_diff_path = Path(r2_packet['diff_artifact']['path'])
        self.assertEqual(fix_diff_path.name, 'round-2-g1-fix.diff')
        self.assertEqual(r2_packet['diff_kind'], 'fix-delta')
        self.assertEqual(r2_packet['diff_base_round'], 1)
        self.assertFalse(r2_packet['include_style_section'])
        self.assertIsNone(r2_packet['second_contract'])
        self.assertEqual(r2_packet['diff_argv'][0], 'git')
        self.assertIn('diff', r2_packet['diff_argv'])
        self.assertEqual(
            r2_packet['diff_artifact']['sha256'],
            hashlib.sha256(fix_diff_path.read_bytes()).hexdigest(),
        )
        diff_text = fix_diff_path.read_text(encoding='utf-8')
        self.assertIn('--- a/src/app.py\n+++ b/src/app.py\n', diff_text)
        self.assertIn('     b = 2\n     c = 3\n     d = 4\n', diff_text)
        self.assertNotIn('-    a = 0\n', diff_text)
        self.assertNotIn(' def main():\n', diff_text)
        self.assertIn(
            '-    return a + b + c + d\n+    return a + b + c + d + 1\n', diff_text
        )
        self.assertIn('--- /dev/null\n+++ b/src/added.py\n', diff_text)
        self.assertIn('--- a/src/removed.py\n+++ /dev/null\n', diff_text)
        self.assertIn(
            '--- a/assets/blob.bin\n+++ b/assets/blob.bin\nBinary files differ\n',
            diff_text,
        )

        mode_cases = (
            ('fast', 'fix-delta', 1, False, 'round-2-g1-fix.diff', False),
            ('thorough', None, None, True, 'round-2-g1-diff.patch', True),
        )
        for (
            mode_name,
            expected_diff_kind,
            expected_base_round,
            expected_include_style,
            expected_artifact_name,
            expect_base_hunk,
        ) in mode_cases:
            with self.subTest(mode=mode_name):
                self.write(
                    'src/app.py',
                    'def main():\n    a = 1\n    b = 2\n    c = 3\n    d = 4\n    return a + b + c + d\n',
                )
                run_dir = self.root / f'run-mode-{mode_name}'
                code, _, stderr = self.init_run(
                    extra_args=['--mode', mode_name, '--scope', 'src/app.py'],
                    run_dir=run_dir,
                )
                self.assertEqual(code, 0, stderr)
                code, _, stderr = run_flow(['prepare-round', '--run-dir', str(run_dir)])
                self.assertEqual(code, 0, stderr)
                code, _, stderr = run_flow(
                    [
                        'ingest-round',
                        '--run-dir',
                        str(run_dir),
                        '--results',
                        json.dumps(
                            [
                                {
                                    'group': 'g1',
                                    'read': ['src/app.py'],
                                    'findings': [
                                        {
                                            'severity': 'Major',
                                            'file': 'src/app.py',
                                            'line': 6,
                                            'summary': 'Fix return',
                                        }
                                    ],
                                    'acceptance': [],
                                }
                            ]
                        ),
                    ]
                )
                self.assertEqual(code, 0, stderr)
                self.write(
                    'src/app.py',
                    'def main():\n    a = 1\n    b = 2\n    c = 3\n    d = 4\n    return a + b + c + d + 2\n',
                )
                code, _, stderr = run_flow(['record-fixes', '--run-dir', str(run_dir)])
                self.assertEqual(code, 0, stderr)
                code, prep, stderr = run_flow(
                    ['prepare-round', '--run-dir', str(run_dir)]
                )
                self.assertEqual(code, 0, (prep, stderr))
                pkt = json.loads(
                    Path(prep['dispatches'][0]['packet_path']).read_text(
                        encoding='utf-8'
                    )
                )
                self.assertEqual(pkt.get('diff_kind'), expected_diff_kind)
                self.assertEqual(pkt.get('diff_base_round'), expected_base_round)
                self.assertEqual(pkt['include_style_section'], expected_include_style)
                artifact_path = Path(pkt['diff_artifact']['path'])
                self.assertEqual(artifact_path.name, expected_artifact_name)
                self.assertEqual(
                    '-    a = 0\n' in artifact_path.read_text(encoding='utf-8'),
                    expect_base_hunk,
                )

        no_copy_dir = self.root / 'run-no-copy'
        self.write('src/app.py', 'def main():\n    return 1\n')
        code, _, stderr = self.init_run(
            extra_args=['--scope', 'src/app.py'], run_dir=no_copy_dir
        )
        self.assertEqual(code, 0, stderr)
        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(no_copy_dir)])
        self.assertEqual(code, 0, stderr)
        code, _, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(no_copy_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': ['src/app.py'],
                            'findings': [
                                {
                                    'severity': 'Major',
                                    'file': 'src/app.py',
                                    'line': 2,
                                    'summary': 'Fix return',
                                }
                            ],
                            'acceptance': [],
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, stderr)
        shutil.rmtree(no_copy_dir / 'round-1-pre')
        self.write('src/app.py', 'def main():\n    return 3\n')
        code, _, stderr = run_flow(
            [
                'record-fixes',
                '--run-dir',
                str(no_copy_dir),
                '--changed-files',
                json.dumps(['src/app.py']),
            ]
        )
        self.assertEqual(code, 0, stderr)
        code, no_copy_prep, stderr = run_flow(
            ['prepare-round', '--run-dir', str(no_copy_dir)]
        )
        self.assertEqual(code, 0, (no_copy_prep, stderr))
        no_copy_pkt = json.loads(
            Path(no_copy_prep['dispatches'][0]['packet_path']).read_text(
                encoding='utf-8'
            )
        )
        self.assertNotIn('diff_kind', no_copy_pkt)
        self.assertTrue(no_copy_pkt['include_style_section'])
        self.assertEqual(
            Path(no_copy_pkt['diff_artifact']['path']).name, 'round-2-g1-diff.patch'
        )

    def test_fast_mode_record_fixes_ends_ready_or_escalates_on_critical_and_unmet(self):
        self.write('docs/a.md', '# A\n')
        cases = (
            (
                'major_only_ends_ready',
                [],
                [
                    {
                        'id': 'F1',
                        'severity': 'Major',
                        'file': 'docs/a.md',
                        'line': 1,
                        'summary': 'Major issue',
                    }
                ],
                [],
                (0, 1, 0),
                'checks_and_ready',
                None,
            ),
            (
                'critical_prepares_verification',
                [],
                [
                    {
                        'id': 'F1',
                        'severity': 'Critical',
                        'file': 'docs/a.md',
                        'line': 1,
                        'summary': 'Critical defect',
                    }
                ],
                [],
                (1, 0, 0),
                'checks_and_prepare_final',
                'prepare-round',
            ),
            (
                'unmet_prepares_verification',
                [{'id': 'A1', 'text': 'Must pass', 'source': 'spec', 'group': 'g1'}],
                [
                    {
                        'id': 'F1',
                        'severity': 'Minor',
                        'file': 'docs/a.md',
                        'line': 1,
                        'summary': 'Minor note',
                    }
                ],
                [{'id': 'A1', 'status': 'unmet'}],
                (0, 0, 1),
                'checks_and_prepare_final',
                'prepare-round',
            ),
        )
        for (
            label,
            acceptance,
            findings,
            acc_results,
            expected_counts,
            expected_action,
            expected_then_command,
        ) in cases:
            with self.subTest(case=label):
                run_dir = self.root / f'run-fast-{label}'
                extra = ['--mode', 'fast']
                if acceptance:
                    extra.extend(['--acceptance', json.dumps(acceptance)])
                code, _, stderr = self.init_run(extra_args=extra, run_dir=run_dir)
                self.assertEqual(code, 0, stderr)
                code, _, stderr = run_flow(['prepare-round', '--run-dir', str(run_dir)])
                self.assertEqual(code, 0, stderr)
                code, ingested, stderr = run_flow(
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
                                    'findings': findings,
                                    'acceptance': acc_results,
                                }
                            ]
                        ),
                    ]
                )
                self.assertEqual(code, 0, (ingested, stderr))
                self.assertEqual(ingested['action'], 'fix')
                stored = json.loads(
                    (run_dir / 'flow-state.json').read_text(encoding='utf-8')
                )
                round_record = stored['rounds']['1']
                self.assertEqual(round_record['action'], 'fix')
                self.assertEqual(
                    (
                        round_record['critical_count'],
                        round_record['major_count'],
                        round_record['unmet_count'],
                    ),
                    expected_counts,
                )

                self.write('docs/a.md', f'# A fixed {label}\n')
                code, recorded, stderr = run_flow(
                    [
                        'record-fixes',
                        '--run-dir',
                        str(run_dir),
                        '--dispositions',
                        json.dumps(
                            [
                                {
                                    'id': 'F1',
                                    'classification': 'semantic',
                                    'disposition': 'fixed',
                                }
                            ]
                        ),
                    ]
                )
                self.assertEqual(code, 0, (recorded, stderr))
                self.assertEqual(recorded['action'], expected_action)
                self.assertEqual(recorded['next']['command'], 'run-check')
                self.assertEqual(
                    'then' in recorded['next'], expected_then_command is not None
                )
                self.assertEqual(
                    (recorded['next'].get('then') or {}).get('command'),
                    expected_then_command,
                )

    def _run_mechanical_fix_round(self, case):
        base = case.get('base', 'def main():\n    # old note\n    return 1\n')
        self.write('src/app.py', base)
        scope = ['src/app.py', *case.get('extra_scope', ())]
        scope_args = []
        for rel_path in scope[1:]:
            self.write(rel_path, 'OTHER = 1\n')
            scope_args += ['--scope', rel_path]
        run_dir = self.root / f'run-skip-{case["name"]}'
        code, _, stderr = self.init_run(
            extra_args=[
                '--mode',
                case.get('mode', 'standard'),
                '--scope',
                'src/app.py',
                *scope_args,
            ],
            run_dir=run_dir,
        )
        self.assertEqual(code, 0, stderr)
        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(run_dir)])
        self.assertEqual(code, 0, stderr)
        finding = {
            'id': 'F1',
            'severity': case.get('severity', 'Minor'),
            'file': 'src/app.py',
            'line': 2,
            'summary': 'Stale note',
            'standard': 'standards/code-design.md',
        }
        code, ingested, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(run_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': scope,
                            'findings': [finding],
                            'acceptance': [],
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (ingested, stderr))
        self.assertEqual(ingested['action'], 'fix')

        check_specs = case.get(
            'checks', [{'command': ['make', 'test'], 'exit_status': 0}]
        )
        early_checks = (
            self._logged_checks(run_dir, check_specs, scope)
            if case.get('log_before_fix')
            else None
        )
        self.write('src/app.py', case.get('fixed', base.replace('old', 'new')))
        if case.get('fix_keeps_old_mtime'):
            old_ns = time.time_ns() - 10 * NS_PER_SECOND
            os.utime(self.repo / 'src/app.py', ns=(old_ns, old_ns))
        if case.get('checks_before_record_fixes'):
            early_checks = self._logged_checks(
                run_dir, check_specs, scope, started_ns=time.time_ns()
            )
        record_args = [
            'record-fixes',
            '--run-dir',
            str(run_dir),
            '--dispositions',
            json.dumps(
                [
                    {
                        'id': 'F1',
                        'classification': case.get('classification', 'mechanical'),
                        'disposition': 'fixed',
                    }
                ]
            ),
        ]
        if 'added' in case:
            self.write(case['added'], 'VALUE = 1\n')
            record_args += ['--added', json.dumps({case['added']: 'split helper'})]
        if early_checks:
            record_args += ['--check-results', json.dumps(early_checks)]
        for check_argv in case.get('record_checks', ()):
            record_args += ['--check', json.dumps(check_argv)]
        code, recorded, stderr = run_flow(record_args)
        self.assertEqual(code, 0, (recorded, stderr))
        if 'after_record' in case:
            self.write('src/app.py', case['after_record'])
        prepare_args = list(case.get('prepare_args', ()))
        if early_checks is None:
            checks = self._logged_checks(
                run_dir, check_specs, scope, started_ns=time.time_ns()
            )
            if checks:
                prepare_args += ['--check-results', json.dumps(checks)]

        code, prepared, stderr = run_flow(
            ['prepare-round', '--run-dir', str(run_dir), *prepare_args]
        )
        self.assertEqual(code, 0, (prepared, stderr))
        code, status, stderr = run_flow(['status', '--run-dir', str(run_dir)])
        self.assertEqual(code, 0, (status, stderr))
        return prepared, status

    def _logged_checks(self, run_dir, checks, paths, started_ns=None):
        """Write a log for each check result and start it at started_ns, or one second before the newest scoped-file mtime for a run before the fix."""
        before_fix_ns = (
            max((self.repo / rel_path).stat().st_mtime_ns for rel_path in paths)
            - NS_PER_SECOND
        )
        logged = []
        for index, check in enumerate(checks):
            item = {
                key: value
                for key, value in check.items()
                if key not in ('log', 'started', 'started_before_fix')
            }
            if check.get('started', True):
                item['started_ns'] = (
                    before_fix_ns
                    if started_ns is None or check.get('started_before_fix')
                    else started_ns
                )
            if check.get('log', True):
                log_path = run_dir / f'post-fix-check-{index}.log'
                log_path.write_text(f'exit {check["exit_status"]}\n', encoding='utf-8')
                item['log_path'] = str(log_path)
            logged.append(item)
        return logged

    def test_standard_mode_skips_verification_for_checked_ast_equal_mechanical_fix(
        self,
    ):
        expected = {
            'reason': 'mechanical-only, AST-equal',
            'round': 1,
            'files': ['src/app.py'],
            'changed_lines': 2,
        }
        cases = (
            {'name': 'eligible'},
            {
                'name': 'record-fixes-check',
                'checks': [],
                'record_checks': [[sys.executable, '-c', 'pass']],
            },
            {
                'name': 'stale-record-fixes-result-with-fresh-prepare-check',
                'checks_before_record_fixes': True,
                'prepare_args': ['--check', json.dumps([sys.executable, '-c', 'pass'])],
            },
        )
        for case in cases:
            with self.subTest(case=case['name']):
                prepared, status = self._run_mechanical_fix_round(case)

                self.assertEqual(prepared['action'], 'checks_and_ready')
                self.assertEqual(prepared['verification_skipped'], expected)
                self.assertEqual(status['verification_skipped'], expected)

    def test_status_drops_verification_skip_after_a_later_dispatched_round(self):
        prepared, _ = self._run_mechanical_fix_round({'name': 'skip-then-final'})
        self.assertEqual(prepared['action'], 'checks_and_ready')
        run_dir = self.root / 'run-skip-skip-then-final'

        code, dispatched, stderr = run_flow(
            ['prepare-round', '--run-dir', str(run_dir), '--round-kind', 'final-style']
        )
        self.assertEqual(code, 0, (dispatched, stderr))
        self.assertEqual(dispatched['action'], 'dispatch')
        code, status, stderr = run_flow(['status', '--run-dir', str(run_dir)])

        self.assertEqual(code, 0, (status, stderr))
        self.assertNotIn('verification_skipped', status)

    def test_standard_mode_keeps_verification_round_when_a_skip_condition_fails(
        self,
    ):
        many_notes = ''.join(f'    # old note {index}\n' for index in range(21))
        cases = (
            {'name': 'semantic', 'classification': 'semantic'},
            {
                'name': 'ast-change',
                'fixed': 'def main():\n    # new note\n    return 2\n',
            },
            {
                'name': 'failed-check',
                'checks': [{'command': ['make', 'test'], 'exit_status': 1}],
            },
            {'name': 'no-checks', 'checks': []},
            {
                'name': 'check-without-log',
                'checks': [
                    {'command': ['make', 'test'], 'exit_status': 0, 'log': False}
                ],
            },
            {
                'name': 'check-started-before-fix-edit',
                'checks': [
                    {
                        'command': ['make', 'test'],
                        'exit_status': 0,
                        'started_before_fix': True,
                    }
                ],
            },
            {
                'name': 'check-without-start-time',
                'checks': [
                    {'command': ['make', 'test'], 'exit_status': 0, 'started': False}
                ],
            },
            {'name': 'check-log-before-fix-edit', 'log_before_fix': True},
            {
                'name': 'check-started-before-record-fixes',
                'fix_keeps_old_mtime': True,
                'checks_before_record_fixes': True,
            },
            {'name': 'major', 'severity': 'Major'},
            {'name': 'added-path', 'added': 'src/extra.py'},
            {
                'name': 'over-line-limit',
                'base': 'def main():\n' + many_notes + '    return 1\n',
                'fixed': 'def main():\n'
                + many_notes.replace('old', 'new')
                + '    return 1\n',
            },
            {
                'name': 'moved-after-record',
                'after_record': 'def main():\n    # later note\n    return 1\n',
            },
            {'name': 'thorough', 'mode': 'thorough'},
        )
        for case in cases:
            with self.subTest(case=case['name']):
                prepared, status = self._run_mechanical_fix_round(case)

                self.assertEqual(prepared['action'], 'dispatch')
                self.assertEqual(prepared['round_kind'], 'post-exit-correctness')
                self.assertNotIn('verification_skipped', prepared)
                self.assertNotIn('verification_skipped', status)

    def test_failed_skip_assessment_check_stops_before_dispatch(self):
        failing = [sys.executable, '-c', 'import sys; sys.exit(1)']

        prepared, status = self._run_mechanical_fix_round(
            {
                'name': 'skip-check-fails',
                'prepare_args': ('--check', json.dumps(failing)),
            }
        )

        self.assertEqual(prepared['action'], 'fix_failed_checks')
        self.assertEqual(prepared['round'], 1)
        self.assertEqual(
            [item['command'] for item in prepared['failed_checks']], [failing]
        )
        self.assertEqual(prepared['next']['command'], 'prepare-round')
        self.assertNotIn('dispatches', prepared)
        self.assertNotIn('verification_skipped', status)

    def test_round_after_failed_skip_assessment_check_reviews_check_fix_files(self):
        failing = [sys.executable, '-c', 'import sys; sys.exit(1)']
        prepared, _ = self._run_mechanical_fix_round(
            {
                'name': 'skip-check-fixed',
                'extra_scope': ['src/b.py'],
                'prepare_args': ('--check', json.dumps(failing)),
            }
        )
        self.assertEqual(prepared['action'], 'fix_failed_checks')

        self.write('src/b.py', 'OTHER = 2\n')
        code, next_round, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.root / 'run-skip-skip-check-fixed')]
        )

        self.assertEqual(code, 0, (next_round, stderr))
        self.assertEqual(
            sorted(
                rel_path
                for dispatch in next_round['dispatches']
                for rel_path in json.loads(Path(dispatch['packet_path']).read_text())[
                    'assigned_paths'
                ]
            ),
            ['src/app.py', 'src/b.py'],
        )

    def _ingest_and_fix(self, run_dir, findings, read, edits, fixed_ids):
        code, ingested, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(run_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': read,
                            'findings': findings,
                            'acceptance': [],
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (ingested, stderr))
        self.assertEqual(ingested['action'], 'fix')
        for rel_path, content in edits.items():
            self.write(rel_path, content)
        dispositions = [
            {'id': finding_id, 'classification': 'semantic', 'disposition': 'fixed'}
            for finding_id in fixed_ids
        ]
        code, recorded, stderr = run_flow(
            [
                'record-fixes',
                '--run-dir',
                str(run_dir),
                '--dispositions',
                json.dumps(dispositions),
            ]
        )
        self.assertEqual(code, 0, (recorded, stderr))

    def test_follow_up_round_skips_file_unchanged_since_last_round_with_closed_findings(
        self,
    ):
        cases = (
            {
                'name': 'unchanged-closed',
                'round2_finding': 'src/a.py',
                'round2_edits': ('src/a.py',),
                'round1_fixed': ('F1', 'F2'),
                'scope': ['src/a.py'],
                'skipped': ['src/b.py'],
            },
            {
                'name': 'edited-again',
                'round2_finding': 'src/a.py',
                'round2_edits': ('src/a.py', 'src/b.py'),
                'round1_fixed': ('F1', 'F2'),
                'scope': ['src/a.py', 'src/b.py'],
                'skipped': None,
            },
            {
                'name': 'last-round-finding',
                'round2_finding': 'src/b.py',
                'round2_edits': ('src/a.py',),
                'round1_fixed': ('F1', 'F2'),
                'scope': ['src/a.py', 'src/b.py'],
                'skipped': None,
            },
            {
                'name': 'open-finding',
                'round2_finding': 'src/a.py',
                'round2_edits': ('src/a.py',),
                'round1_fixed': ('F1',),
                'scope': ['src/a.py', 'src/b.py'],
                'skipped': None,
            },
        )
        for case in cases:
            with self.subTest(case=case['name']):
                run_dir = self.root / f'run-unchanged-{case["name"]}'
                self._run_two_fix_rounds(
                    run_dir,
                    case['round1_fixed'],
                    case['round2_finding'],
                    case['round2_edits'],
                )

                code, prepared, stderr = run_flow(
                    ['prepare-round', '--run-dir', str(run_dir)]
                )

                self.assertEqual(code, 0, (prepared, stderr))
                self.assertEqual(prepared['action'], 'dispatch')
                self.assertEqual(prepared['round'], 3)
                self.assertEqual(prepared.get('unchanged_skipped'), case['skipped'])
                self.assertEqual(self._round_paths(run_dir, 3), case['scope'])

    def _run_two_fix_rounds(
        self, run_dir, round1_fixed, round2_finding, round2_edits, mode='thorough'
    ):
        """Review src/a.py and src/b.py, fix, run a fix-delta correctness round, and fix again."""

        def finding(finding_id, rel_path):
            return {
                'id': finding_id,
                'severity': 'Major',
                'file': rel_path,
                'line': 1,
                'summary': 'Wrong value',
                'standard': 'standards/code-style.md',
            }

        self.write('src/a.py', 'A = 1\n')
        self.write('src/b.py', 'B = 1\n')
        code, _, stderr = self.init_run(
            extra_args=[
                '--mode',
                mode,
                '--scope',
                'src/a.py',
                '--scope',
                'src/b.py',
            ],
            run_dir=run_dir,
        )
        self.assertEqual(code, 0, stderr)
        both = ['src/a.py', 'src/b.py']
        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(run_dir)])
        self.assertEqual(code, 0, stderr)
        self._ingest_and_fix(
            run_dir,
            [finding('F1', 'src/a.py'), finding('F2', 'src/b.py')],
            both,
            {'src/a.py': 'A = 2\n', 'src/b.py': 'B = 2\n'},
            round1_fixed,
        )
        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(run_dir)])
        self.assertEqual(code, 0, stderr)
        self._ingest_and_fix(
            run_dir,
            [finding('F3', round2_finding)],
            both,
            {rel_path: 'VALUE = 3\n' for rel_path in round2_edits},
            ('F3',),
        )

    def _round_paths(self, run_dir, round_num):
        state = json.loads((run_dir / 'flow-state.json').read_text())
        return sorted(
            rel_path
            for group in state['rounds'][str(round_num)]['groups'].values()
            for rel_path in group['paths']
        )

    def test_final_style_round_keeps_file_only_a_correctness_only_round_saw(self):
        run_dir = self.root / 'run-unchanged-final-style'
        self._run_two_fix_rounds(
            run_dir, ('F1', 'F2'), 'src/a.py', ('src/a.py',), mode='standard'
        )

        code, prepared, stderr = run_flow(
            ['prepare-round', '--run-dir', str(run_dir), '--round-kind', 'final-style']
        )

        self.assertEqual(code, 0, (prepared, stderr))
        self.assertEqual(prepared['action'], 'dispatch')
        self.assertEqual(prepared['round_kind'], 'final-style')
        self.assertIsNone(prepared.get('unchanged_skipped'))
        self.assertEqual(self._round_paths(run_dir, 3), ['src/a.py', 'src/b.py'])

    def _prepare_with_sync_check(self, name, recipe):
        self.write('Makefile', f'sync-check:\n\t@{recipe}\n')
        self.write('src/app.py', 'VALUE = 1\n')
        run_dir = self.root / f'run-sync-{name}'
        code, _, stderr = self.init_run(
            extra_args=['--scope', 'src/app.py'], run_dir=run_dir
        )
        self.assertEqual(code, 0, stderr)
        code, prepared, stderr = run_flow(['prepare-round', '--run-dir', str(run_dir)])
        self.assertEqual(code, 0, (prepared, stderr))
        sync_checks = [
            item
            for item in prepared['check_results']
            if item['command'] == ['make', 'sync-check']
        ]
        self.assertEqual(len(sync_checks), 1)
        return prepared, sync_checks[0]

    def test_pre_round_gate_dispatches_review_after_passing_make_sync_check(self):
        prepared, sync_check = self._prepare_with_sync_check('passing', 'true')

        self.assertEqual(prepared['action'], 'dispatch')
        self.assertEqual(sync_check['exit_status'], 0)

    def test_pre_round_gate_stops_on_failing_make_sync_check(self):
        prepared, sync_check = self._prepare_with_sync_check('failing', 'false')

        self.assertEqual(prepared['action'], 'fix_style_gate')
        self.assertNotEqual(sync_check['exit_status'], 0)
        self.assertEqual(
            [item['tool'] for item in prepared['diagnostics']], ['sync-check']
        )
        self.assertNotIn('dispatches', prepared)

    def _review_fix_and_prepare(
        self,
        run_dir,
        scope,
        finding_file,
        edits,
        record_args=(),
        prepare_args=(),
        init_args=(),
        agent_id=None,
    ):
        init_args = ['--mode', 'standard', *init_args]
        for rel_path in scope:
            init_args += ['--scope', rel_path]
        code, _, stderr = self.init_run(extra_args=init_args, run_dir=run_dir)
        self.assertEqual(code, 0, stderr)
        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(run_dir)])
        self.assertEqual(code, 0, stderr)
        finding = {
            'id': 'F1',
            'severity': 'Major',
            'file': finding_file,
            'line': 1,
            'summary': 'Wrong value',
            'standard': 'standards/code-style.md',
        }
        result = {
            'group': 'g1',
            'read': list(scope),
            'findings': [finding],
            'acceptance': [],
            **({'agent_id': agent_id} if agent_id else {}),
        }
        code, ingested, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(run_dir),
                '--results',
                json.dumps([result]),
            ]
        )
        self.assertEqual(code, 0, (ingested, stderr))
        self.assertEqual(ingested['action'], 'fix')
        for rel_path, content in edits.items():
            self.write(rel_path, content)
        dispositions = [
            {'id': 'F1', 'classification': 'semantic', 'disposition': 'fixed'}
        ]
        code, recorded, stderr = run_flow(
            [
                'record-fixes',
                '--run-dir',
                str(run_dir),
                '--dispositions',
                json.dumps(dispositions),
                *record_args,
            ]
        )
        self.assertEqual(code, 0, (recorded, stderr))
        code, prepared, stderr = run_flow(
            ['prepare-round', '--run-dir', str(run_dir), *prepare_args]
        )
        self.assertEqual(code, 0, (prepared, stderr))
        return prepared

    _DELTA_BASE = (
        'def helper(value):\n    return value + 1\n\n\ndef other():\n    return 0\n'
    )

    def _delta_dispatch(self, name, base, edits, record_args=(), agent_id=None):
        self.write('src/app.py', base)
        prepared = self._review_fix_and_prepare(
            self.root / f'run-delta-{name}',
            ['src/app.py'],
            'src/app.py',
            edits,
            record_args=record_args,
            agent_id=agent_id,
        )
        self.assertEqual(prepared['action'], 'dispatch')
        [dispatch] = prepared['dispatches']
        packet = json.loads(Path(dispatch['packet_path']).read_text())
        return dispatch, packet['delta_context']

    def _helper_caller_refs(self, context):
        return [(ref['path'], ref['line']) for ref in context['callers']['helper']]

    def test_fix_delta_round_bounds_review_to_touched_symbols_and_callers(self):
        self.write('src/use.py', 'from app import helper\n\nRESULT = helper(1)\n')
        self.git('add', 'src/use.py')
        self.git('commit', '-qm', 'caller')
        cases = (('fresh', None), ('resume', 'agent-a'))
        for dispatch_mode, agent_id in cases:
            with self.subTest(dispatch_mode=dispatch_mode):
                dispatch, context = self._delta_dispatch(
                    f'bounded-{dispatch_mode}',
                    self._DELTA_BASE,
                    {'src/app.py': self._DELTA_BASE.replace('+ 1', '+ 2')},
                    agent_id=agent_id,
                )
                prompt_text = Path(dispatch['prompt_path']).read_text()

                self.assertEqual(dispatch['dispatch_mode'], dispatch_mode)
                self.assertEqual(dispatch['review_scope'], 'delta')
                self.assertEqual(
                    context['touched_symbols'],
                    [{'path': 'src/app.py', 'symbol': 'helper', 'line': 1}],
                )
                self.assertEqual(
                    self._helper_caller_refs(context),
                    [('src/use.py', '1'), ('src/use.py', '3')],
                )
                self.assertIn('Review scope: `delta`', prompt_text)
                self.assertIn('`helper`', prompt_text)
                self.assertIn('`src/use.py:3`', prompt_text)

    def test_fix_delta_callers_include_untracked_modules(self):
        self.write('src/new_use.py', 'from app import helper\n\nRESULT = helper(1)\n')

        dispatch, context = self._delta_dispatch(
            'untracked-caller',
            self._DELTA_BASE,
            {'src/app.py': self._DELTA_BASE.replace('+ 1', '+ 2')},
        )

        self.assertEqual(dispatch['review_scope'], 'delta')
        self.assertEqual(
            self._helper_caller_refs(context),
            [('src/new_use.py', '1'), ('src/new_use.py', '3')],
        )

    def test_fix_delta_round_falls_back_to_whole_file_for_unbounded_delta(self):
        large = ''.join(f'VALUE_{index} = {index}\n' for index in range(400))
        cases = (
            {
                'name': 'huge',
                'base': large,
                'edits': {'src/app.py': large.replace(' = ', ' = 1 + ')},
                'record': (),
                'reason': 'fix delta exceeds the inline diff limit',
            },
            {
                'name': 'added-path',
                'base': self._DELTA_BASE,
                'edits': {
                    'src/app.py': self._DELTA_BASE.replace('+ 1', '+ 2'),
                    'src/extra.py': 'EXTRA = 1\n',
                },
                'record': ('--added', json.dumps({'src/extra.py': 'split helper'})),
                'reason': 'fix delta adds, deletes, or renames a path',
            },
        )
        for case in cases:
            with self.subTest(case=case['name']):
                dispatch, context = self._delta_dispatch(
                    case['name'], case['base'], case['edits'], case['record']
                )

                self.assertEqual(dispatch['review_scope'], 'whole-file')
                self.assertEqual(context['reason'], case['reason'])
                self.assertNotIn('touched_symbols', context)
                self.assertIn(case['reason'], Path(dispatch['prompt_path']).read_text())

    def test_fix_delta_hunk_lines_that_look_like_file_headers_stay_hunk_lines(self):
        self.write('q.sql', 'SELECT 1;\nSELECT 2;\n')
        self.write('notes.txt', 'one\n++ b/x\ntwo\n')
        diff_text = (
            '--- a/q.sql\n+++ b/q.sql\n@@ -1,3 +1,2 @@\n'
            ' SELECT 1;\n--- old comment\n SELECT 2;\n'
            '--- a/notes.txt\n+++ b/notes.txt\n@@ -1,2 +1,3 @@\n'
            ' one\n+++ b/x\n two\n'
        )

        context = bound_fix_delta(
            diff_text, str(self.repo), set(), ['notes.txt', 'q.sql']
        )

        self.assertEqual(context['review_scope'], 'delta')
        self.assertEqual(
            context['touched_symbols'],
            [
                {'path': 'notes.txt', 'symbol': '<module>', 'line': None},
                {'path': 'q.sql', 'symbol': '<module>', 'line': None},
            ],
        )

    def test_fix_delta_falls_back_to_whole_file_for_assigned_path_without_hunk(self):
        self.write('src/a.py', 'A = 2\n')
        self.write('src/b.py', 'B = 1\n')
        diff_text = '--- a/src/a.py\n+++ b/src/a.py\n@@ -1 +1 @@\n-A = 1\n+A = 2\n'

        context = bound_fix_delta(
            diff_text, str(self.repo), set(), ['src/a.py', 'src/b.py']
        )

        self.assertEqual(
            context,
            {
                'review_scope': 'whole-file',
                'reason': 'assigned path has no fix-delta hunk: src/b.py',
            },
        )

    def test_fix_delta_last_line_newline_change_keeps_later_files_bounded(self):
        body = 'def f():\n' + ''.join(f'    print({i})\n' for i in range(8))
        later = 'def h():\n    return 1\n\n\ndef g():\n    return 0\n'
        cases = (
            ('newline-added', body + 'X = 1', body + 'X = 2\n'),
            ('newline-removed', body + 'X = 1\n', body + 'X = 2'),
        )
        for name, base, edited in cases:
            with self.subTest(case=name):
                self.write('src/a.py', base)
                self.write('src/b.py', later)
                prepared = self._review_fix_and_prepare(
                    self.root / f'run-delta-eol-{name}',
                    ['src/a.py', 'src/b.py'],
                    'src/a.py',
                    {'src/a.py': edited, 'src/b.py': later.replace('0', '9')},
                )
                [dispatch] = prepared['dispatches']
                packet = json.loads(Path(dispatch['packet_path']).read_text())

                self.assertEqual(
                    packet['delta_context']['touched_symbols'],
                    [
                        {'path': 'src/a.py', 'symbol': '<module>', 'line': None},
                        {'path': 'src/b.py', 'symbol': 'g', 'line': 5},
                    ],
                )

    def test_fix_delta_numbers_lines_like_unified_diff_and_ast(self):
        prints = ''.join(f'    print({i})\n' for i in range(8))
        cases = (
            (
                'form-feed-python',
                'src/a.py',
                'def f():\n    return 1\n\x0c\ndef g():\n    return 0\n',
                'def f():\n    return 1\n\x0c\ndef g():\n    return 9\n',
                ('delta', [{'path': 'src/a.py', 'symbol': 'g', 'line': 4}]),
            ),
            (
                'form-feed-regex',
                'src/a.js',
                'function f() {\n  a();\x0c b();\n}\n'
                'function g() { return 0; }\nfunction h() { return 1; }\n',
                'function f() {\n  a();\x0c b();\n}\n'
                'function g() { return 9; }\nfunction h() { return 1; }\n',
                ('delta', [{'path': 'src/a.js', 'symbol': 'g', 'line': 4}]),
            ),
            (
                'lone-cr-outside-hunk',
                'src/a.py',
                f'X = 1  # a\rb = 2\ndef f():\n{prints}def g():\n    return 0\n',
                f'X = 1  # a\rb = 2\ndef f():\n{prints}def g():\n    return 9\n',
                ('whole-file', None),
            ),
            (
                'lone-cr-removed-line',
                'src/a.py',
                'X = 1  # a\rb = 2\n\n\ndef g():\n    return 0\n',
                'X = 1\n\n\ndef g():\n    return 0\n',
                ('whole-file', None),
            ),
        )
        for name, rel_path, base, edited, expected in cases:
            with self.subTest(case=name):
                self.write(rel_path, base)
                prepared = self._review_fix_and_prepare(
                    self.root / f'run-delta-lines-{name}',
                    [rel_path],
                    rel_path,
                    {rel_path: edited},
                )
                [dispatch] = prepared['dispatches']
                context = json.loads(Path(dispatch['packet_path']).read_text())[
                    'delta_context'
                ]

                self.assertEqual(
                    (context['review_scope'], context.get('touched_symbols')),
                    expected,
                )

    def test_prepare_round_clamps_routed_effort_to_supported_efforts(self):
        self.write('src/app.py', 'VALUE = 1\n')

        prepared = self._review_fix_and_prepare(
            self.root / 'run-effort-clamp',
            ['src/app.py'],
            'src/app.py',
            {'src/app.py': 'VALUE = 2\n'},
            prepare_args=('--round-kind', 'final-style'),
            init_args=('--supported-efforts', 'medium,high'),
        )

        [dispatch] = prepared['dispatches']
        self.assertEqual(
            (dispatch['effort'], dispatch.get('routed_effort')), ('medium', 'low')
        )

    def test_init_rejects_unknown_supported_effort(self):
        self.write('src/app.py', 'VALUE = 1\n')

        code, out, _ = self.init_run(
            extra_args=['--scope', 'src/app.py', '--supported-efforts', 'turbo'],
            run_dir=self.root / 'run-effort-bad',
        )

        self.assertNotEqual(code, 0, out)

    def _ingest_follow_up_with_delta_check(
        self,
        name,
        check_argv,
        flags=(),
        ingest_flags=(),
        round_kind='post-exit-correctness',
        collect_before_ingest=False,
    ):
        self.write('src/app.py', 'VALUE = 1\n')
        self.write('src/b.py', 'OTHER = 1\n')
        run_dir = self.root / f'run-supersede-{name}'
        prepared = self._review_fix_and_prepare(
            run_dir,
            ['src/app.py', 'src/b.py'],
            'src/app.py',
            {'src/app.py': 'VALUE = 2\n'},
            prepare_args=(
                '--round-kind',
                round_kind,
                '--check',
                json.dumps(check_argv),
                *flags,
            ),
        )
        if prepared['action'] != 'dispatch':
            return run_dir, prepared, []
        if collect_before_ingest:
            run_flow(['collect-checks', '--run-dir', str(run_dir), '--timeout', '60'])
        late_finding = {
            'id': 'F2',
            'severity': 'Minor',
            'file': 'src/app.py',
            'line': 1,
            'summary': 'Rename VALUE',
            'standard': 'standards/code-style.md',
        }
        result = {
            'group': prepared['dispatches'][0]['group'],
            'read': ['src/app.py'],
            'findings': [late_finding],
            'acceptance': [],
        }
        code, ingested, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(run_dir),
                '--results',
                json.dumps([result]),
                *ingest_flags,
            ]
        )
        self.assertEqual(code, 0, (ingested, stderr))
        ledger = json.loads((run_dir / 'dispositions.json').read_text())
        round_two = [f for f in ledger['findings'] if f.get('round') == 2]
        return run_dir, ingested, round_two

    def test_follow_up_ingest_with_pending_groups_fails_before_async_check_wait(self):
        unknown_group = [{'group': 'no-such-group', 'findings': [], 'acceptance': []}]
        cases = (
            ('pending-groups', (), 'pending group results'),
            (
                'unknown-group',
                ('--results', json.dumps(unknown_group)),
                'unknown group in results',
            ),
        )
        for name, ingest_args, expected_error in cases:
            with self.subTest(case=name):
                release = self.root / f'release-check-{name}'
                finished = self.root / f'check-finished-{name}'
                held_check = [
                    sys.executable,
                    '-c',
                    'import pathlib, sys, time\n'
                    'release, finished = map(pathlib.Path, sys.argv[1:])\n'
                    'deadline = time.monotonic() + 60\n'
                    'while not release.exists() and time.monotonic() < deadline:\n'
                    '    time.sleep(0.05)\n'
                    'finished.write_text("done")\n',
                    str(release),
                    str(finished),
                ]
                self.write('src/app.py', 'VALUE = 1\n')
                run_dir = self.root / f'run-before-wait-{name}'
                prepared = self._review_fix_and_prepare(
                    run_dir,
                    ['src/app.py'],
                    'src/app.py',
                    {'src/app.py': 'VALUE = 2\n'},
                    prepare_args=('--check', json.dumps(held_check), '--async-checks'),
                )
                self.assertEqual(prepared['action'], 'dispatch')

                code, ingested, _ = run_flow(
                    ['ingest-round', '--run-dir', str(run_dir), *ingest_args]
                )
                check_finished_during_ingest = finished.exists()
                release.write_text('go')
                run_flow(
                    ['collect-checks', '--run-dir', str(run_dir), '--timeout', '60']
                )

                self.assertEqual(
                    (
                        code,
                        ingested['error'].split(':')[0],
                        check_finished_during_ingest,
                    ),
                    (2, expected_error, False),
                )

    def test_passing_delta_check_keeps_follow_up_review_result(self):
        _, ingested, round_two = self._ingest_follow_up_with_delta_check(
            'sync-passing', [sys.executable, '-c', 'pass']
        )

        self.assertEqual(ingested['action'], 'fix_terminal')
        self.assertEqual(len(round_two), 1)

    def test_failed_delta_check_supersedes_follow_up_review_result(self):
        cases = (
            {'name': 'sync-failing', 'delay': 0, 'expected_round': 2},
            {
                'name': 'async-failing',
                'delay': 0,
                'flags': ('--async-checks',),
                'expected_round': 3,
            },
            {
                'name': 'async-failing-after-check-wait',
                'delay': 3,
                'flags': ('--async-checks',),
                'ingest_flags': ('--check-wait', '0'),
                'expected_round': 3,
            },
            {
                'name': 'async-failing-collected-before-ingest',
                'delay': 0,
                'flags': ('--async-checks',),
                'collect_before_ingest': True,
                'expected_round': 3,
            },
            {
                'name': 'final-style-sync-failing',
                'delay': 0,
                'round_kind': 'final-style',
                'expected_round': 2,
            },
            {
                'name': 'final-style-async-failing',
                'delay': 0,
                'flags': ('--async-checks',),
                'round_kind': 'final-style',
                'expected_round': 3,
            },
        )
        for case in cases:
            with self.subTest(case=case['name']):
                marker = self.root / f'check-fails-{case["name"]}'
                marker.write_text('fail')
                check = [
                    sys.executable,
                    '-c',
                    f'import os, sys, time; time.sleep({case["delay"]}); '
                    f'sys.exit(os.path.exists({str(marker)!r}))',
                ]
                round_kind = case.get('round_kind', 'post-exit-correctness')
                run_dir, outcome, round_two = self._ingest_follow_up_with_delta_check(
                    case['name'],
                    check,
                    case.get('flags', ()),
                    case.get('ingest_flags', ()),
                    round_kind,
                    case.get('collect_before_ingest', False),
                )

                self.assertEqual(outcome['action'], 'fix_failed_checks')
                self.assertEqual(
                    [item['command'] for item in outcome['failed_checks']],
                    [check],
                )
                self.assertEqual(round_two, [])

                marker.unlink()

                self.write('src/b.py', 'OTHER = 2\n')
                code, next_round, stderr = run_flow(outcome['next']['argv'][2:])

                self.assertEqual(code, 0, (next_round, stderr))
                self.assertEqual(
                    (next_round['round'], next_round['round_kind']),
                    (case['expected_round'], round_kind),
                )
                self.assertEqual(
                    sorted(
                        rel_path
                        for dispatch in next_round['dispatches']
                        for rel_path in json.loads(
                            Path(dispatch['packet_path']).read_text()
                        )['assigned_paths']
                    ),
                    ['src/app.py', 'src/b.py'],
                )

    def test_next_argv_after_fixed_sync_delta_check_keeps_follow_up_review(self):
        marker = self.root / 'delta-check-fails'
        marker.write_text('fail')
        marker_check = [
            sys.executable,
            '-c',
            f'import os, sys; sys.exit(os.path.exists({str(marker)!r}))',
        ]
        run_dir, stopped, _ = self._ingest_follow_up_with_delta_check(
            'sync-fixed', marker_check
        )
        self.assertEqual(stopped['action'], 'fix_failed_checks')
        marker.unlink()
        self.write('src/b.py', 'OTHER = 2\n')

        code, prepared, stderr = run_flow(stopped['next']['argv'][2:])
        self.assertEqual(code, 0, (prepared, stderr))
        result = {
            'group': prepared['dispatches'][0]['group'],
            'read': ['src/app.py', 'src/b.py'],
            'findings': [],
            'acceptance': [],
        }
        code, ingested, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(run_dir),
                '--results',
                json.dumps([result]),
            ]
        )

        self.assertEqual(code, 0, (ingested, stderr))
        self.assertEqual(
            (prepared['round'], ingested['action']), (2, 'checks_and_ready')
        )

    def test_async_check_collected_after_its_round_closed_keeps_next_review(self):
        release = self.root / 'release-late-check'
        held_failing = [
            sys.executable,
            '-c',
            'import pathlib, sys, time\n'
            'deadline = time.monotonic() + 60\n'
            'while not pathlib.Path(sys.argv[1]).exists()'
            ' and time.monotonic() < deadline:\n'
            '    time.sleep(0.05)\n'
            'sys.exit(1)\n',
            str(release),
        ]
        self.write('src/app.py', 'VALUE = 1\n')
        run_dir = self.root / 'run-late-async-check'
        code, _, stderr = self.init_run(
            extra_args=['--mode', 'standard', '--scope', 'src/app.py'],
            run_dir=run_dir,
        )
        self.assertEqual(code, 0, stderr)
        self._review_and_fix_round_one(
            run_dir,
            ('--check', json.dumps(held_failing), '--async-checks'),
            ('--check-wait', '0'),
        )
        release.write_text('go')
        code, collected, stderr = run_flow(
            ['collect-checks', '--run-dir', str(run_dir), '--timeout', '60']
        )
        self.assertEqual(code, 0, (collected, stderr))
        self.assertEqual(
            [item['command'] for item in collected['failed_checks']], [held_failing]
        )
        code, prepared, stderr = run_flow(['prepare-round', '--run-dir', str(run_dir)])
        self.assertEqual(code, 0, (prepared, stderr))

        code, ingested, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(run_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': prepared['dispatches'][0]['group'],
                            'read': ['src/app.py'],
                            'findings': [],
                            'acceptance': [],
                        }
                    ]
                ),
            ]
        )

        self.assertEqual(code, 0, (ingested, stderr))
        self.assertEqual(
            (prepared['round'], ingested['action']), (2, 'checks_and_ready')
        )

    def _review_and_fix_round_one(self, run_dir, prepare_args, ingest_args):
        code, prepared, stderr = run_flow(
            ['prepare-round', '--run-dir', str(run_dir), *prepare_args]
        )
        self.assertEqual(code, 0, (prepared, stderr))
        finding = {
            'id': 'F1',
            'severity': 'Major',
            'file': 'src/app.py',
            'line': 1,
            'summary': 'Wrong value',
            'standard': 'standards/code-style.md',
        }
        code, ingested, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(run_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': prepared['dispatches'][0]['group'],
                            'read': ['src/app.py'],
                            'findings': [finding],
                            'acceptance': [],
                        }
                    ]
                ),
                *ingest_args,
            ]
        )
        self.assertEqual(code, 0, (ingested, stderr))
        self.write('src/app.py', 'VALUE = 2\n')
        code, recorded, stderr = run_flow(
            [
                'record-fixes',
                '--run-dir',
                str(run_dir),
                '--dispositions',
                json.dumps(
                    [{'id': 'F1', 'classification': 'semantic', 'disposition': 'fixed'}]
                ),
            ]
        )
        self.assertEqual(code, 0, (recorded, stderr))

    def _kill_async_checks(self, run_dir):
        state = json.loads((run_dir / 'flow-state.json').read_text())
        for item in state.get('async_checks') or ():
            os.killpg(item['pid'], signal.SIGKILL)

    @unittest.skipUnless(os.name == 'posix', 'kills async check process groups')
    def test_follow_up_ingest_supersedes_by_latest_check_result_of_its_round(self):
        marker = self.root / 'check-fails'
        marker_check = [
            sys.executable,
            '-c',
            f'import os, sys; sys.exit(os.path.exists({str(marker)!r}))',
        ]
        slow_check = [sys.executable, '-c', 'import time; time.sleep(60)']
        cases = (
            {
                'name': 'failure-fixed-then-check-passes',
                'check': marker_check,
                'fix_after_collect': True,
                'prepare_args': ('--check', json.dumps(marker_check)),
                'expected_action': 'checks_and_ready',
            },
            {
                'name': 'dead-check-of-command-that-died-earlier',
                'check': slow_check,
                'first_prepare_args': (
                    '--check',
                    json.dumps(slow_check),
                    '--async-checks',
                ),
                'kill': True,
                'collect_after_prepare': True,
                'expected_action': 'fix_failed_checks',
            },
        )
        for case in cases:
            with self.subTest(case=case['name']):
                marker.write_text('fail')
                self.write('src/app.py', 'VALUE = 1\n')
                run_dir = self.root / f'run-latest-check-{case["name"]}'
                code, _, stderr = self.init_run(
                    extra_args=['--mode', 'standard', '--scope', 'src/app.py'],
                    run_dir=run_dir,
                )
                self.assertEqual(code, 0, stderr)
                code, prepared, stderr = run_flow(
                    [
                        'prepare-round',
                        '--run-dir',
                        str(run_dir),
                        *case.get('first_prepare_args', ()),
                    ]
                )
                self.assertEqual(code, 0, (prepared, stderr))
                if case.get('kill'):
                    self._kill_async_checks(run_dir)
                finding = {
                    'id': 'F1',
                    'severity': 'Major',
                    'file': 'src/app.py',
                    'line': 1,
                    'summary': 'Wrong value',
                    'standard': 'standards/code-style.md',
                }
                code, ingested, stderr = run_flow(
                    [
                        'ingest-round',
                        '--run-dir',
                        str(run_dir),
                        '--results',
                        json.dumps(
                            [
                                {
                                    'group': 'g1',
                                    'read': ['src/app.py'],
                                    'findings': [finding],
                                    'acceptance': [],
                                }
                            ]
                        ),
                    ]
                )
                self.assertEqual(code, 0, (ingested, stderr))
                self.write('src/app.py', 'VALUE = 2\n')
                record_args = [
                    'record-fixes',
                    '--run-dir',
                    str(run_dir),
                    '--dispositions',
                    json.dumps(
                        [
                            {
                                'id': 'F1',
                                'classification': 'semantic',
                                'disposition': 'fixed',
                            }
                        ]
                    ),
                ]
                code, recorded, stderr = run_flow(
                    [
                        *record_args,
                        '--check',
                        json.dumps(case['check']),
                        '--async-checks',
                    ]
                )
                self.assertEqual(code, 0, (recorded, stderr))
                if case.get('kill'):
                    self._kill_async_checks(run_dir)
                if case.get('fix_after_collect'):
                    run_flow(
                        ['collect-checks', '--run-dir', str(run_dir), '--timeout', '60']
                    )
                    marker.unlink()
                    self.write('src/app.py', 'VALUE = 3\n')
                    code, recorded, stderr = run_flow(record_args)
                    self.assertEqual(code, 0, (recorded, stderr))
                code, prepared, stderr = run_flow(
                    [
                        'prepare-round',
                        '--run-dir',
                        str(run_dir),
                        *case.get('prepare_args', ()),
                    ]
                )
                self.assertEqual(code, 0, (prepared, stderr))
                if case.get('collect_after_prepare'):
                    run_flow(
                        ['collect-checks', '--run-dir', str(run_dir), '--timeout', '60']
                    )
                code, ingested, stderr = run_flow(
                    [
                        'ingest-round',
                        '--run-dir',
                        str(run_dir),
                        '--results',
                        json.dumps(
                            [
                                {
                                    'group': prepared['dispatches'][0]['group'],
                                    'read': ['src/app.py'],
                                    'findings': [],
                                    'acceptance': [],
                                }
                            ]
                        ),
                    ]
                )

                self.assertEqual(code, 0, (ingested, stderr))
                self.assertEqual(ingested['action'], case['expected_action'])

    def test_verification_round_code_design_terminal_by_mode(self):
        cases = (
            (
                'standard',
                {
                    'id': 'F1',
                    'severity': 'Minor',
                    'file': 'docs/a.md',
                    'line': 1,
                    'summary': 'Round 1 design issue',
                    'standard': 'standards/code-design.md',
                },
                'fix_terminal',
                'checks_and_ready',
                None,
            ),
            (
                'fast',
                {
                    'id': 'F1',
                    'severity': 'Critical',
                    'file': 'docs/a.md',
                    'line': 1,
                    'summary': 'Round 1 critical issue',
                },
                'fix_terminal',
                'checks_and_ready',
                None,
            ),
            (
                'thorough',
                {
                    'id': 'F1',
                    'severity': 'Minor',
                    'file': 'docs/a.md',
                    'line': 1,
                    'summary': 'Round 1 design issue',
                    'standard': 'standards/code-design.md',
                },
                'fix',
                'checks_and_prepare_final',
                'prepare-round',
            ),
        )
        for (
            mode_name,
            r1_finding,
            expected_r2_action,
            expected_r2_record_action,
            expected_then_command,
        ) in cases:
            with self.subTest(mode=mode_name):
                self.write('docs/a.md', f'# Base {mode_name}\n')
                run_dir = self.root / f'run-verify-{mode_name}'
                code, _, stderr = self.init_run(
                    extra_args=['--mode', mode_name, '--scope', 'docs/a.md'],
                    run_dir=run_dir,
                )
                self.assertEqual(code, 0, stderr)
                code, _, stderr = run_flow(['prepare-round', '--run-dir', str(run_dir)])
                self.assertEqual(code, 0, stderr)
                code, r1_ingest, stderr = run_flow(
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
                                    'findings': [r1_finding],
                                    'acceptance': [],
                                }
                            ]
                        ),
                    ]
                )
                self.assertEqual(code, 0, (r1_ingest, stderr))
                self.assertEqual(r1_ingest['action'], 'fix')

                self.write('docs/a.md', f'# Fixed r1 {mode_name}\n')
                code, r1_recorded, stderr = run_flow(
                    [
                        'record-fixes',
                        '--run-dir',
                        str(run_dir),
                        '--dispositions',
                        json.dumps(
                            [
                                {
                                    'id': 'F1',
                                    'classification': 'semantic',
                                    'disposition': 'fixed',
                                }
                            ]
                        ),
                    ]
                )
                self.assertEqual(code, 0, (r1_recorded, stderr))
                self.assertEqual(r1_recorded['action'], 'checks_and_prepare_final')
                self.assertEqual(
                    r1_recorded['next']['then']['command'], 'prepare-round'
                )

                code, r2_prep, stderr = run_flow(
                    ['prepare-round', '--run-dir', str(run_dir)]
                )
                self.assertEqual(code, 0, (r2_prep, stderr))
                self.assertEqual(r2_prep['round_kind'], 'post-exit-correctness')

                r2_findings = [
                    {
                        'id': 'F2',
                        'severity': 'Minor',
                        'file': 'docs/a.md',
                        'line': 1,
                        'summary': 'Small style note',
                        'standard': 'standards/code-style.md',
                    },
                    {
                        'id': 'F3',
                        'severity': 'Minor',
                        'file': 'docs/a.md',
                        'line': 1,
                        'summary': 'Design structure note',
                        'standard': 'standards/code-design.md',
                    },
                ]
                code, r2_ingest, stderr = run_flow(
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
                                    'findings': r2_findings,
                                    'acceptance': [],
                                }
                            ]
                        ),
                    ]
                )
                self.assertEqual(code, 0, (r2_ingest, stderr))
                self.assertEqual(r2_ingest['action'], expected_r2_action)
                stored = json.loads(
                    (run_dir / 'flow-state.json').read_text(encoding='utf-8')
                )
                self.assertEqual(stored['rounds']['2']['action'], expected_r2_action)
                self.assertEqual(stored['rounds']['2']['critical_count'], 0)
                self.assertEqual(stored['rounds']['2']['major_count'], 0)
                self.assertEqual(stored['rounds']['2']['unmet_count'], 0)

                self.write('docs/a.md', f'# Fixed r2 {mode_name}\n')
                code, r2_recorded, stderr = run_flow(
                    [
                        'record-fixes',
                        '--run-dir',
                        str(run_dir),
                        '--dispositions',
                        json.dumps(
                            [
                                {
                                    'id': 'F2',
                                    'classification': 'mechanical',
                                    'disposition': 'fixed',
                                },
                                {
                                    'id': 'F3',
                                    'classification': 'semantic',
                                    'disposition': 'fixed',
                                },
                            ]
                        ),
                    ]
                )
                self.assertEqual(code, 0, (r2_recorded, stderr))
                self.assertEqual(r2_recorded['action'], expected_r2_record_action)
                self.assertEqual(r2_recorded['next']['command'], 'run-check')
                self.assertEqual(
                    'then' in r2_recorded['next'], expected_then_command is not None
                )
                self.assertEqual(
                    (r2_recorded['next'].get('then') or {}).get('command'),
                    expected_then_command,
                )

    def test_last_action_stored_and_status_uses_it_when_findings_open(self):
        self.write('docs/a.md', '# A\n')
        code, _, stderr = self.init_run(extra_args=['--mode', 'fast'])
        self.assertEqual(code, 0, stderr)

        state_path = self.run_dir / 'flow-state.json'
        code, prep, stderr = run_flow(['prepare-round', '--run-dir', str(self.run_dir)])
        self.assertEqual(code, 0, (prep, stderr))
        state = json.loads(state_path.read_text(encoding='utf-8'))
        self.assertEqual(
            state['last_action'], {'action': 'dispatch', 'next': prep['next']}
        )

        code, res, stderr = run_flow(
            [
                'result',
                '--run-dir',
                str(self.run_dir),
                '--result',
                json.dumps(
                    {
                        'group': 'g1',
                        'read': ['docs/a.md'],
                        'findings': [
                            {
                                'id': 'F1',
                                'severity': 'Major',
                                'file': 'docs/a.md',
                                'line': 1,
                                'summary': 'Major issue',
                            }
                        ],
                        'acceptance': [],
                    }
                ),
            ]
        )
        self.assertEqual(code, 0, (res, stderr))
        state = json.loads(state_path.read_text(encoding='utf-8'))
        self.assertEqual(
            state['last_action'], {'action': 'result', 'next': res['next']}
        )

        code, ingest_out, stderr = run_flow(
            ['ingest-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (ingest_out, stderr))
        state = json.loads(state_path.read_text(encoding='utf-8'))
        self.assertEqual(
            state['last_action'], {'action': 'fix', 'next': ingest_out['next']}
        )

        code, status_after_ingest, stderr = run_flow(
            ['status', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (status_after_ingest, stderr))
        self.assertEqual(status_after_ingest['next'], ingest_out['next'])

        self.write('docs/a.md', '# A updated\n')
        code, rec_out, stderr = run_flow(
            ['record-fixes', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (rec_out, stderr))
        self.assertEqual(rec_out['action'], 'checks_and_ready')
        self.assertNotIn('then', rec_out['next'])
        state = json.loads(state_path.read_text(encoding='utf-8'))
        self.assertEqual(
            state['last_action'],
            {'action': 'checks_and_ready', 'next': rec_out['next']},
        )

        code, status_open_after_fixes, stderr = run_flow(
            ['status', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (status_open_after_fixes, stderr))
        self.assertEqual(status_open_after_fixes['findings_open'], 1)
        self.assertEqual(status_open_after_fixes['next'], rec_out['next'])
        self.assertEqual(status_open_after_fixes['next']['command'], 'run-check')
        self.assertNotIn('then', status_open_after_fixes['next'])

        code, rec_closed, stderr = run_flow(
            [
                'record-fixes',
                '--run-dir',
                str(self.run_dir),
                '--dispositions',
                json.dumps(
                    [
                        {
                            'id': 'F1',
                            'classification': 'semantic',
                            'disposition': 'fixed',
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (rec_closed, stderr))
        code, status_closed, stderr = run_flow(
            ['status', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (status_closed, stderr))
        self.assertEqual(status_closed['findings_open'], 0)
        self.assertEqual(status_closed['next']['command'], 'prepare-round')

        gate_dir = self.root / 'run-gate-status'
        code, _, stderr = self.init_run(extra_args=['--gate'], run_dir=gate_dir)
        self.assertEqual(code, 0, stderr)
        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(gate_dir)])
        self.assertEqual(code, 0, stderr)
        code, gate_ingest, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(gate_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': ['docs/a.md'],
                            'findings': [
                                {
                                    'id': 'F1',
                                    'severity': 'Major',
                                    'file': 'docs/a.md',
                                    'line': 1,
                                    'summary': 'Gate finding',
                                }
                            ],
                            'acceptance': [],
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (gate_ingest, stderr))
        self.assertEqual(gate_ingest['action'], 'ask_gate_approval')
        code, _, stderr = run_flow(['approve-gate', '--run-dir', str(gate_dir)])
        self.assertEqual(code, 0, stderr)
        code, gate_status, stderr = run_flow(['status', '--run-dir', str(gate_dir)])
        self.assertEqual(code, 0, (gate_status, stderr))
        self.assertEqual(gate_status['next']['command'], 'record-fixes')

    def test_approve_gate_returns_fix_dispatch_with_verification_retry(self):
        self.write('docs/a.md', '# A\n')
        code, _, stderr = self.init_run(extra_args=['--gate'])
        self.assertEqual(code, 0, stderr)
        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(self.run_dir)])
        self.assertEqual(code, 0, stderr)
        finding = {'severity': 'Minor', 'file': 'docs/a.md', 'summary': 'typo'}
        code, gate_ingest, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': ['docs/a.md'],
                            'findings': [
                                {**finding, 'id': 'F1', 'line': 1},
                                {**finding, 'id': 'F2', 'line': 99},
                            ],
                            'acceptance': [],
                            'agent_id': 'rev-gate-1',
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (gate_ingest, stderr))
        self.assertEqual(gate_ingest['action'], 'ask_gate_approval')

        code, approved, stderr = run_flow(
            ['approve-gate', '--run-dir', str(self.run_dir)]
        )

        self.assertEqual(code, 0, (approved, stderr))
        self.assertTrue(approved['gate_approved'])
        self.assertEqual(approved['action'], 'fix_terminal')
        self.assertEqual([f['id'] for f in approved['unverified_findings']], ['F2'])
        self.assertEqual(len(approved['worker_prompts']), 1)
        self.assertEqual(approved['worker_prompts'][0]['files'], ['docs/a.md'])
        self.assertTrue(Path(approved['worker_prompts'][0]['prompt_path']).is_file())
        retries = approved['verification_retry_dispatches']
        self.assertEqual(
            [(r['group'], r['resume_agent_id'], r['finding_ids']) for r in retries],
            [('g1', 'rev-gate-1', ['F2'])],
        )
        self.assertEqual(approved['next']['command'], 'record-fixes')

    def test_approve_gate_returns_fix_dispatch_for_unmet_only_gate_round(self):
        self.write('docs/a.md', '# A\n')
        acceptance = json.dumps(
            [{'id': 'A1', 'text': 'Must work', 'source': 'spec', 'group': 'g1'}]
        )
        code, _, stderr = self.init_run(
            extra_args=['--gate', '--acceptance', acceptance]
        )
        self.assertEqual(code, 0, stderr)
        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(self.run_dir)])
        self.assertEqual(code, 0, stderr)
        code, gate_ingest, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': ['docs/a.md'],
                            'findings': [],
                            'acceptance': [
                                {'id': 'A1', 'status': 'unmet', 'source': 'docs/a.md:1'}
                            ],
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (gate_ingest, stderr))
        self.assertEqual(gate_ingest['action'], 'ask_gate_approval')

        code, approved, stderr = run_flow(
            ['approve-gate', '--run-dir', str(self.run_dir)]
        )

        self.assertEqual(code, 0, (approved, stderr))
        self.assertTrue(approved['gate_approved'])
        self.assertEqual(approved['action'], 'fix')
        self.assertEqual([item['id'] for item in approved['unmet']], ['A1'])
        self.assertNotIn('next_action', approved)

    def test_save_verified_verdicts_skips_repo_cache_when_lock_is_held(self):
        with patch.object(sys, 'path', [str(SCRIPTS_DIR), *sys.path]):
            import _flow.rounds as rounds
        if rounds.fcntl is None:
            self.skipTest('fcntl is unavailable; restored on POSIX platforms')
        self.write('docs/a.md', '# A\n')
        self.run_dir.mkdir()
        state = {
            'repo': str(self.repo),
            'round_scope': ['docs/a.md'],
            'baseline_commit': 'base',
        }
        cache_dir = self.root / 'verdict-cache'
        outcome = {}

        def save():
            outcome['path'] = rounds._save_verified_verdicts(self.run_dir, state)

        with patch.dict(os.environ, {'AGENTS_PRIOR_VERDICTS_DIR': str(cache_dir)}):
            repo_cache = rounds._repo_verdicts_cache_path(self.repo, self.run_dir)
            cache_dir.mkdir()
            lock_path = repo_cache.with_name(repo_cache.name + '.lock')
            with (
                open(lock_path, 'a', encoding='utf-8') as holder,
                patch.object(rounds, 'VERDICT_CACHE_LOCK_WAIT_SECONDS', 0.2),
            ):
                rounds.fcntl.flock(holder.fileno(), rounds.fcntl.LOCK_EX)
                saver = threading.Thread(target=save, daemon=True)
                saver.start()
                saver.join(timeout=10)
                finished_while_locked = not saver.is_alive()
                rounds.fcntl.flock(holder.fileno(), rounds.fcntl.LOCK_UN)
            saver.join(timeout=10)

        self.assertTrue(finished_while_locked)
        local = json.loads(Path(outcome['path']).read_text(encoding='utf-8'))
        self.assertEqual(list(local['verdicts']), ['docs/a.md'])
        self.assertFalse(repo_cache.exists())

    def test_dispatch_seconds_zero_uses_round_timestamps(self):
        self.write('docs/a.md', '# A\n')
        code, _, stderr = self.init_run()
        self.assertEqual(code, 0, stderr)
        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(self.run_dir)])
        self.assertEqual(code, 0, stderr)

        state_path = self.run_dir / 'flow-state.json'
        state = json.loads(state_path.read_text(encoding='utf-8'))
        backdated = (
            (datetime.now(timezone.utc) - timedelta(seconds=20))
            .isoformat()
            .replace('+00:00', 'Z')
        )
        state['rounds']['1']['dispatched_at'] = backdated
        state_path.write_text(json.dumps(state), encoding='utf-8')

        code, res_out, stderr = run_flow(
            [
                'result',
                '--run-dir',
                str(self.run_dir),
                '--result',
                json.dumps(
                    {
                        'group': 'g1',
                        'read': ['docs/a.md'],
                        'findings': [],
                        'acceptance': [],
                        'dispatch_seconds': 0,
                    }
                ),
            ]
        )
        self.assertEqual(code, 0, (res_out, stderr))
        self.assertIsInstance(res_out['dispatch_seconds'], float)
        self.assertGreaterEqual(res_out['dispatch_seconds'], 15.0)
        updated = json.loads(state_path.read_text(encoding='utf-8'))
        self.assertEqual(
            updated['rounds']['1']['results']['g1']['dispatch_seconds'],
            res_out['dispatch_seconds'],
        )

        ingest_dir = self.root / 'run-zero-ingest'
        code, _, stderr = self.init_run(
            extra_args=['--scope', 'docs/a.md'], run_dir=ingest_dir
        )
        self.assertEqual(code, 0, stderr)
        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(ingest_dir)])
        self.assertEqual(code, 0, stderr)
        ingest_state_path = ingest_dir / 'flow-state.json'
        ingest_state = json.loads(ingest_state_path.read_text(encoding='utf-8'))
        ingest_state['rounds']['1']['dispatched_at'] = backdated
        ingest_state_path.write_text(json.dumps(ingest_state), encoding='utf-8')
        code, ingested, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(ingest_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': ['docs/a.md'],
                            'findings': [],
                            'acceptance': [],
                            'dispatch_seconds': 0,
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (ingested, stderr))
        self.assertGreaterEqual(ingested['dispatch_seconds'], 15.0)

    def test_validate_round_results_accepts_and_rejects_model_effort_and_tool_calls(
        self,
    ):
        self.write('docs/a.md', '# A\n')
        code, _, stderr = self.init_run()
        self.assertEqual(code, 0, stderr)
        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(self.run_dir)])
        self.assertEqual(code, 0, stderr)

        base_result = {
            'group': 'g1',
            'read': ['docs/a.md'],
            'findings': [],
            'acceptance': [],
        }
        valid_cases = (
            {},
            {'model': None, 'effort': None, 'tool_calls': None},
            {'model': 'claude-sonnet-4-6', 'effort': 'high', 'tool_calls': 0},
            {'model': 'gpt-5.4', 'effort': 'medium', 'tool_calls': 17},
        )
        for extra in valid_cases:
            with self.subTest(valid=extra):
                code, out, stderr = run_flow(
                    [
                        'result',
                        '--run-dir',
                        str(self.run_dir),
                        '--result',
                        json.dumps({**base_result, **extra}),
                    ]
                )
                self.assertEqual(code, 0, (out, stderr))
                self.assertEqual(out['action'], 'result')
                self.assertEqual(out['received'], 'g1')
                for key in ('model', 'effort', 'tool_calls'):
                    if extra.get(key) is not None:
                        self.assertEqual(out[key], extra[key])

        invalid_cases = (
            ('model', ''),
            ('model', '   '),
            ('model', 123),
            ('model', True),
            ('effort', ''),
            ('effort', '   '),
            ('effort', 42),
            ('effort', False),
            ('tool_calls', -1),
            ('tool_calls', True),
            ('tool_calls', False),
            ('tool_calls', 1.5),
            ('tool_calls', '5'),
        )
        for field_name, bad_value in invalid_cases:
            with self.subTest(field=field_name, bad=bad_value):
                code, out, stderr = run_flow(
                    [
                        'result',
                        '--run-dir',
                        str(self.run_dir),
                        '--result',
                        json.dumps({**base_result, field_name: bad_value}),
                    ]
                )
                self.assertEqual(code, 2, (out, stderr))
                self.assertIn(field_name, out['error'])

    def test_replacement_verification_round_after_mutation_keeps_fix_delta(self):
        self.write(
            'src/app.py',
            'def main():\n    a = 0\n    b = 2\n    c = 3\n    d = 4\n    return a + b + c + d\n',
        )
        self.git('add', 'src/app.py')
        self.git('commit', '-qm', 'base')
        self.write(
            'src/app.py',
            'def main():\n    a = 1\n    b = 2\n    c = 3\n    d = 4\n    return a + b + c + d\n',
        )

        code, _, stderr = self.init_run(
            extra_args=['--mode', 'standard', '--scope', 'src/app.py']
        )
        self.assertEqual(code, 0, stderr)
        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(self.run_dir)])
        self.assertEqual(code, 0, stderr)
        code, r1_ingested, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': ['src/app.py'],
                            'findings': [
                                {
                                    'severity': 'Major',
                                    'file': 'src/app.py',
                                    'line': 6,
                                    'summary': 'Fix return',
                                }
                            ],
                            'acceptance': [],
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (r1_ingested, stderr))
        self.assertEqual(r1_ingested['action'], 'fix')

        self.write(
            'src/app.py',
            'def main():\n    a = 1\n    b = 2\n    c = 3\n    d = 4\n    return a + b + c + d + 1\n',
        )
        code, _, stderr = run_flow(['record-fixes', '--run-dir', str(self.run_dir)])
        self.assertEqual(code, 0, stderr)
        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(self.run_dir)])
        self.assertEqual(code, 0, stderr)

        self.write(
            'src/app.py',
            'def main():\n    a = 1\n    b = 2\n    c = 3\n    d = 4\n    return a + b + c + d + 2\n',
        )
        code, r2_ingested, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': ['src/app.py'],
                            'findings': [],
                            'acceptance': [],
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (r2_ingested, stderr))
        self.assertEqual(r2_ingested['action'], 'mutation_detected')

        code, r3_prep, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (r3_prep, stderr))
        self.assertEqual(r3_prep['round'], 3)
        self.assertEqual(r3_prep['round_kind'], 'post-exit-correctness')
        r3_packet = json.loads(
            Path(r3_prep['dispatches'][0]['packet_path']).read_text(encoding='utf-8')
        )
        self.assertEqual(r3_packet.get('diff_kind'), 'fix-delta')
        self.assertEqual(r3_packet.get('diff_base_round'), 1)
        self.assertFalse(r3_packet['include_style_section'])
        self.assertIsNone(r3_packet['second_contract'])
        self.assertEqual(
            Path(r3_packet['diff_artifact']['path']).name, 'round-3-g1-fix.diff'
        )

    def test_record_fixes_detects_deleted_scoped_file_restored_during_fixes(self):
        self.write('docs/a.md', '# A\n')
        self.write('docs/restored.md', '# Original\n')
        self.git('add', 'docs/a.md', 'docs/restored.md')
        self.git('commit', '-qm', 'add docs')

        self.write('docs/a.md', '# A changed\n')
        (self.repo / 'docs' / 'restored.md').unlink()

        code, _, stderr = self.init_run()
        self.assertEqual(code, 0, stderr)
        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(self.run_dir)])
        self.assertEqual(code, 0, stderr)
        code, r1_ingested, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': ['docs/a.md', 'docs/restored.md'],
                            'findings': [
                                {
                                    'severity': 'Major',
                                    'file': 'docs/restored.md',
                                    'line': 1,
                                    'summary': 'Restore deleted file',
                                }
                            ],
                            'acceptance': [],
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (r1_ingested, stderr))
        self.assertEqual(r1_ingested['action'], 'fix')

        self.write('docs/restored.md', '# Restored\n')
        code, recorded, stderr = run_flow(
            ['record-fixes', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (recorded, stderr))
        self.assertEqual(recorded['changed_files'], ['docs/restored.md'])
        state_after = json.loads(
            (self.run_dir / 'flow-state.json').read_text(encoding='utf-8')
        )
        self.assertEqual(state_after['last_fix_changed_files'], ['docs/restored.md'])
        self.assertEqual(state_after['fix_changed_files'], ['docs/restored.md'])

    def _start_docs_run(self, count, extra_args=()):
        for idx in range(count):
            self.write(f'docs/s_{idx:02d}.md', f'# S {idx}\n')
        return run_flow(
            [
                'start',
                '--repo',
                str(self.repo),
                '--harness',
                'claude',
                '--run-dir',
                str(self.run_dir),
                *extra_args,
            ]
        )

    def _auto_ingest_single_finding(self, finding):
        return run_flow(
            [
                'result',
                '--run-dir',
                str(self.run_dir),
                '--auto-ingest',
                '--result',
                json.dumps(
                    {
                        'group': 'g1',
                        'read': ['docs/s_00.md'],
                        'findings': [finding],
                        'acceptance': [],
                    }
                ),
            ]
        )

    def test_start_fast_path_keeps_small_docs_diff_in_one_group(self):
        ext_constraint = str(SCRIPTS_DIR.parent / 'standards' / 'code-style.md')
        code, started, stderr = self._start_docs_run(
            36, ['--constraints', ext_constraint]
        )
        self.assertEqual(code, 0, (started, stderr))
        self.assertEqual(started['action'], 'dispatch')
        self.assertEqual(started['mode'], 'fast-path')
        self.assertEqual(started['groups'], 1)
        self.assertEqual(
            started['init']['round_scope'], [f'docs/s_{i:02d}.md' for i in range(36)]
        )
        state = json.loads(
            (self.run_dir / 'flow-state.json').read_text(encoding='utf-8')
        )
        self.assertEqual(state['constraints'], [ext_constraint])

    def test_init_constraints_text_forms(self):
        self.write('src/app.py', 'def main():\n    return 1\n')
        external = str(SCRIPTS_DIR.parent / 'standards' / 'code-style.md')
        accepted = {
            'bare path': ('AGENTS.md', ['AGENTS.md']),
            'comma list': ('docs/a.md, AGENTS.md', ['AGENTS.md', 'docs/a.md']),
            'absolute path': (external, [external]),
        }
        for name, (raw, expected) in accepted.items():
            with self.subTest(name):
                run_dir = self.root / f'run-constraints-{name.replace(" ", "-")}'
                code, _, stderr = self.init_run(
                    extra_args=['--constraints', raw], run_dir=run_dir
                )
                self.assertEqual(code, 0, stderr)
                state = json.loads(
                    (run_dir / 'flow-state.json').read_text(encoding='utf-8')
                )
                self.assertEqual(state['constraints'], expected)
        rejected = {
            'missing file': f'@{self.root / "absent.json"}',
            'malformed JSON': '["AGENTS.md",',
        }
        for name, raw in rejected.items():
            with self.subTest(name):
                run_dir = self.root / f'run-constraints-{name.replace(" ", "-")}'
                code, data, _ = self.init_run(
                    extra_args=['--constraints', raw], run_dir=run_dir
                )
                self.assertNotEqual(code, 0)
                self.assertIn('--constraints', data['error'])

    def test_result_auto_ingest_assigns_id_to_blank_finding_id(self):
        code, started, stderr = self._start_docs_run(1)
        self.assertEqual(code, 0, (started, stderr))
        code, auto_out, stderr = self._auto_ingest_single_finding(
            {
                'id': '',
                'severity': 'Minor',
                'file': 'docs/s_00.md',
                'line': 1,
                'summary': 'Polish heading',
            }
        )
        self.assertEqual(code, 0, (auto_out, stderr))
        self.assertEqual(auto_out['action'], 'fix_terminal')
        self.assertEqual(auto_out['worker_batches'][0]['findings'][0]['id'], 'F1')

    def test_ingest_round_rejects_non_string_file_on_blank_id_finding(self):
        code, started, stderr = self._start_docs_run(1)
        self.assertEqual(code, 0, (started, stderr))
        result = {
            'group': 'g1',
            'read': ['docs/s_00.md'],
            'findings': [
                {'id': '', 'severity': 'Minor', 'file': 5, 'summary': 'Bad file'}
            ],
            'acceptance': [],
        }
        code, ingested, _ = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps([result]),
            ]
        )
        self.assertNotEqual(code, 0)
        self.assertIn('finding file must be a string', ingested['error'])

    def test_record_fixes_accepts_wrapped_dispositions_and_added_list(self):
        code, started, stderr = self._start_docs_run(1)
        self.assertEqual(code, 0, (started, stderr))
        code, auto_out, stderr = self._auto_ingest_single_finding(
            {
                'severity': 'Minor',
                'file': 'docs/s_00.md',
                'line': 1,
                'summary': 'Polish heading',
            }
        )
        self.assertEqual(code, 0, (auto_out, stderr))
        self.write('docs/new_doc.md', '# New\n')
        code, rec_out, stderr = run_flow(
            [
                'record-fixes',
                '--run-dir',
                str(self.run_dir),
                '--dispositions',
                json.dumps(
                    {
                        'dispositions': [
                            {
                                'id': 'F1',
                                'root_cause': 'heading',
                                'classification': 'mechanical',
                                'disposition': 'fixed',
                            }
                        ]
                    }
                ),
                '--added',
                json.dumps(['docs/new_doc.md']),
            ]
        )
        self.assertEqual(code, 0, (rec_out, stderr))
        self.assertEqual(rec_out['action'], 'checks_and_ready')
        state_final = json.loads(
            (self.run_dir / 'flow-state.json').read_text(encoding='utf-8')
        )
        self.assertIn('docs/new_doc.md', state_final['added_paths'])

    def test_warm_retry_resume_dispatch_when_agent_id_recorded(self):
        self.write('docs/a.md', '# A\n')
        acceptance = [
            {'id': 'A1', 'text': 'Must hold', 'source': 'spec', 'group': 'g1'}
        ]
        code, _, stderr = self.init_run(
            extra_args=['--acceptance', json.dumps(acceptance)]
        )
        self.assertEqual(code, 0, stderr)
        code, prep1, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(prep1['dispatches'][0]['dispatch_mode'], 'fresh')

        code, ingest_retry, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'agent_id': 'agent-conv-42',
                            'read': ['docs/a.md'],
                            'findings': [],
                            'acceptance': [
                                {
                                    'id': 'A1',
                                    'status': 'blocked',
                                    'reason': 'missing log',
                                }
                            ],
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (ingest_retry, stderr))
        self.assertEqual(ingest_retry['action'], 'retry_acceptance')
        retry_disp = ingest_retry['retry_dispatches'][0]
        self.assertEqual(retry_disp['dispatch_mode'], 'resume')
        self.assertEqual(retry_disp['resume_agent_id'], 'agent-conv-42')
        retry_prompt = Path(retry_disp['prompt_path']).read_text(encoding='utf-8')
        self.assertIn('Warm retry delta', retry_prompt)
        self.assertIn('A1', retry_prompt)

        # The merged retry result meets A1 and closes the round.
        code, merge_out, stderr = run_flow(
            [
                'result',
                '--run-dir',
                str(self.run_dir),
                '--merge',
                '--auto-ingest',
                '--result',
                json.dumps(
                    {
                        'group': 'g1',
                        'read': ['docs/a.md'],
                        'findings': [
                            {
                                'severity': 'Major',
                                'file': 'docs/a.md',
                                'line': 1,
                                'standard': 'code-style.md Naming',
                                'summary': 'Fix gap',
                            }
                        ],
                        'acceptance': [
                            {
                                'id': 'A1',
                                'status': 'met, untested',
                                'source': 'docs/a.md:1',
                            }
                        ],
                    }
                ),
            ]
        )
        self.assertEqual(code, 0, (merge_out, stderr))
        self.assertEqual(merge_out['action'], 'checks_and_ready')

        # Second run with Major finding in 1 file in standard mode uses hybrid warm-resume.
        run_dir2 = self.root / 'run-hybrid-followup'
        code, _, stderr = self.init_run(
            extra_args=['--no-reuse-prior-verdicts'], run_dir=run_dir2
        )
        self.assertEqual(code, 0, stderr)
        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(run_dir2)])
        self.assertEqual(code, 0, stderr)
        code, ingest2, stderr = run_flow(
            [
                'result',
                '--run-dir',
                str(run_dir2),
                '--auto-ingest',
                '--result',
                json.dumps(
                    {
                        'group': 'g1',
                        'agent_id': 'agent-conv-99',
                        'read': ['docs/a.md'],
                        'findings': [
                            {
                                'severity': 'Major',
                                'file': 'docs/a.md',
                                'line': 1,
                                'standard': 'code-style.md Naming',
                                'summary': 'Fix gap',
                            }
                        ],
                        'acceptance': [],
                    }
                ),
            ]
        )
        self.assertEqual(code, 0, (ingest2, stderr))
        self.assertEqual(ingest2['action'], 'fix')
        code, _, stderr = run_flow(
            [
                'record-fixes',
                '--run-dir',
                str(run_dir2),
                '--changed-files',
                json.dumps(['docs/a.md']),
            ]
        )
        self.assertEqual(code, 0, stderr)
        code, prep2, stderr = run_flow(
            [
                'prepare-round',
                '--run-dir',
                str(run_dir2),
                '--round-kind',
                'post-exit-correctness',
            ]
        )
        self.assertEqual(code, 0, (prep2, stderr))
        self.assertEqual(prep2['dispatches'][0]['dispatch_mode'], 'resume')
        self.assertEqual(prep2['dispatches'][0]['resume_agent_id'], 'agent-conv-99')
        resume_prompt = Path(prep2['dispatches'][0]['prompt_path']).read_text(
            encoding='utf-8'
        )
        self.assertIn('Warm post-exit delta', resume_prompt)

        # Thorough mode keeps post-exit-correctness fresh even for single-file Major fixes.
        run_dir3 = self.root / 'run-thorough-followup'
        code, _, stderr = self.init_run(
            extra_args=['--mode', 'thorough', '--no-reuse-prior-verdicts'],
            run_dir=run_dir3,
        )
        self.assertEqual(code, 0, stderr)
        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(run_dir3)])
        self.assertEqual(code, 0, stderr)
        code, ingest3, stderr = run_flow(
            [
                'result',
                '--run-dir',
                str(run_dir3),
                '--auto-ingest',
                '--result',
                json.dumps(
                    {
                        'group': 'g1',
                        'agent_id': 'agent-conv-100',
                        'read': ['docs/a.md'],
                        'findings': [
                            {
                                'severity': 'Major',
                                'file': 'docs/a.md',
                                'line': 1,
                                'standard': 'code-style.md Naming',
                                'summary': 'Fix gap',
                            }
                        ],
                        'acceptance': [],
                    }
                ),
            ]
        )
        self.assertEqual(code, 0, (ingest3, stderr))
        code, _, stderr = run_flow(
            [
                'record-fixes',
                '--run-dir',
                str(run_dir3),
                '--changed-files',
                json.dumps(['docs/a.md']),
            ]
        )
        self.assertEqual(code, 0, stderr)
        code, prep3, stderr = run_flow(
            [
                'prepare-round',
                '--run-dir',
                str(run_dir3),
                '--round-kind',
                'post-exit-correctness',
            ]
        )
        self.assertEqual(code, 0, (prep3, stderr))
        self.assertEqual(prep3['dispatches'][0]['dispatch_mode'], 'fresh')

    def test_check_results_embedded_in_compiled_dispatch_prompt(self):
        self.write('src/app.py', 'def ok():\n    return True\n')
        check_log = self.root / 'pytest.log'
        check_log.write_text('1 passed\n', encoding='utf-8')
        check_results = [
            {
                'command': ['pytest', '-q'],
                'exit_status': 0,
                'log_path': str(check_log),
                'cached': True,
            }
        ]
        code, started, stderr = run_flow(
            [
                'start',
                '--repo',
                str(self.repo),
                '--harness',
                'claude',
                '--run-dir',
                str(self.run_dir),
                '--check-results',
                json.dumps(check_results),
            ]
        )
        self.assertEqual(code, 0, (started, stderr))
        prompt_text = Path(started['dispatches'][0]['prompt_path']).read_text(
            encoding='utf-8'
        )
        self.assertIn('## Executed check evidence', prompt_text)
        self.assertIn('pytest -q', prompt_text)
        self.assertIn(str(check_log), prompt_text)
        self.assertIn(hashlib.sha256(b'1 passed\n').hexdigest(), prompt_text)
        self.assertIn('(cached)', prompt_text)

    def test_prepare_round_check_results_merge_without_duplicates(self):
        self.write('src/app.py', 'def ok():\n    return True\n')
        logs = {}
        for name in ('pytest', 'ruff'):
            logs[name] = self.root / f'{name}.log'
            logs[name].write_text(f'{name} ok\n', encoding='utf-8')
        first = {
            'command': ['pytest'],
            'exit_status': 0,
            'log_path': str(logs['pytest']),
        }
        second = {'command': ['ruff'], 'exit_status': 0, 'log_path': str(logs['ruff'])}
        code, _, stderr = self.init_run(
            extra_args=['--check-results', json.dumps([first])]
        )
        self.assertEqual(code, 0, stderr)
        code, prepared, stderr = run_flow(
            [
                'prepare-round',
                '--run-dir',
                str(self.run_dir),
                '--check-results',
                json.dumps([first, second]),
            ]
        )
        self.assertEqual(code, 0, (prepared, stderr))
        packet = json.loads(
            Path(prepared['dispatches'][0]['packet_path']).read_text(encoding='utf-8')
        )
        self.assertEqual(
            [entry['command'] for entry in packet['check_results']],
            [['pytest'], ['ruff']],
        )

    def _ingest_coverage_gap(self, agent_id=None):
        self.write('docs/a.md', '# A\n')
        self.write('docs/b.md', '# B\n')
        code, _, stderr = self.init_run()
        self.assertEqual(code, 0, stderr)
        code, prepared, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (prepared, stderr))
        result = {
            'group': 'g1',
            'read': ['docs/a.md'],
            'findings': [],
            'acceptance': [],
        }
        if agent_id:
            result['agent_id'] = agent_id
        code, ingested, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps([result]),
            ]
        )
        self.assertEqual(code, 0, (ingested, stderr))
        self.assertEqual(ingested['action'], 'retry_coverage')
        return prepared['dispatches'][0], ingested['retry_dispatches']

    def test_coverage_retry_resumes_recorded_agent_with_missing_paths(self):
        _, retries = self._ingest_coverage_gap(agent_id='agent-cov-7')
        self.assertEqual(len(retries), 1)
        retry = retries[0]
        self.assertEqual(retry['dispatch_mode'], 'resume')
        self.assertEqual(retry['resume_agent_id'], 'agent-cov-7')
        prompt_path = Path(retry['prompt_path'])
        self.assertEqual(
            retry['prompt_sha256'],
            hashlib.sha256(prompt_path.read_bytes()).hexdigest(),
        )
        self.assertIn('docs/b.md', prompt_path.read_text(encoding='utf-8'))

    def test_coverage_retry_without_agent_reuses_original_dispatch(self):
        original, retries = self._ingest_coverage_gap()
        self.assertEqual(
            [
                {
                    key: retry[key]
                    for key in (
                        'dispatch_mode',
                        'packet_path',
                        'prompt_path',
                        'prompt_sha256',
                    )
                }
                for retry in retries
            ],
            [
                {
                    'dispatch_mode': 'fresh',
                    'packet_path': original['packet_path'],
                    'prompt_path': original['prompt_path'],
                    'prompt_sha256': original['prompt_sha256'],
                }
            ],
        )

    def test_check_results_rejected_when_log_evidence_is_unverifiable(self):
        self.write('src/app.py', 'def ok():\n    return True\n')
        check_log = self.root / 'pytest.log'
        check_log.write_text('1 passed\n', encoding='utf-8')
        cases = {
            'hash mismatch': {
                'command': ['pytest'],
                'exit_status': 0,
                'log_path': str(check_log),
                'log_sha256': '0' * 64,
            },
            'missing log': {
                'command': ['pytest'],
                'exit_status': 0,
                'log_path': str(self.root / 'absent.log'),
            },
            'non-integer exit status': {'command': ['pytest'], 'exit_status': '0'},
        }
        for name, entry in cases.items():
            with self.subTest(name):
                run_dir = self.root / f'run-{name.replace(" ", "-")}'
                code, out, stderr = run_flow(
                    [
                        'start',
                        '--repo',
                        str(self.repo),
                        '--harness',
                        'claude',
                        '--run-dir',
                        str(run_dir),
                        '--check-results',
                        json.dumps([entry]),
                    ]
                )
                self.assertNotEqual(code, 0, (out, stderr))
                self.assertFalse((run_dir / 'flow-state.json').exists())

    def test_compiled_prompt_inline_diff_fence_outlasts_markdown_fences(self):
        self.write('docs/guide.md', 'Intro\n\n```\ncode\n```\n\nOld tail\n')
        self.git('add', 'docs/guide.md')
        self.git('commit', '-qm', 'add guide')
        self.write('docs/guide.md', 'Intro\n\n```\ncode\n```\n\nNew tail\n')
        code, _, stderr = self.init_run()
        self.assertEqual(code, 0, stderr)
        code, prepared, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (prepared, stderr))
        dispatch = prepared['dispatches'][0]
        prompt_text = Path(dispatch['prompt_path']).read_text(encoding='utf-8')
        diff_text = Path(dispatch['diff_artifact']['path']).read_text(encoding='utf-8')
        self.assertIn(' ```', diff_text)

        section = prompt_text.split('## Inline diff\n\n', 1)[1].splitlines()
        opening = section[0]
        fence = opening[: len(opening) - len(opening.lstrip('`'))]
        closing_index = next(
            index
            for index, line in enumerate(section[1:], start=1)
            if line.strip().startswith(fence) and not line.strip().strip('`')
        )
        self.assertEqual('\n'.join(section[1:closing_index]), diff_text.rstrip('\n'))

    def test_init_blocks_secret_paths_and_excludes_default_artifacts(self):
        self.write('src/app.py', 'x = 1\n')
        try:
            self.write('.env', 'API_KEY=secret\n')
        except PermissionError:
            self.skipTest('environment denies .env creation')
        self.write('.env.example', 'API_KEY=example\n')
        self.write('node_modules/pkg/index.js', 'module.exports = 1;\n')
        code, data, stderr = self.init_run()
        self.assertEqual(code, 0, (data, stderr))
        self.assertEqual(data['blocked_secrets'], ['.env'])
        self.assertIn('.env.example', data['round_scope'])
        self.assertIn('src/app.py', data['round_scope'])
        self.assertNotIn('.env', data['round_scope'])
        self.assertNotIn('node_modules/pkg/index.js', data['round_scope'])
        self.assertIn('node_modules/pkg/index.js', data['generated_excluded'])

    def test_lenses_splits_initial_round_dedups_and_surfaces_unverified_findings(self):
        self.write('src/app.py', 'def f():\n    return 1\n')
        code, started, stderr = run_flow(
            [
                'start',
                '--repo',
                str(self.repo),
                '--harness',
                'claude',
                '--run-dir',
                str(self.run_dir),
                '--lenses',
            ]
        )
        self.assertEqual(code, 0, (started, stderr))
        groups = [d['group'] for d in started['dispatches']]
        self.assertEqual(groups, ['g1-core', 'g1-verify'])
        for d in started['dispatches']:
            prompt = Path(d['prompt_path']).read_text(encoding='utf-8')
            self.assertIn(f"Review lens: `{d['lens']}`", prompt)

        r_core = {
            'group': 'g1-core',
            'read': ['src/app.py'],
            'findings': [
                {
                    'severity': 'Minor',
                    'file': 'src/app.py',
                    'line': 1,
                    'root_cause': 'shared bug',
                    'summary': 'core finding',
                },
                {
                    'severity': 'Minor',
                    'file': 'src/app.py',
                    'line': 99,
                    'summary': 'hallucinated line',
                },
            ],
            'acceptance': [],
        }
        r_verify = {
            'group': 'g1-verify',
            'read': ['src/app.py'],
            'findings': [
                {
                    'severity': 'Major',
                    'file': 'src/app.py',
                    'line': 2,
                    'root_cause': 'shared bug',
                    'summary': 'verify upgraded severity',
                },
            ],
            'acceptance': [],
        }
        code, _, stderr = run_flow(
            ['result', '--run-dir', str(self.run_dir), '--result', json.dumps(r_core)]
        )
        self.assertEqual(code, 0, stderr)
        code, ingested, stderr = run_flow(
            [
                'result',
                '--run-dir',
                str(self.run_dir),
                '--result',
                json.dumps(r_verify),
                '--auto-ingest',
            ]
        )
        self.assertEqual(code, 0, (ingested, stderr))
        self.assertEqual(ingested['action'], 'fix')
        all_findings = [
            f for batch in ingested['worker_batches'] for f in batch['findings']
        ]
        self.assertEqual(len(all_findings), 2)
        by_summary = {f['summary']: f for f in all_findings}
        self.assertEqual(by_summary['verify upgraded severity']['severity'], 'Major')
        self.assertNotIn('core finding', by_summary)
        self.assertEqual(len(ingested['unverified_findings']), 1)
        self.assertEqual(ingested['unverified_findings'][0]['line'], 99)

        code, fixed, stderr = run_flow(
            [
                'record-fixes',
                '--run-dir',
                str(self.run_dir),
                '--worker-seconds',
                '4.5',
                '--worker-tool-calls',
                '9',
                '--changed-files',
                json.dumps(['src/app.py']),
            ]
        )
        self.assertEqual(code, 0, (fixed, stderr))
        self.assertEqual(fixed['worker_seconds'], 4.5)
        self.assertEqual(fixed['worker_tool_calls'], 9)

    def test_prior_verdicts_skips_matching_sha256_and_invalidates_on_edit(self):
        self.write('src/a.py', 'a = 1\n')
        self.write('src/b.py', 'b = 1\n')
        sha_a = hashlib.sha256((self.repo / 'src/a.py').read_bytes()).hexdigest()
        prior = {'src/a.py': sha_a, 'src/b.py': '0' * 64}

        code, started, stderr = run_flow(
            [
                'start',
                '--repo',
                str(self.repo),
                '--harness',
                'claude',
                '--run-dir',
                str(self.run_dir),
                '--prior-verdicts',
                json.dumps(prior),
            ]
        )
        self.assertEqual(code, 0, (started, stderr))
        self.assertEqual(started['init']['prior_verified_paths'], ['src/a.py'])
        self.assertEqual(started['scope_source'], 'prior-verdicts')
        packet = json.loads(
            Path(started['dispatches'][0]['packet_path']).read_text(encoding='utf-8')
        )
        self.assertEqual(packet['assigned_paths'], ['src/b.py'])

        sha_b = hashlib.sha256((self.repo / 'src/b.py').read_bytes()).hexdigest()
        run_dir_2 = self.root / 'run-all-prior'
        code, init2, stderr = run_flow(
            [
                'init',
                '--repo',
                str(self.repo),
                '--harness',
                'claude',
                '--run-dir',
                str(run_dir_2),
                '--prior-verdicts',
                json.dumps({'src/a.py': sha_a, 'src/b.py': sha_b}),
            ]
        )
        self.assertEqual(code, 0, (init2, stderr))
        self.assertEqual(init2['next_action'], 'checks')
        self.write('src/a.py', 'a = 2\n')
        code, prep2, stderr = run_flow(['prepare-round', '--run-dir', str(run_dir_2)])
        self.assertEqual(code, 0, (prep2, stderr))
        self.assertEqual(prep2['action'], 'dispatch')
        packet2 = json.loads(
            Path(prep2['dispatches'][0]['packet_path']).read_text(encoding='utf-8')
        )
        self.assertEqual(packet2['assigned_paths'], ['src/a.py'])

    def test_wave_bcd_batch_result_coalesced_fixes_auto_lenses_snippets_and_prior_reuse(
        self,
    ):
        self.write('src/auth_handler.py', 'def login(user):\n    return bool(user)\n')
        self.write('src/other.py', 'def helper():\n    return 1\n')
        verdicts_dir = self.root / 'verdicts-cache'
        check_cache = self.root / 'shared-check-cache'
        acceptance = [
            {
                'id': 'AC1',
                'text': 'login validates user',
                'source': 'spec',
                'paths': ['src/auth_handler.py'],
            }
        ]
        with patch.dict(
            os.environ,
            {
                'AGENTS_PRIOR_VERDICTS_DIR': str(verdicts_dir),
                'AGENTS_CHECK_CACHE_DIR': str(check_cache),
            },
        ):
            code, started, stderr = run_flow(
                [
                    'start',
                    '--repo',
                    str(self.repo),
                    '--harness',
                    'claude',
                    '--run-dir',
                    str(self.run_dir),
                    '--acceptance',
                    json.dumps(acceptance),
                    '--auto-lenses',
                ]
            )
            self.assertEqual(code, 0, (started, stderr))
            self.assertIn('worker', started['init']['profiles'])
            self.assertIn('parallel_checks_hint', started)
            self.assertIn(str(check_cache), started['parallel_checks_hint']['argv'])
            self.assertEqual(
                [d['group'] for d in started['dispatches']], ['g1-core', 'g1-verify']
            )

            verify_prompt = Path(started['dispatches'][1]['prompt_path']).read_text(
                encoding='utf-8'
            )
            self.assertIn('"id": "AC1"', verify_prompt)

            batch = [
                {
                    'group': 'g1-core',
                    'agent_id': 'agent-core-1',
                    'read': ['src/auth_handler.py', 'src/other.py'],
                    'findings': [
                        {
                            'severity': 'Major',
                            'file': 'src/auth_handler.py',
                            'line': 2,
                            'root_cause': 'weak check',
                            'summary': 'check truthy only',
                        },
                        {
                            'severity': 'Minor',
                            'file': 'src/missing.py',
                            'line': 5,
                            'summary': 'phantom path',
                        },
                    ],
                    'acceptance': [],
                },
                {
                    'group': 'g1-verify',
                    'read': ['src/auth_handler.py', 'src/other.py'],
                    'findings': [],
                    'acceptance': [
                        {
                            'id': 'AC1',
                            'status': 'proven by test',
                            'method': 'inspection',
                            'source': 'spec',
                        }
                    ],
                },
            ]
            code, ingested, stderr = run_flow(
                [
                    'result',
                    '--run-dir',
                    str(self.run_dir),
                    '--results',
                    json.dumps(batch),
                    '--auto-ingest',
                ]
            )
            self.assertEqual(code, 0, (ingested, stderr))
            self.assertEqual(ingested['action'], 'fix')
            self.assertEqual(len(ingested['verified_worker_batches']), 1)
            verified_finding = ingested['verified_worker_batches'][0]['findings'][0]
            self.assertIn('2:     return bool(user)', verified_finding['snippet'])
            self.assertEqual(len(ingested['verification_retry_dispatches']), 1)
            self.assertEqual(
                ingested['verification_retry_dispatches'][0]['resume_agent_id'],
                'agent-core-1',
            )

            self.write(
                'src/auth_handler.py', 'def login(user):\n    return user is not None\n'
            )
            check_log = self.root / 'pytest.log'
            check_log.write_text('ok\n', encoding='utf-8')
            check_entry = [
                {
                    'command': ['pytest'],
                    'exit_status': 0,
                    'log_path': str(check_log),
                    'log_sha256': hashlib.sha256(b'ok\n').hexdigest(),
                }
            ]
            code, advanced, stderr = run_flow(
                [
                    'record-fixes',
                    '--run-dir',
                    str(self.run_dir),
                    '--changed-files',
                    json.dumps(['src/auth_handler.py']),
                    '--dispositions',
                    json.dumps(
                        [
                            {
                                'id': 'F1',
                                'disposition': 'fixed',
                                'classification': 'semantic',
                            },
                            {
                                'id': 'F2',
                                'disposition': 'declined',
                                'classification': 'mechanical',
                            },
                        ]
                    ),
                    '--check-results',
                    json.dumps(check_entry),
                    '--prepare-next',
                ]
            )
            self.assertEqual(code, 0, (advanced, stderr))
            self.assertEqual(advanced['action'], 'dispatch')
            self.assertEqual(advanced['round'], 2)
            self.assertEqual(advanced['findings_fixed'], 1)
            self.assertEqual(advanced['findings_declined'], 1)

            r2_res = {
                'group': 'g1',
                'read': ['src/auth_handler.py'],
                'findings': [],
                'acceptance': [
                    {
                        'id': 'AC1',
                        'status': 'proven by test',
                        'method': 'test',
                        'source': 'spec',
                    }
                ],
            }
            code, r2_out, stderr = run_flow(
                [
                    'result',
                    '--run-dir',
                    str(self.run_dir),
                    '--result',
                    json.dumps(r2_res),
                    '--auto-ingest',
                ]
            )
            self.assertEqual(code, 0, (r2_out, stderr))
            self.assertEqual(r2_out['action'], 'checks_and_ready')
            self.assertTrue(Path(r2_out['verified_verdicts_path']).is_file())

            run_dir_reuse = self.root / 'run-reuse'
            code, reused, stderr = run_flow(
                [
                    'init',
                    '--repo',
                    str(self.repo),
                    '--harness',
                    'claude',
                    '--run-dir',
                    str(run_dir_reuse),
                    '--reuse-prior-verdicts',
                ]
            )
            self.assertEqual(code, 0, (reused, stderr))
            self.assertEqual(
                sorted(reused['prior_verified_paths']),
                ['src/auth_handler.py', 'src/other.py'],
            )
            self.assertEqual(reused['next_action'], 'checks')

    def test_prior_verdicts_does_not_skip_unevaluated_acceptance_or_return_checks(self):
        self.write('src/a.py', 'a = 1\n')
        self.write('src/b.py', 'b = 1\n')
        sha_a = hashlib.sha256((self.repo / 'src/a.py').read_bytes()).hexdigest()
        sha_b = hashlib.sha256((self.repo / 'src/b.py').read_bytes()).hexdigest()
        prior = {'src/a.py': sha_a, 'src/b.py': sha_b}

        for case_name, acceptance, expected_paths in (
            (
                'path-owned-unevaluated',
                [
                    {
                        'id': 'A1',
                        'text': 'Check a',
                        'source': 'spec',
                        'paths': ['src/a.py'],
                    }
                ],
                ['src/a.py'],
            ),
            (
                'global-unevaluated',
                [{'id': 'A1', 'text': 'Check global', 'source': 'spec'}],
                ['src/a.py', 'src/b.py'],
            ),
        ):
            with self.subTest(case=case_name):
                run_dir = self.root / f'run-{case_name}'
                code, init_out, stderr = run_flow(
                    [
                        'init',
                        '--repo',
                        str(self.repo),
                        '--harness',
                        'claude',
                        '--run-dir',
                        str(run_dir),
                        '--prior-verdicts',
                        json.dumps(prior),
                        '--acceptance',
                        json.dumps(acceptance),
                    ]
                )
                self.assertEqual(code, 0, (init_out, stderr))
                self.assertEqual(init_out['next_action'], 'prepare_round')
                code, prep_out, stderr = run_flow(
                    ['prepare-round', '--run-dir', str(run_dir)]
                )
                self.assertEqual(code, 0, (prep_out, stderr))
                self.assertEqual(prep_out['action'], 'dispatch')
                packet = json.loads(
                    Path(prep_out['dispatches'][0]['packet_path']).read_text(
                        encoding='utf-8'
                    )
                )
                self.assertEqual(packet['assigned_paths'], expected_paths)
                self.assertEqual([c['id'] for c in packet['acceptance']], ['A1'])

    def test_prior_verdicts_partial_skip_preserves_carried_evidence_and_assesses_remaining(
        self,
    ):
        self.write('src/a.py', 'a = 1\n')
        self.write('src/b.py', 'b = 1\n')
        sha_a = hashlib.sha256((self.repo / 'src/a.py').read_bytes()).hexdigest()
        prior = {'src/a.py': sha_a}
        acceptance = [
            {
                'id': 'A1',
                'text': 'Check a',
                'source': 'spec',
                'paths': ['src/a.py'],
                'evidence': ['prior: A1 verified'],
            },
            {
                'id': 'A2',
                'text': 'Check b',
                'source': 'spec',
                'paths': ['src/b.py'],
            },
        ]
        code, started, stderr = run_flow(
            [
                'start',
                '--repo',
                str(self.repo),
                '--harness',
                'claude',
                '--run-dir',
                str(self.run_dir),
                '--prior-verdicts',
                json.dumps(prior),
                '--acceptance',
                json.dumps(acceptance),
            ]
        )
        self.assertEqual(code, 0, (started, stderr))
        self.assertEqual(started['scope_source'], 'prior-verdicts')
        packet = json.loads(
            Path(started['dispatches'][0]['packet_path']).read_text(encoding='utf-8')
        )
        self.assertEqual(packet['assigned_paths'], ['src/b.py'])
        self.assertEqual([c['id'] for c in packet['acceptance']], ['A2'])
        self.assertEqual(
            [(c['id'], c['evidence']) for c in packet['carried_evidence']],
            [('A1', ['prior: A1 verified'])],
        )

    def test_multigroup_acceptance_retry_routes_to_reporting_group(self):
        self.write('src/a.py', ''.join(f'a_{i} = {i}\n' for i in range(2000)))
        self.write('src/b.py', ''.join(f'b_{i} = {i}\n' for i in range(2000)))
        acceptance = [
            {
                'id': 'AC1',
                'text': 'Both files align',
                'source': 'spec',
                'paths': ['src/a.py', 'src/b.py'],
            }
        ]
        code, started, stderr = run_flow(
            [
                'start',
                '--repo',
                str(self.repo),
                '--harness',
                'claude',
                '--run-dir',
                str(self.run_dir),
                '--acceptance',
                json.dumps(acceptance),
            ]
        )
        self.assertEqual(code, 0, (started, stderr))
        self.assertEqual(started['mode'], 'manifest')
        self.assertEqual([d['group'] for d in started['dispatches']], ['g1', 'g2'])

        code, retry_out, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': ['src/a.py'],
                            'findings': [],
                            'acceptance': [
                                {
                                    'id': 'AC1',
                                    'status': 'blocked',
                                    'method': 'test-inspection',
                                    'source': 'missing trace',
                                }
                            ],
                        },
                        {
                            'group': 'g2',
                            'read': ['src/b.py'],
                            'findings': [],
                            'acceptance': [
                                {
                                    'id': 'AC1',
                                    'status': 'proven by test',
                                    'method': 'test-inspection',
                                    'source': 'tests/b_test.py',
                                }
                            ],
                        },
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (retry_out, stderr))
        self.assertEqual(retry_out['action'], 'retry_acceptance')
        self.assertEqual([d['group'] for d in retry_out['retry_dispatches']], ['g1'])
        self.assertEqual(retry_out['retry_dispatches'][0]['criteria_ids'], ['AC1'])

    def test_verify_findings_rejects_blank_outside_and_invalid_line_guards(self):
        scripts_dir = str(SCRIPTS_DIR.resolve())
        sys.path.insert(0, scripts_dir)
        try:
            from _flow.verify_findings import verify_findings
        finally:
            if sys.path[0] == scripts_dir:
                sys.path.pop(0)

        self.write('src/a.py', 'x = 1\ny = 2\n')
        outside_file = self.root / 'outside.py'
        outside_file.write_text('secret = 1\n', encoding='utf-8')
        (self.repo / 'src/link_out.py').symlink_to(outside_file)
        (self.repo / 'src/dir').mkdir(exist_ok=True)

        cases = (
            ('blank_file_with_line', {'file': '   ', 'line': 5}, False, 'missing'),
            (
                'blank_file_without_line',
                {'file': '   ', 'line': None},
                False,
                'missing',
            ),
            ('list_file', {'file': ['src/a.py'], 'line': 1}, False, 'missing'),
            ('outside_rel', {'file': '../outside.py', 'line': 1}, False, 'escapes'),
            (
                'outside_symlink',
                {'file': 'src/link_out.py', 'line': 1},
                False,
                'escapes',
            ),
            ('not_found', {'file': 'src/missing.py', 'line': 1}, False, 'not found'),
            ('directory', {'file': 'src/dir', 'line': 1}, False, 'not file'),
            ('bool_line', {'file': 'src/a.py', 'line': True}, False, 'boolean'),
            ('non_int_line', {'file': 'src/a.py', 'line': 'abc'}, False, 'non-integer'),
            ('zero_line', {'file': 'src/a.py', 'line': 0}, False, 'out of bounds'),
            ('high_line', {'file': 'src/a.py', 'line': 999}, False, 'out of bounds'),
            ('no_file_no_line', {'file': None, 'line': None}, True, 'no file path'),
            (
                'no_file_with_line',
                {'file': None, 'line': 1},
                False,
                'without file path',
            ),
            ('valid_file_and_line', {'file': 'src/a.py', 'line': 2}, True, 'ok'),
        )
        for name, finding, expected_verified, expected_note_fragment in cases:
            with self.subTest(case=name):
                checked = verify_findings([finding], self.repo)
                self.assertEqual(checked[0]['verified'], expected_verified)
                self.assertIn(expected_note_fragment, checked[0]['verification_note'])

    def test_init_excludes_snapshots_directory_at_root_and_nested_paths(self):
        self.write('src/app.py', 'x = 1\n')
        self.write('snapshots/home.snap', 'snap1\n')
        self.write('tests/snapshots/card.snap', 'snap2\n')
        code, init_out, stderr = self.init_run()
        self.assertEqual(code, 0, (init_out, stderr))
        self.assertEqual(init_out['round_scope'], ['src/app.py'])
        self.assertEqual(
            sorted(init_out['generated_excluded']),
            ['snapshots/home.snap', 'tests/snapshots/card.snap'],
        )

    def test_prompt_acceptance_template_uses_valid_method_choices(self):
        self.write('src/app.py', 'x = 1\n')
        acceptance = [{'id': 'A1', 'text': 'Check app', 'source': 'spec'}]
        code, started, stderr = run_flow(
            [
                'start',
                '--repo',
                str(self.repo),
                '--harness',
                'claude',
                '--run-dir',
                str(self.run_dir),
                '--acceptance',
                json.dumps(acceptance),
            ]
        )
        self.assertEqual(code, 0, (started, stderr))
        prompt_text = Path(started['dispatches'][0]['prompt_path']).read_text(
            encoding='utf-8'
        )
        self.assertIn('<test-inspection|mechanical|manual|unavailable>', prompt_text)

    def setup_round_one_fix(self):
        self.write('src/a.py', 'a = 1\n')
        self.write('src/b.py', 'b = 1\n')
        code, started, stderr = run_flow(
            [
                'start',
                '--repo',
                str(self.repo),
                '--harness',
                'claude',
                '--run-dir',
                str(self.run_dir),
            ]
        )
        self.assertEqual(code, 0, (started, stderr))
        code, ingested, stderr = run_flow(
            [
                'result',
                '--run-dir',
                str(self.run_dir),
                '--result',
                json.dumps(
                    {
                        'group': 'g1',
                        'read': ['src/a.py', 'src/b.py'],
                        'findings': [
                            {
                                'severity': 'Major',
                                'file': 'src/a.py',
                                'line': 1,
                                'summary': 'fix a',
                            }
                        ],
                        'acceptance': [],
                    }
                ),
                '--auto-ingest',
            ]
        )
        self.assertEqual(code, 0, (ingested, stderr))
        self.assertEqual(ingested['action'], 'fix')
        self.write('src/a.py', 'a = 2\n')

    def test_record_fixes_prepare_next_forwards_full_scope(self):
        self.setup_round_one_fix()
        code, advanced, stderr = run_flow(
            [
                'record-fixes',
                '--run-dir',
                str(self.run_dir),
                '--changed-files',
                json.dumps(['src/a.py']),
                '--dispositions',
                json.dumps(
                    [{'id': 'F1', 'disposition': 'fixed', 'classification': 'semantic'}]
                ),
                '--prepare-next',
                '--full-scope',
            ]
        )
        self.assertEqual(code, 0, (advanced, stderr))
        self.assertEqual(advanced['action'], 'dispatch')
        self.assertEqual(advanced['scope_source'], 'full-scope')
        packet = json.loads(
            Path(advanced['dispatches'][0]['packet_path']).read_text(encoding='utf-8')
        )
        self.assertEqual(packet['assigned_paths'], ['src/a.py', 'src/b.py'])

    def test_record_fixes_prepare_next_forwards_changed_since_last(self):
        self.setup_round_one_fix()
        code, advanced, stderr = run_flow(
            [
                'record-fixes',
                '--run-dir',
                str(self.run_dir),
                '--changed-files',
                json.dumps(['src/a.py']),
                '--dispositions',
                json.dumps(
                    [{'id': 'F1', 'disposition': 'fixed', 'classification': 'semantic'}]
                ),
                '--prepare-next',
                '--changed-since-last',
                json.dumps(['src/b.py']),
            ]
        )
        self.assertEqual(code, 0, (advanced, stderr))
        self.assertEqual(advanced['action'], 'dispatch')
        self.assertEqual(advanced['scope_source'], 'changed-since-last')
        packet = json.loads(
            Path(advanced['dispatches'][0]['packet_path']).read_text(encoding='utf-8')
        )
        self.assertEqual(packet['assigned_paths'], ['src/b.py'])

    def test_result_normalizes_integer_finding_id_and_rejects_boolean(self):
        self.write('src/a.py', 'a = 1\n')
        code, started, stderr = run_flow(
            [
                'start',
                '--repo',
                str(self.repo),
                '--harness',
                'claude',
                '--run-dir',
                str(self.run_dir),
            ]
        )
        self.assertEqual(code, 0, (started, stderr))
        code, bad, _ = run_flow(
            [
                'result',
                '--run-dir',
                str(self.run_dir),
                '--result',
                json.dumps(
                    {
                        'group': 'g1',
                        'read': ['src/a.py'],
                        'findings': [{'id': True, 'summary': 'bool id'}],
                        'acceptance': [],
                    }
                ),
            ]
        )
        self.assertEqual(code, 2)
        self.assertIn('finding id must be a non-empty string', bad['error'])

        code, ingested, stderr = run_flow(
            [
                'result',
                '--run-dir',
                str(self.run_dir),
                '--result',
                json.dumps(
                    {
                        'group': 'g1',
                        'read': ['src/a.py'],
                        'findings': [
                            {
                                'id': 1,
                                'severity': 'Minor',
                                'file': 'src/a.py',
                                'line': 1,
                                'summary': 'integer id',
                            }
                        ],
                        'acceptance': [],
                    }
                ),
                '--auto-ingest',
            ]
        )
        self.assertEqual(code, 0, (ingested, stderr))
        dispositions = json.loads(
            Path(ingested['dispositions_path']).read_text(encoding='utf-8')
        )
        self.assertEqual(dispositions['findings'][0]['id'], '1')

    def test_help_exit_zero_emits_no_metrics(self):
        recorder = self.root / 'recorder.py'
        log_path = self.root / 'recorded.jsonl'
        recorder.write_text(
            'import json\n'
            f'LOG = {str(log_path)!r}\n'
            'def record(*args, **kwargs):\n'
            '    with open(LOG, "a", encoding="utf-8") as handle:\n'
            '        handle.write(json.dumps({"args": args, "kwargs": kwargs}) + "\\n")\n',
            encoding='utf-8',
        )
        env = dict(os.environ, AGENTS_METRICS_MODULE=str(recorder))
        env.pop('AGENTS_METRICS', None)
        for argv in (['--help'], ['init', '--help']):
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), *argv],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(log_path.exists())

    def test_default_reuse_prior_verdicts_and_opt_out_flag(self):
        self.write('docs/note.md', '# Note\n')
        verdicts_dir = self.root / 'prior-verdicts'
        with patch.dict(os.environ, {'AGENTS_PRIOR_VERDICTS_DIR': str(verdicts_dir)}):
            code, started, stderr = run_flow(
                [
                    'start',
                    '--repo',
                    str(self.repo),
                    '--harness',
                    'claude',
                    '--run-dir',
                    str(self.run_dir),
                ]
            )
            self.assertEqual(code, 0, (started, stderr))
            code, ingested, stderr = run_flow(
                [
                    'ingest-round',
                    '--run-dir',
                    str(self.run_dir),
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
            self.assertEqual(code, 0, (ingested, stderr))
            self.assertEqual(ingested['action'], 'checks_and_ready')

            run_default = self.root / 'run-default'
            code, default_init, stderr = self.init_run(run_dir=run_default)
            self.assertEqual(code, 0, (default_init, stderr))
            self.assertEqual(default_init['prior_verified_paths'], ['docs/note.md'])
            self.assertEqual(default_init['next_action'], 'checks')

            run_opt_out = self.root / 'run-opt-out'
            code, opt_out_init, stderr = self.init_run(
                extra_args=['--no-reuse-prior-verdicts'], run_dir=run_opt_out
            )
            self.assertEqual(code, 0, (opt_out_init, stderr))
            self.assertEqual(opt_out_init['prior_verified_paths'], [])
            self.assertEqual(opt_out_init['next_action'], 'prepare_round')

            self.write('other.txt', 'moves HEAD\n')
            self.git('add', 'other.txt')
            self.git('commit', '-qm', 'move baseline')
            run_moved = self.root / 'run-moved-head'
            code, moved_init, stderr = self.init_run(run_dir=run_moved)
            self.assertEqual(code, 0, (moved_init, stderr))
            self.assertEqual(moved_init['prior_verified_paths'], [])
            self.assertEqual(moved_init['next_action'], 'prepare_round')

    def test_ingest_round_emits_worker_prompts_with_snippets_and_fast_start(self):
        self.write('src/worker_target.py', 'def calc(x):\n    return x + 1\n')
        code, started, stderr = run_flow(
            [
                'start',
                '--repo',
                str(self.repo),
                '--harness',
                'claude',
                '--run-dir',
                str(self.run_dir),
            ]
        )
        self.assertEqual(code, 0, (started, stderr))
        code, ingested, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': ['src/worker_target.py'],
                            'findings': [
                                {
                                    'severity': 'Major',
                                    'file': 'src/worker_target.py',
                                    'line': 2,
                                    'root_cause': 'off-by-one',
                                    'summary': 'Must return x + 2',
                                }
                            ],
                            'acceptance': [],
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (ingested, stderr))
        self.assertEqual(ingested['action'], 'fix')
        prompts = ingested.get('worker_prompts') or []
        self.assertEqual(len(prompts), 1)
        prompt_path = Path(prompts[0]['prompt_path'])
        self.assertTrue(prompt_path.is_file())
        self.assertEqual(
            hashlib.sha256(prompt_path.read_bytes()).hexdigest(),
            prompts[0]['prompt_sha256'],
        )
        text = prompt_path.read_text(encoding='utf-8')
        self.assertIn('pre_verified_by_engine: true', text)
        self.assertIn('2:     return x + 1', text)
        self.assertIn('off-by-one', text)
        self.assertRegex(
            text, r'Role source: `[^`]*worker\.toml` \(sha256 `[0-9a-f]{64}`\)'
        )
        self.assertRegex(
            text,
            r'Resolver argv: `[^`]*role-profile\.py --harness claude --role worker',
        )
        self.assertNotIn('<check argv>', text)

    def test_start_inline_check_runs_and_embeds_results(self):
        self.write('src/checked.py', 'VALUE = 1\n')
        check_argv = [sys.executable, '-c', 'print("inline-check-ok")']
        code, started, stderr = run_flow(
            [
                'start',
                '--repo',
                str(self.repo),
                '--harness',
                'claude',
                '--run-dir',
                str(self.run_dir),
                '--check',
                json.dumps(check_argv),
            ]
        )
        self.assertEqual(code, 0, (started, stderr))
        self.assertEqual(started['action'], 'dispatch')
        self.assertEqual(len(started.get('check_results') or []), 1)
        self.assertEqual(started['check_results'][0]['exit_status'], 0)
        prompt_text = Path(started['dispatches'][0]['prompt_path']).read_text(
            encoding='utf-8'
        )
        self.assertIn('## Executed check evidence', prompt_text)
        self.assertIn('inline-check-ok', prompt_text)

    def test_hybrid_round_two_fresh_on_critical_code_design_and_wide_scope(self):
        for case_name, files, finding, changed_files in (
            (
                'critical',
                ['docs/a.md'],
                {
                    'severity': 'Critical',
                    'file': 'docs/a.md',
                    'line': 1,
                    'summary': 'Critical defect',
                },
                ['docs/a.md'],
            ),
            (
                'code-design',
                ['docs/a.md'],
                {
                    'severity': 'Major',
                    'file': 'docs/a.md',
                    'line': 1,
                    'standard': 'code-design.md',
                    'summary': 'Architecture boundary violation',
                },
                ['docs/a.md'],
            ),
            (
                'wide-scope',
                ['docs/a.md', 'docs/b.md', 'docs/c.md'],
                {
                    'severity': 'Major',
                    'file': 'docs/a.md',
                    'line': 1,
                    'summary': 'Three files changed',
                },
                ['docs/a.md', 'docs/b.md', 'docs/c.md'],
            ),
        ):
            with self.subTest(case=case_name):
                for rel in files:
                    self.write(rel, '# Doc\n')
                run_case = self.root / f'run-{case_name}'
                code, _, stderr = run_flow(
                    [
                        'start',
                        '--repo',
                        str(self.repo),
                        '--harness',
                        'claude',
                        '--run-dir',
                        str(run_case),
                        '--no-reuse-prior-verdicts',
                    ]
                )
                self.assertEqual(code, 0, stderr)
                code, ingested, stderr = run_flow(
                    [
                        'ingest-round',
                        '--run-dir',
                        str(run_case),
                        '--results',
                        json.dumps(
                            [
                                {
                                    'group': 'g1',
                                    'agent_id': f'agent-{case_name}',
                                    'read': files,
                                    'findings': [finding],
                                    'acceptance': [],
                                }
                            ]
                        ),
                    ]
                )
                self.assertEqual(code, 0, (ingested, stderr))
                code, advanced, stderr = run_flow(
                    [
                        'record-fixes',
                        '--run-dir',
                        str(run_case),
                        '--changed-files',
                        json.dumps(changed_files),
                        '--prepare-next',
                    ]
                )
                self.assertEqual(code, 0, (advanced, stderr))
                self.assertEqual(advanced['action'], 'dispatch')
                self.assertEqual(advanced['dispatches'][0]['dispatch_mode'], 'fresh')

    def test_async_checks_collect_and_ingest_auto_collect(self):
        self.write('src/async_target.py', 'VAL = 1\n')
        check_argv = [sys.executable, '-c', 'print("async-ok")']
        code, started, stderr = run_flow(
            [
                'start',
                '--repo',
                str(self.repo),
                '--harness',
                'claude',
                '--run-dir',
                str(self.run_dir),
                '--check',
                json.dumps(check_argv),
                '--async-checks',
                '--no-reuse-prior-verdicts',
            ]
        )
        self.assertEqual(code, 0, (started, stderr))
        self.assertEqual(started['action'], 'dispatch')
        self.assertEqual(len(started.get('async_checks') or []), 1)
        self.assertNotIn('check_results', started)

        code, ingested, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': ['src/async_target.py'],
                            'findings': [],
                            'acceptance': [],
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (ingested, stderr))
        self.assertEqual(ingested['action'], 'checks_and_ready')
        self.assertEqual(len(ingested.get('collected_checks') or []), 1)
        self.assertEqual(ingested['collected_checks'][0]['exit_status'], 0)

        code, collected, stderr = run_flow(
            ['collect-checks', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (collected, stderr))
        self.assertEqual(collected['status'], 'ok')
        self.assertEqual(collected['pending'], [])

    def test_auto_checks_selects_narrow_tests(self):
        self.write('src/sample_mod.py', 'def val():\n    return 1\n')
        self.write(
            'tests/test_sample_mod.py',
            'import unittest\n\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertTrue(True)\n',
        )
        code, started, stderr = run_flow(
            [
                'start',
                '--repo',
                str(self.repo),
                '--harness',
                'claude',
                '--run-dir',
                str(self.run_dir),
                '--auto-checks',
                '--no-reuse-prior-verdicts',
            ]
        )
        self.assertEqual(code, 0, (started, stderr))
        self.assertEqual(started['action'], 'dispatch')
        check_results = started.get('check_results') or []
        self.assertTrue(
            any(
                'test_sample_mod.py' in ' '.join(item['command'])
                for item in check_results
            ),
            check_results,
        )
        self.assertTrue(all(item['exit_status'] == 0 for item in check_results))

    def _start_run(self, run_dir):
        code, started, stderr = run_flow(
            [
                'start',
                '--repo',
                str(self.repo),
                '--harness',
                'claude',
                '--run-dir',
                str(run_dir),
                '--no-reuse-prior-verdicts',
            ]
        )
        self.assertEqual(code, 0, (started, stderr))
        return started

    def _ingest_one(self, run_dir, finding, agent_id=None, extra=(), read=None):
        result = {
            'group': 'g1',
            'read': read or [finding['file']],
            'findings': [finding] if finding else [],
            'acceptance': [],
        }
        if agent_id:
            result['agent_id'] = agent_id
        code, ingested, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(run_dir),
                *extra,
                '--results',
                json.dumps([result]),
            ]
        )
        self.assertEqual(code, 0, (ingested, stderr))
        return ingested

    def test_ingest_surfaces_pending_failed_and_stale_async_checks(self):
        self.write('src/async_state.py', 'VAL = 1\n')
        self._start_run(self.run_dir)
        exited = subprocess.Popen([sys.executable, '-c', 'pass'])
        exited.wait()
        state_path = self.run_dir / 'flow-state.json'
        state = json.loads(state_path.read_text(encoding='utf-8'))
        now = datetime.now(timezone.utc).timestamp()
        state['async_checks'] = [
            {
                'id': 'running',
                'command': ['running-check'],
                'result_path': str(self.run_dir / 'running.json'),
                'pid': os.getpid(),
                'launched_at': now,
            },
            {
                'id': 'died',
                'command': ['died-check'],
                'result_path': str(self.run_dir / 'died.json'),
                'pid': exited.pid,
                'launched_at': now,
            },
            {
                'id': 'reused-pid',
                'command': ['stale-check'],
                'result_path': str(self.run_dir / 'stale.json'),
                'pid': os.getpid(),
                'launched_at': now - 100000,
            },
        ]
        state_path.write_text(json.dumps(state), encoding='utf-8')

        ingested = self._ingest_one(
            self.run_dir,
            None,
            extra=('--check-wait', '0'),
            read=['src/async_state.py'],
        )

        self.assertEqual(ingested['action'], 'checks_and_ready')
        self.assertEqual([c['id'] for c in ingested['pending_checks']], ['running'])
        self.assertEqual(
            sorted(c['command'][0] for c in ingested['failed_checks']),
            ['died-check', 'stale-check'],
        )
        self.assertEqual(ingested['next']['command'], 'collect-checks')

    def test_record_fixes_runs_explicit_auto_and_async_checks(self):
        self.write('src/fix_target.py', 'VAL = 1\n')
        check_argv = [sys.executable, '-c', 'print("fix-check-ok")']
        finding = {
            'severity': 'Minor',
            'file': 'src/fix_target.py',
            'line': 1,
            'summary': 'Rename VAL',
        }
        cases = (
            ('inline', ['--check', json.dumps(check_argv)], 'check_results', 1),
            (
                'async',
                ['--check', json.dumps(check_argv), '--async-checks'],
                'async_checks',
                1,
            ),
            ('auto', ['--auto-checks'], 'auto_checks', None),
        )
        for name, flags, output_key, expected_count in cases:
            with self.subTest(case=name):
                run_case = self.root / f'run-fixes-{name}'
                self._start_run(run_case)
                self._ingest_one(run_case, finding)

                code, fixed, stderr = run_flow(
                    [
                        'record-fixes',
                        '--run-dir',
                        str(run_case),
                        '--changed-files',
                        json.dumps(['src/fix_target.py']),
                        *flags,
                    ]
                )

                self.assertEqual(code, 0, (fixed, stderr))
                self.assertIn(output_key, fixed)
                if expected_count is not None:
                    self.assertEqual(len(fixed[output_key]), expected_count)
                else:
                    self.assertEqual(
                        fixed['auto_checks']['uncovered_paths'], ['src/fix_target.py']
                    )

    def test_worker_prompt_never_cuts_pack_and_marks_incomplete_standards(self):
        self.write('src/pack_target.py', 'def calc(x):\n    return x + 1\n')
        finding = {
            'severity': 'Major',
            'file': 'src/pack_target.py',
            'line': 2,
            'standard': 'code-design.md Isolation',
            'summary': 'Must return x + 2',
        }
        cases = (
            (
                'oversize',
                'sliced_standards:\n' + ('x' * 30000) + '\nPACK-TAIL\n',
                'not inline: read these files',
                False,
            ),
            (
                'truncated',
                'sliced_standards:\n### code-design.md :: Isolation\nbody\n\n'
                '... truncated to max-standard-bytes\n',
                'no complete sliced standards',
                True,
            ),
        )
        for name, pack_body, expected_clause, pack_inline in cases:
            with self.subTest(case=name):
                run_case = self.root / f'run-pack-{name}'
                self._start_run(run_case)
                state = json.loads(
                    (run_case / 'flow-state.json').read_text(encoding='utf-8')
                )
                pack_path = state['rounds']['1']['groups']['g1']['context_pack']
                Path(pack_path).write_text(pack_body, encoding='utf-8')

                ingested = self._ingest_one(run_case, finding)

                prompt_text = Path(
                    ingested['worker_prompts'][0]['prompt_path']
                ).read_text(encoding='utf-8')
                self.assertIn(expected_clause, prompt_text)
                self.assertIn(pack_path, prompt_text)
                self.assertEqual('PACK-TAIL' in prompt_text, False)
                self.assertEqual(
                    '### code-design.md :: Isolation' in prompt_text, pack_inline
                )

    def test_post_exit_resume_requires_agent_id_and_standard_on_major(self):
        self.write('docs/resume.md', '# Doc\n')
        cases = (
            ('with-standard', 'agent-a', 'code-style.md Naming', 'resume'),
            ('no-standard', 'agent-b', None, 'fresh'),
            ('no-agent-id', None, 'code-style.md Naming', 'fresh'),
        )
        for name, agent_id, standard, expected_mode in cases:
            with self.subTest(case=name):
                run_case = self.root / f'run-resume-{name}'
                finding = {
                    'severity': 'Major',
                    'file': 'docs/resume.md',
                    'line': 1,
                    'summary': 'Heading is wrong',
                }
                if standard:
                    finding['standard'] = standard
                self._start_run(run_case)
                self._ingest_one(run_case, finding, agent_id=agent_id)

                code, advanced, stderr = run_flow(
                    [
                        'record-fixes',
                        '--run-dir',
                        str(run_case),
                        '--changed-files',
                        json.dumps(['docs/resume.md']),
                        '--prepare-next',
                    ]
                )

                self.assertEqual(code, 0, (advanced, stderr))
                self.assertEqual(advanced['action'], 'dispatch')
                self.assertEqual(
                    advanced['dispatches'][0]['dispatch_mode'], expected_mode
                )

    def test_dispatch_prompt_surfaces_python_ast_findings_from_active_baseline(self):
        self.write('src/svc.py', 'def process_item(item):\n    return item\n')
        self.write(
            'src/caller.py',
            'from src.svc import process_item\n\nRES = process_item("x")\n',
        )
        self.write(
            'tests/test_svc.py',
            'from src.svc import process_item\n\n'
            'def test_process():\n    assert process_item("x") == "x"\n',
        )
        self.git('add', 'src/svc.py', 'src/caller.py', 'tests/test_svc.py')
        self.git('commit', '-qm', 'baseline v1')

        self.write(
            'src/svc.py',
            'def process_item(item, mode):\n'
            '    try:\n'
            '        handle = open("audit.log", encoding="utf-8")  # noqa: SIM115\n'
            '        return (item, mode, handle.read())\n'
            '    except Exception:  # noqa: BLE001, S110\n'
            '        pass\n\n'
            'def untested_public():\n'
            '    return 1\n',
        )
        self.git('add', 'src/svc.py')
        self.git('commit', '-qm', 'defect v2')

        code, started, stderr = run_flow(
            [
                'start',
                '--repo',
                str(self.repo),
                '--harness',
                'claude',
                '--run-dir',
                str(self.run_dir),
                '--baseline',
                'HEAD~1',
                '--scope',
                'src/svc.py',
                '--no-reuse-prior-verdicts',
            ]
        )
        self.assertEqual(code, 0, (started, stderr))
        self.assertIn('dispatches', started, started)
        prompt_text = Path(started['dispatches'][0]['prompt_path']).read_text(
            encoding='utf-8'
        )
        self.assertIn('## Diff facts', prompt_text)
        self.assertIn('- Python AST findings:', prompt_text)
        for kind in (
            '[signature_mismatch]',
            '[swallowed_exception]',
            '[unclosed_open]',
            '[untested_public_function]',
        ):
            self.assertIn(kind, prompt_text)

    def test_dispatch_prompt_omits_ast_findings_on_clean_python_diff(self):
        self.write('src/clean.py', 'def greet(name):\n    return name\n')
        self.write(
            'tests/test_clean.py',
            'from src.clean import greet\n\n'
            'def test_greet():\n    assert greet("a") == "a"\n',
        )
        self.git('add', 'src/clean.py', 'tests/test_clean.py')
        self.git('commit', '-qm', 'clean baseline')

        self.write(
            'src/clean.py',
            'def greet(name, suffix="!"):\n'
            '    try:\n'
            '        with open("greeting.txt", encoding="utf-8") as handle:\n'
            '            _ = handle.read()\n'
            '        return f"{name}{suffix}"\n'
            '    except OSError:\n'
            '        return name\n',
        )
        started = self._start_run(self.run_dir)
        prompt_text = Path(started['dispatches'][0]['prompt_path']).read_text(
            encoding='utf-8'
        )
        self.assertNotIn('Python AST findings:', prompt_text)

    def test_verify_regression_flag_blocks_decorative_and_passes_real_fix(self):
        self.write('src/__init__.py', '')
        self.write('src/calc.py', 'def add(a, b):\n    return a - b\n')
        self.write(
            'tests/test_calc.py',
            'import unittest\n\n'
            'from src.calc import add\n\n\n'
            'class CalcTests(unittest.TestCase):\n'
            '    def test_zero(self):\n'
            '        self.assertEqual(add(2, 0), 2)\n',
        )
        self.git('add', 'src/__init__.py', 'src/calc.py', 'tests/test_calc.py')
        self.git('commit', '-qm', 'baseline calc')

        # Decorative test: passes even without the production fix in src/calc.py
        self.write('src/calc.py', 'def add(a, b):\n    return a + b\n')
        self.write(
            'tests/test_calc.py',
            'import unittest\n\n'
            'from src.calc import add\n\n\n'
            'class CalcTests(unittest.TestCase):\n'
            '    def test_zero(self):\n'
            '        self.assertEqual(add(2, 0), 2)\n\n'
            '    def test_decorative(self):\n'
            '        self.assertEqual(1 + 1, 2)\n',
        )

        # Default omission preserves prior behavior (readiness succeeds)
        default_dir = self.root / 'run-default-no-vr'
        default_started = self._start_run(default_dir)
        self.assertEqual(default_started.get('action'), 'dispatch', default_started)
        self.assertNotIn('regression_verification', default_started)
        default_ingested = self._ingest_one(
            default_dir,
            None,
            read=['src/calc.py', 'tests/test_calc.py'],
        )
        self.assertEqual(default_ingested['action'], 'checks_and_ready')

        # With --verify-regression on start, decorative test blocks readiness
        blocked_dir = self.root / 'run-vr-blocked'
        code, started, stderr = run_flow(
            [
                'start',
                '--repo',
                str(self.repo),
                '--harness',
                'claude',
                '--run-dir',
                str(blocked_dir),
                '--verify-regression',
                '--no-reuse-prior-verdicts',
            ]
        )
        self.assertEqual(code, 0, (started, stderr))
        self.assertEqual(started['action'], 'dispatch')
        self.assertEqual(
            started['regression_verification']['status'], 'decorative_tests'
        )
        vr_checks = [
            c
            for c in (started.get('check_results') or [])
            if 'verify-regression.py' in ' '.join(c.get('command') or [])
        ]
        self.assertEqual(len(vr_checks), 1, started.get('check_results'))
        self.assertEqual(vr_checks[0]['exit_status'], 1)
        prompt_text = Path(started['dispatches'][0]['prompt_path']).read_text(
            encoding='utf-8'
        )
        self.assertIn('verify-regression.py', prompt_text)

        blocked_ingested = self._ingest_one(
            blocked_dir,
            None,
            read=['src/calc.py', 'tests/test_calc.py'],
        )
        self.assertEqual(blocked_ingested['action'], 'stop_decorative_tests')
        self.assertEqual(blocked_ingested['blocker']['code'], 'decorative_tests')
        self.assertFalse((blocked_dir / 'verified-verdicts.json').exists())

        # Replace decorative test with real regression test; prepare-round --verify-regression passes
        self.write(
            'tests/test_calc.py',
            'import unittest\n\n'
            'from src.calc import add\n\n\n'
            'class CalcTests(unittest.TestCase):\n'
            '    def test_zero(self):\n'
            '        self.assertEqual(add(2, 0), 2)\n\n'
            '    def test_positive(self):\n'
            '        self.assertEqual(add(2, 3), 5)\n',
        )
        verified_dir = self.root / 'run-vr-verified'
        code, _, stderr = run_flow(
            [
                'init',
                '--repo',
                str(self.repo),
                '--harness',
                'claude',
                '--run-dir',
                str(verified_dir),
                '--no-reuse-prior-verdicts',
            ]
        )
        self.assertEqual(code, 0, stderr)
        code, prepared, stderr = run_flow(
            [
                'prepare-round',
                '--run-dir',
                str(verified_dir),
                '--verify-regression',
            ]
        )
        self.assertEqual(code, 0, (prepared, stderr))
        self.assertEqual(prepared['regression_verification']['status'], 'verified')
        vr_checks_ok = [
            c
            for c in (prepared.get('check_results') or [])
            if 'verify-regression.py' in ' '.join(c.get('command') or [])
        ]
        self.assertEqual(len(vr_checks_ok), 1, prepared.get('check_results'))
        self.assertEqual(vr_checks_ok[0]['exit_status'], 0)
        verified_ingested = self._ingest_one(
            verified_dir,
            None,
            read=['src/calc.py', 'tests/test_calc.py'],
        )
        self.assertEqual(verified_ingested['action'], 'checks_and_ready')

    def test_isolated_worktree_isolates_mutations_reuses_verdicts_and_cleans_up(self):
        self.write('src/a.py', 'def alpha():\n    return 1\n')
        self.write('src/b.py', 'def beta():\n    return 1\n')
        self.write('src/deleted.py', 'def gone():\n    return 0\n')
        self.git('add', 'src/a.py', 'src/b.py', 'src/deleted.py')
        self.git('commit', '-qm', 'baseline files')

        reviewed_a = 'def alpha():\n    return 2\n'
        reviewed_helper = 'def helper():\n    return 42\n'
        self.write('src/a.py', reviewed_a)
        self.write('src/new_helper.py', reviewed_helper)
        (self.repo / 'src' / 'deleted.py').unlink()

        verdicts_dir = self.root / 'prior-verdicts'
        stream_dir = self.root / 'stream-run'
        scope_list = ['src/a.py', 'src/new_helper.py', 'src/deleted.py']
        with patch.dict(os.environ, {'AGENTS_PRIOR_VERDICTS_DIR': str(verdicts_dir)}):
            code, started, stderr = run_flow(
                [
                    'start',
                    '--repo',
                    str(self.repo),
                    '--harness',
                    'claude',
                    '--run-dir',
                    str(stream_dir),
                    '--scope-from',
                    json.dumps(scope_list),
                    '--no-commit',
                    '--isolated-worktree',
                    '--no-reuse-prior-verdicts',
                ]
            )
            self.assertEqual(code, 0, (started, stderr))
            self.assertEqual(started['action'], 'dispatch')
            wt_info = started['review_worktree']
            self.assertTrue(wt_info['active'])
            wt_path = Path(wt_info['path'])
            self.assertTrue(wt_path.is_dir())
            self.assertEqual(
                (wt_path / 'src' / 'a.py').read_text(encoding='utf-8'), reviewed_a
            )
            self.assertEqual(
                (wt_path / 'src' / 'new_helper.py').read_text(encoding='utf-8'),
                reviewed_helper,
            )
            self.assertFalse((wt_path / 'src' / 'deleted.py').exists())

            packet = json.loads(
                Path(started['dispatches'][0]['packet_path']).read_text(
                    encoding='utf-8'
                )
            )
            self.assertEqual(packet['repository'], str(wt_path))
            prompt_text = Path(started['dispatches'][0]['prompt_path']).read_text(
                encoding='utf-8'
            )
            self.assertIn(str(wt_path), prompt_text)
            self.assertIn(str(wt_path), self.git('worktree', 'list', '--porcelain'))

            # Mutate all scoped and sibling files in main repo during active review
            self.write('src/a.py', 'def alpha():\n    return 999\n')
            self.write('src/b.py', 'def beta():\n    return 999\n')
            self.write('src/deleted.py', 'def restored():\n    return 1\n')

            code, ingested, stderr = run_flow(
                [
                    'ingest-round',
                    '--run-dir',
                    str(stream_dir),
                    '--results',
                    json.dumps(
                        [
                            {
                                'group': 'g1',
                                'read': scope_list,
                                'findings': [],
                                'acceptance': [],
                            }
                        ]
                    ),
                ]
            )
            self.assertEqual(code, 0, (ingested, stderr))
            self.assertEqual(ingested['action'], 'checks_and_ready')
            self.assertFalse(wt_path.exists())
            self.assertNotIn(str(wt_path), self.git('worktree', 'list', '--porcelain'))
            state = json.loads(
                (stream_dir / 'flow-state.json').read_text(encoding='utf-8')
            )
            self.assertFalse(state['review_worktree']['active'])

            verdicts_payload = json.loads(
                Path(ingested['verified_verdicts_path']).read_text(encoding='utf-8')
            )
            self.assertEqual(
                verdicts_payload['verdicts']['src/a.py'],
                hashlib.sha256(reviewed_a.encode('utf-8')).hexdigest(),
            )

            # Final wrap-up reuses unmutated src/new_helper.py and re-reviews mutated src/a.py
            wrapup_dir = self.root / 'wrapup-run'
            code, wrapup_started, stderr = run_flow(
                [
                    'start',
                    '--repo',
                    str(self.repo),
                    '--harness',
                    'claude',
                    '--run-dir',
                    str(wrapup_dir),
                    '--scope-from',
                    json.dumps(['src/a.py', 'src/new_helper.py']),
                ]
            )
            self.assertEqual(code, 0, (wrapup_started, stderr))
            self.assertEqual(
                wrapup_started['init']['prior_verified_paths'], ['src/new_helper.py']
            )
            wrapup_packet = json.loads(
                Path(wrapup_started['dispatches'][0]['packet_path']).read_text(
                    encoding='utf-8'
                )
            )
            self.assertEqual(wrapup_packet['assigned_paths'], ['src/a.py'])

    def test_isolated_worktree_init_freeze_non_terminal_retention_and_cleanup(self):
        self.write('src/a.py', 'a = 1\n')
        self.write('src/b.py', 'b = 1\n')
        self.git('add', 'src/a.py', 'src/b.py')
        self.git('commit', '-qm', 'init')

        self.write('src/a.py', 'a = 2\n')
        self.write('src/b.py', 'b = 2\n')
        run_dir = self.root / 'isolated-init-run'
        code, init_out, stderr = self.init_run(
            extra_args=['--isolated-worktree', '--no-reuse-prior-verdicts'],
            run_dir=run_dir,
        )
        self.assertEqual(code, 0, (init_out, stderr))
        wt_path = Path(init_out['review_worktree']['path'])
        self.assertTrue(wt_path.is_dir())

        # Mutate main tree between init and prepare-round; isolated worktree stays frozen
        self.write('src/a.py', 'a = 3\n')
        code, prep_out, stderr = run_flow(['prepare-round', '--run-dir', str(run_dir)])
        self.assertEqual(code, 0, (prep_out, stderr))
        self.assertEqual(
            (wt_path / 'src' / 'a.py').read_text(encoding='utf-8'), 'a = 2\n'
        )

        # Non-terminal retry_coverage keeps the worktree alive
        code, retry_out, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(run_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': ['src/a.py'],
                            'findings': [],
                            'acceptance': [],
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (retry_out, stderr))
        self.assertEqual(retry_out['action'], 'retry_coverage')
        self.assertTrue(wt_path.is_dir())

        code, clean_out, stderr = run_flow(['cleanup', '--run-dir', str(run_dir)])
        self.assertEqual(code, 0, (clean_out, stderr))
        self.assertTrue(clean_out['cleaned'])
        self.assertFalse(wt_path.exists())
        self.assertNotIn(str(wt_path), self.git('worktree', 'list', '--porcelain'))

        # Cleanup is idempotent
        code, clean_again, stderr = run_flow(['cleanup', '--run-dir', str(run_dir)])
        self.assertEqual(code, 0, (clean_again, stderr))
        self.assertFalse(clean_again['cleaned'])

    def test_isolated_worktree_deferred_cleanup_while_async_checks_pending(self):
        self.write('src/async_wt.py', 'VAL = 1\n')
        self.git('add', 'src/async_wt.py')
        self.git('commit', '-qm', 'baseline async wt')
        self.write('src/async_wt.py', 'VAL = 2\n')

        started_flag = self.root / 'async-started.flag'
        release_flag = self.root / 'async-release.flag'
        cwd_proof = self.root / 'async-cwd.txt'
        check_script = (
            'import pathlib, sys, time\n'
            'started, release, proof = [pathlib.Path(p) for p in sys.argv[1:4]]\n'
            'cwd_before = str(pathlib.Path.cwd().resolve())\n'
            'started.write_text(cwd_before, encoding="utf-8")\n'
            'deadline = time.monotonic() + 15.0\n'
            'while not release.exists() and time.monotonic() < deadline:\n'
            '    time.sleep(0.02)\n'
            'if not release.exists():\n'
            '    sys.exit(1)\n'
            'cwd_after = str(pathlib.Path.cwd().resolve())\n'
            'proof.write_text(f"{cwd_before}\\n{cwd_after}\\n", encoding="utf-8")\n'
        )
        check_argv = [
            sys.executable,
            '-c',
            check_script,
            str(started_flag),
            str(release_flag),
            str(cwd_proof),
        ]

        code, started, stderr = run_flow(
            [
                'start',
                '--repo',
                str(self.repo),
                '--harness',
                'claude',
                '--run-dir',
                str(self.run_dir),
                '--check',
                json.dumps(check_argv),
                '--async-checks',
                '--isolated-worktree',
                '--no-reuse-prior-verdicts',
            ]
        )
        self.assertEqual(code, 0, (started, stderr))
        wt_path = Path(started['review_worktree']['path']).resolve()
        self.assertTrue(wt_path.is_dir())

        deadline = time.monotonic() + 10.0
        while not started_flag.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(started_flag.exists(), 'async check process did not start')
        # Checks run on the main checkout, which holds gitignored build state.
        self.assertEqual(
            started_flag.read_text(encoding='utf-8'), str(self.repo.resolve())
        )

        code, ingested, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--check-wait',
                '0',
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': ['src/async_wt.py'],
                            'findings': [],
                            'acceptance': [],
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (ingested, stderr))
        self.assertEqual(ingested['action'], 'checks_and_ready')
        self.assertEqual(ingested['next']['command'], 'collect-checks')
        self.assertEqual(len(ingested.get('pending_checks') or []), 1)
        self.assertTrue(wt_path.is_dir())
        self.assertIn(str(wt_path), self.git('worktree', 'list', '--porcelain'))

        release_flag.write_text('go\n', encoding='utf-8')
        code, collected, stderr = run_flow(
            ['collect-checks', '--run-dir', str(self.run_dir), '--timeout', '15']
        )
        self.assertEqual(code, 0, (collected, stderr))
        self.assertEqual(collected['status'], 'ok')
        self.assertEqual(collected['pending'], [])
        self.assertEqual(len(collected['collected']), 1)
        self.assertEqual(collected['collected'][0]['exit_status'], 0)
        self.assertEqual(
            cwd_proof.read_text(encoding='utf-8').splitlines(),
            [str(self.repo.resolve()), str(self.repo.resolve())],
        )
        self.assertFalse(wt_path.exists())
        self.assertNotIn(str(wt_path), self.git('worktree', 'list', '--porcelain'))
        state = json.loads(
            (self.run_dir / 'flow-state.json').read_text(encoding='utf-8')
        )
        self.assertFalse(state['review_worktree']['active'])

    def test_isolated_worktree_prepare_round_prior_verdicts_defers_cleanup(self):
        self.write('src/prior_async.py', 'VAL = 1\n')
        self.git('add', 'src/prior_async.py')
        self.git('commit', '-qm', 'baseline prior async')
        self.write('src/prior_async.py', 'VAL = 2\n')

        run_dir = self.root / 'prior-async-run'
        code, init_out, stderr = self.init_run(
            extra_args=['--isolated-worktree', '--no-reuse-prior-verdicts'],
            run_dir=run_dir,
        )
        self.assertEqual(code, 0, (init_out, stderr))
        wt_path = Path(init_out['review_worktree']['path']).resolve()

        state_path = run_dir / 'flow-state.json'
        state = json.loads(state_path.read_text(encoding='utf-8'))
        state['prior_verdicts'] = {
            'src/prior_async.py': hashlib.sha256(b'VAL = 2\n').hexdigest()
        }
        state_path.write_text(json.dumps(state), encoding='utf-8')

        started_flag = self.root / 'prep-async-started.flag'
        release_flag = self.root / 'prep-async-release.flag'
        check_script = (
            'import pathlib, sys, time\n'
            'started, release = [pathlib.Path(p) for p in sys.argv[1:3]]\n'
            'started.write_text(str(pathlib.Path.cwd().resolve()), encoding="utf-8")\n'
            'deadline = time.monotonic() + 15.0\n'
            'while not release.exists() and time.monotonic() < deadline:\n'
            '    time.sleep(0.02)\n'
            'sys.exit(0 if release.exists() else 1)\n'
        )
        check_argv = [
            sys.executable,
            '-c',
            check_script,
            str(started_flag),
            str(release_flag),
        ]

        code, prep_out, stderr = run_flow(
            [
                'prepare-round',
                '--run-dir',
                str(run_dir),
                '--check',
                json.dumps(check_argv),
                '--async-checks',
            ]
        )
        self.assertEqual(code, 0, (prep_out, stderr))
        self.assertEqual(prep_out['action'], 'checks_and_ready')
        self.assertEqual(prep_out['next']['command'], 'collect-checks')
        self.assertTrue(wt_path.is_dir())

        deadline = time.monotonic() + 10.0
        while not started_flag.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(started_flag.exists())
        # Checks run on the main checkout, which holds gitignored build state.
        self.assertEqual(
            started_flag.read_text(encoding='utf-8'), str(self.repo.resolve())
        )

        release_flag.write_text('go\n', encoding='utf-8')
        code, collected, stderr = run_flow(
            ['collect-checks', '--run-dir', str(run_dir), '--timeout', '15']
        )
        self.assertEqual(code, 0, (collected, stderr))
        self.assertEqual(collected['status'], 'ok')
        self.assertFalse(wt_path.exists())
        self.assertNotIn(str(wt_path), self.git('worktree', 'list', '--porcelain'))

    def test_verify_regression_rechecks_after_fix_in_round_two(self):
        self.write('src/__init__.py', '')
        self.write('src/calc.py', 'def add(a, b):\n    return a - b\n')
        self.write(
            'tests/test_calc.py',
            'import unittest\n\n'
            'from src.calc import add\n\n\n'
            'class CalcTests(unittest.TestCase):\n'
            '    def test_zero(self):\n'
            '        self.assertEqual(add(2, 0), 2)\n',
        )
        self.git('add', 'src/__init__.py', 'src/calc.py', 'tests/test_calc.py')
        self.git('commit', '-qm', 'baseline calc')

        for mode_name, use_prepare_next in (
            ('prepare_next', True),
            ('separate_prepare', False),
        ):
            with self.subTest(mode=mode_name):
                self.write('src/calc.py', 'def add(a, b):\n    return a + b\n')
                self.write(
                    'tests/test_calc.py',
                    'import unittest\n\n'
                    'from src.calc import add\n\n\n'
                    'class CalcTests(unittest.TestCase):\n'
                    '    def test_zero(self):\n'
                    '        self.assertEqual(add(2, 0), 2)\n\n'
                    '    def test_decorative(self):\n'
                    '        self.assertEqual(1 + 1, 2)\n',
                )
                case_dir = self.root / f'run-vr-recheck-{mode_name}'
                code, started, stderr = run_flow(
                    [
                        'start',
                        '--repo',
                        str(self.repo),
                        '--harness',
                        'claude',
                        '--run-dir',
                        str(case_dir),
                        '--verify-regression',
                        '--no-reuse-prior-verdicts',
                    ]
                )
                self.assertEqual(code, 0, (started, stderr))
                self.assertEqual(started['action'], 'dispatch')
                self.assertEqual(
                    started['regression_verification']['status'], 'decorative_tests'
                )

                finding = {
                    'id': 'F1',
                    'severity': 'Major',
                    'file': 'tests/test_calc.py',
                    'line': 9,
                    'summary': 'Replace decorative assertion with real regression check',
                    'root_cause': 'decorative test',
                    'classification': 'semantic',
                }
                ingested_r1 = self._ingest_one(
                    case_dir,
                    finding,
                    read=['src/calc.py', 'tests/test_calc.py'],
                )
                self.assertEqual(ingested_r1['action'], 'fix')

                self.write(
                    'tests/test_calc.py',
                    'import unittest\n\n'
                    'from src.calc import add\n\n\n'
                    'class CalcTests(unittest.TestCase):\n'
                    '    def test_zero(self):\n'
                    '        self.assertEqual(add(2, 0), 2)\n\n'
                    '    def test_positive(self):\n'
                    '        self.assertEqual(add(2, 3), 5)\n',
                )
                record_argv = [
                    'record-fixes',
                    '--run-dir',
                    str(case_dir),
                    '--dispositions',
                    json.dumps([{'id': 'F1', 'disposition': 'fixed'}]),
                ]
                if use_prepare_next:
                    record_argv.append('--prepare-next')
                code, record_out, stderr = run_flow(record_argv)
                self.assertEqual(code, 0, (record_out, stderr))

                if use_prepare_next:
                    prepared_r2 = record_out
                else:
                    state = json.loads(
                        (case_dir / 'flow-state.json').read_text(encoding='utf-8')
                    )
                    self.assertNotIn('regression_verification', state)
                    code, prepared_r2, stderr = run_flow(
                        ['prepare-round', '--run-dir', str(case_dir)]
                    )
                    self.assertEqual(code, 0, (prepared_r2, stderr))

                self.assertEqual(prepared_r2['action'], 'dispatch')
                self.assertEqual(prepared_r2['round'], 2)
                self.assertEqual(
                    prepared_r2['regression_verification']['status'], 'verified'
                )

                ingested_r2 = self._ingest_one(
                    case_dir,
                    None,
                    read=['tests/test_calc.py'],
                )
                self.assertEqual(ingested_r2['action'], 'checks_and_ready')

    def test_isolated_worktree_fix_terminal_preserves_snippets(self):
        self.write('src/a.py', 'def alpha():\n    return 1\n')
        self.git('add', 'src/a.py')
        self.git('commit', '-qm', 'baseline a')
        self.write('src/a.py', 'def alpha():\n    value = 2\n    return value\n')

        code, started, stderr = run_flow(
            [
                'start',
                '--repo',
                str(self.repo),
                '--harness',
                'claude',
                '--run-dir',
                str(self.run_dir),
                '--isolated-worktree',
                '--no-reuse-prior-verdicts',
            ]
        )
        self.assertEqual(code, 0, (started, stderr))
        wt_path = Path(started['review_worktree']['path'])
        self.assertTrue(wt_path.is_dir())

        finding = {
            'id': 'F1',
            'severity': 'Minor',
            'file': 'src/a.py',
            'line': 2,
            'summary': 'Simplify local variable',
            'standard': 'code-style',
            'root_cause': 'redundant local',
            'classification': 'mechanical',
        }
        ingested = self._ingest_one(
            self.run_dir,
            finding,
            read=['src/a.py'],
        )
        self.assertEqual(ingested['action'], 'fix_terminal')
        self.assertFalse(wt_path.exists())
        self.assertIn(
            '2:     value = 2',
            ingested['verified_worker_batches'][0]['findings'][0].get('snippet', ''),
        )
        self.assertIn(
            '2:     value = 2',
            ingested['worker_batches'][0]['findings'][0].get('snippet', ''),
        )
        prompt_text = Path(ingested['worker_prompts'][0]['prompt_path']).read_text(
            encoding='utf-8'
        )
        self.assertIn('2:     value = 2', prompt_text)

    def _commit_calc_fixture(self):
        self.write('src/__init__.py', '')
        self.write('src/calc.py', 'def add(a, b):\n    return a - b\n')
        self.write(
            'tests/test_calc.py',
            'import unittest\n\n'
            'from src.calc import add\n\n\n'
            'class CalcTests(unittest.TestCase):\n'
            '    def test_zero(self):\n'
            '        self.assertEqual(add(2, 0), 2)\n',
        )
        self.git('add', 'src/__init__.py', 'src/calc.py', 'tests/test_calc.py')
        self.git('commit', '-qm', 'baseline calc')
        self.write('src/calc.py', 'def add(a, b):\n    return a + b\n')

    def _write_calc_test(self, body):
        self.write(
            'tests/test_calc.py',
            'import unittest\n\n'
            'from src.calc import add\n\n\n'
            'class CalcTests(unittest.TestCase):\n' + body,
        )

    def _start_with_regression(self):
        code, started, stderr = run_flow(
            [
                'start',
                '--repo',
                str(self.repo),
                '--harness',
                'claude',
                '--run-dir',
                str(self.run_dir),
                '--verify-regression',
                '--no-reuse-prior-verdicts',
            ]
        )
        self.assertEqual(code, 0, (started, stderr))
        return started

    def test_record_fixes_terminal_path_reruns_regression_verification(self):
        self._commit_calc_fixture()
        self._write_calc_test(
            '    def test_zero(self):\n        self.assertEqual(add(2, 0), 2)\n\n'
            '    def test_decorative(self):\n        self.assertEqual(1 + 1, 2)\n'
        )
        started = self._start_with_regression()
        self.assertEqual(
            started['regression_verification']['status'], 'decorative_tests'
        )
        finding = {
            'id': 'F1',
            'severity': 'Minor',
            'file': 'src/calc.py',
            'line': 2,
            'summary': 'Name the sum',
            'standard': 'code-style',
            'root_cause': 'inline expression',
            'classification': 'semantic',
        }
        ingested = self._ingest_one(
            self.run_dir, finding, read=['src/calc.py', 'tests/test_calc.py']
        )
        self.assertEqual(ingested['action'], 'fix_terminal')

        # The fix touches production code only; the tests stay decorative.
        self.write(
            'src/calc.py', 'def add(a, b):\n    total = a + b\n    return total\n'
        )
        record_argv = [
            'record-fixes',
            '--run-dir',
            str(self.run_dir),
            '--dispositions',
            json.dumps([{'id': 'F1', 'disposition': 'fixed'}]),
        ]
        code, recorded, stderr = run_flow(record_argv)
        self.assertEqual(code, 0, (recorded, stderr))
        self.assertEqual(recorded['action'], 'stop_decorative_tests')
        self.assertEqual(recorded['blocker']['code'], 'decorative_tests')

        self._write_calc_test(
            '    def test_positive(self):\n        self.assertEqual(add(2, 3), 5)\n'
        )
        code, recorded, stderr = run_flow(record_argv)
        self.assertEqual(code, 0, (recorded, stderr))
        self.assertEqual(recorded['action'], 'checks_and_ready')
        self.assertEqual(recorded['regression_verification']['status'], 'verified')

    def test_verify_regression_reports_inconclusive_without_blocking(self):
        self._commit_calc_fixture()
        # Fails before and after the production fix: no proof either way.
        self._write_calc_test(
            '    def test_wrong(self):\n        self.assertEqual(add(2, 3), 6)\n'
        )
        started = self._start_with_regression()
        self.assertEqual(started['action'], 'dispatch')
        verdict = started['regression_verification']
        self.assertEqual(verdict['status'], 'inconclusive')
        self.assertTrue(all(c['exit_status'] != 0 for c in verdict['fixed_checks']))
        ingested = self._ingest_one(
            self.run_dir, None, read=['src/calc.py', 'tests/test_calc.py']
        )
        self.assertEqual(ingested['action'], 'checks_and_ready')

    @unittest.skipUnless(shutil.which('ruff'), 'ruff required for formatter test')
    def test_isolated_style_gate_formats_main_checkout_and_review_copy(self):
        self.write('pyproject.toml', '[tool.ruff]\n')
        self.write('src/fmt.py', 'x = 1\n')
        self.git('add', 'pyproject.toml', 'src/fmt.py')
        self.git('commit', '-qm', 'baseline fmt')
        self.write('src/fmt.py', 'x=2\n')

        code, started, stderr = run_flow(
            [
                'start',
                '--repo',
                str(self.repo),
                '--harness',
                'claude',
                '--run-dir',
                str(self.run_dir),
                '--isolated-worktree',
                '--no-reuse-prior-verdicts',
            ]
        )
        self.assertEqual(code, 0, (started, stderr))
        wt_path = Path(started['review_worktree']['path'])
        main_text = (self.repo / 'src' / 'fmt.py').read_text(encoding='utf-8')
        self.assertEqual(main_text, 'x = 2\n')
        self.assertEqual(
            (wt_path / 'src' / 'fmt.py').read_text(encoding='utf-8'), main_text
        )

    def test_isolated_worktree_falls_back_without_baseline_commit(self):
        import _step_common

        fresh = self.root / 'fresh'
        fresh.mkdir()
        subprocess.run(['git', '-C', str(fresh), 'init', '-q'], check=True)
        (fresh / 'a.py').write_text('A = 1\n', encoding='utf-8')
        code, started, stderr = run_flow(
            [
                'start',
                '--repo',
                str(fresh),
                '--harness',
                'claude',
                '--run-dir',
                str(self.run_dir),
                '--isolated-worktree',
                '--no-reuse-prior-verdicts',
            ]
        )
        self.assertEqual(code, 0, (started, stderr))
        self.assertEqual(started['action'], 'dispatch')
        self.assertIn('isolated_worktree_fallback', started['init'])
        self.assertNotIn('review_worktree', started)

        stream_dir = self.root / 'stream'
        self.assertNotIn(
            '--isolated-worktree',
            _step_common.streaming_review_argv(
                str(fresh), 'claude', stream_dir, 'a', ['a.py']
            ),
        )
        self.assertIn(
            '--isolated-worktree',
            _step_common.streaming_review_argv(
                str(self.repo), 'claude', stream_dir, 'b', ['README.md']
            ),
        )

    def test_corrupt_verdict_cache_is_replaced_on_clean_round(self):
        self.write('src/a.py', 'A = 2\n')
        verdicts_dir = self.root / 'verdicts'
        verdicts_dir.mkdir()
        repo_hash = hashlib.sha256(
            str(self.repo.resolve()).encode('utf-8')
        ).hexdigest()[:16]
        cache_file = verdicts_dir / f'{repo_hash}.json'
        cache_file.write_text('{corrupt', encoding='utf-8')
        with patch.dict(os.environ, {'AGENTS_PRIOR_VERDICTS_DIR': str(verdicts_dir)}):
            self._start_run(self.run_dir)
            ingested = self._ingest_one(self.run_dir, None, read=['src/a.py'])
        self.assertEqual(ingested['action'], 'checks_and_ready')
        cached = json.loads(cache_file.read_text(encoding='utf-8'))
        self.assertEqual(
            cached['verdicts']['src/a.py'],
            hashlib.sha256(b'A = 2\n').hexdigest(),
        )

    def test_dispatch_entries_name_prompt_result_path_and_retry_baseline(self):
        self.write('docs/a.md', '# A\n')
        self.git('add', 'docs/a.md')
        self.git('commit', '-qm', 'add doc')
        baseline_sha = self.git('rev-parse', 'HEAD~1').strip()
        self.write('docs/a.md', '# A\n\nchanged\n')
        # Long criteria push the original packet past the inline-pack limit.
        acceptance = [
            {
                'id': f'A{index}',
                'text': f'Criterion {index} ' + 'x' * 1200,
                'source': 'spec',
                'group': 'g1',
            }
            for index in range(25)
        ]
        code, _, stderr = self.init_run(
            extra_args=[
                '--baseline',
                baseline_sha,
                '--acceptance',
                json.dumps(acceptance),
                '--no-reuse-prior-verdicts',
            ]
        )
        self.assertEqual(code, 0, stderr)
        code, prepared, stderr = run_flow(
            ['prepare-round', '--run-dir', str(self.run_dir)]
        )
        self.assertEqual(code, 0, (prepared, stderr))
        for item in prepared['dispatches']:
            self.assertTrue(Path(item['result_path']).is_absolute())
            self.assertIn(
                item['result_path'],
                Path(item['prompt_path']).read_text(encoding='utf-8'),
            )
        self.assertGreater(
            Path(prepared['dispatches'][0]['packet_path']).stat().st_size, 24576
        )

        code, ingested, stderr = run_flow(
            [
                'ingest-round',
                '--run-dir',
                str(self.run_dir),
                '--results',
                json.dumps(
                    [
                        {
                            'group': 'g1',
                            'read': ['docs/a.md'],
                            'findings': [],
                            'acceptance': [
                                {
                                    'id': 'A0',
                                    'status': 'met, untested',
                                    'source': 'docs/a.md:1',
                                }
                            ],
                        }
                    ]
                ),
            ]
        )
        self.assertEqual(code, 0, (ingested, stderr))
        self.assertEqual(ingested['action'], 'retry_acceptance')
        self.assertTrue(ingested['retry_dispatches'])
        for item in ingested['retry_dispatches']:
            prompt_text = Path(item['prompt_path']).read_text(encoding='utf-8')
            self.assertIn(item['result_path'], prompt_text)
            retry_packet = json.loads(
                Path(item['packet_path']).read_text(encoding='utf-8')
            )
            self.assertEqual(extract_diff_baseline(retry_packet), baseline_sha)
            # Older retry packets without the copied baseline read the original.
            retry_packet.pop('diff_baseline', None)
            self.assertEqual(extract_diff_baseline(retry_packet), baseline_sha)


if __name__ == '__main__':
    unittest.main()
