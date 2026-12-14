import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'policy-guard.py'
SCRIPTS_DIR = SCRIPT.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from _policy import evaluate_policy  # noqa: E402
from _policy.git_backup import check_git_backup  # noqa: E402
from _policy.git_push import check_git_push  # noqa: E402
from _policy.metrics import metrics_recorder, record_metric  # noqa: E402
from _policy.shell_parse import (  # noqa: E402
    PYTHON_PATH_ENV,
    shell_suffix,
    stdlib_can_be_shadowed,
)


def run_policy(payload, cwd, extra_args=(), env=None):
    merged = os.environ.copy()
    merged['AGENTS_METRICS'] = 'off'
    merged['AGENTS_HOME'] = str(Path(cwd) / '.no-agents-home')
    merged.pop('LOCAL_GUARDS_HOOK_FORMAT', None)
    if env:
        merged.update(env)
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), *extra_args],
        cwd=cwd,
        env=merged,
        input=payload if isinstance(payload, str) else json.dumps(payload),
        text=True,
        capture_output=True,
        timeout=10,
    )
    out = json.loads(proc.stdout) if proc.stdout.strip() else None
    return proc.returncode, out, proc.stderr


class PolicyGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name).resolve() / 'work'
        self.work.mkdir()

    def test_secret_detection_across_all_harness_payloads_never_echoes_secret(self):
        aws_key = 'AKIA' + 'IOSFODNN7EXAMPLE'
        gh_token = 'ghp_' + ('a' * 36)
        private_key_header = '-----BEGIN ' + 'PRIVATE KEY-----\nABC\n'
        default_cases = [
            (
                'claude_write',
                {
                    'cwd': str(self.work),
                    'tool_name': 'Write',
                    'tool_input': {'file_path': 'env.txt', 'content': f'K={aws_key}'},
                },
                aws_key,
            ),
            (
                'claude_edit',
                {
                    'cwd': str(self.work),
                    'tool_name': 'Edit',
                    'tool_input': {
                        'file_path': 'cfg.py',
                        'new_string': f'T="{gh_token}"',
                    },
                },
                gh_token,
            ),
            (
                'codex_patch',
                {
                    'cwd': str(self.work),
                    'tool_name': 'apply_patch',
                    'tool_input': {
                        'command': f'*** Begin Patch\n*** Add File: key.pem\n+{private_key_header}*** End Patch\n'
                    },
                },
                'PRIVATE KEY',
            ),
        ]
        for label, payload, secret in default_cases:
            with self.subTest(case=label):
                code, out, err = run_policy(payload, self.work)
                self.assertEqual((code, err), (0, ''))
                output = out['hookSpecificOutput']
                self.assertEqual(output['permissionDecision'], 'deny')
                self.assertNotIn(secret, output['permissionDecisionReason'])

        decision_cases = [
            (
                'antigravity_write',
                ('--antigravity',),
                {
                    'cwd': str(self.work),
                    'hookEventName': 'PreToolUse',
                    'toolCall': {
                        'name': 'write_file',
                        'args': {'Path': str(self.work / 'a.txt'), 'Content': aws_key},
                    },
                },
                aws_key,
            ),
            (
                'antigravity_edit',
                ('--antigravity',),
                {
                    'cwd': str(self.work),
                    'hookEventName': 'PreToolUse',
                    'toolCall': {
                        'name': 'edit_file',
                        'args': {
                            'Path': 'a.txt',
                            'Edits': [{'Target': 'x', 'Replacement': gh_token}],
                        },
                    },
                },
                gh_token,
            ),
            (
                'pi_edit',
                ('--pi',),
                {
                    'cwd': str(self.work),
                    'toolName': 'edit',
                    'input': {'path': 'a.txt', 'newText': aws_key},
                },
                aws_key,
            ),
        ]
        for label, args, payload, secret in decision_cases:
            with self.subTest(case=label):
                code, out, err = run_policy(payload, self.work, args)
                self.assertEqual((code, err), (0, ''))
                self.assertEqual(out['decision'], 'deny')
                self.assertNotIn(secret, out['reason'])

    def test_secrets_allow_paths_and_extra_patterns(self):
        aws_key = 'AKIA' + 'IOSFODNN7EXAMPLE'
        custom_tok = 'MYAPP_SECRET_' + '1234567890'
        (self.work / '.agents-guards.toml').write_text(
            '[secrets]\nallow_paths = ["fixtures/**"]\nextra_patterns = ["MYAPP_SECRET_[0-9]{10}"]\n',
            encoding='utf-8',
        )
        code, out, _ = run_policy(
            {
                'cwd': str(self.work),
                'tool_name': 'Write',
                'tool_input': {'file_path': 'fixtures/sample.txt', 'content': aws_key},
            },
            self.work,
        )
        self.assertEqual((code, out), (0, None))

        code, out, _ = run_policy(
            {
                'cwd': str(self.work),
                'tool_name': 'Write',
                'tool_input': {'file_path': 'src/app.py', 'content': custom_tok},
            },
            self.work,
        )
        self.assertEqual(code, 0)
        self.assertEqual(out['hookSpecificOutput']['permissionDecision'], 'deny')
        self.assertNotIn(
            custom_tok, out['hookSpecificOutput']['permissionDecisionReason']
        )

    def test_destructive_rm_blocking_and_workspace_local_allow(self):
        for cmd in (
            'rm -rf /',
            'rm -rf ~',
            'rm -rf $HOME/projects',
            'rm -rf ../escape',
            'echo ok && rm -rf /tmp/outside',
            'command rm -Rf .',
        ):
            with self.subTest(deny=cmd):
                code, out, _ = run_policy(
                    {
                        'cwd': str(self.work),
                        'hookEventName': 'PreToolUse',
                        'toolCall': {
                            'name': 'run_command',
                            'args': {'CommandLine': cmd},
                        },
                    },
                    self.work,
                    ('--antigravity',),
                )
                self.assertEqual(code, 0)
                self.assertEqual(out['decision'], 'deny')

        for cmd in ('rm -rf ./dist', 'rm -rf build/out', 'rm /tmp/single_file.txt'):
            with self.subTest(allow=cmd):
                code, out, _ = run_policy(
                    {
                        'cwd': str(self.work),
                        'hookEventName': 'PreToolUse',
                        'toolCall': {
                            'name': 'run_command',
                            'args': {'CommandLine': cmd},
                        },
                    },
                    self.work,
                    ('--antigravity',),
                )
                self.assertEqual((code, out), (0, {'decision': 'allow'}))

    def test_protected_paths_and_custom_rules(self):
        (self.work / '.agents-guards.toml').write_text(
            '[protected_paths]\n'
            'deny_write = ["*.lock", "secrets/**"]\n'
            'allow_write = ["secrets/README.md"]\n\n'
            '[[rules]]\n'
            'id = "allow-safe-curl"\n'
            'action = "allow"\n'
            'match_command_regex = "^curl https://localhost"\n\n'
            '[[rules]]\n'
            'id = "deny-curl"\n'
            'action = "deny"\n'
            'match_command_regex = "\\\\bcurl\\\\b"\n'
            'reason = "curl disabled by repo policy"\n',
            encoding='utf-8',
        )
        code, out, _ = run_policy(
            {
                'cwd': str(self.work),
                'tool_name': 'Write',
                'tool_input': {'file_path': 'uv.lock', 'content': 'data'},
            },
            self.work,
        )
        self.assertEqual(out['hookSpecificOutput']['permissionDecision'], 'deny')

        code, out, _ = run_policy(
            {
                'cwd': str(self.work),
                'tool_name': 'Write',
                'tool_input': {'file_path': 'secrets/README.md', 'content': 'docs'},
            },
            self.work,
        )
        self.assertEqual((code, out), (0, None))

        code, out, _ = run_policy(
            {
                'cwd': str(self.work),
                'tool_name': 'Bash',
                'tool_input': {'command': 'curl https://localhost:8080/health'},
            },
            self.work,
        )
        self.assertEqual((code, out), (0, None))

        code, out, _ = run_policy(
            {
                'cwd': str(self.work),
                'tool_name': 'Bash',
                'tool_input': {'command': 'curl https://example.com'},
            },
            self.work,
        )
        self.assertEqual(out['hookSpecificOutput']['permissionDecision'], 'deny')
        self.assertIn(
            'curl disabled by repo policy',
            out['hookSpecificOutput']['permissionDecisionReason'],
        )

    def test_malformed_json_and_toml_fail_closed(self):
        code, out, _ = run_policy('{bad json', self.work, ('--pi',))
        self.assertEqual(code, 0)
        self.assertEqual(out['decision'], 'deny')

        (self.work / '.agents-guards.toml').write_text(
            'not = [valid toml', encoding='utf-8'
        )
        code, out, _ = run_policy(
            {
                'cwd': str(self.work),
                'tool_name': 'Bash',
                'tool_input': {'command': 'ls'},
            },
            self.work,
        )
        self.assertEqual(code, 0)
        self.assertEqual(out['hookSpecificOutput']['permissionDecision'], 'deny')

    def test_parent_traversal_and_single_star_glob_cannot_bypass_allowlists(self):
        aws_key = 'AKIA' + 'IOSFODNN7EXAMPLE'
        (self.work / '.agents-guards.toml').write_text(
            '[secrets]\n'
            'allow_paths = ["fixtures/*"]\n\n'
            '[protected_paths]\n'
            'deny_write = ["secrets/**", "public/**"]\n'
            'allow_write = ["public/*"]\n',
            encoding='utf-8',
        )
        for file_path, content in (
            ('fixtures/../secret.txt', aws_key),
            ('fixtures/nested/sample.txt', aws_key),
            ('public/../secrets/key.txt', 'data'),
            ('public/nested/note.txt', 'data'),
        ):
            with self.subTest(deny_path=file_path):
                code, out, _ = run_policy(
                    {
                        'cwd': str(self.work),
                        'tool_name': 'Write',
                        'tool_input': {'file_path': file_path, 'content': content},
                    },
                    self.work,
                )
                self.assertEqual(code, 0)
                self.assertEqual(
                    out['hookSpecificOutput']['permissionDecision'], 'deny'
                )

        for file_path, content in (
            ('fixtures/sample.txt', aws_key),
            ('public/ok.txt', 'data'),
        ):
            with self.subTest(allow_path=file_path):
                code, out, _ = run_policy(
                    {
                        'cwd': str(self.work),
                        'tool_name': 'Write',
                        'tool_input': {'file_path': file_path, 'content': content},
                    },
                    self.work,
                )
                self.assertEqual((code, out), (0, None))

    def test_subdirectory_cwd_evaluates_globs_against_git_root(self):
        subprocess.run(
            ['git', '-C', str(self.work), 'init', '-q'],
            check=True,
            capture_output=True,
        )
        (self.work / '.agents-guards.toml').write_text(
            '[protected_paths]\n'
            'deny_write = ["secrets/**"]\n'
            'allow_write = ["secrets/README.md"]\n\n'
            '[[rules]]\n'
            'id = "deny-infra"\n'
            'action = "deny"\n'
            'match_path_glob = "infra/**"\n'
            'reason = "infra protected"\n',
            encoding='utf-8',
        )
        subdir = self.work / 'apps' / 'web'
        subdir.mkdir(parents=True)

        for file_path in ('../../secrets/key.txt', '../../infra/main.tf'):
            with self.subTest(deny_from_subdir=file_path):
                code, out, _ = run_policy(
                    {
                        'cwd': str(subdir),
                        'tool_name': 'Write',
                        'tool_input': {'file_path': file_path, 'content': 'x'},
                    },
                    subdir,
                )
                self.assertEqual(code, 0)
                self.assertEqual(
                    out['hookSpecificOutput']['permissionDecision'], 'deny'
                )

        code, out, _ = run_policy(
            {
                'cwd': str(subdir),
                'tool_name': 'Write',
                'tool_input': {'file_path': '../../secrets/README.md', 'content': 'ok'},
            },
            subdir,
        )
        self.assertEqual((code, out), (0, None))

        code, out, _ = run_policy(
            {
                'cwd': str(subdir),
                'tool_name': 'Write',
                'tool_input': {'file_path': 'secrets/local.txt', 'content': 'ok'},
            },
            subdir,
        )
        self.assertEqual((code, out), (0, None))

    def test_destructive_rm_shell_wrappers_comments_subshells_and_unsafe_tokens(self):
        for cmd in (
            'echo ok # note\nrm -rf /',
            'sudo -u root rm -rf /',
            'sudo -D / rm -rf etc',
            'sudo --chdir=/ rm -rf etc',
            'env -u HOME rm -rf /',
            'env -S "rm -rf /"',
            'env --split-string="rm -rf /"',
            'env -S "rm -rf" /',
            'env -C / rm -rf etc',
            'env --chdir=/ rm -rf etc',
            'env -C ./dist rm -rf ../..',
            'timeout 10 rm -rf /',
            'if true; then rm -rf /; fi',
            '(rm -rf /)',
            'bash -c "rm -rf /"',
            'bash -o errexit -c "rm -rf /"',
            'bash +x -c "rm -rf /"',
            'sh -c "echo ok && rm -rf /"',
            'rm -rf ~root',
            'rm -rf $PWD',
            'rm -rf $(pwd)',
            'rm -rf `pwd`',
            'echo "unterminated',
        ):
            with self.subTest(deny=cmd):
                code, out, _ = run_policy(
                    {
                        'cwd': str(self.work),
                        'hookEventName': 'PreToolUse',
                        'toolCall': {
                            'name': 'run_command',
                            'args': {'CommandLine': cmd},
                        },
                    },
                    self.work,
                    ('--antigravity',),
                )
                self.assertEqual(code, 0)
                self.assertEqual(out['decision'], 'deny')

        for cmd in (
            'echo ok # note; rm -rf /\nls',
            'echo "ok # not a comment"',
            'env -C ./dist rm -rf tmp',
        ):
            with self.subTest(allow=cmd):
                code, out, _ = run_policy(
                    {
                        'cwd': str(self.work),
                        'hookEventName': 'PreToolUse',
                        'toolCall': {
                            'name': 'run_command',
                            'args': {'CommandLine': cmd},
                        },
                    },
                    self.work,
                    ('--antigravity',),
                )
                self.assertEqual((code, out), (0, {'decision': 'allow'}))

    def test_apply_patch_update_move_delete_and_leading_whitespace(self):
        (self.work / '.agents-guards.toml').write_text(
            '[protected_paths]\n'
            'deny_write = ["*.lock", "secrets/**"]\n\n'
            '[[rules]]\n'
            'id = "deny-infra"\n'
            'action = "deny"\n'
            'match_path_glob = "infra/**"\n'
            'reason = "infra protected"\n',
            encoding='utf-8',
        )
        patches = [
            (
                'update_protected',
                '*** Begin Patch\n*** Update File: secrets/key.txt\n@@\n+new\n*** End Patch\n',
            ),
            (
                'move_from_protected',
                '*** Begin Patch\n*** Update File: secrets/key.txt\n*** Move to: tmp.txt\n@@\n+new\n*** End Patch\n',
            ),
            (
                'move_to_protected',
                '*** Begin Patch\n*** Update File: tmp.txt\n*** Move to: secrets/key.txt\n@@\n+new\n*** End Patch\n',
            ),
            (
                'delete_protected',
                '*** Begin Patch\n*** Delete File: uv.lock\n*** End Patch\n',
            ),
            (
                'leading_whitespace_delete_rule',
                '\n  *** Begin Patch\n*** Delete File: infra/main.tf\n*** End Patch\n',
            ),
        ]
        for label, patch in patches:
            with self.subTest(patch=label):
                code, out, _ = run_policy(
                    {
                        'cwd': str(self.work),
                        'tool_name': 'apply_patch',
                        'tool_input': {'command': patch},
                    },
                    self.work,
                )
                self.assertEqual(code, 0)
                self.assertEqual(
                    out['hookSpecificOutput']['permissionDecision'], 'deny'
                )

    def test_invalid_rule_fields_and_invalid_regexes_fail_closed(self):
        invalid_configs = [
            (
                'rule_regex_int',
                '[[rules]]\naction = "deny"\nmatch_command_regex = 123\n',
                {
                    'cwd': str(self.work),
                    'tool_name': 'Bash',
                    'tool_input': {'command': 'ls'},
                },
            ),
            (
                'rule_id_int',
                '[[rules]]\nid = 42\naction = "deny"\nmatch_command_regex = "curl"\n',
                {
                    'cwd': str(self.work),
                    'tool_name': 'Bash',
                    'tool_input': {'command': 'ls'},
                },
            ),
            (
                'rule_bad_regex_on_write',
                '[[rules]]\naction = "deny"\nmatch_command_regex = "[unclosed"\n',
                {
                    'cwd': str(self.work),
                    'tool_name': 'Write',
                    'tool_input': {'file_path': 'a.txt', 'content': 'hi'},
                },
            ),
            (
                'secrets_bad_regex',
                '[secrets]\nextra_patterns = ["[unclosed"]\n',
                {
                    'cwd': str(self.work),
                    'tool_name': 'Write',
                    'tool_input': {'file_path': 'a.txt', 'content': 'hi'},
                },
            ),
        ]
        for label, toml_text, payload in invalid_configs:
            with self.subTest(case=label):
                (self.work / '.agents-guards.toml').write_text(
                    toml_text, encoding='utf-8'
                )
                code, out, _ = run_policy(payload, self.work)
                self.assertEqual(code, 0)
                self.assertEqual(
                    out['hookSpecificOutput']['permissionDecision'], 'deny'
                )

    def test_destructive_rm_command_substitutions_redirections_ansi_c_cd_and_wrappers(
        self,
    ):
        deny_cmds = (
            'echo $(rm -rf /)',
            'echo "$(rm -rf /)"',
            'true `rm -rf /`',
            'X=$(rm -rf /)',
            'echo `echo \\`rm -rf /\\``',
            'echo $(unterminated',
            "env -S 'echo $(rm -rf /)'",
            'echo ok > $(rm -rf /)',
            'echo $(cd / && rm -rf etc)',
            'cd / && rm -rf etc',
            'cd .. && rm -rf sibling',
            'pushd / && rm -rf etc',
            'popd && rm -rf tmp',
            'cd && rm -rf tmp',
            'cd - && rm -rf tmp',
            'cd * && rm -rf tmp',
            '</dev/null rm -rf /',
            '2>/dev/null rm -rf /',
            'rm>/dev/null -rf /',
            'rm -rf / &>/dev/null',
            'rm -rf ./tmp >',
            "$'rm' -rf /",
            "rm $'-rf' /",
            "rm -rf $'/'",
            "rm -rf $'\\x2f'",
            "rm -rf $'\\u002f'",
            "rm -rf $'\\057'",
            "echo $'unterminated",
            '/usr/bin/env rm -rf /',
            '/usr/bin/sudo rm -rf /',
            '/usr/bin/timeout 10 rm -rf /',
            '/usr/bin/nohup rm -rf /',
            'bash --rcfile /dev/null -c "rm -rf /"',
            'bash --init-file /dev/null -c "rm -rf /"',
            'bash --rcfile=/dev/null -c "rm -rf /"',
            "bash -c - 'rm -rf /'",
            "sh -c - 'rm -rf /'",
            "zsh -c - 'rm -rf /'",
            "bash -c + 'rm -rf /'",
            "bash + -c 'rm -rf /'",
            "sh -c + 'rm -rf /'",
            "sh + -c 'rm -rf /'",
            "bash -c + - 'rm -rf /'",
            "zsh -c + 'rm -rf /'",
            "bash -oc errexit 'rm -rf /'",
            "sh -oc errexit 'rm -rf /'",
            "bash -Oc errexit 'rm -rf /'",
            'while rm -rf /; do break; done',
            'until rm -rf /; do :; done',
            'time rm -rf /',
            'time -p rm -rf /',
            'exec rm -rf /',
            'exec -a x rm -rf /',
            'echo "$(case x in x) rm -rf / ;; esac)"',
            'echo "$(case x in (a|b) rm -rf / ;; esac)"',
            'echo "$(case x in @(a|b)) rm -rf / ;; esac)"',
            'echo "$(case x in a) ls ;& b) rm -rf / ;; esac)"',
            'echo "$(case x in a) ls ;;& b) rm -rf / ;; esac)"',
            'echo "$(case x in a) case y in y) rm -rf / ;; esac ;; esac)"',
            'echo "$(case x in a) rm -rf /\nesac)"',
            'echo "$(case x in a) ls)"',
            'echo "$(case x in ) ls ;; esac)"',
            'echo "$(case x bad in x) ls ;; esac)"',
            'echo "$(case x in a|) ls ;; esac)"',
            'echo "$(f() { case x in x) rm -rf / ;; esac; }; f)"',
            'echo "$(f() case x in x) rm -rf / ;; esac; f)"',
            'echo "$(f() if case x in x) rm -rf / ;; esac; then :; fi; f)"',
            'echo "$(function f { case x in x) rm -rf / ;; esac; }; f)"',
            'echo "$(time -p case x in x) rm -rf / ;; esac)"',
        )
        for cmd in deny_cmds:
            with self.subTest(deny=cmd):
                code, out, _ = run_policy(
                    {
                        'cwd': str(self.work),
                        'hookEventName': 'PreToolUse',
                        'toolCall': {
                            'name': 'run_command',
                            'args': {'CommandLine': cmd},
                        },
                    },
                    self.work,
                    ('--antigravity',),
                )
                self.assertEqual(code, 0)
                self.assertEqual(out['decision'], 'deny')

        allow_cmds = (
            'echo $(ls)',
            'echo $(cd / && ls) && rm -rf ./tmp',
            'cd sub && rm -rf tmp',
            'rm -rf ./tmp >/dev/null',
            'rm -rf ./tmp 2>&1',
            'rm -rf ./tmp &>/dev/null',
            "echo $'hello\\nworld'",
            "bash -c - 'ls'",
            "bash -c + 'ls'",
            "bash + -c 'ls'",
            "bash -oc errexit 'ls'",
            'exec ls',
            'time ls',
            'time -p ls',
            'echo "$(case x in x) ls ;; esac)"',
            'echo "$(case x in (a|b) ls ;; esac)"',
            'echo "$(case x in @(a|b)) ls ;; esac)"',
            'echo "$(case x in esac)"',
            'echo "$(echo case)"',
            'echo "$(echo $(ls))"',
            'echo "$(f() { case x in x) ls ;; esac; }; f)"',
            'echo "$(f() case x in x) ls ;; esac; f)"',
            'echo "$(function f { case x in x) ls ;; esac; }; f)"',
            'echo "$(function f() { case x in x) ls ;; esac; }; f)"',
            'echo "$(time -p case x in x) ls ;; esac)"',
        )
        for cmd in allow_cmds:
            with self.subTest(allow=cmd):
                code, out, _ = run_policy(
                    {
                        'cwd': str(self.work),
                        'hookEventName': 'PreToolUse',
                        'toolCall': {
                            'name': 'run_command',
                            'args': {'CommandLine': cmd},
                        },
                    },
                    self.work,
                    ('--antigravity',),
                )
                self.assertEqual((code, out), (0, {'decision': 'allow'}))

    def test_shell_depth_and_command_substitution_nesting_overflow_fail_closed(self):
        nested_bash = 'ls'
        for _ in range(12):
            nested_bash = f'bash -c {json.dumps(nested_bash)}'

        nested_subst = 'ls'
        for _ in range(22):
            nested_subst = f'$(echo {nested_subst})'

        overflow_cases = (
            ('shell_depth_overflow', nested_bash),
            ('command_substitution_nesting_overflow', f'echo {nested_subst}'),
        )
        for label, cmd in overflow_cases:
            with self.subTest(case=label):
                code, out, _ = run_policy(
                    {
                        'cwd': str(self.work),
                        'hookEventName': 'PreToolUse',
                        'toolCall': {
                            'name': 'run_command',
                            'args': {'CommandLine': cmd},
                        },
                    },
                    self.work,
                    ('--antigravity',),
                )
                self.assertEqual(code, 0)
                self.assertEqual(out['decision'], 'deny')

    def test_apply_patch_double_plus_added_line_scans_secrets(self):
        aws_key = 'AKIA' + 'IOSFODNN7EXAMPLE'
        for prefix in ('+', '++'):
            with self.subTest(prefix=prefix):
                patch = (
                    '*** Begin Patch\n'
                    '*** Add File: key.txt\n'
                    f'+{prefix}{aws_key}\n'
                    '*** End Patch\n'
                )
                code, out, err = run_policy(
                    {
                        'cwd': str(self.work),
                        'tool_name': 'apply_patch',
                        'tool_input': {'command': patch},
                    },
                    self.work,
                )
                self.assertEqual((code, err), (0, ''))
                output = out['hookSpecificOutput']
                self.assertEqual(output['permissionDecision'], 'deny')
                self.assertNotIn(aws_key, output['permissionDecisionReason'])


class PolicyPackageAndGitGuardsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.work = self.root / 'work'
        self.work.mkdir()
        self.env = dict(
            os.environ,
            AGENTS_METRICS='off',
            AGENTS_HOME=str(self.root / 'agents-home'),
            AGENTS_METRICS_MODULE='',
            GIT_AUTHOR_NAME='Test',
            GIT_AUTHOR_EMAIL='test@example.com',
            GIT_COMMITTER_NAME='Test',
            GIT_COMMITTER_EMAIL='test@example.com',
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM='1',
        )
        self.env.pop('LOCAL_GUARDS_HOOK_FORMAT', None)
        for key in PYTHON_PATH_ENV:
            self.env.pop(key, None)

    def git(self, *args, cwd=None):
        return subprocess.check_output(
            ['git', '-C', str(cwd or self.work), *args],
            env=self.env,
            text=True,
        ).strip()

    def init_repo(self, repo=None):
        target = repo or self.work
        target.mkdir(parents=True, exist_ok=True)
        self.git('init', '-q', '-b', 'main', cwd=target)
        (target / 'file.txt').write_text('initial\n', encoding='utf-8')
        self.git('add', 'file.txt', cwd=target)
        self.git('commit', '-q', '-m', 'Initial', cwd=target)
        self.git('branch', 'feature', cwd=target)

    def backup_refs(self, repo=None):
        out = self.git('for-each-ref', '--format=%(refname)', 'refs/backup', cwd=repo)
        return out.splitlines() if out else []

    def backup_reflogs(self, repo=None):
        out = self.git(
            'reflog',
            'show',
            '--format=%gs',
            '--grep-reflog=^local-guards: backup ',
            'HEAD',
            cwd=repo,
        )
        return out.splitlines() if out else []

    def test_git_push_submodule_rules_and_alias_rejection(self):
        self.init_repo()
        self.git('config', 'alias.publish', 'push')
        self.git('config', 'alias.status', '!git push origin main')

        with mock.patch.dict(os.environ, self.env, clear=True):
            for cmd in (
                'git push origin main',
                'git-receive-pack origin',
                'bash -c "git push origin main"',
                'eval "git push origin main"',
                'G=git; $G push origin main',
                'G=git; G=echo; $G push origin main',
                'git -c alias.p=push p origin main',
                'git publish',
                'git commit -m push',
                'git config alias.p push; git p',
            ):
                with self.subTest(deny=cmd):
                    self.assertIsNotNone(check_git_push(cmd, self.work))

            for cmd in (
                'git status',
                'git status --short; git log -1',
                'git config user.name',
                'echo "git push origin main"',
                "cat <<'EOF'\ngit push origin main\nEOF",
            ):
                with self.subTest(allow=cmd):
                    self.assertIsNone(check_git_push(cmd, self.work))

    def test_python_heredoc_exemption_and_stdlib_shadowing(self):
        edit_body = (
            "from pathlib import Path\n"
            "p = Path('notes.md')\n"
            "p.write_text(p.read_text().replace('a', 'b'))\n"
        )
        heredoc = "python3 - <<'PY'\n" + edit_body + 'PY'
        with mock.patch.dict(os.environ, self.env, clear=True):
            self.assertEqual(shell_suffix(heredoc, str(self.work)), '')
            self.assertEqual(
                shell_suffix(heredoc + '\ngit diff --check', str(self.work)),
                'git diff --check',
            )
            self.assertIsNone(
                shell_suffix(heredoc + '\ngit push origin main', str(self.work))
            )
            self.assertIsNone(check_git_push(heredoc + '\ngit diff --check', self.work))
            self.assertIsNotNone(
                check_git_push(heredoc + '\ngit push origin main', self.work)
            )

            exec_heredoc = (
                "python3 - <<'PY'\nimport subprocess\n"
                "subprocess.run(['git', 'push', 'origin', 'main'])\nPY"
            )
            self.assertIsNone(shell_suffix(exec_heredoc, str(self.work)))
            self.assertIsNotNone(check_git_push(exec_heredoc, self.work))

            (self.work / 'math.py').write_text('# shadow\n', encoding='utf-8')
            self.assertTrue(stdlib_can_be_shadowed(str(self.work)))
            with mock.patch.object(sys, 'stdlib_module_names', (), create=True):
                self.assertTrue(stdlib_can_be_shadowed(str(self.work)))
            self.assertIsNone(shell_suffix(heredoc, str(self.work)))
            self.assertIsNotNone(
                check_git_push(heredoc + '\ngit diff --check', self.work)
            )

            (self.work / 'math.py').unlink()
            with mock.patch.dict(os.environ, {'PYTHONPATH': str(self.work)}):
                self.assertTrue(stdlib_can_be_shadowed(str(self.work)))

    def test_git_backup_submodule_creates_refs_reflogs_and_checks_errors(self):
        self.init_repo()
        main_sha = self.git('rev-parse', 'main')
        feature_sha = self.git('rev-parse', 'feature')

        with mock.patch.dict(os.environ, self.env, clear=True):
            self.assertIsNone(check_git_backup('git merge feature', self.work))
            refs = self.backup_refs()
            self.assertEqual(len(refs), 1)
            self.assertRegex(refs[0], r'^refs/backup/main-\d{8}-\d{6}$')
            self.assertEqual(self.git('rev-parse', refs[0]), main_sha)
            self.assertEqual(
                self.backup_reflogs(), [f'local-guards: backup main {main_sha}']
            )

            self.assertIsNone(
                check_git_backup('git checkout feature && git merge main', self.work)
            )
            self.assertEqual(
                self.backup_reflogs()[0], f'local-guards: backup feature {feature_sha}'
            )

            other = self.root / 'other'
            self.init_repo(other)
            other_sha = self.git('rev-parse', 'main', cwd=other)
            self.assertIsNone(
                check_git_backup('git -C ../other branch -D feature', self.work)
            )
            self.assertEqual(
                self.backup_reflogs(other),
                [f'local-guards: backup feature {other_sha}'],
            )

            self.git('update-ref', 'refs/remotes/origin/topic', main_sha)
            self.assertIsNotNone(
                check_git_backup('git branch -rM origin/topic origin/new', self.work)
            )
            self.assertIsNotNone(
                check_git_backup('git -C /missing/repo merge feature', self.work)
            )

            head_log = self.work / '.git' / 'logs' / 'HEAD'
            head_log.unlink()
            head_log.mkdir()
            (head_log / 'block').write_text('busy\n', encoding='utf-8')
            deny = check_git_backup('git merge feature', self.work)
            self.assertIsNotNone(deny)
            self.assertIn('reflog write', deny)

    def test_metrics_submodule_discovery_prefers_highest_numeric_version(self):
        cache_root = self.root / 'cache' / 'phil0v'
        scripts = cache_root / 'local-guards' / '0.4.0' / 'scripts'
        scripts.mkdir(parents=True)

        for version in ('0.2.0', '0.10.0', '0.9.0', 'preview'):
            log = self.root / f'{version}.log'
            target = cache_root / 'usage-metrics' / version / 'scripts' / 'metrics.py'
            target.parent.mkdir(parents=True)
            target.write_text(
                'import json\n'
                f'LOG = {str(log)!r}\n'
                'def record(*args, **kwargs):\n'
                "    with open(LOG, 'a', encoding='utf-8') as fh:\n"
                '        fh.write(json.dumps({"args": list(args), "kwargs": kwargs}) + "\\n")\n',
                encoding='utf-8',
            )

        with mock.patch.dict(
            os.environ,
            {'AGENTS_METRICS_MODULE': '', 'AGENTS_HOME': str(self.root / 'home')},
        ):
            os.environ.pop('AGENTS_METRICS', None)
            mod = metrics_recorder(scripts_dir=scripts)
            self.assertIsNotNone(mod)
            record_metric('ok', 0.0, outcome='allow', scripts_dir=scripts)

        self.assertTrue((self.root / '0.10.0.log').is_file())
        self.assertFalse((self.root / '0.9.0.log').exists())
        self.assertFalse((self.root / 'preview.log').exists())

    def test_policy_guard_enables_git_guards_and_runs_deny_checks_before_backup(self):
        self.init_repo()
        (self.work / '.agents-guards.toml').write_text(
            '[[rules]]\n'
            'id = "deny-curl"\n'
            'action = "deny"\n'
            'match_command_regex = "\\\\bcurl\\\\b"\n'
            'reason = "curl disabled"\n',
            encoding='utf-8',
        )

        code, out, err = run_policy(
            {
                'cwd': str(self.work),
                'tool_name': 'Bash',
                'tool_input': {'command': 'git push origin main'},
            },
            self.work,
            env=self.env,
        )
        self.assertEqual((code, err), (0, ''))
        self.assertEqual(out['hookSpecificOutput']['permissionDecision'], 'deny')
        self.assertEqual(self.backup_refs(), [])

        for label, cmd in (
            ('destructive_rm', 'git merge feature && rm -rf /'),
            ('custom_rule', 'git merge feature && curl https://example.com'),
            ('git_push', 'git merge feature && git push origin main'),
            ('missing_repo', 'git -C /missing/repo merge feature'),
        ):
            with self.subTest(deny_before_backup=label):
                code, out, err = run_policy(
                    {
                        'cwd': str(self.work),
                        'hookEventName': 'PreToolUse',
                        'toolCall': {
                            'name': 'run_command',
                            'args': {'CommandLine': cmd},
                        },
                    },
                    self.work,
                    ('--antigravity',),
                    env=self.env,
                )
                self.assertEqual((code, err), (0, ''))
                self.assertEqual(out['decision'], 'deny')
                self.assertEqual(self.backup_refs(), [])
                self.assertEqual(self.backup_reflogs(), [])

        code, out, err = run_policy(
            {
                'cwd': str(self.work),
                'hookEventName': 'PreToolUse',
                'toolCall': {
                    'name': 'run_command',
                    'args': {'CommandLine': 'git merge feature'},
                },
            },
            self.work,
            ('--antigravity',),
            env=self.env,
        )
        self.assertEqual((code, out, err), (0, {'decision': 'allow'}, ''))
        main_sha = self.git('rev-parse', 'main')
        self.assertEqual(len(self.backup_refs()), 1)
        self.assertEqual(
            self.backup_reflogs(), [f'local-guards: backup main {main_sha}']
        )

        with mock.patch.dict(os.environ, self.env, clear=False):
            result = evaluate_policy(
                {
                    'cwd': str(self.work),
                    'tool_name': 'Bash',
                    'tool_input': {'command': 'git merge feature'},
                },
            )
        self.assertIsNone(result)
        self.assertEqual(len(self.backup_refs()), 2)

    def test_deeply_nested_command_substitution_fails_closed(self):
        self.init_repo()
        (self.work / '.agents-guards.toml').write_text(
            '[destructive_rm]\nenabled = false\n', encoding='utf-8'
        )
        nested = ('$(echo ' * 500) + 'git push' + (')' * 500)
        with mock.patch.dict(os.environ, self.env, clear=True):
            push_reason = check_git_push(nested, self.work)
            backup_reason = check_git_backup(
                ('$(echo ' * 500) + 'git merge main' + (')' * 500), self.work
            )
            policy_reason = evaluate_policy(
                {
                    'cwd': str(self.work),
                    'tool_name': 'Bash',
                    'tool_input': {'command': nested},
                }
            )
        expected = 'the git subcommand could not be parsed; run it in its plain form'
        self.assertEqual(push_reason, expected)
        self.assertEqual(backup_reason, expected)
        self.assertEqual(policy_reason, expected)

    def test_home_prefixed_variables_remain_expanded_and_are_denied(self):
        self.init_repo()
        with mock.patch.dict(os.environ, self.env, clear=True):
            for cmd in (
                'HOME_CMD=git; $HOME_CMD push',
                'git $HOME_SUBCMD',
            ):
                with self.subTest(push=cmd):
                    self.assertIsNotNone(check_git_push(cmd, self.work))
                with self.subTest(policy=cmd):
                    self.assertIsNotNone(
                        evaluate_policy(
                            {
                                'cwd': str(self.work),
                                'tool_name': 'Bash',
                                'tool_input': {'command': cmd},
                            }
                        )
                    )
            self.assertIsNotNone(check_git_backup('git $HOME_SUBCMD', self.work))

    def test_redirect_glued_ampersand_operators_do_not_bypass_git_guards(self):
        self.init_repo()
        non_repo = self.root / 'non-repo'
        non_repo.mkdir()

        with mock.patch.dict(os.environ, self.env, clear=True):
            for cmd in (
                'true >/dev/null&&git push origin main',
                'true >/dev/null&git push origin main',
                'true 2>&1&&git push origin main',
                'true 2>&1&git push origin main',
                'true </dev/null&&git push origin main',
            ):
                with self.subTest(push_deny=cmd):
                    self.assertIsNotNone(check_git_push(cmd, self.work))

            for cmd in (
                'true >/dev/null&&git merge feature',
                'true >/dev/null&git merge feature',
                'true 2>&1&&git merge feature',
                'true 2>&1&git merge feature',
            ):
                with self.subTest(backup_deny=cmd):
                    self.assertIsNotNone(check_git_backup(cmd, non_repo))

            for cmd in (
                'true >/dev/null&&git merge feature',
                'true >/dev/null&git merge feature',
            ):
                with self.subTest(backup_created=cmd):
                    before = len(self.backup_refs())
                    self.assertIsNone(check_git_backup(cmd, self.work))
                    self.assertEqual(len(self.backup_refs()), before + 1)

            for cmd in (
                'git status 2>&1',
                'git status >/dev/null 2>&1',
                'git status <&0',
            ):
                with self.subTest(fd_dup_allow=cmd):
                    self.assertIsNone(check_git_push(cmd, self.work))

    def test_metrics_discovery_skips_non_file_highest_version_and_falls_back(self):
        cache_root = self.root / 'cache-broken' / 'phil0v'
        scripts = cache_root / 'local-guards' / '0.4.0' / 'scripts'
        scripts.mkdir(parents=True)

        broken_highest = (
            cache_root / 'usage-metrics' / '0.11.0' / 'scripts' / 'metrics.py'
        )
        broken_highest.mkdir(parents=True)

        valid_lower = cache_root / 'usage-metrics' / '0.9.0' / 'scripts' / 'metrics.py'
        valid_lower.parent.mkdir(parents=True)
        valid_lower.write_text('VERSION = "0.9.0"\n', encoding='utf-8')

        home_root = self.root / 'fallback-home'
        home_metrics = (
            home_root / 'plugins' / 'usage-metrics' / 'scripts' / 'metrics.py'
        )
        home_metrics.parent.mkdir(parents=True)
        home_metrics.write_text('VERSION = "home"\n', encoding='utf-8')

        with mock.patch.dict(
            os.environ,
            {'AGENTS_METRICS_MODULE': '', 'AGENTS_HOME': str(home_root)},
        ):
            mod = metrics_recorder(scripts_dir=scripts)
            self.assertIsNotNone(mod)
            self.assertEqual(mod.VERSION, '0.9.0')

            valid_lower.unlink()
            valid_lower.symlink_to(self.root / 'does-not-exist')
            fallback_mod = metrics_recorder(scripts_dir=scripts)
            self.assertIsNotNone(fallback_mod)
            self.assertEqual(fallback_mod.VERSION, 'home')


if __name__ == '__main__':
    unittest.main()
