from functools import lru_cache
from pathlib import Path
import json
import re
import shlex

try:
    import tomllib  # novermin
except ModuleNotFoundError:
    import _tomli as tomllib

from .diff_facts import extract_diff_facts, render_diff_facts_markdown

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
CLOSEOUT_REFERENCE = PACKAGE_ROOT / 'references' / 'closeout.md'
ACCEPTANCE_TABLE_SECTION = '## Inspection groups and gates'
ACCEPTANCE_TABLE_HEADER = '| status |'
INLINE_DIFF_MAX_LINES = 600
INLINE_PACK_MAX_BYTES = 24576
DISPOSITIONS_MAX_ITEMS = 25
DEFAULT_RETRY_BUDGET = 20
DEFAULT_ROUND_BUDGET = 60
MAX_DIFF_FACTS_BYTES = 262144
MIN_FENCE_LENGTH = 3
BACKTICK_RUN = re.compile(r'`+')
SLICED_STANDARDS_MARKER = 'sliced_standards:'
PACK_TRUNCATION_MARKERS = (
    '... truncated to max-standard-bytes',
    '... truncated: output',
)
STANDARDS_FAST_START = (
    'its sliced standards are complete, so they replace reading the full standards '
    'files from disk; open a standards file only for a section the pack omits. '
    'This covers standards files only: still read the role source, the '
    '`<package>/references/dispatch.md` sections the role names, the routed review '
    'standard, and the repository instructions'
)
STANDARDS_FROM_DISK = 'read the standards the role names from disk'
FINDING_SCHEMA_EXAMPLE = json.dumps(
    {
        'severity': '<Critical|Major|Minor>',
        'file': '<repository-relative path>',
        'line': 1,
        'summary': '<defect>',
        'root_cause': '<decision, rule, or pattern that produced it>',
        'standard': '<standard file and section, for example code-design.md Isolation>',
    },
    ensure_ascii=True,
)


def has_complete_sliced_standards(pack_text):
    return (
        bool(pack_text)
        and SLICED_STANDARDS_MARKER in pack_text
        and not any(marker in pack_text for marker in PACK_TRUNCATION_MARKERS)
    )


def _style_contract_section(second_contract):
    source = (second_contract or {}).get('role_source') or {}
    try:
        instructions = tomllib.loads(Path(source['path']).read_text(encoding='utf-8'))[
            'instructions'
        ]
    except (KeyError, OSError, TypeError, ValueError):
        return '\n'.join(
            [
                '## Style contract',
                '',
                f'- Not inline: read `{source.get("path", "style-reviewer.toml")}` '
                'and apply its instructions to the style section.',
            ]
        )
    return '\n'.join(
        [
            '## Style contract',
            '',
            'The full `style-reviewer` instructions follow; they replace reading '
            '`style-reviewer.toml`. Report style items in a separate `## Style` '
            'section of the report.',
            '',
            _fenced(instructions.strip(), 'text'),
        ]
    )


@lru_cache(maxsize=None)
def _acceptance_status_table():
    text = _read_bounded_text(CLOSEOUT_REFERENCE) or ''
    section = text.partition(ACCEPTANCE_TABLE_SECTION)[2].split('\n## ', 1)[0]
    rows = []
    for line in section.splitlines():
        if line.startswith(ACCEPTANCE_TABLE_HEADER) or (rows and line.startswith('|')):
            rows.append(line)
        elif rows:
            break
    if rows:
        return '\n'.join(rows)
    return (
        f'- Acceptance status table: `{CLOSEOUT_REFERENCE}` '
        f'(`Inspection groups and gates`).'
    )


def _fenced(body, info):
    longest = max((len(run) for run in BACKTICK_RUN.findall(body)), default=0)
    fence = '`' * max(MIN_FENCE_LENGTH, longest + 1)
    return f'{fence}{info}\n{body}\n{fence}'


