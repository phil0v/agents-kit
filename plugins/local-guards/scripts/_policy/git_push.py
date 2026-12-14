import re

from .shell_parse import (
    GuardDenied,
    guard_prefilter,
    guard_scan,
    guard_segment,
    guard_unparsed_reason,
)

BLOCKED_REASON = 'git push is blocked by local-guards policy-guard.py'
TRIGGER = 'push|send-pack|http-push|receive-pack'
_TRIGGER_RE = re.compile(rf'^({TRIGGER})$')


def check_git_push(command, cwd):
    if not command or not guard_prefilter(command):
        return None

    def check_segment(state):
        outcome = guard_segment(state, TRIGGER)
        if outcome == 0:
            subcommand = state.args[0] if state.args else ''
            if _TRIGGER_RE.match(subcommand):
                raise GuardDenied(BLOCKED_REASON)
            if state.bare_word:
                raise GuardDenied(
                    f'git {subcommand} carries the bare word {state.bare_word} — '
                    'the hook cannot tell it is not the subcommand; join it into a '
                    'longer word or run the git command with plain options'
                )
        elif outcome == 2:
            raise GuardDenied(guard_unparsed_reason(state, TRIGGER))

    try:
        guard_scan(check_segment, command, cwd)
    except GuardDenied as denied:
        return denied.reason
    return None
