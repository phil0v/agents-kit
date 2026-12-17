#!/usr/bin/env python3
"""Offline review-quality benchmark runner and external reviewer scorer."""

from __future__ import annotations

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
CODE_FLOW_SCRIPTS = ROOT / 'plugins' / 'code-flow' / 'scripts'
CONTEXT_PACK_SCRIPT = CODE_FLOW_SCRIPTS / 'context-pack.py'
VERIFY_REGRESSION_SCRIPT = CODE_FLOW_SCRIPTS / 'verify-regression.py'
STANDARDS_DIR = ROOT / 'plugins' / 'code-flow' / 'standards'
DEFAULT_CORPUS = ROOT / 'tools' / 'eval_corpus' / 'cases.json'

if str(CODE_FLOW_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CODE_FLOW_SCRIPTS))

from _flow.ast_audit import audit_python_diff  # noqa: E402
from _flow.diff_facts import extract_diff_facts  # noqa: E402


class EvalConfigError(ValueError):
    """Raised on invalid CLI arguments, corpus structure, or results input."""


def _validate_threshold(value: float, flag: str) -> float:
    if not (0.0 <= value <= 1.0):
        raise EvalConfigError(f'{flag} must be between 0.0 and 1.0, got {value}')
    return value


def _load_json_file(path: Path, label: str) -> Any:
    if not path.is_file():
        raise EvalConfigError(f'{label} file not found: {path}')
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError) as err:
        raise EvalConfigError(f'failed to parse {label} JSON ({path}): {err}') from err


DETERMINISTIC_LIST_FIELDS = (
    'expected_ast_kinds',
    'expected_residual_symbols',
    'expected_signals',
    'expected_standards',
)


def _is_string_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _validate_expected_findings(case_id: str, expected_findings: Any) -> None:
    if not isinstance(expected_findings, list) or not all(
        isinstance(item, dict) for item in expected_findings
    ):
        raise EvalConfigError(
            f'corpus case {case_id} field expected_findings must be a list of objects'
        )
    for index, item in enumerate(expected_findings):
        if 'file' in item and not isinstance(item['file'], str):
            raise EvalConfigError(
                f'corpus case {case_id} field expected_findings[{index}].file '
                'must be a string'
            )
        if 'keywords' in item and not _is_string_list(item['keywords']):
            raise EvalConfigError(
                f'corpus case {case_id} field expected_findings[{index}].keywords '
                'must be a list of strings'
            )


def _validate_deterministic(case_id: str, det_spec: Any) -> None:
    if not isinstance(det_spec, dict):
        raise EvalConfigError(
            f'corpus case {case_id} field deterministic must be an object'
        )
    for key in DETERMINISTIC_LIST_FIELDS:
        if key in det_spec and not _is_string_list(det_spec[key]):
            raise EvalConfigError(
                f'corpus case {case_id} field deterministic.{key} '
                'must be a list of strings'
            )
    verify = det_spec.get('expected_verify_regression')
    if verify is not None and not isinstance(verify, str):
        raise EvalConfigError(
            f'corpus case {case_id} field deterministic.expected_verify_regression '
            'must be a string'
        )


def _validate_case_field_types(entry: dict[str, Any]) -> None:
    case_id = entry['id']
    if not isinstance(entry['is_defect'], bool):
        raise EvalConfigError(f'corpus case {case_id} field is_defect must be a bool')
    if not isinstance(entry['defect_type'], str):
        raise EvalConfigError(
            f'corpus case {case_id} field defect_type must be a string'
        )
    for key in ('baseline_files', 'changed_files'):
        files = entry[key]
        if not isinstance(files, dict) or not all(
            isinstance(content, str) for content in files.values()
        ):
            raise EvalConfigError(
                f'corpus case {case_id} field {key} must map paths to text'
            )
    if 'deleted_files' in entry and not _is_string_list(entry['deleted_files']):
        raise EvalConfigError(
            f'corpus case {case_id} field deleted_files must be a list of strings'
        )
    _validate_deterministic(case_id, entry['deterministic'])
    _validate_expected_findings(case_id, entry['expected_findings'])


