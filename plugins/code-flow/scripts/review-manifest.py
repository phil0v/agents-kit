#!/usr/bin/env python3

import argparse
import json
import os
from pathlib import Path
import sys
import time

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import _metrics  # noqa: E402
from _flow.manifest_core import (  # noqa: E402
    MAX_GROUP_FILES,
    MAX_GROUP_LINES,
    ROUND_KINDS,
    init_manifest,
    load_manifest,
    render_group,
    validate_manifest,
)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


INIT_EPILOG = '''acceptance criteria:
  every criterion has exactly the fields
  id, text, source, group, evidence: id, text, and source are nonempty
  strings, id unique across the manifest; group is null or the id of a
  manifest group; evidence is a list of nonempty reference strings.
  A criterion either names an owning group or carries evidence from an
  earlier round; both at once, or neither, is rejected. A --acceptance
  entry states the owner as a group id, or as paths belonging to
  exactly one group.
  initial-correctness assigns every criterion to an owning group;
  final-style assigns none, carrying every criterion on its evidence.'''


def _manifest_run_id(module):
    if module is None:
        return None
    inherited = os.environ.get('AGENTS_RUN_ID')
    if inherited:
        return inherited
    return module.new_run_id()


def _record_run(status, started, round_kind=None):
    _metrics.record_run(
        'review-manifest', status, started, __file__, round_kind=round_kind
    )


def main():
    started = time.monotonic()
    status = 'fail'
    round_kind = None
    parser = Parser(
        description='Validate or initialize a review-round manifest, or render one group packet.'
    )
    commands = parser.add_subparsers(dest='command', required=True)
    validate = commands.add_parser('validate')
    validate.add_argument('--repo', required=True, type=Path)
    validate.add_argument('--manifest', required=True, type=Path)
    render = commands.add_parser('render')
    render.add_argument('--manifest', required=True, type=Path)
    render.add_argument('--group', required=True)
    initialize = commands.add_parser(
        'init',
        description='Write a review-round manifest to stdout.',
        epilog=INIT_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    initialize.add_argument('--repo', required=True, type=Path)
    initialize.add_argument(
        '--scope-from',
        required=True,
        help='JSON array of repository-relative scoped paths; '
        '@<path> reads the JSON from a file',
    )
    initialize.add_argument(
        '--round-scope',
        default=None,
        help='JSON array of repository-relative round-scoped paths '
        'for follow-up rounds; @<path> reads the JSON from a file',
    )
    initialize.add_argument(
        '--added',
        default='{}',
        help='JSON object mapping added paths to reasons; '
        '@<path> reads the JSON from a file',
    )
    initialize.add_argument(
        '--exclude',
        default='[]',
        help='JSON array of scoped excluded paths - generated-path '
        'set paths and terminal-evidence paths - kept in '
        'original_scope but excluded from the round scope; '
        '@<path> reads the JSON from a file',
    )
    initialize.add_argument('--round-kind', required=True, choices=ROUND_KINDS)
    initialize.add_argument('--baseline', default='HEAD')
    initialize.add_argument(
        '--current-baseline',
        default=None,
        help='baseline revision or --cached for current_diff (defaults to --baseline)',
    )
    initialize.add_argument(
        '--context-pack',
        action='append',
        default=[],
        metavar='ID=PATH',
        help='attach a context_pack path to a group, repeatable',
    )
    initialize.add_argument(
        '--group',
        action='append',
        metavar='ID=PATH[,PATH...]',
        help='explicit group specification, repeatable',
    )
    initialize.add_argument(
        '--auto-groups',
        action='store_true',
        help='partition the scope by the file and line limits',
    )
    initialize.add_argument(
        '--constraints',
        default='[]',
        help='JSON array of constraint paths; @<path> reads the JSON from a file',
    )
    initialize.add_argument(
        '--acceptance',
        default='[]',
        help='JSON array of acceptance criteria; @<path> reads the JSON from a file',
    )
    try:
        try:
            args = parser.parse_args()
            if args.command == 'validate':
                manifest = load_manifest(args.manifest)
                validate_manifest(manifest, args.repo)
                result = {'valid': True, 'manifest': str(args.manifest)}
            elif args.command == 'init':
                round_kind = args.round_kind
                result = init_manifest(args)
                run_id = _manifest_run_id(_metrics.recorder_module(__file__))
                if run_id is not None:
                    result['run'] = run_id
                    os.environ['AGENTS_RUN_ID'] = run_id
            else:
                manifest = load_manifest(args.manifest)
                validate_manifest(manifest)
                result = render_group(manifest, args.group, args.manifest)
        except SystemExit as exit_request:
            status = 'ok' if not exit_request.code else 'fail'
            raise
        except (OSError, ValueError) as error:
            print(json.dumps({'error': str(error)}, ensure_ascii=True, sort_keys=True))
            return 2
        print(json.dumps(result, ensure_ascii=True, sort_keys=True))
        status = 'ok'
        return 0
    finally:
        _record_run(status, started, round_kind)


__all__ = [
    'MAX_GROUP_FILES',
    'MAX_GROUP_LINES',
    'ROUND_KINDS',
]


if __name__ == '__main__':
    sys.exit(main())
