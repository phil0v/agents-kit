import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / 'skills/code-reviewer/scripts/prepare-review.py'
)
VERIFY_SCRIPT = (
    Path(__file__).resolve().parents[1]
    / 'skills/code-reviewer/scripts/verify-findings.py'
)


class PrepareReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name) / 'repo'
        self.repo.mkdir()
        for args in (
            ('init', '-q'),
            ('config', 'user.name', 'Prep Test'),
            ('config', 'user.email', 'prep@example.test'),
        ):
            subprocess.run(['git', '-C', str(self.repo), *args], check=True)
        (self.repo / 'app.py').write_text('def ok():\n    return 1\n', encoding='utf-8')
        subprocess.run(['git', '-C', str(self.repo), 'add', 'app.py'], check=True)
        subprocess.run(
            ['git', '-C', str(self.repo), 'commit', '-qm', 'init'], check=True
        )

    def test_prepare_review_compiles_scope_route_standards_and_diff(self):
        (self.repo / 'app.py').write_text('def ok():\n    return 2\n', encoding='utf-8')
        (self.repo / 'test_app.py').write_text(
            'def test_ok():\n    assert True\n', encoding='utf-8'
        )
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), '--repo', str(self.repo), '--format', 'json'],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        packet = json.loads(proc.stdout)
        self.assertEqual(packet['route'], 'code-reviewer.md')
        self.assertIn('python.md', packet['selected_standards'])
        self.assertIn('test-quality.md', packet['selected_standards'])
        self.assertEqual(len(packet['bundles']), 1)
        self.assertEqual(packet['bundles'][0]['files'], ['app.py', 'test_app.py'])
        self.assertIn('-    return 1', packet['bundles'][0]['diff'])
        self.assertIn('+    return 2', packet['bundles'][0]['diff'])

    def test_prepare_review_detects_frontend_route_and_markdown_output(self):
        (self.repo / 'package.json').write_text(
            '{"dependencies": {"react": "^19.0.0"}}\n', encoding='utf-8'
        )
        (self.repo / 'App.tsx').write_text(
            'export function App() { return null; }\n', encoding='utf-8'
        )
        proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                '--repo',
                str(self.repo),
                '--format',
                'markdown',
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('# Compiled Review Packet (frontend.md)', proc.stdout)
        self.assertIn('App.tsx', proc.stdout)

    def test_prepare_review_extracts_diff_facts_and_residual_references(self):
        (self.repo / 'caller.py').write_text(
            'from legacy import old_helper\nvalue = old_helper()\n', encoding='utf-8'
        )
        (self.repo / 'legacy.py').write_text(
            'def old_helper():\n    return 42\n', encoding='utf-8'
        )
        subprocess.run(
            ['git', '-C', str(self.repo), 'add', 'caller.py', 'legacy.py'], check=True
        )
        subprocess.run(
            ['git', '-C', str(self.repo), 'commit', '-qm', 'add caller'], check=True
        )
        (self.repo / 'legacy.py').write_text(
            'def new_helper():\n    return 99\n', encoding='utf-8'
        )
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), '--repo', str(self.repo), '--format', 'json'],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        packet = json.loads(proc.stdout)
        facts = packet['diff_facts']
        removed_names = [item['symbol'] for item in facts['removed_symbols']]
        self.assertIn('old_helper', removed_names)
        self.assertIn('old_helper', facts['residual_references'])
        self.assertTrue(
            any(
                ref['path'] == 'caller.py'
                for ref in facts['residual_references']['old_helper']
            )
        )

    def test_verify_findings_checks_bounds_dedups_and_emits_sarif(self):
        findings = [
            {
                'id': 'F1',
                'severity': 'Minor',
                'file': 'app.py',
                'line': 1,
                'root_cause': 'missing guard',
                'summary': 'first copy',
            },
            {
                'id': 'F2',
                'severity': 'Major',
                'file': 'app.py',
                'line': 2,
                'root_cause': 'missing guard',
                'summary': 'duplicate higher severity',
            },
            {
                'id': 'F3',
                'severity': 'Minor',
                'file': 'app.py',
                'line': 999,
                'summary': 'line out of bounds',
            },
            {
                'id': 'F4',
                'severity': 'Major',
                'file': 'missing.py',
                'line': 1,
                'summary': 'missing file',
            },
        ]
        proc = subprocess.run(
            [
                sys.executable,
                str(VERIFY_SCRIPT),
                '--repo',
                str(self.repo),
                '--findings',
                json.dumps(findings),
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(
            report['stats'],
            {'total': 4, 'verified': 1, 'unverified': 2, 'deduplicated': 1},
        )
        self.assertEqual(report['verified'][0]['id'], 'F2')
        self.assertEqual([item['id'] for item in report['unverified']], ['F3', 'F4'])

        sarif_proc = subprocess.run(
            [
                sys.executable,
                str(VERIFY_SCRIPT),
                '--repo',
                str(self.repo),
                '--findings',
                json.dumps(findings),
                '--format',
                'sarif',
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )
        self.assertEqual(sarif_proc.returncode, 0, sarif_proc.stderr)
        sarif = json.loads(sarif_proc.stdout)
        self.assertEqual(sarif['version'], '2.1.0')
        self.assertEqual(len(sarif['runs'][0]['results']), 3)

    def test_prepare_review_small_diff_uses_60_file_threshold_by_default(self):
        for index in range(1, 31):
            (self.repo / f'pkg/m{index:02d}.py').parent.mkdir(
                parents=True, exist_ok=True
            )
            (self.repo / f'pkg/m{index:02d}.py').write_text('x = 1\n', encoding='utf-8')
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), '--repo', str(self.repo), '--format', 'json'],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        packet = json.loads(proc.stdout)
        pkg_bundles = [b for b in packet['bundles'] if b['files'][0].startswith('pkg/')]
        self.assertEqual(len(pkg_bundles), 1)
        self.assertEqual(pkg_bundles[0]['file_count'], 30)

        explicit_proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                '--repo',
                str(self.repo),
                '--max-files',
                '10',
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )
        self.assertEqual(explicit_proc.returncode, 0, explicit_proc.stderr)
        explicit_packet = json.loads(explicit_proc.stdout)
        explicit_pkg = [
            b for b in explicit_packet['bundles'] if b['files'][0].startswith('pkg/')
        ]
        self.assertEqual([b['file_count'] for b in explicit_pkg], [10, 10, 10])

    def test_prepare_review_deleted_file_symbols_not_attributed_to_prior_file(self):
        (self.repo / 'alpha.py').write_text(
            'def alpha_fn():\n    return 1\n', encoding='utf-8'
        )
        (self.repo / 'obsolete.py').write_text(
            'def deleted_only_symbol():\n    return 2\n', encoding='utf-8'
        )
        subprocess.run(
            ['git', '-C', str(self.repo), 'add', 'alpha.py', 'obsolete.py'],
            check=True,
        )
        subprocess.run(
            ['git', '-C', str(self.repo), 'commit', '-qm', 'add alpha and obsolete'],
            check=True,
        )
        (self.repo / 'alpha.py').write_text(
            'def alpha_fn():\n    return 10\n', encoding='utf-8'
        )
        subprocess.run(
            ['git', '-C', str(self.repo), 'rm', '-q', 'obsolete.py'], check=True
        )
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), '--repo', str(self.repo), '--format', 'json'],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        packet = json.loads(proc.stdout)
        by_sym = {
            item['symbol']: item['files']
            for item in packet['diff_facts']['removed_symbols']
        }
        self.assertEqual(by_sym.get('deleted_only_symbol'), ['obsolete.py'])

    def test_prepare_review_unborn_branch_includes_staged_and_worktree_diffs(self):
        unborn = Path(self.tmp.name) / 'unborn'
        unborn.mkdir()
        for args in (
            ('init', '-q'),
            ('config', 'user.name', 'Prep Test'),
            ('config', 'user.email', 'prep@example.test'),
        ):
            subprocess.run(['git', '-C', str(unborn), *args], check=True)
        (unborn / 'mod.py').write_text(
            'def staged_ver():\n    return 1\n', encoding='utf-8'
        )
        (unborn / 'item[1].py').write_text('x = 1\n', encoding='utf-8')
        subprocess.run(
            ['git', '-C', str(unborn), 'add', 'mod.py', 'item[1].py'], check=True
        )
        (unborn / 'mod.py').write_text(
            'def worktree_ver():\n    return 2\n', encoding='utf-8'
        )

        proc = subprocess.run(
            [sys.executable, str(SCRIPT), '--repo', str(unborn), '--format', 'json'],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        packet = json.loads(proc.stdout)
        combined = '\n'.join(b['diff'] for b in packet['bundles'])
        self.assertIn('staged_ver', combined)
        self.assertIn('worktree_ver', combined)
        self.assertIn('item[1].py', combined)

    def test_prepare_review_out_commit_range_and_invalid_max_standards_bytes(self):
        first_sha = subprocess.run(
            ['git', '-C', str(self.repo), 'rev-parse', 'HEAD'],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        (self.repo / 'app.py').write_text('def ok():\n    return 2\n', encoding='utf-8')
        subprocess.run(['git', '-C', str(self.repo), 'add', 'app.py'], check=True)
        subprocess.run(
            ['git', '-C', str(self.repo), 'commit', '-qm', 'second'], check=True
        )
        second_sha = subprocess.run(
            ['git', '-C', str(self.repo), 'rev-parse', 'HEAD'],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

        out_file = Path(self.tmp.name) / 'packet.json'
        commit_proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                '--repo',
                str(self.repo),
                '--out',
                str(out_file),
                '--commit',
                first_sha,
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )
        self.assertEqual(commit_proc.returncode, 0, commit_proc.stderr)
        self.assertEqual(commit_proc.stdout, '')
        root_packet = json.loads(out_file.read_text(encoding='utf-8'))
        self.assertEqual(root_packet['scope']['mode'], 'commit')
        self.assertIn('+def ok():', root_packet['bundles'][0]['diff'])

        range_proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                '--repo',
                str(self.repo),
                '--from',
                first_sha,
                '--to',
                second_sha,
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )
        self.assertEqual(range_proc.returncode, 0, range_proc.stderr)
        range_packet = json.loads(range_proc.stdout)
        self.assertEqual(range_packet['scope']['mode'], 'range')
        self.assertIn('+    return 2', range_packet['bundles'][0]['diff'])

        for bad_bytes in ('0', '-5'):
            with self.subTest(max_standards_bytes=bad_bytes):
                bad_proc = subprocess.run(
                    [
                        sys.executable,
                        str(SCRIPT),
                        '--repo',
                        str(self.repo),
                        '--max-standards-bytes',
                        bad_bytes,
                    ],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(bad_proc.returncode, 2)
                self.assertIn('positive', bad_proc.stderr)

    def test_verify_findings_inputs_validation_and_sarif_line_coercion(self):
        (self.repo / 'empty.py').write_text('', encoding='utf-8')
        findings = [
            {
                'id': 'F_STR_LINE',
                'severity': 'Major',
                'file': 'app.py',
                'line': '2',
                'root_cause': 'same root',
                'summary': 'numeric string line',
            },
            {
                'id': 'F_DUP_LOWER',
                'severity': 'Minor',
                'file': 'app.py',
                'line': 1,
                'root_cause': 'same root',
                'summary': 'duplicate lower severity',
            },
            {
                'id': 'F_BOOL',
                'severity': 'Minor',
                'file': 'app.py',
                'line': True,
                'summary': 'bool line',
            },
            {
                'id': 'F_NONINT',
                'severity': 'Minor',
                'file': 'app.py',
                'line': 'abc',
                'summary': 'non-int line',
            },
            {
                'id': 'F_ESCAPE',
                'severity': 'Minor',
                'file': '../outside.py',
                'line': 1,
                'summary': 'path escape',
            },
            {
                'id': 'F_EMPTY_OK',
                'severity': 'Minor',
                'file': 'empty.py',
                'line': 1,
                'summary': 'empty file line 1',
            },
            {
                'id': 'F_EMPTY_OOB',
                'severity': 'Minor',
                'file': 'empty.py',
                'line': 2,
                'summary': 'empty file line 2',
            },
            {
                'id': 'F_BLANK_WITH_LINE',
                'severity': 'Minor',
                'file': '   ',
                'line': 1,
                'summary': 'blank file with line',
            },
            {
                'id': 'F_BLANK_NO_LINE',
                'severity': 'Minor',
                'file': '   ',
                'line': None,
                'summary': 'blank file no line',
            },
            {
                'id': 'F_INT_FILE',
                'severity': 'Minor',
                'file': 123,
                'line': None,
                'summary': 'non-string int file',
            },
            {
                'id': 'F_LIST_FILE',
                'severity': 'Minor',
                'file': ['app.py'],
                'line': 1,
                'summary': 'unhashable list file',
            },
        ]
        findings_file = Path(self.tmp.name) / 'findings.json'
        findings_file.write_text(json.dumps(findings), encoding='utf-8')

        at_proc = subprocess.run(
            [
                sys.executable,
                str(VERIFY_SCRIPT),
                '--repo',
                str(self.repo),
                '--findings',
                f'@{findings_file}',
                '--no-dedup',
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )
        self.assertEqual(at_proc.returncode, 0, at_proc.stderr)
        no_dedup_report = json.loads(at_proc.stdout)
        self.assertEqual(no_dedup_report['stats']['deduplicated'], 0)
        self.assertEqual(len(no_dedup_report['findings']), 11)
        by_id = {item['id']: item for item in no_dedup_report['findings']}
        self.assertTrue(by_id['F_STR_LINE']['verified'])
        self.assertFalse(by_id['F_BOOL']['verified'])
        self.assertIn('boolean', by_id['F_BOOL']['verification_note'])
        self.assertFalse(by_id['F_NONINT']['verified'])
        self.assertIn('non-integer', by_id['F_NONINT']['verification_note'])
        self.assertFalse(by_id['F_ESCAPE']['verified'])
        self.assertIn('escapes', by_id['F_ESCAPE']['verification_note'])
        self.assertTrue(by_id['F_EMPTY_OK']['verified'])
        self.assertFalse(by_id['F_EMPTY_OOB']['verified'])
        for missing_id in (
            'F_BLANK_WITH_LINE',
            'F_BLANK_NO_LINE',
            'F_INT_FILE',
            'F_LIST_FILE',
        ):
            with self.subTest(missing_id=missing_id):
                self.assertFalse(by_id[missing_id]['verified'])
                self.assertIn(
                    'missing or blank', by_id[missing_id]['verification_note']
                )

        stdin_sarif = subprocess.run(
            [
                sys.executable,
                str(VERIFY_SCRIPT),
                '--repo',
                str(self.repo),
                '--findings',
                '-',
                '--format',
                'sarif',
            ],
            input=json.dumps(findings),
            capture_output=True,
            text=True,
        )
        self.assertEqual(stdin_sarif.returncode, 0, stdin_sarif.stderr)
        sarif = json.loads(stdin_sarif.stdout)
        results_by_msg = {
            res['message']['text']: res for res in sarif['runs'][0]['results']
        }
        self.assertEqual(
            results_by_msg['numeric string line']['locations'][0]['physicalLocation'][
                'region'
            ],
            {'startLine': 2},
        )
        self.assertNotIn(
            'region',
            results_by_msg['bool line']['locations'][0]['physicalLocation'],
        )
        self.assertNotIn(
            'region',
            results_by_msg['non-int line']['locations'][0]['physicalLocation'],
        )
        for msg in (
            'blank file with line',
            'blank file no line',
            'non-string int file',
            'unhashable list file',
        ):
            with self.subTest(sarif_msg=msg):
                self.assertNotIn('locations', results_by_msg[msg])


if __name__ == '__main__':
    unittest.main()