def load_corpus(corpus_path: Path) -> list[dict[str, Any]]:
    """Load and validate the evaluation corpus cases."""
    data = _load_json_file(corpus_path, 'corpus')
    if not isinstance(data, dict) or not isinstance(data.get('cases'), list):
        raise EvalConfigError('corpus JSON must be an object with a "cases" list')
    cases: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    required_keys = {
        'id',
        'defect_type',
        'is_defect',
        'language',
        'baseline_files',
        'changed_files',
        'expected_findings',
        'deterministic',
    }
    for entry in data['cases']:
        if not isinstance(entry, dict):
            raise EvalConfigError('each corpus case must be an object')
        missing = sorted(required_keys - set(entry))
        if missing:
            raise EvalConfigError(
                f'corpus case {entry.get("id", "<unknown>")} missing keys: {missing}'
            )
        case_id = entry['id']
        if not isinstance(case_id, str) or not case_id:
            raise EvalConfigError('corpus case id must be a non-empty string')
        if case_id == '.' or '/' in case_id or '\\' in case_id or '..' in case_id:
            raise EvalConfigError(
                f'corpus case id contains invalid path characters: {case_id}'
            )
        if case_id in seen_ids:
            raise EvalConfigError(f'duplicate corpus case id: {case_id}')
        _validate_case_field_types(entry)
        seen_ids.add(case_id)
        cases.append(entry)
    return cases


