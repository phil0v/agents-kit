import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'tools' / 'eval-review-quality.py'
CORPUS = ROOT / 'tools' / 'eval_corpus' / 'cases.json'

EXPECTED_DEFECT_TYPES = frozenset(
    {
        'signature_arity_mismatch',
        'swallowed_exception',
        'unclosed_file_handle',
        'subprocess_shell_injection',
        'sql_string_interpolation',
        'path_traversal',
        'toctou_race_pattern',
        'ignored_return_error',
        'off_by_one_boundary',
        'missing_authorization_check',
        'decorative_passing_test',
        'stale_removed_symbol_ref',
    }
)


def _load_eval_module():
    spec = importlib.util.spec_from_file_location('eval_review_quality', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _build_perfect_results(cases):
    payload = {}
    for case in cases:
        if not case['is_defect']:
            payload[case['id']] = {'findings': []}
            continue
        findings = []
        for expected in case['expected_findings']:
            findings.append(
                {
                    'file': expected['file'],
                    'category': expected.get('category', 'correctness'),
                    'severity': expected.get('severity', 'major'),
                    'summary': f"Detected {expected['keywords'][0]} issue",
                }
            )
        payload[case['id']] = {'findings': findings}
    return payload


def _run_cli(*args):
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )
    return proc.returncode, proc.stdout, proc.stderr


def _make_corpus_case(
    case_id='sample_case',
    baseline_files=None,
    changed_files=None,
    deleted_files=None,
):
    case = {
        'id': case_id,
        'defect_type': 'clean',
        'is_defect': False,
        'language': 'python',
        'baseline_files': (
            baseline_files if baseline_files is not None else {'app.py': 'x = 1\n'}
        ),
        'changed_files': changed_files if changed_files is not None else {},
        'expected_findings': [],
        'deterministic': {
            'expected_ast_kinds': [],
            'expected_residual_symbols': [],
            'expected_signals': [],
            'expected_standards': [],
            'expected_verify_regression': 'ok',
        },
    }
    if deleted_files is not None:
        case['deleted_files'] = deleted_files
    return case


