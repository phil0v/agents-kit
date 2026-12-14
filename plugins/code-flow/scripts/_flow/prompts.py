from pathlib import Path
import shlex

PACKAGE_ROOT = Path(__file__).resolve().parents[2]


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
    budget = packet.get('budget', 20 if is_retry else 60)

    role_lines = [
        '## Role',
        '',
        f'- Profile: {role_profile["name"]}',
        f'- Model: {role_profile["model"]}',
        f'- Effort: {effort_text}',
        (
            f'- Role source: `{role_source["path"]}` '
            f'(sha256 `{role_source["sha256"]}`) '
            f'- verify the hash and follow that contract.'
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
            f'- verify the hash and follow that contract for the style section.'
        )
    role_lines.append(f'- Budget: {budget} tool calls')

    resolved_repo = repo or packet.get('repository') or ''
    input_lines = [
        '## Inputs',
        '',
        (
            f'- Package root: `{PACKAGE_ROOT}` '
            f'- resolve symlinks first; resolve `<package>/` paths against this root.'
        ),
        (
            f'- Repository of record: `{resolved_repo}` '
            f'- read assigned files there and confirm visibility as the role contract requires.'
        ),
        (
            f'- Packet: `{packet_path}` (sha256 `{packet_sha256}`) '
            f'- verify, then read; it is the rendered group packet; do not run validate or render.'
        ),
    ]
    if is_retry and packet.get('packet_path'):
        input_lines.append(
            f'- Original packet: `{packet["packet_path"]}` '
            f'(sha256 `{packet.get("packet_sha256", "")}`) - verify before reading.'
        )
    if packet.get('context_pack'):
        input_lines.append(
            f'- Context pack: `{packet["context_pack"]}` (advisory, standards included).'
        )
    if packet.get('gate_report'):
        input_lines.append(f'- Gate report: `{packet["gate_report"]}`.')
    input_lines.append(
        f'- Dispositions ledger: `{packet["dispositions_path"]}` '
        f'(sha256 `{packet["dispositions_sha256"]}`).'
    )
    diff_artifact = packet.get('diff_artifact')
    if isinstance(diff_artifact, dict):
        input_lines.append(
            f'- Diff artifact: `{diff_artifact["path"]}` '
            f'(sha256 `{diff_artifact["sha256"]}`, lines {diff_artifact["lines"]}).'
        )
    if packet.get('diff_kind') == 'fix-delta':
        input_lines.append(
            f'- Diff kind: `fix-delta` (fix delta since round '
            f'{packet.get("diff_base_round")}; judge the fixes and regressions '
            f'in it, and open other files for context only).'
        )
    if not is_retry:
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
            '`dispatch_seconds`. A partial review is never a clean verdict.'
        )
    else:
        return_summary = (
            'Return one JSON object as the final message: `group`, '
            '`read` (every assigned path judged), `findings`, '
            '`acceptance` (status, method, source per criterion), '
            '`dispatch_seconds`. A partial review is never a clean verdict.'
        )
    return_lines = [
        '## Return',
        '',
        return_summary,
        f'- Result path: `{result_path}`',
        '- Last line of the report: state the count of tool calls of this dispatch.',
    ]

    sections = [
        title,
        '\n'.join(role_lines),
        '\n'.join(input_lines),
        '\n'.join(routing_lines),
        '\n'.join(return_lines),
    ]
    return '\n\n'.join(sections) + '\n'
