#!/usr/bin/env python3
"""Declarative PreToolUse policy engine for local-guards."""

import json
import os
from pathlib import Path
import subprocess
import sys
import time

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from _policy import evaluate_policy, record_metric  # noqa: E402


def _detect_format(argv, payload=None):
    if '--antigravity' in argv:
        return 'antigravity'
    if '--pi' in argv:
        return 'pi'
    env_fmt = os.environ.get('LOCAL_GUARDS_HOOK_FORMAT', '').strip()
    if env_fmt in ('antigravity', 'pi'):
        return env_fmt
    if isinstance(payload, dict) and (
        'toolCall' in payload or 'hookEventName' in payload
    ):
        return 'antigravity'
    return 'default'


def _emit_allow(hook_format):
    if hook_format in ('antigravity', 'pi'):
        print(json.dumps({'decision': 'allow'}))


def _emit_deny(hook_format, reason):
    if hook_format in ('antigravity', 'pi'):
        print(json.dumps({'decision': 'deny', 'reason': reason}))
    else:
        print(
            json.dumps(
                {
                    'hookSpecificOutput': {
                        'hookEventName': 'PreToolUse',
                        'permissionDecision': 'deny',
                        'permissionDecisionReason': reason,
                    }
                }
            )
        )


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    started = time.monotonic()
    status = 'fail'
    outcome = 'deny'
    hook_format = _detect_format(args)
    try:
        try:
            payload = json.load(sys.stdin)
            if not isinstance(payload, dict):
                raise ValueError('hook payload must be a JSON object')
            hook_format = _detect_format(args, payload)
        except (ValueError, UnicodeDecodeError) as error:
            _emit_deny(hook_format, f'local-guards: invalid hook payload ({error})')
            return 0
        try:
            deny_reason = evaluate_policy(payload)
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            _emit_deny(hook_format, f'local-guards: policy error ({error})')
            return 0
        status = 'ok'
        if deny_reason is not None:
            outcome = 'deny'
            _emit_deny(hook_format, deny_reason)
        else:
            outcome = 'allow'
            _emit_allow(hook_format)
        return 0
    finally:
        record_metric(status, started, outcome=outcome)


if __name__ == '__main__':
    sys.exit(main())
