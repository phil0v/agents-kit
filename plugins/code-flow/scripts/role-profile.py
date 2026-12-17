#!/usr/bin/env python3
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import time

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import _metrics  # noqa: E402
from _flow.manifest_core import ROUND_KINDS  # noqa: E402
from _role_profiles import RoleProfiles  # noqa: E402

EFFORT_LADDER = ('off', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra')


def clean_outcome(outcome):
    if not isinstance(outcome, dict):
        return False
    return (
        outcome.get('exit_status') == 0
        and not outcome.get('skipped')
        and not outcome.get('timed_out')
        and not outcome.get('diagnostics')
    )


def _record_digest(repo, path):
    if not path or '\0' in path or Path(path).is_absolute():
        return None
    parts = Path(path).parts
    if any(part in ('', '.', '..') for part in parts):
        return None
    repo_real = repo.resolve()
    raw = repo_real / path
    parent_real = Path(os.path.realpath(raw.parent))
    if not parent_real.is_relative_to(repo_real):
        return None
    candidate = parent_real / raw.name
    if os.path.islink(candidate):
        return hashlib.sha256(os.fsencode(os.readlink(candidate))).hexdigest()
    target_real = candidate.resolve()
    if not target_real.is_relative_to(repo_real):
        return None
    return hashlib.sha256(target_real.read_bytes()).hexdigest()


def clean_record(record, repo):
    if not isinstance(record, dict) or record.get('uncovered'):
        return False
    path = record.get('path')
    sha256 = record.get('sha256')
    tools = record.get('tools')
    if (
        not isinstance(path, str)
        or not isinstance(sha256, str)
        or not isinstance(tools, list)
    ):
        return False
    try:
        current = _record_digest(repo, path)
    except OSError:
        return False
    return (
        current is not None
        and current == sha256
        and all(clean_outcome(outcome) for outcome in tools)
    )


def gate_report_verified(report_path, repo):
    try:
        report = json.loads(report_path.read_text(encoding='utf-8'))
    except OSError:
        return False
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ValueError(f'malformed gate report: {error}') from error
    if not isinstance(report, dict):
        raise ValueError('malformed gate report: expected a JSON object')
    files = report.get('files')
    if (
        report.get('deadline_exceeded')
        or not isinstance(files, list)
        or not files
        or not any(isinstance(record, dict) and record.get('tools') for record in files)
    ):
        return False
    return all(clean_record(record, repo) for record in files)


def apply_gate_report(profile, role, gate_report, repo):
    if (
        gate_report is None
        or role != 'style-reviewer'
        or profile['effort_policy'] != 'explicit'
    ):
        return profile
    if repo is None:
        raise ValueError('--gate-report requires --repo for hash verification')
    if gate_report_verified(gate_report, repo):
        profile = profile | {'effort': 'low'}
    return profile


def parse_supported_efforts(raw):
    if raw is None:
        return None
    levels = [part.strip() for part in raw.split(',')]
    if any(level not in EFFORT_LADDER for level in levels):
        raise ValueError(
            'invalid --supported-efforts: expected a comma-separated list of '
            + ', '.join(EFFORT_LADDER)
        )
    return set(levels)


def clamp_routed_effort(profile, supported):
    routed = profile['effort']
    if supported is None or routed in supported:
        return profile
    rank = EFFORT_LADDER.index(routed)
    ranks = sorted(EFFORT_LADDER.index(level) for level in supported)
    above = [level for level in ranks if level > rank]
    clamped = EFFORT_LADDER[above[0] if above else ranks[-1]]
    return profile | {'effort': clamped, 'routed_effort': routed}


def apply_dispatch_routing(profile, role, args):
    routed = apply_gate_report(profile, role, args.gate_report, args.repo)
    if routed['effort'] == profile['effort']:
        return routed
    return clamp_routed_effort(routed, args.supported_efforts)


def parse_roles(raw_role):
    if ',' not in raw_role:
        return None
    roles = [part.strip() for part in raw_role.split(',')]
    if any(not name for name in roles) or len(set(roles)) != len(roles):
        raise ValueError('invalid --role list: expected unique nonempty role names')
    return roles


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def _record_run(status, started, role=None, model=None):
    _metrics.record_run(
        'role-profile', status, started, __file__, role=role, model=model
    )


def main():
    started = time.monotonic()
    status = 'fail'
    role = model = None
    recorded = True
    parser = Parser(
        description='Resolve the effective bundled role contract for a harness.'
    )
    parser.add_argument(
        '--list-harnesses',
        action='store_true',
        help='emit the accepted --harness ids as JSON and exit 0; takes no '
        '--harness or --role and records no metrics event',
    )
    parser.add_argument('--harness')
    parser.add_argument('--role')
    parser.add_argument(
        '--gate-report',
        type=Path,
        metavar='PATH',
        help='style-gate report carried by the dispatch; for style-reviewer a '
        'verified report resolves effort to low, any other outcome keeps '
        'the default effort',
    )
    parser.add_argument(
        '--repo',
        type=Path,
        metavar='PATH',
        help='repository root the gate report file hashes are recomputed under; '
        'required with --gate-report for style-reviewer',
    )
    parser.add_argument(
        '--round-kind',
        choices=ROUND_KINDS,
        metavar='KIND',
        help='review-round kind carried by the dispatch; validated only, '
        'every role and kind keeps its default effort',
    )
    parser.add_argument(
        '--provider',
        metavar='ID',
        help='provider table id that overrides the mapping provider selection '
        'for this one resolution; affects model and entry effort only and '
        'is never persisted',
    )
    parser.add_argument(
        '--supported-efforts',
        metavar='LEVELS',
        help='comma-separated effort levels the target model supports; an '
        'effort set by --gate-report routing outside this set '
        'resolves to the nearest supported level above it, else the highest '
        'below it, and routed_effort names the routed value; other efforts '
        'are never changed',
    )
    try:
        try:
            args = parser.parse_args()
            if args.list_harnesses:
                recorded = False
                print(
                    json.dumps(
                        {'harnesses': sorted(RoleProfiles().profiles)},
                        ensure_ascii=True,
                    )
                )
                return 0
            if args.harness is None or args.role is None:
                raise ValueError('--harness and --role are required')
            args.supported_efforts = parse_supported_efforts(args.supported_efforts)
            role = args.role
            roles = parse_roles(args.role)
            resolver = RoleProfiles()
            if roles is None:
                profile = resolver.resolve(args.harness, role, args.provider)
                model = profile['model']
                output = apply_dispatch_routing(profile, role, args)
            else:
                role = ','.join(roles)
                profiles = {
                    name: apply_dispatch_routing(
                        resolver.resolve(args.harness, name, args.provider),
                        name,
                        args,
                    )
                    for name in roles
                }
                model = ','.join(profile['model'] for profile in profiles.values())
                output = {'profiles': profiles}
        except SystemExit as exit_request:
            status = 'ok' if not exit_request.code else 'fail'
            raise
        except (ValueError, OSError) as error:
            print(json.dumps({'error': str(error)}))
            return 2
        print(json.dumps(output, ensure_ascii=True))
        status = 'ok'
        return 0
    finally:
        if recorded:
            _record_run(status, started, role, model)


if __name__ == '__main__':
    sys.exit(main())