class EvalReviewQualityTests(unittest.TestCase):
    def test_corpus_covers_twelve_defect_types_and_four_clean_controls(self):
        module = _load_eval_module()
        cases = module.load_corpus(CORPUS)

        defects = [case for case in cases if case['is_defect']]
        controls = [case for case in cases if not case['is_defect']]

        self.assertEqual(len(cases), 16)
        self.assertEqual(len(defects), 12)
        self.assertEqual(len(controls), 4)
        self.assertEqual(
            {case['defect_type'] for case in defects}, EXPECTED_DEFECT_TYPES
        )
        for case in defects:
            with self.subTest(defect=case['id']):
                self.assertTrue(case['expected_findings'])
                for expected in case['expected_findings']:
                    self.assertTrue(expected['file'])
                    self.assertTrue(expected['keywords'])
        for case in controls:
            with self.subTest(control=case['id']):
                self.assertEqual(case['expected_findings'], [])

    def test_deterministic_mode_meets_thresholds_across_corpus(self):
        code, stdout, stderr = _run_cli('--mode', 'deterministic', '--json')

        self.assertEqual(code, 0, stderr)
        report = json.loads(stdout)
        self.assertTrue(report['passed'])
        self.assertEqual(report['total_cases'], 16)
        self.assertEqual(report['recall'], 1.0)
        self.assertEqual(report['precision'], 1.0)
        self.assertEqual(report['routing_accuracy'], 1.0)
        self.assertEqual(report['verify_regression_accuracy'], 1.0)

    def test_score_results_thresholds_on_synthetic_reviewer_payloads(self):
        module = _load_eval_module()
        cases = module.load_corpus(CORPUS)
        perfect_map = _build_perfect_results(cases)
        defect_ids = [case['id'] for case in cases if case['is_defect']]
        control_ids = [case['id'] for case in cases if not case['is_defect']]

        partial_pass_map = {
            k: {'findings': list(v['findings'])} for k, v in perfect_map.items()
        }
        for missed_id in defect_ids[:2]:
            partial_pass_map[missed_id] = {'findings': []}

        low_recall_map = {case['id']: {'findings': []} for case in cases}
        for hit_id in defect_ids[:2]:
            low_recall_map[hit_id] = perfect_map[hit_id]

        noisy_precision_map = {
            k: {'findings': list(v['findings'])} for k, v in perfect_map.items()
        }
        for clean_id in control_ids:
            noisy_precision_map[clean_id] = {
                'findings': [{'file': 'src/fake.py', 'summary': 'Spurious warning'}]
            }

        list_payload = {
            'results': [
                {'id': case_id, 'findings': entry['findings']}
                for case_id, entry in perfect_map.items()
            ]
        }

        scenarios = (
            ('perfect_map', {'cases': perfect_map}, '1.0', '1.0', 0, 1.0, 1.0, 0),
            (
                'passing_threshold',
                {'cases': partial_pass_map},
                '0.8',
                '1.0',
                0,
                round(10 / 12, 4),
                1.0,
                0,
            ),
            (
                'failing_recall',
                {'cases': low_recall_map},
                '0.8',
                '0.8',
                1,
                round(2 / 12, 4),
                1.0,
                0,
            ),
            (
                'failing_precision',
                {'cases': noisy_precision_map},
                '1.0',
                '0.9',
                1,
                1.0,
                0.75,
                4,
            ),
            ('list_results_shape', list_payload, '1.0', '1.0', 0, 1.0, 1.0, 0),
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_root = Path(tmp_dir)
            for (
                name,
                payload,
                min_rec,
                min_prec,
                exp_code,
                exp_rec,
                exp_prec,
                exp_clean_fp,
            ) in scenarios:
                with self.subTest(scenario=name):
                    results_path = tmp_root / f'{name}.json'
                    results_path.write_text(json.dumps(payload), encoding='utf-8')

                    code, stdout, stderr = _run_cli(
                        '--mode',
                        'score-results',
                        '--results',
                        str(results_path),
                        '--min-recall',
                        min_rec,
                        '--min-precision',
                        min_prec,
                        '--json',
                    )

                    self.assertEqual(code, exp_code, (stdout, stderr))
                    report = json.loads(stdout)
                    self.assertEqual(report['passed'], exp_code == 0)
                    self.assertEqual(report['recall'], exp_rec)
                    self.assertEqual(report['precision'], exp_prec)
                    self.assertEqual(report['clean_false_positive_cases'], exp_clean_fp)

    def test_score_results_rejects_invalid_inputs_with_exit_two(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_root = Path(tmp_dir)
            unknown_path = tmp_root / 'unknown.json'
            unknown_path.write_text(
                json.dumps({'cases': {'nonexistent_case': {'findings': []}}}),
                encoding='utf-8',
            )
            valid_path = tmp_root / 'empty.json'
            valid_path.write_text(json.dumps({'cases': {}}), encoding='utf-8')

            invalid_cases = (
                ('missing_results_flag', ('--mode', 'score-results')),
                (
                    'missing_results_file',
                    (
                        '--mode',
                        'score-results',
                        '--results',
                        str(tmp_root / 'absent.json'),
                    ),
                ),
                (
                    'unknown_case_id',
                    ('--mode', 'score-results', '--results', str(unknown_path)),
                ),
                (
                    'invalid_threshold',
                    (
                        '--mode',
                        'score-results',
                        '--results',
                        str(valid_path),
                        '--min-recall',
                        '1.5',
                    ),
                ),
            )
            for name, cli_args in invalid_cases:
                with self.subTest(case=name):
                    code, _, stderr = _run_cli(*cli_args)
                    self.assertEqual(code, 2, stderr)

    def test_load_corpus_rejects_path_traversal_in_case_id(self):
        module = _load_eval_module()
        bad_ids = ('../escape', 'sub/case', 'sub\\case', 'case..name', '.')
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_root = Path(tmp_dir)
            for idx, bad_id in enumerate(bad_ids):
                with self.subTest(case_id=bad_id):
                    corpus_path = tmp_root / f'corpus_{idx}.json'
                    corpus_path.write_text(
                        json.dumps({'cases': [_make_corpus_case(case_id=bad_id)]}),
                        encoding='utf-8',
                    )
                    with self.assertRaises(module.EvalConfigError):
                        module.load_corpus(corpus_path)

    def test_run_deterministic_eval_rejects_unsafe_case_paths(self):
        module = _load_eval_module()
        unsafe_cases = (
            ('deleted_parent_escape', {'deleted_files': ['../outside.txt']}),
            ('deleted_dot', {'deleted_files': ['.']}),
            ('deleted_empty', {'deleted_files': ['']}),
            ('changed_empty', {'changed_files': {'': 'x = 1\n'}}),
            ('changed_dot', {'changed_files': {'.': 'x = 1\n'}}),
            (
                'baseline_parent_escape',
                {'baseline_files': {'../outside.py': 'x = 1\n'}},
            ),
        )
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_root = Path(tmp_dir)
            for name, overrides in unsafe_cases:
                with self.subTest(case=name):
                    corpus_path = tmp_root / f'{name}.json'
                    corpus_path.write_text(
                        json.dumps({'cases': [_make_corpus_case(**overrides)]}),
                        encoding='utf-8',
                    )
                    with self.assertRaises(module.EvalConfigError):
                        module.run_deterministic_eval(corpus_path)

    def test_malformed_corpus_field_types_exit_two(self):
        malformed_cases = (
            ('changed_files_list', {'changed_files': ['app.py']}),
            ('baseline_files_list', {'baseline_files': ['app.py']}),
            ('baseline_content_not_text', {'baseline_files': {'app.py': 1}}),
            ('deleted_files_string', {'deleted_files': 'legacy'}),
            ('deleted_files_object', {'deleted_files': {'app.py': True}}),
            ('deterministic_list', {'deterministic': []}),
            ('expected_findings_strings', {'expected_findings': ['app.py']}),
            ('expected_findings_string', {'expected_findings': 'app.py'}),
            ('expected_findings_object', {'expected_findings': {'file': 'app.py'}}),
            ('expected_findings_null', {'expected_findings': None}),
            (
                'expected_keywords_string',
                {'expected_findings': [{'file': 'app.py', 'keywords': 'off-by-one'}]},
            ),
            (
                'expected_keywords_int',
                {'expected_findings': [{'file': 'app.py', 'keywords': 5}]},
            ),
            (
                'expected_file_int',
                {'expected_findings': [{'file': 5, 'keywords': ['boundary']}]},
            ),
            ('is_defect_string', {'is_defect': 'false'}),
            ('defect_type_int', {'defect_type': 5}),
            ('deleted_files_int_item', {'deleted_files': [5]}),
            (
                'deterministic_signals_string',
                {
                    'deterministic': {
                        **_make_corpus_case()['deterministic'],
                        'expected_signals': 'python',
                    }
                },
            ),
            (
                'deterministic_verify_int',
                {
                    'deterministic': {
                        **_make_corpus_case()['deterministic'],
                        'expected_verify_regression': 0,
                    }
                },
            ),
        )
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_root = Path(tmp_dir)
            results_path = tmp_root / 'results.json'
            results_path.write_text(
                json.dumps(
                    {
                        'cases': {
                            'sample_case': {
                                'findings': [{'file': 'app.py', 'summary': 'bug'}]
                            }
                        }
                    }
                ),
                encoding='utf-8',
            )
            for name, overrides in malformed_cases:
                case = _make_corpus_case()
                case.update(overrides)
                if 'expected_findings' in overrides:
                    case.update(defect_type='off_by_one_boundary', is_defect=True)
                corpus_path = tmp_root / f'{name}.json'
                corpus_path.write_text(json.dumps({'cases': [case]}), encoding='utf-8')
                for mode_args in (
                    ('--mode', 'deterministic'),
                    ('--mode', 'score-results', '--results', str(results_path)),
                ):
                    with self.subTest(case=name, mode=mode_args[1]):
                        code, _, stderr = _run_cli(
                            *mode_args, '--corpus', str(corpus_path)
                        )

                        self.assertEqual(code, 2, stderr)
                        self.assertTrue(stderr.startswith('error:'), stderr)

    def test_helper_tool_failures_exit_two_without_traceback(self):
        module = _load_eval_module()
        failing_tools = (
            (
                'context_pack_nonzero_exit',
                'CONTEXT_PACK_SCRIPT',
                'import sys\nsys.exit(3)\n',
                {},
            ),
            (
                'context_pack_invalid_json',
                'CONTEXT_PACK_SCRIPT',
                'print("not json")\n',
                {},
            ),
            (
                'verify_regression_error_exit',
                'VERIFY_REGRESSION_SCRIPT',
                'import sys\nsys.exit(2)\n',
                {},
            ),
            ('git_commit_fails', None, '', {'baseline_files': {}}),
            (
                'changed_path_collides_with_baseline_file',
                None,
                '',
                {
                    'baseline_files': {'pkg': 'x = 1\n'},
                    'changed_files': {'pkg/a.py': 'x = 2\n'},
                },
            ),
        )
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_root = Path(tmp_dir)
            for name, script_attr, stub_source, overrides in failing_tools:
                with self.subTest(tool=name):
                    case = _make_corpus_case(changed_files={'app.py': 'x = 2\n'})
                    case.update(overrides)
                    corpus_path = tmp_root / f'{name}.json'
                    corpus_path.write_text(
                        json.dumps({'cases': [case]}), encoding='utf-8'
                    )
                    patches = contextlib.ExitStack()
                    if script_attr is not None:
                        stub_path = tmp_root / f'{name}_stub.py'
                        stub_path.write_text(stub_source, encoding='utf-8')
                        patches.enter_context(
                            mock.patch.object(module, script_attr, stub_path)
                        )
                    stderr = io.StringIO()

                    with patches, contextlib.redirect_stderr(stderr):
                        code = module.main(['--corpus', str(corpus_path)])

                    self.assertEqual(code, 2, stderr.getvalue())
                    self.assertTrue(
                        stderr.getvalue().startswith('error:'), stderr.getvalue()
                    )

    def test_score_results_rejects_duplicate_result_case_ids_with_exit_two(self):
        module = _load_eval_module()
        case_id = module.load_corpus(CORPUS)[0]['id']
        duplicate_payloads = (
            (
                'wrapped_results_list',
                {
                    'results': [
                        {'id': case_id, 'findings': []},
                        {
                            'id': case_id,
                            'findings': [{'file': 'app.py', 'summary': 'dup'}],
                        },
                    ]
                },
            ),
            (
                'top_level_results_list',
                [
                    {'case_id': case_id, 'findings': []},
                    {'case_id': case_id, 'findings': []},
                ],
            ),
        )
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_root = Path(tmp_dir)
            for name, payload in duplicate_payloads:
                with self.subTest(shape=name):
                    results_path = tmp_root / f'{name}.json'
                    results_path.write_text(json.dumps(payload), encoding='utf-8')
                    code, _, stderr = _run_cli(
                        '--mode',
                        'score-results',
                        '--results',
                        str(results_path),
                    )
                    self.assertEqual(code, 2, stderr)
                    self.assertIn('duplicate result case id', stderr)


if __name__ == '__main__':
    unittest.main()