def _format_check_results(check_results):
    lines = []
    for item in check_results:
        cmd = item.get('command')
        cmd_text = shlex.join(cmd) if isinstance(cmd, list) else str(cmd or '')
        log_text = ''
        if item.get('log_path'):
            log_text = (
                f', log `{item["log_path"]}` (sha256 `{item.get("log_sha256", "")}`)'
            )
        lines.append(
            f'- `{cmd_text}` -> exit `{item.get("exit_status")}`{log_text}'
            + (' (cached)' if item.get('cached') else '')
        )
    return lines


def _read_bounded_text(path, max_bytes=None):
    if not path:
        return None
    target = Path(path)
    if not target.is_file():
        return None
    data = target.read_bytes()
    if max_bytes is not None and len(data) > max_bytes:
        return None
    return data.decode('utf-8', errors='replace')


def _review_scope_line(delta_context):
    if delta_context.get('review_scope') == 'delta':
        return (
            '- Review scope: `delta`. Judge the fix-delta hunks and the touched '
            'symbols below. Do not read the assigned files whole. Open a caller '
            'or the surrounding code only to confirm an effect of a touched '
            'symbol. List each assigned path in `read` after you judge its delta.'
        )
    return (
        f'- Review scope: `whole-file` ({delta_context.get("reason", "")}). '
        'Read each assigned file whole; the fix-delta diff shows what changed.'
    )


def _touched_symbols_section(delta_context):
    symbols = delta_context.get('touched_symbols') or []
    if delta_context.get('review_scope') != 'delta' or not symbols:
        return None
    lines = ['## Touched symbols', '']
    for item in symbols:
        location = item['path'] + (f':{item["line"]}' if item.get('line') else '')
        lines.append(f'- `{item["symbol"]}` (`{location}`)')
    callers = delta_context.get('callers') or {}
    if callers:
        lines.extend(['', 'Callers and references (bounded):'])
        for name in sorted(callers):
            refs = ', '.join(f'`{ref["path"]}:{ref["line"]}`' for ref in callers[name])
            lines.append(f'- `{name}` -> {refs}')
    return '\n'.join(lines)


def _format_dispositions(dispositions_path):
    text = _read_bounded_text(dispositions_path)
    if not text:
        return []
    try:
        payload = json.loads(text)
    except ValueError:
        return []
    findings = payload.get('findings') if isinstance(payload, dict) else None
    if not isinstance(findings, list) or not findings:
        return []
    lines = []
    for item in findings[:DISPOSITIONS_MAX_ITEMS]:
        if not isinstance(item, dict):
            continue
        loc = f'{item.get("file")}:{item.get("line")}' if item.get('file') else 'scope'
        lines.append(
            f'- `{item.get("id", "")}` [{item.get("severity", "")}] '
            f'`{loc}` ({item.get("disposition", "open")}): {item.get("summary", "")}'
        )
    if len(findings) > DISPOSITIONS_MAX_ITEMS:
        lines.append(f'- ... ({len(findings) - DISPOSITIONS_MAX_ITEMS} more in ledger)')
    return lines


def _baseline_from_packet_fields(packet):
    explicit = packet.get('diff_baseline')
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    diff_argv = packet.get('diff_argv')
    if isinstance(diff_argv, list) and 'diff' in diff_argv and '--' in diff_argv:
        diff_idx = diff_argv.index('diff')
        sep_idx = diff_argv.index('--', diff_idx + 1)
        revisions = [
            part
            for part in diff_argv[diff_idx + 1 : sep_idx]
            if isinstance(part, str) and part and not part.startswith('-')
        ]
        if revisions:
            return revisions[0]
    return None


def extract_diff_baseline(packet):
    baseline = _baseline_from_packet_fields(packet)
    if baseline:
        return baseline
    orig_packet_path = packet.get('packet_path')
    if orig_packet_path:
        try:
            orig_text = Path(orig_packet_path).read_text(encoding='utf-8')
        except OSError:
            orig_text = None
        if orig_text:
            try:
                orig_packet = json.loads(orig_text)
            except ValueError:
                orig_packet = None
            if isinstance(orig_packet, dict):
                baseline = _baseline_from_packet_fields(orig_packet)
                if baseline:
                    return baseline
    return 'HEAD'


