from .git_backup import check_git_backup
from .git_push import check_git_push
from .metrics import record_metric
from .rules import (
    check_custom_rules,
    check_edit_freshness,
    check_protected_paths,
    extract_action,
    load_policy,
)
from .secrets import check_secrets
from .shell_parse import check_destructive_rm


def evaluate_policy(payload):
    cwd, command, writes, edits = extract_action(payload)
    policy = load_policy(cwd)
    git_root = policy.get('git_root')

    checks = (
        lambda: check_destructive_rm(command, cwd, policy['destructive_rm']),
        lambda: check_protected_paths(writes, cwd, policy['protected_paths'], git_root),
        lambda: check_secrets(writes, cwd, policy['secrets'], git_root),
        lambda: check_custom_rules(command, writes, cwd, policy['rules'], git_root),
        lambda: check_git_push(command, cwd),
        lambda: check_git_backup(command, cwd),
        lambda: check_edit_freshness(edits, cwd),
    )

    for check in checks:
        reason = check()
        if reason is not None:
            return reason
    return None


__all__ = ['evaluate_policy', 'record_metric']
