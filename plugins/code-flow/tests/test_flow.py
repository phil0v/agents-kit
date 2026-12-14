from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import load_script_module

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / 'scripts'
SCRIPT = SCRIPTS_DIR / 'flow.py'
RUN_CHECK_SCRIPT = SCRIPTS_DIR / 'run-check.py'
REPOSITORY_SCRIPT = SCRIPTS_DIR / 'repository.py'
REVIEW_MANIFEST_SCRIPT = SCRIPTS_DIR / 'review-manifest.py'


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

    def test_prepare_round_manifest_path_over_twenty_four_files(self):
        for index in range(25):
            self.write(f'docs/file_{index:02d}.md', f'# Doc {index}\n')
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
        packet = json.loads(
            Path(prepared['dispatches'][0]['packet_path']).read_text(encoding='utf-8')
        )
        self.assertTrue(packet['include_style_section'])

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
                    (unborn / f'notes_{index:02d}.md').write_text(
                        f'# Notes {index}\n', encoding='utf-8'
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

    def test_manifest_acceptance_bindings_and_carried_evidence_across_rounds(self):
        for index in range(25):
            self.write(f'docs/file_{index:02d}.md', f'# Doc {index}\n')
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

    def prepare_first_round(self, paths=(), acceptance=()):
        for path in paths:
            self.write(path, f'# {path}\n')
        code, data, stderr = self.init_run(
            extra_args=['--acceptance', json.dumps(list(acceptance))]
        )
        self.assertEqual(code, 0, (data, stderr))
        return run_flow(['prepare-round', '--run-dir', str(self.run_dir)])

    def test_prepare_round_rejects_criterion_spanning_groups(self):
        for index in range(25):
            self.write(f'docs/file_{index:02d}.md', f'# Doc {index}\n')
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
        self.assertEqual(code, 2, (data, stderr))
        self.assertIn('acceptance_binding', data['error'])
        self.assertIn('A7', data['error'])
        self.assertIn("['g1', 'g2']", data['error'])
        self.assertIn('flow.py init', data['error'])

    def test_prepare_round_rejects_criterion_matching_no_group(self):
        self.write('docs/a.md', '# A\n')
        cases = {
            'paths': {'paths': ['docs/missing.md']},
            'group': {'group': 'g9'},
        }
        for name, binding in cases.items():
            with self.subTest(binding=name):
                shutil.rmtree(self.run_dir, ignore_errors=True)
                code, data, stderr = self.prepare_first_round(
                    acceptance=[
                        {'id': 'A8', 'text': 'Unmatched', 'source': 'spec', **binding}
                    ]
                )
                self.assertEqual(code, 2, (data, stderr))
                self.assertIn('acceptance_binding', data['error'])
                self.assertIn('A8', data['error'])
                self.assertIn('flow.py init', data['error'])

    def test_prepare_round_rejects_criteria_without_binding(self):
        self.write('docs/a.md', '# A\n')
        code, data, stderr = self.prepare_first_round(
            acceptance=[
                {'id': 'A1', 'text': 'Bound', 'source': 'spec', 'group': 'g1'},
                {'id': 'A2', 'text': 'Unbound', 'source': 'spec'},
                {'id': 'A3', 'text': 'Also unbound', 'source': 'spec'},
            ]
        )
        self.assertEqual(code, 2, (data, stderr))
        self.assertIn('acceptance_binding', data['error'])
        self.assertIn('A2', data['error'])
        self.assertIn('A3', data['error'])
        self.assertNotIn('A1', data['error'])
        self.assertIn('flow.py init', data['error'])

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

    def start_fix_rounds(self, paths, acceptance=()):
        code, data, stderr = self.prepare_first_round(paths, acceptance)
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

    def test_narrowed_round_rejects_criterion_spanning_its_groups(self):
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
        self.assertEqual(code, 2, (data, stderr))
        self.assertIn('acceptance_binding', data['error'])
        self.assertIn('A1', data['error'])
        self.assertIn('span', data['error'])

    def test_narrowed_round_keeps_initial_group_paths_after_full_scope_round(self):
        self.start_fix_rounds(
            ['docs/a.md', 'docs/b.md'],
            [{'id': 'A1', 'text': 'Group', 'source': 'spec', 'group': 'g1'}],
        )
        self.write('docs/a.md', ''.join(f'line {n}\n' for n in range(3100)))
        self.record_fix('--changed-files', json.dumps(['docs/a.md', 'docs/b.md']))
        code, data, stderr = self.prepare_follow_up()
        self.assertEqual(code, 2, (data, stderr))
        self.assertIn('acceptance_binding', data['error'])
        self.assertIn('criterion A1: group g1', data['error'])
        self.assertIn("['g1', 'g2']", data['error'])
        self.assertIn('--full-scope', data['error'])

        code, full_scope, stderr = self.prepare_follow_up('--full-scope')
        self.assertEqual(code, 0, (full_scope, stderr))
        self.assertEqual(
            [dispatch['group'] for dispatch in full_scope['dispatches']], ['g1', 'g2']
        )
        self.record_fix('--changed-files', json.dumps(['docs/a.md', 'docs/b.md']))
        code, data, stderr = self.prepare_follow_up()
        self.assertEqual(code, 2, (data, stderr))
        self.assertIn('criterion A1: group g1', data['error'])
        self.assertIn('--full-scope', data['error'])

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

    def test_narrowed_round_names_remedy_of_each_binding_error_kind(self):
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
        self.assertEqual(code, 2, (data, stderr))
        self.assertIn('criterion A1: group g1', data['error'])
        self.assertIn('A2', data['error'])
        self.assertIn('--full-scope', data['error'])
        self.assertIn('carry it as evidence at flow.py init', data['error'])
        self.assertEqual(data['error'].count('remedy: '), 2)

    def test_follow_up_round_narrows_state_written_before_fix_changed_files(self):
        paths = [f'docs/file_{index:02d}.md' for index in range(25)]
        self.start_fix_rounds(
            paths, [{'id': 'A1', 'text': 'Group', 'source': 'spec', 'group': 'g2'}]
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

    def test_narrowed_round_rejects_criterion_without_binding(self):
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
        self.assertEqual(code, 2, (data, stderr))
        self.assertIn('acceptance_binding', data['error'])
        self.assertIn('A1', data['error'])
        self.assertIn('flow.py init', data['error'])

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
                'findings': [{'id': '   ', 'severity': 'Minor', 'summary': 'bad'}],
                'acceptance': [],
            },
            {
                'group': 'g1',
                'read': ['docs/a.md', 'docs/b.md'],
                'findings': [{'id': None, 'severity': 'Minor', 'summary': 'bad'}],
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
            self.write(f'docs/item_{index:02d}.md', f'# Item {index}\n')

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
            self.write(f'docs/file_{index:02d}.md', f'# Doc {index}\n')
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
            self.write(path, f'# {path}\n')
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

        code, _, stderr = run_flow(['prepare-round', '--run-dir', str(self.run_dir)])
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
                    '--',
                    '<check argv>',
                ],
            },
        )

        gate_dir = self.root / 'run-gate'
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
            self.write(f'docs/f_{idx:02d}.md', f'# Doc {idx}\n')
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
            self.write(f'docs/t_{idx:02d}.md', f'# T {idx}\n')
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
            extra_args=['--scope', 'docs/t_00.md'], run_dir=clamp_dir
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
            self.write(f'docs/r_{idx:02d}.md', f'# R {idx}\n')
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

    def test_status_gate_summary_open_retry_closed_and_invalidated(self):
        for idx in range(25):
            self.write(f'docs/s_{idx:02d}.md', f'# S {idx}\n')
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


if __name__ == '__main__':
    unittest.main()