def render_dispatch_prompt(
    packet,
    packet_path,
    packet_sha256,
    repo,
    resolver_argv,
    result_path,
    mode=None,
):
    resolved_mode = (
        mode if mode is not None else (packet.get('mode') or 'targeted-retry')
    )
    title = (
        f'# Close-out inspection dispatch: '
        f'round {packet["round"]}, '
        f'group {packet["group_id"]}, '
        f'kind {packet["round_kind"]}, '
        f'mode {resolved_mode}'
    )

    role_profile = packet['role_profile']
    role_source = role_profile['role_source']
    effort = role_profile.get('effort')
    effort_text = effort if effort is not None else 'runtime default'
    is_retry = 'criteria' in packet
    budget = packet.get(
        'budget', DEFAULT_RETRY_BUDGET if is_retry else DEFAULT_ROUND_BUDGET
    )

    role_lines = [
        '## Role',
        '',
        f'- Profile: {role_profile["name"]}',
        f'- Model: {role_profile["model"]}',
        f'- Effort: {effort_text}',
        (
            f'- Role source: `{role_source["path"]}` '
            f'(sha256 `{role_source["sha256"]}`) '
            f'- pre_verified_by_engine: true; read the role instructions directly without re-hashing.'
        ),
    ]
    second_contract = packet.get('second_contract')
    if isinstance(second_contract, dict) and isinstance(
        second_contract.get('role_source'), dict
    ):
        second_source = second_contract['role_source']
        role_lines.append(
            f'- Secondary contract ({second_contract["name"]}): '
            f'`{second_source["path"]}` (sha256 `{second_source["sha256"]}`) '
            f'- pre_verified_by_engine: true.'
        )
    role_lines.append(f'- Budget: {budget} tool calls')
    if packet.get('lens'):
        role_lines.append(
            f'- Review lens: `{packet["lens"]}` ({packet.get("lens_focus", "")})'
        )

    diff_artifact = packet.get('diff_artifact')
    diff_text = None
    if (
        isinstance(diff_artifact, dict)
        and (diff_artifact.get('lines') or 0) <= INLINE_DIFF_MAX_LINES
    ):
        diff_text = _read_bounded_text(diff_artifact.get('path'))
    pack_text = _read_bounded_text(
        packet.get('context_pack'), max_bytes=INLINE_PACK_MAX_BYTES
    )

    resolved_repo = repo or packet.get('repository') or ''
    input_lines = [
        '## Inputs',
        '',
        (
            '- Integrity: `pre_verified_by_engine: true` (flow.py computed every '
            'hash below from its own run directory when it rendered this prompt; '
            'do not re-hash them and do not open the packet). The other '
            '`<package>/references/dispatch.md` sections that the role names '
            'still apply.'
        ),
        (
            f'- Package root: `{PACKAGE_ROOT}` '
            f'- resolve symlinks first; resolve `<package>/` paths against this root.'
        ),
        (
            f'- Repository of record: `{resolved_repo}` '
            f'- read assigned files there and confirm visibility as the role contract requires.'
        ),
        (f'- Packet: `{packet_path}` (sha256 `{packet_sha256}`)'),
    ]
    if is_retry and packet.get('packet_path'):
        input_lines.append(
            f'- Original packet: `{packet["packet_path"]}` '
            f'(sha256 `{packet.get("packet_sha256", "")}`).'
        )
    if packet.get('context_pack'):
        input_lines.append(
            f'- Context pack: `{packet["context_pack"]}` (advisory, standards included; '
            + (
                'inline below).'
                if pack_text is not None
                else 'not inline: read this file).'
            )
        )
    if has_complete_sliced_standards(pack_text):
        input_lines.append(
            f'- Fast-start: the inline context pack is complete; {STANDARDS_FAST_START}.'
        )
    if packet.get('gate_report'):
        input_lines.append(f'- Gate report: `{packet["gate_report"]}`.')
    input_lines.append(
        f'- Dispositions ledger: `{packet["dispositions_path"]}` '
        f'(sha256 `{packet["dispositions_sha256"]}`).'
    )
    if isinstance(diff_artifact, dict):
        input_lines.append(
            f'- Diff artifact: `{diff_artifact["path"]}` '
            f'(sha256 `{diff_artifact["sha256"]}`, lines {diff_artifact["lines"]}; '
            + (
                'inline below).'
                if diff_text is not None
                else 'not inline: read this file).'
            )
        )
    if packet.get('diff_kind') == 'fix-delta':
        input_lines.append(
            f'- Diff kind: `fix-delta` (fix delta since round '
            f'{packet.get("diff_base_round")}; judge the fixes and regressions '
            f'in it, and open other files for context only).'
        )
    delta_context = packet.get('delta_context')
    if isinstance(delta_context, dict):
        input_lines.append(_review_scope_line(delta_context))
    if not is_retry:
        assigned = packet.get('assigned_paths') or []
        untracked = packet.get('scoped_untracked') or []
        input_lines.append(
            f'- Assigned paths ({len(assigned)}): '
            + (', '.join(f'`{p}`' for p in assigned) if assigned else 'none')
        )
        if untracked:
            input_lines.append(
                f'- Scoped untracked ({len(untracked)}): '
                + ', '.join(f'`{p}`' for p in untracked)
            )
        constraints = packet.get('constraints') or []
        constraints_text = (
            ', '.join(f'`{path}`' for path in constraints) if constraints else 'none'
        )
        input_lines.append(f'- Constraints: {constraints_text}')
        include_style = bool(packet.get('include_style_section'))
        if include_style:
            input_lines.append(
                '- Style section: `include_style_section=true` (included).'
            )
        else:
            input_lines.append(
                '- Style section: `include_style_section=false` (style section omitted).'
            )
        criteria = packet.get('acceptance') or []
        if criteria:
            input_lines.append('- Acceptance criteria:')
            for criterion in criteria:
                input_lines.append(
                    f'  - `{criterion.get("id", "")}`: {criterion.get("text", "")} '
                    f'(source: {criterion.get("source", "")})'
                )
        else:
            input_lines.append(
                '- Acceptance criteria: none supplied (`acceptance: []`)'
            )
        carried = packet.get('carried_evidence') or []
        if carried:
            input_lines.append(
                '- Carried acceptance evidence: '
                + ', '.join(f'`{c.get("id", "")}`' for c in carried)
            )
    else:
        input_lines.append('- Criteria:')
        for criterion in packet.get('criteria') or []:
            evidence = criterion.get('evidence') or []
            evidence_text = ', '.join(evidence) if evidence else 'none'
            input_lines.append(
                f'  - `{criterion.get("id", "")}`: {criterion.get("text", "")} '
                f'(source: {criterion.get("source", "")}; '
                f'evidence: {evidence_text}; '
                f'reason: {criterion.get("reason", "")})'
            )

    extra_sections = []

    check_results = packet.get('check_results') or []
    if check_results:
        extra_sections.append(
            '\n'.join(
                [
                    '## Executed check evidence',
                    '',
                    *_format_check_results(check_results),
                ]
            )
        )

    disposition_lines = _format_dispositions(packet.get('dispositions_path'))
    if disposition_lines:
        extra_sections.append(
            '## Prior dispositions\n\n' + '\n'.join(disposition_lines)
        )

    facts_source = diff_text
    if facts_source is None and isinstance(diff_artifact, dict):
        facts_source = _read_bounded_text(
            diff_artifact.get('path'), max_bytes=MAX_DIFF_FACTS_BYTES
        )
    if facts_source:
        facts_md = render_diff_facts_markdown(
            extract_diff_facts(
                facts_source,
                repo_root=resolved_repo or None,
                baseline=extract_diff_baseline(packet),
            )
        )
        if facts_md:
            extra_sections.append(facts_md)

    if diff_text is not None:
        body = diff_text.rstrip('\n') or '(empty diff)'
        extra_sections.append(f'## Inline diff\n\n{_fenced(body, "diff")}')

    symbols_section = (
        _touched_symbols_section(delta_context)
        if isinstance(delta_context, dict)
        else None
    )
    if symbols_section:
        extra_sections.append(symbols_section)

    if pack_text is not None:
        extra_sections.append(
            f'## Inline context pack\n\n{_fenced(pack_text.rstrip(), "text")}'
        )

    if not is_retry and bool(packet.get('include_style_section')):
        extra_sections.append(_style_contract_section(second_contract))

    routing_lines = [
        '## Routing',
        '',
        f'- Resolver argv: `{shlex.join(resolver_argv)}`',
        '- Consume these values; do not re-run the resolver.',
    ]

    if is_retry:
        return_summary = (
            'Return one JSON object as the final message: `group`, '
            '`read` (limited to what the retry judged), `findings`, '
            '`acceptance` (only the listed criteria; status, method, source per criterion), '
            '`dispatch_seconds`.'
        )
    else:
        return_summary = (
            'Return one JSON object as the final message: `group`, '
            '`read` (every assigned path judged), `findings`, '
            '`acceptance` (status, method, source per criterion), '
            '`dispatch_seconds`.'
        )
    criteria_source = (
        packet.get('criteria') if is_retry else packet.get('acceptance')
    ) or []
    acceptance_template = [
        {
            'id': c.get('id', ''),
            'status': '<proven by test|met, untested|unmet|not reached|blocked>',
            'method': '<test-inspection|mechanical|manual|unavailable>',
            'source': c.get('source', ''),
        }
        for c in criteria_source
    ]
    schema_example = json.dumps(
        {
            'group': packet['group_id'],
            'read': list(packet.get('assigned_paths') or []) if not is_retry else [],
            'findings': [],
            'acceptance': acceptance_template,
            'dispatch_seconds': 0,
            'tool_calls': 0,
        },
        ensure_ascii=True,
    )
    return_lines = [
        '## Return',
        '',
        _acceptance_status_table(),
        '',
        return_summary,
        f'- Result schema example: `{schema_example}`',
        f'- Finding schema example: `{FINDING_SCHEMA_EXAMPLE}`',
        '- Every finding names `standard` (the standard file and section it breaches); '
        'a Major finding without `standard` is not eligible for warm resume.',
        f'- Result path: `{result_path}`',
        '- Last line of the report: state the count of tool calls of this dispatch.',
    ]

    sections = [
        title,
        '\n'.join(role_lines),
        '\n'.join(input_lines),
        *extra_sections,
        '\n'.join(routing_lines),
        '\n'.join(return_lines),
    ]
    return '\n\n'.join(sections) + '\n'