def _git(repo_dir: Path, *args: str) -> str:
    proc = subprocess.run(
        ['git', '-C', str(repo_dir), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return proc.stdout


def _resolve_case_path(base_dir: Path, rel_path: str) -> Path:
    if not isinstance(rel_path, str) or not rel_path or rel_path == '.':
        raise EvalConfigError(
            f'case path must be a non-empty relative path: {rel_path!r}'
        )
    base_real = base_dir.resolve()
    target = (base_real / rel_path).resolve()
    if target == base_real or os.path.commonpath([str(target), str(base_real)]) != str(
        base_real
    ):
        raise EvalConfigError(f'case path escapes base directory: {rel_path}')
    return target


def _write_case_files(repo_dir: Path, files: dict[str, str]) -> None:
    for rel_path, content in files.items():
        target = _resolve_case_path(repo_dir, rel_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding='utf-8')


def _prepare_case_repo(repo_dir: Path, case: dict[str, Any]) -> list[str]:
    repo_dir.mkdir(parents=True, exist_ok=True)
    for git_args in (
        ('init', '-q', '-b', 'main'),
        ('config', 'user.name', 'Eval Review Runner'),
        ('config', 'user.email', 'eval-review@example.test'),
    ):
        _git(repo_dir, *git_args)

    baseline_files = case['baseline_files']
    _write_case_files(repo_dir, baseline_files)
    _git(repo_dir, 'add', '.')
    _git(repo_dir, 'commit', '-qm', 'baseline')

    changed_files = case['changed_files']
    _write_case_files(repo_dir, changed_files)
    for rel_path in changed_files:
        if rel_path not in baseline_files:
            _git(repo_dir, 'add', '-N', rel_path)
    for rel_path in case.get('deleted_files') or ():
        target = _resolve_case_path(repo_dir, rel_path)
        if target.exists():
            target.unlink()

    return sorted(changed_files)


def _run_context_pack(
    repo_dir: Path, changed_paths: list[str]
) -> tuple[list[str], list[str], bool]:
    if not changed_paths:
        return [], [], True
    env = os.environ.copy()
    env['AGENTS_METRICS'] = 'off'
    proc = subprocess.run(
        [
            sys.executable,
            str(CONTEXT_PACK_SCRIPT),
            '--repo',
            str(repo_dir),
            '--format',
            'json',
            '--include-standards',
            '--slice-standards',
            '--standards-dir',
            str(STANDARDS_DIR),
            '--no-cache',
            *changed_paths,
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f'context-pack.py failed ({proc.returncode}): {proc.stderr or proc.stdout}'
        )
    payload = json.loads(proc.stdout)
    sliced = payload.get('sliced_standards') or {}
    signals = sorted(sliced.get('signals') or [])
    standards = sorted(
        item['standard'] for item in (payload.get('recommended_standards') or [])
    )
    sections = sliced.get('sections') or []
    has_sections = bool(sections) if standards else True
    return signals, standards, has_sections


def _run_verify_regression(repo_dir: Path, facts_dir: Path) -> str:
    env = os.environ.copy()
    env['AGENTS_METRICS'] = 'off'
    env['AGENTS_REPO_FACTS_DIR'] = str(facts_dir)
    proc = subprocess.run(
        [
            sys.executable,
            str(VERIFY_REGRESSION_SCRIPT),
            '--repo',
            str(repo_dir),
            '--baseline',
            'HEAD',
            '--no-cache',
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    if proc.returncode not in (0, 1):
        raise RuntimeError(
            f'verify-regression.py failed ({proc.returncode}): {proc.stderr or proc.stdout}'
        )
    payload = json.loads(proc.stdout)
    return str(payload.get('status', 'unknown'))


def _evaluate_deterministic_case(
    tmp_root: Path, case: dict[str, Any]
) -> dict[str, Any]:
    case_id = case['id']
    case_root = _resolve_case_path(tmp_root, case_id)
    repo_dir = case_root / 'repo'
    facts_dir = case_root / 'facts-cache'
    facts_dir.mkdir(parents=True, exist_ok=True)

    changed_paths = _prepare_case_repo(repo_dir, case)
    diff_text = _git(repo_dir, 'diff', 'HEAD', '--')

    facts = extract_diff_facts(diff_text, repo_root=repo_dir, baseline='HEAD')
    direct_ast = audit_python_diff(diff_text, repo_root=repo_dir, baseline='HEAD')
    fact_ast = facts.get('ast_findings') or []
    ast_consistent = direct_ast == fact_ast

    signals, standards, has_sections = _run_context_pack(repo_dir, changed_paths)
    verify_status = _run_verify_regression(repo_dir, facts_dir)

    det_spec = case['deterministic']
    expected_detections: list[str] = []
    for kind in det_spec.get('expected_ast_kinds') or ():
        expected_detections.append(f'ast_audit:{kind}')
    for sym in det_spec.get('expected_residual_symbols') or ():
        expected_detections.append(f'residual_ref:{sym}')
    if det_spec.get('expected_verify_regression') == 'decorative_tests':
        expected_detections.append('verify_regression:decorative_tests')

    actual_detections: list[str] = []
    for finding in fact_ast:
        actual_detections.append(f'ast_audit:{finding["kind"]}')
    for sym in sorted(facts.get('residual_references') or {}):
        actual_detections.append(f'residual_ref:{sym}')
    if verify_status == 'decorative_tests':
        actual_detections.append('verify_regression:decorative_tests')

    exp_counts = Counter(expected_detections)
    act_counts = Counter(actual_detections)
    tp = sum((exp_counts & act_counts).values())
    fn = sum((exp_counts - act_counts).values())
    fp = sum((act_counts - exp_counts).values())

    expected_signals = sorted(det_spec.get('expected_signals') or ())
    expected_standards = sorted(det_spec.get('expected_standards') or ())
    routing_ok = (
        signals == expected_signals and standards == expected_standards and has_sections
    )
    verify_ok = verify_status == det_spec.get('expected_verify_regression')
    passed = fn == 0 and fp == 0 and routing_ok and verify_ok and ast_consistent

    return {
        'id': case_id,
        'defect_type': case['defect_type'],
        'is_defect': bool(case['is_defect']),
        'passed': passed,
        'tp': tp,
        'fp': fp,
        'fn': fn,
        'expected_detections': expected_detections,
        'actual_detections': actual_detections,
        'routing_ok': routing_ok,
        'expected_signals': expected_signals,
        'actual_signals': signals,
        'expected_standards': expected_standards,
        'actual_standards': standards,
        'verify_ok': verify_ok,
        'expected_verify_regression': det_spec.get('expected_verify_regression'),
        'actual_verify_regression': verify_status,
        'ast_consistent': ast_consistent,
    }


def run_deterministic_eval(
    corpus_path: Path,
    min_recall: float = 1.0,
    min_precision: float = 1.0,
    min_routing_accuracy: float = 1.0,
) -> dict[str, Any]:
    """Run deterministic offline tools over the benchmark corpus and compute metrics."""
    _validate_threshold(min_recall, '--min-recall')
    _validate_threshold(min_precision, '--min-precision')
    _validate_threshold(min_routing_accuracy, '--min-routing-accuracy')

    started = time.monotonic()
    cases = load_corpus(corpus_path)
    case_results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix='eval-review-quality-') as tmp_dir:
        tmp_root = Path(tmp_dir).resolve()
        for case in cases:
            case_results.append(_evaluate_deterministic_case(tmp_root, case))

    total_tp = sum(item['tp'] for item in case_results)
    total_fp = sum(item['fp'] for item in case_results)
    total_fn = sum(item['fn'] for item in case_results)
    recall = total_tp / (total_tp + total_fn) if (total_tp + total_fn) else 1.0
    precision = total_tp / (total_tp + total_fp) if (total_tp + total_fp) else 1.0
    routing_passed = sum(1 for item in case_results if item['routing_ok'])
    routing_accuracy = routing_passed / len(case_results) if case_results else 1.0
    verify_passed = sum(1 for item in case_results if item['verify_ok'])
    verify_accuracy = verify_passed / len(case_results) if case_results else 1.0
    defect_cases = sum(1 for item in case_results if item['is_defect'])
    clean_cases = len(case_results) - defect_cases

    passed = (
        recall >= min_recall
        and precision >= min_precision
        and routing_accuracy >= min_routing_accuracy
        and verify_accuracy == 1.0
        and all(item['ast_consistent'] for item in case_results)
    )
    return {
        'mode': 'deterministic',
        'passed': passed,
        'total_cases': len(case_results),
        'defect_cases': defect_cases,
        'clean_cases': clean_cases,
        'deterministic_detectable_cases': total_tp + total_fn,
        'tp': total_tp,
        'fp': total_fp,
        'fn': total_fn,
        'recall': round(recall, 4),
        'precision': round(precision, 4),
        'routing_accuracy': round(routing_accuracy, 4),
        'verify_regression_accuracy': round(verify_accuracy, 4),
        'min_recall': min_recall,
        'min_precision': min_precision,
        'min_routing_accuracy': min_routing_accuracy,
        'seconds': round(time.monotonic() - started, 3),
        'cases': case_results,
    }


def _extract_findings_list(entry: Any, case_id: str) -> list[dict[str, Any]]:
    if isinstance(entry, list):
        findings = entry
    elif isinstance(entry, dict):
        findings = entry.get('findings', [])
    else:
        raise EvalConfigError(
            f'invalid result entry for {case_id}: expected dict or list'
        )
    if not isinstance(findings, list):
        raise EvalConfigError(f'findings for {case_id} must be a list')
    for item in findings:
        if not isinstance(item, dict):
            raise EvalConfigError(f'each finding for {case_id} must be a JSON object')
    return findings


def _normalize_results_payload(raw_data: Any) -> dict[str, list[dict[str, Any]]]:
    by_case: dict[str, list[dict[str, Any]]] = {}
    if isinstance(raw_data, list):
        entries = raw_data
    elif isinstance(raw_data, dict):
        if isinstance(raw_data.get('results'), list):
            entries = raw_data['results']
        else:
            mapping = (
                raw_data.get('cases')
                if isinstance(raw_data.get('cases'), dict)
                else raw_data
            )
            if not isinstance(mapping, dict):
                raise EvalConfigError('results JSON mapping must be an object')
            for case_id, entry in mapping.items():
                by_case[str(case_id)] = _extract_findings_list(entry, str(case_id))
            return by_case
    else:
        raise EvalConfigError('results JSON must be an object or list')

    for item in entries:
        if not isinstance(item, dict):
            raise EvalConfigError('each entry in results list must be an object')
        case_id = item.get('id') or item.get('case_id')
        if not isinstance(case_id, str) or not case_id:
            raise EvalConfigError(
                'each result list item must include non-empty "id" or "case_id"'
            )
        if case_id in by_case:
            raise EvalConfigError(f'duplicate result case id: {case_id}')
        by_case[case_id] = _extract_findings_list(item, case_id)
    return by_case


def _normalize_rel_path(value: Any) -> str:
    if not isinstance(value, str):
        return ''
    cleaned = value.strip().replace('\\', '/')
    while cleaned.startswith('./'):
        cleaned = cleaned[2:]
    return cleaned


def _finding_text(finding: dict[str, Any]) -> str:
    parts = [
        str(finding.get(field, ''))
        for field in (
            'summary',
            'description',
            'message',
            'issue',
            'title',
            'rule',
            'defect_type',
            'category',
        )
        if finding.get(field) is not None
    ]
    return ' '.join(parts).lower()


def _finding_matches(
    expected: dict[str, Any], reported: dict[str, Any], defect_type: str
) -> bool:
    exp_file = _normalize_rel_path(expected.get('file'))
    rep_file = _normalize_rel_path(reported.get('file'))
    if exp_file:
        if not rep_file:
            return False
        if rep_file != exp_file and not rep_file.endswith(f'/{exp_file}'):
            return False

    if reported.get('defect_type') == defect_type:
        return True
    haystack = _finding_text(reported)
    keywords = [str(kw).lower() for kw in (expected.get('keywords') or ())]
    return any(kw in haystack for kw in keywords)


def score_external_results(
    corpus_path: Path,
    results_path: Path,
    min_recall: float = 1.0,
    min_precision: float = 1.0,
) -> dict[str, Any]:
    """Score external reviewer JSON findings against expected corpus findings."""
    _validate_threshold(min_recall, '--min-recall')
    _validate_threshold(min_precision, '--min-precision')

    cases = load_corpus(corpus_path)
    raw_results = _load_json_file(results_path, 'results')
    reported_by_case = _normalize_results_payload(raw_results)

    corpus_ids = {case['id'] for case in cases}
    unknown_ids = sorted(set(reported_by_case) - corpus_ids)
    if unknown_ids:
        raise EvalConfigError(f'results contain unknown corpus case ids: {unknown_ids}')

    total_tp = total_fp = total_fn = clean_tn = clean_fp_cases = 0
    case_scores: list[dict[str, Any]] = []

    for case in cases:
        case_id = case['id']
        expected_list = case['expected_findings']
        reported_list = reported_by_case.get(case_id, [])

        if not case['is_defect']:
            fp = len(reported_list)
            total_fp += fp
            if fp == 0:
                clean_tn += 1
            else:
                clean_fp_cases += 1
            case_scores.append(
                {
                    'id': case_id,
                    'is_defect': False,
                    'tp': 0,
                    'fp': fp,
                    'fn': 0,
                    'reported_count': len(reported_list),
                }
            )
            continue

        matched_reported_indices: set[int] = set()
        tp = 0
        for expected in expected_list:
            for idx, reported in enumerate(reported_list):
                if idx in matched_reported_indices:
                    continue
                if _finding_matches(expected, reported, case['defect_type']):
                    matched_reported_indices.add(idx)
                    tp += 1
                    break

        fn = len(expected_list) - tp
        fp = len(reported_list) - tp
        total_tp += tp
        total_fn += fn
        total_fp += fp
        case_scores.append(
            {
                'id': case_id,
                'is_defect': True,
                'tp': tp,
                'fp': fp,
                'fn': fn,
                'reported_count': len(reported_list),
            }
        )

    recall = total_tp / (total_tp + total_fn) if (total_tp + total_fn) else 1.0
    precision = total_tp / (total_tp + total_fp) if (total_tp + total_fp) else 1.0
    passed = recall >= min_recall and precision >= min_precision

    return {
        'mode': 'score-results',
        'passed': passed,
        'total_cases': len(cases),
        'tp': total_tp,
        'fp': total_fp,
        'fn': total_fn,
        'clean_true_negatives': clean_tn,
        'clean_false_positive_cases': clean_fp_cases,
        'recall': round(recall, 4),
        'precision': round(precision, 4),
        'min_recall': min_recall,
        'min_precision': min_precision,
        'cases': case_scores,
    }


def _render_human_report(summary: dict[str, Any]) -> None:
    mode = summary['mode']
    if mode == 'deterministic':
        print(
            'review-quality deterministic: '
            f"{summary['total_cases']} cases ({summary['defect_cases']} defects, {summary['clean_cases']} clean) | "
            f"recall={summary['recall']:.2f} precision={summary['precision']:.2f} "
            f"routing_accuracy={summary['routing_accuracy']:.2f} "
            f"verify_regression={summary['verify_regression_accuracy']:.2f} "
            f"({summary['seconds']:.2f}s)"
        )
        for item in summary['cases']:
            mark = 'PASS' if item['passed'] else 'FAIL'
            print(
                f"  [{mark}] {item['id']} "
                f"(detect={item['actual_detections']}, signals={item['actual_signals']}, "
                f"verify={item['actual_verify_regression']})"
            )
        return

    print(
        'review-quality score-results: '
        f"{summary['total_cases']} cases | "
        f"recall={summary['recall']:.2f} (min {summary['min_recall']:.2f}) "
        f"precision={summary['precision']:.2f} (min {summary['min_precision']:.2f}) "
        f"[tp={summary['tp']} fp={summary['fp']} fn={summary['fn']}]"
    )
    for item in summary['cases']:
        mark = 'PASS' if item['fn'] == 0 and item['fp'] == 0 else 'MISS'
        print(
            f"  [{mark}] {item['id']} (tp={item['tp']} fp={item['fp']} fn={item['fn']})"
        )


def build_parser() -> argparse.ArgumentParser:
    """Build CLI argument parser for eval-review-quality."""
    parser = argparse.ArgumentParser(
        description='Evaluate deterministic review checks and external reviewer outputs.'
    )
    parser.add_argument(
        '--mode',
        choices=('deterministic', 'score-results'),
        default='deterministic',
        help='evaluation mode',
    )
    parser.add_argument(
        '--corpus',
        type=Path,
        default=DEFAULT_CORPUS,
        help='path to benchmark corpus JSON',
    )
    parser.add_argument(
        '--results',
        type=Path,
        help='path to external reviewer findings JSON (required for --mode score-results)',
    )
    parser.add_argument(
        '--min-recall',
        type=float,
        default=1.0,
        help='minimum required recall threshold in [0.0, 1.0]',
    )
    parser.add_argument(
        '--min-precision',
        type=float,
        default=1.0,
        help='minimum required precision threshold in [0.0, 1.0]',
    )
    parser.add_argument(
        '--min-routing-accuracy',
        type=float,
        default=1.0,
        help='minimum required context-pack signal-routing accuracy in [0.0, 1.0]',
    )
    parser.add_argument('--json', action='store_true', help='emit JSON report')
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    """CLI entrypoint."""
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
        if args.mode == 'score-results':
            if args.results is None:
                raise EvalConfigError('--results is required when --mode score-results')
            summary = score_external_results(
                corpus_path=args.corpus,
                results_path=args.results,
                min_recall=args.min_recall,
                min_precision=args.min_precision,
            )
        else:
            summary = run_deterministic_eval(
                corpus_path=args.corpus,
                min_recall=args.min_recall,
                min_precision=args.min_precision,
                min_routing_accuracy=args.min_routing_accuracy,
            )
    except EvalConfigError as err:
        print(f'error: {err}', file=sys.stderr)
        return 2
    except (
        RuntimeError,
        subprocess.SubprocessError,
        json.JSONDecodeError,
        OSError,
    ) as err:
        print(f'error: evaluation tool run failed: {err}', file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(summary, ensure_ascii=True, indent=2, sort_keys=True))
    else:
        _render_human_report(summary)
    return 0 if summary['passed'] else 1


if __name__ == '__main__':
    sys.exit(main())
