import os
from pathlib import Path

from .manifest_core import load_json_arg
from .state import (
    DEFAULT_CLOSEOUT_MODE,
    _apply_added_paths,
    _closed_rounds,
    _fix_base_links_path,
    _load_dispositions,
    _next_flow,
    _next_run_check,
    _normalize_repo_path,
    _read_json,
    _record_last_action,
    _state_paths,
    _write_json,
    sha256_file,
)

VALID_CLASSIFICATIONS = frozenset({'mechanical', 'semantic'})


def _normalized_text(value):
    if not isinstance(value, str):
        return ''
    return value.strip()


def _link_finding_groups(findings):
    parent = list(range(len(findings)))

    def find(index):
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(left, right):
        left_root = find(left)
        right_root = find(right)
        if left_root != right_root:
            parent[right_root] = left_root

    by_file = {}
    by_cause = {}
    for index, finding in enumerate(findings):
        file_path = _normalized_text(finding.get('file'))
        if file_path:
            union(by_file.setdefault(file_path, index), index)
        root_cause = _normalized_text(finding.get('root_cause'))
        if root_cause:
            union(by_cause.setdefault(root_cause, index), index)
    return [find(index) for index in range(len(findings))]


def _partition_worker_batches(findings):
    if not findings:
        return []
    roots = _link_finding_groups(findings)
    grouped_findings = {}
    grouped_files = {}
    for root, finding in zip(roots, findings):
        grouped_findings.setdefault(root, []).append(finding)
        files = grouped_files.setdefault(root, set())
        file_path = _normalized_text(finding.get('file'))
        if file_path:
            files.add(file_path)

    located = []
    unlocated_findings = []
    for root, items in grouped_findings.items():
        files = sorted(grouped_files[root])
        if files:
            located.append((files, items))
        else:
            unlocated_findings.extend(items)
    located.sort(key=lambda entry: entry[0][0])

    ordered = list(located)
    if unlocated_findings:
        ordered.append(([], unlocated_findings))
    return [
        {
            'batch_id': f'b{index}',
            'files': files,
            'findings': items,
        }
        for index, (files, items) in enumerate(ordered, start=1)
    ]


def _record_round_findings(results, dispositions, round_num):
    used_ids = {finding['id'] for finding in dispositions['findings']}
    used_ids.update(
        raw_finding['id']
        for result in results
        for raw_finding in result.get('findings') or []
        if raw_finding.get('id')
    )

    next_id = len(dispositions['findings']) + 1
    round_findings = []
    for result in results:
        group_id = result['group']
        for raw_finding in result.get('findings') or []:
            finding_id = raw_finding.get('id')
            if not finding_id:
                while f'F{next_id}' in used_ids:
                    next_id += 1
                finding_id = f'F{next_id}'
                used_ids.add(finding_id)
                next_id += 1
            entry = {
                'id': finding_id,
                'group': group_id,
                'round': round_num,
                'severity': raw_finding.get('severity', 'Minor'),
                'file': raw_finding.get('file'),
                'line': raw_finding.get('line'),
                'summary': raw_finding.get('summary') or raw_finding.get('title', ''),
                'standard': raw_finding.get('standard'),
                'root_cause': raw_finding.get('root_cause'),
                'classification': raw_finding.get('classification'),
                'disposition': raw_finding.get('disposition', 'open'),
            }
            dispositions['findings'].append(entry)
            round_findings.append(entry)
    return round_findings


def _validate_disposition_updates(updates, findings):
    if not isinstance(updates, list):
        raise ValueError('--dispositions must be a JSON list')
    by_id = {f['id']: f for f in findings}
    for update in updates:
        if not isinstance(update, dict):
            raise ValueError('each disposition update must be a JSON object')
        finding_id = update.get('id')
        if not isinstance(finding_id, str) or not finding_id.strip():
            raise ValueError('each disposition update requires a non-empty string id')
        if finding_id not in by_id:
            valid = ', '.join(sorted(by_id)[:20]) or 'none'
            raise ValueError(f'unknown finding id: {finding_id}; valid ids: {valid}')
        classification = update.get('classification')
        if classification is not None and (
            not isinstance(classification, str)
            or classification not in VALID_CLASSIFICATIONS
        ):
            raise ValueError(
                f'invalid classification for {finding_id}: {classification!r}'
            )
    return updates


def _apply_disposition_updates(updates, dispositions):
    by_id = {f['id']: f for f in dispositions['findings']}
    updated_ids = set()
    for update in updates:
        target = by_id[update['id']]
        for key in ('root_cause', 'classification', 'disposition'):
            if key in update:
                target[key] = update[key]
        updated_ids.add(update['id'])
    return updated_ids