def render_resume_retry_prompt(packet, result_path, gap_kind='acceptance'):
    lines = [
        (
            f'# Warm retry delta: round {packet["round"]}, '
            f'group {packet["group_id"]}, kind {packet.get("round_kind", "targeted-correctness")}'
        ),
        '',
        'Continue in this active session without re-reading role definitions, standards, or already judged files.',
        '',
        '## Delta inputs',
        '',
    ]
    if gap_kind == 'coverage':
        missing = packet.get('missing_paths') or []
        unexpected = packet.get('unexpected_paths') or []
        lines.append(
            '- Missing `read:` paths: '
            + (', '.join(f'`{p}`' for p in missing) if missing else 'none')
        )
        if unexpected:
            lines.append(
                '- Remove unexpected `read:` paths: '
                + ', '.join(f'`{p}`' for p in unexpected)
            )
    elif gap_kind == 'verification':
        lines.append(
            '- Unverified findings below failed file or line-bound checks. Verify against actual files or withdraw them cleanly:'
        )
        for item in packet.get('unverified_findings') or []:
            lines.append(
                f'  - `{item.get("id", "")}` `{item.get("file")}:{item.get("line")}`: '
                f'{item.get("summary", "")} (reason: {item.get("verification_note", "")})'
            )
    else:
        lines.append('- Gap acceptance criteria to verify:')
        for criterion in packet.get('criteria') or []:
            evidence = criterion.get('evidence') or []
            evidence_text = ', '.join(evidence) if evidence else 'none'
            lines.append(
                f'  - `{criterion.get("id", "")}`: {criterion.get("text", "")} '
                f'(source: {criterion.get("source", "")}; '
                f'evidence: {evidence_text}; '
                f'reason: {criterion.get("reason", "")})'
            )

    check_results = packet.get('check_results') or []
    if check_results:
        lines.extend(['', '## Executed check evidence', ''])
        lines.extend(_format_check_results(check_results))

    lines.extend(
        [
            '',
            '## Return',
            '',
            _acceptance_status_table(),
            '',
            f'Return only the updated JSON object to `{result_path}` (`group`, `read`, `findings`, `acceptance`, `dispatch_seconds`, `tool_calls`).',
        ]
    )
    return '\n'.join(lines) + '\n'


def _worker_pack_line(pack_paths, pack_text):
    if not pack_paths:
        return None
    paths_text = ', '.join(f'`{path}`' for path in pack_paths)
    if pack_text is None:
        return f'- Context pack: {paths_text} (not inline: read these files; {STANDARDS_FROM_DISK}).'
    if has_complete_sliced_standards(pack_text):
        return f'- Context pack: {paths_text} (inline below; {STANDARDS_FAST_START}).'
    return f'- Context pack: {paths_text} (inline below; no complete sliced standards: {STANDARDS_FROM_DISK}).'


def render_worker_fix_prompt(
    batch,
    state,
    repo,
    check_argvs,
    worker_profile,
    resolver_argv,
    pack_paths=(),
    pack_text=None,
    selector_error=None,
):
    batch_id = batch.get('batch_id') or 'b1'
    files = batch.get('files') or []
    findings = batch.get('findings') or []
    constraints = state.get('constraints') or []
    round_num = state.get('round', 1)
    role_source = worker_profile['role_source']
    effort = worker_profile.get('effort')

    lines = [
        f'# Close-out fix dispatch: round {round_num}, batch {batch_id}',
        '',
        '## Role',
        '',
        f'- Profile: {worker_profile["name"]}',
        f'- Model: {worker_profile["model"]}',
        f'- Effort: {effort if effort is not None else "runtime default"}',
        f'- Role source: `{role_source["path"]}` (sha256 `{role_source["sha256"]}`) '
        '- pre_verified_by_engine: true; read the role instructions directly without re-hashing.',
        f'- Resolver argv: `{shlex.join(resolver_argv)}` - consume these values; do not re-run the resolver.',
        '',
        '## Inputs',
        '',
        '- Integrity: `pre_verified_by_engine: true` (flow.py rendered the findings and snippets below from its run directory; do not re-hash them).',
        f'- Package root: `{PACKAGE_ROOT}` - resolve `<package>/` paths against this root.',
        f'- Repository of record: `{repo}` - confirm visibility of tracked and untracked edits before reporting.',
        f'- Assigned files ({len(files)}): '
        + (', '.join(f'`{path}`' for path in files) if files else 'none'),
        '- Constraints: '
        + (', '.join(f'`{path}`' for path in constraints) if constraints else 'none'),
        '- Preserve unrelated edits in the repository; edit only assigned files (report any needed extra path instead of widening scope).',
        '- For added or reworked behavioral regression tests, follow `disable-fail-restore` in `<package>/references/closeout.md`.',
    ]
    pack_line = _worker_pack_line(pack_paths, pack_text)
    if pack_line:
        lines.append(pack_line)
    lines += [
        '',
        '## Findings to fix',
        '',
    ]
    for item in findings:
        loc = f'{item.get("file")}:{item.get("line")}' if item.get('file') else 'scope'
        lines.append(
            f'### `{item.get("id", "")}` [{item.get("severity", "Minor")}] `{loc}`'
        )
        lines.append(f'- Summary: {item.get("summary", "")}')
        if item.get('root_cause'):
            lines.append(f'- Root cause: {item.get("root_cause")}')
        if item.get('standard'):
            lines.append(f'- Standard: `{item.get("standard")}`')
        if item.get('snippet'):
            lines.extend(['', _fenced(item['snippet'].rstrip(), 'text')])
        lines.append('')

    lines.extend(['## Validation commands', ''])
    lines.extend(f'- `{shlex.join(argv)}`' for argv in check_argvs)
    if not check_argvs:
        lines.append('- None: no recorded or selected check targets the batch files.')
    if selector_error:
        lines.append(
            f'- test-selector.py failed ({selector_error}); no selected check is listed.'
        )

    if pack_text is not None:
        lines.extend(
            [
                '',
                '## Inline context pack',
                '',
                _fenced(pack_text.rstrip(), 'text'),
            ]
        )

    lines.extend(
        [
            '',
            '## Return',
            '',
            '- Changed files with reason and post-edit SHA-256 (verified visible in repository of record).',
            '- Classification per fix (`mechanical` with gate/log evidence, or `semantic` with eliminated root cause).',
            '- Checks run (exact command, exit status, log path and SHA-256) and `disable-fail-restore` evidence when applicable.',
            '- Verdict (`done`, `blocked`, or `not started`) and tool-call count on the last line.',
        ]
    )
    return '\n'.join(lines) + '\n'