def _derive_fix_changed_files(state):
    round_num = state.get('round', 0)
    round_record = (
        state.get('rounds', {}).get(str(round_num)) if round_num > 0 else None
    )
    fix_base_dir = round_record.get('fix_base_dir') if round_record else None
    if not fix_base_dir:
        return set()
    base_dir = Path(fix_base_dir)
    if not base_dir.is_dir():
        return set()

    repo_root = Path(state['repo'])
    changed = set()
    copied_paths = set()
    for copied_file in base_dir.rglob('*'):
        if not copied_file.is_file():
            continue
        rel_path = copied_file.relative_to(base_dir).as_posix()
        copied_paths.add(rel_path)
        current = repo_root / rel_path
        if (
            not os.path.lexists(current)
            or os.path.islink(current)
            or not current.is_file()
            or current.read_bytes() != copied_file.read_bytes()
        ):
            changed.add(rel_path)

    links_path = _fix_base_links_path(base_dir)
    links = _read_json(links_path, 'fix base links') if links_path.is_file() else {}
    for rel_path, target in links.items():
        current = repo_root / rel_path
        if not os.path.islink(current) or os.readlink(current) != target:
            changed.add(rel_path)

    capture_scope_path = round_record.get('capture_scope_path')
    if capture_scope_path and Path(capture_scope_path).is_file():
        capture_scope = _read_json(capture_scope_path, 'capture scope')
        for rel_path in capture_scope:
            if rel_path in copied_paths or rel_path in links:
                continue
            if os.path.lexists(repo_root / rel_path):
                changed.add(rel_path)
    return changed


def _should_end_after_fixes(state):
    closed_rounds = _closed_rounds(state)
    if not closed_rounds:
        return False
    if closed_rounds[-1].get('action') == 'fix_terminal':
        return True
    run_mode = state.get('mode') or DEFAULT_CLOSEOUT_MODE
    return run_mode == 'fast' and not any(
        record.get('critical_count', 0) > 0 or record.get('unmet_count', 0) > 0
        for record in closed_rounds
    )


def cmd_record_fixes(args):
    run_dir, state_path, dispositions_path = _state_paths(args.run_dir)
    state = _read_json(state_path, 'flow-state.json')
    dispositions = _load_dispositions(dispositions_path)

    updates = None
    if args.dispositions is not None:
        updates = _validate_disposition_updates(
            load_json_arg(args.dispositions, '--dispositions'),
            dispositions['findings'],
        )

    added_paths = set()
    if args.added is not None:
        raw_added = load_json_arg(args.added, '--added')
        _apply_added_paths(state, raw_added)
        added_paths = {_normalize_repo_path(p) for p in raw_added}

    explicit_changed = set()
    if args.changed_files is not None:
        raw_changed = load_json_arg(args.changed_files, '--changed-files')
        if not isinstance(raw_changed, list):
            raise ValueError('--changed-files must be a JSON list')
        explicit_changed = {_normalize_repo_path(p) for p in raw_changed}

    derived_changed = _derive_fix_changed_files(state)
    changed_files = sorted(derived_changed | explicit_changed | added_paths)

    updated_ids = set()
    if updates is not None:
        updated_ids = _apply_disposition_updates(updates, dispositions)
        _write_json(dispositions_path, dispositions)

    state['last_fix_changed_files'] = changed_files
    state['fix_changed_files'] = sorted(
        set(state.get('fix_changed_files', [])) | set(changed_files)
    )

    if _should_end_after_fixes(state):
        action = 'checks_and_ready'
        next_step = _next_run_check(state['repo'], state['run_id'])
    else:
        action = 'checks_and_prepare_final'
        next_step = _next_run_check(
            state['repo'],
            state['run_id'],
            then=_next_flow('prepare-round', run_dir),
        )
    _record_last_action(state, action, next_step)
    _write_json(state_path, state)

    latest_round = state['round']
    candidates = [
        f
        for f in dispositions['findings']
        if f.get('round') == latest_round or f['id'] in updated_ids
    ]
    all_mechanical = bool(candidates) and all(
        f.get('classification') == 'mechanical' for f in candidates
    )

    return {
        'action': action,
        'changed_files': changed_files,
        'all_mechanical': all_mechanical,
        'dispositions_path': str(dispositions_path),
        'dispositions_sha256': sha256_file(dispositions_path),
        'next': next_step,
    }