def render_post_exit_resume_prompt(
    packet, result_path, diff_text, check_results, dispositions_path
):
    diff_artifact = packet.get('diff_artifact')
    lines = [
        (
            f'# Warm post-exit delta: round {packet["round"]}, '
            f'group {packet["group_id"]}, kind {packet.get("round_kind", "post-exit-correctness")}'
        ),
        '',
        'Continue in this active session without re-reading role definitions, standards, or already judged unchanged files.',
        '',
        '## Delta inputs',
        '',
        f'- Repository of record: `{packet.get("repository", "")}`',
        f'- Assigned paths ({len(packet.get("assigned_paths") or [])}): '
        + (', '.join(f'`{p}`' for p in (packet.get('assigned_paths') or [])) or 'none'),
    ]
    if isinstance(diff_artifact, dict):
        lines.append(
            f'- Fix-delta diff artifact: `{diff_artifact.get("path", "")}` '
            f'(sha256 `{diff_artifact.get("sha256", "")}`, lines {diff_artifact.get("lines", 0)}; '
            + (
                'inline below).'
                if diff_text is not None
                else 'not inline: read this file).'
            )
        )
    if packet.get('diff_base_round') is not None:
        lines.append(
            f'- Diff base: fix delta since round {packet.get("diff_base_round")}; '
            'verify that each fix eliminated its root cause and check for regressions.'
        )
    delta_context = packet.get('delta_context')
    symbols_section = None
    if isinstance(delta_context, dict):
        lines.append(_review_scope_line(delta_context))
        symbols_section = _touched_symbols_section(delta_context)

    disposition_lines = _format_dispositions(dispositions_path)
    if disposition_lines:
        lines.extend(['', '## Prior dispositions', ''])
        lines.extend(disposition_lines)

    if check_results:
        lines.extend(['', '## Executed check evidence', ''])
        lines.extend(_format_check_results(check_results))

    if diff_text is not None:
        body = diff_text.rstrip('\n') or '(empty diff)'
        lines.extend(['', '## Fix delta diff', '', _fenced(body, 'diff')])

    if symbols_section:
        lines.extend(['', symbols_section])

    criteria = packet.get('acceptance') or []
    if criteria:
        lines.extend(['', '## Acceptance criteria', ''])
        for criterion in criteria:
            lines.append(
                f'- `{criterion.get("id", "")}`: {criterion.get("text", "")} '
                f'(source: {criterion.get("source", "")})'
            )

    acceptance_template = [
        {
            'id': c.get('id', ''),
            'status': '<proven by test|met, untested|unmet|not reached|blocked>',
            'method': '<test-inspection|mechanical|manual|unavailable>',
            'source': c.get('source', ''),
        }
        for c in criteria
    ]
    schema_example = json.dumps(
        {
            'group': packet['group_id'],
            'read': list(packet.get('assigned_paths') or []),
            'findings': [],
            'acceptance': acceptance_template,
            'dispatch_seconds': 0,
            'tool_calls': 0,
        },
        ensure_ascii=True,
    )
    lines.extend(
        [
            '',
            '## Return',
            '',
            _acceptance_status_table(),
            '',
            f'- Result schema example: `{schema_example}`',
            f'- Result path: `{result_path}`',
            '- Last line of the report: state the count of tool calls of this dispatch.',
        ]
    )
    return '\n'.join(lines) + '\n'
