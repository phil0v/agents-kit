import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'policy-guard.py'


def run_policy(payload, cwd):
    env = dict(
        os.environ,
        AGENTS_HOME=str(Path(cwd) / '.no-agents-home'),
        AGENTS_METRICS='off',
    )
    env.pop('LOCAL_GUARDS_HOOK_FORMAT', None)
    proc = subprocess.run(
        [sys.executable, str(SCRIPT)],
        cwd=cwd,
        env=env,
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        timeout=10,
    )
    out = json.loads(proc.stdout) if proc.stdout.strip() else None
    return proc.returncode, out


def decision(out):
    if out is None:
        return 'allow', None
    if 'hookSpecificOutput' in out:
        spec = out['hookSpecificOutput']
        return spec['permissionDecision'], spec.get('permissionDecisionReason')
    return out['decision'], out.get('reason')


class EditFreshnessTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name).resolve()
        (self.work / 'src.txt').write_text('alpha\nbeta\n', encoding='utf-8')
        (self.work / 'repeat.txt').write_text('x = 1\ny = 2\nx = 1\n', encoding='utf-8')

    def claude_edit(self, path, old_string, replace_all=None, new_string='gamma\n'):
        tool_input = {
            'file_path': path,
            'old_string': old_string,
            'new_string': new_string,
        }
        if replace_all is not None:
            tool_input['replace_all'] = replace_all
        return {'cwd': str(self.work), 'tool_name': 'Edit', 'tool_input': tool_input}

    def assert_decision(self, payload, expected, reason_part=None):
        code, out = run_policy(payload, self.work)
        self.assertEqual(code, 0)
        actual, reason = decision(out)
        self.assertEqual(actual, expected)
        if reason_part is not None:
            self.assertIn(reason_part, reason)
        return reason

    def test_single_match_is_allowed(self):
        self.assert_decision(self.claude_edit('src.txt', 'beta\n'), 'allow')

    def test_zero_matches_is_denied_as_stale_with_the_path(self):
        reason = self.assert_decision(
            self.claude_edit('src.txt', 'missing\n'), 'deny', 'stale edit target'
        )
        self.assertTrue(reason.startswith('local-guards: '))
        self.assertIn('read src.txt first', reason)

    def test_multiple_matches_are_denied_with_the_count_and_remedy(self):
        reason = self.assert_decision(
            self.claude_edit('repeat.txt', 'x = 1\n'), 'deny', 'ambiguous edit target'
        )
        self.assertIn('2 matches', reason)
        self.assertIn('replace_all', reason)

    def test_multiple_matches_with_replace_all_are_allowed(self):
        self.assert_decision(
            self.claude_edit('repeat.txt', 'x = 1\n', replace_all=True), 'allow'
        )

    def test_empty_old_string_is_allowed(self):
        self.assert_decision(self.claude_edit('src.txt', ''), 'allow')

    def test_missing_file_is_allowed(self):
        self.assert_decision(self.claude_edit('absent.txt', 'beta\n'), 'allow')

    def test_absolute_path_is_checked_too(self):
        target = self.work / 'repeat.txt'
        payload = self.claude_edit(str(target), 'x = 1\n')
        self.assert_decision(payload, 'deny', 'ambiguous edit target')

    def test_non_edit_actions_are_unchanged(self):
        write = {
            'cwd': str(self.work),
            'tool_name': 'Write',
            'tool_input': {'file_path': 'src.txt', 'content': 'nothing\n'},
        }
        self.assert_decision(write, 'allow')

    def test_antigravity_edit_targets_are_checked(self):
        def edit_file(edits):
            return {
                'cwd': str(self.work),
                'hookEventName': 'PreToolUse',
                'toolCall': {
                    'name': 'edit_file',
                    'args': {'Path': 'repeat.txt', 'Edits': edits},
                },
            }

        self.assert_decision(
            edit_file([{'Target': 'x = 1\n', 'Replacement': 'x = 2\n'}]),
            'deny',
            'ambiguous edit target',
        )
        self.assert_decision(
            edit_file([{'Target': 'y = 2\n', 'Replacement': 'y = 3\n'}]), 'allow'
        )
        self.assert_decision(edit_file([{'Replacement': 'y = 3\n'}]), 'allow')

    def test_pi_edit_targets_are_checked(self):
        def edit(old_text):
            return {
                'cwd': str(self.work),
                'toolName': 'edit',
                'input': {'path': 'src.txt', 'oldText': old_text, 'newText': 'gamma\n'},
            }

        self.assert_decision(edit('beta\n'), 'allow')
        self.assert_decision(edit('missing\n'), 'deny', 'stale edit target')

    def test_crlf_file_with_multiline_lf_old_string_is_allowed(self):
        (self.work / 'crlf.txt').write_bytes(b'alpha\r\nbeta\r\ngamma\r\n')
        self.assert_decision(self.claude_edit('crlf.txt', 'alpha\nbeta\n'), 'allow')

    def test_curly_quote_file_with_straight_quote_old_string_is_allowed(self):
        (self.work / 'quotes.txt').write_text(
            'say “hello” and ‘bye’\n', encoding='utf-8'
        )
        self.assert_decision(
            self.claude_edit('quotes.txt', 'say "hello" and \'bye\''), 'allow'
        )

    def test_normalized_matches_keep_the_ambiguity_rule(self):
        (self.work / 'crlf.txt').write_bytes(b'x = 1\r\ny = 2\r\nx = 1\r\ny = 2\r\n')
        self.assert_decision(
            self.claude_edit('crlf.txt', 'x = 1\ny = 2\n'),
            'deny',
            'ambiguous edit target',
        )

    def test_stale_text_in_crlf_file_is_still_denied(self):
        (self.work / 'crlf.txt').write_bytes(b'alpha\r\nbeta\r\n')
        self.assert_decision(
            self.claude_edit('crlf.txt', 'alpha\nmissing\n'),
            'deny',
            'stale edit target',
        )

    def test_undecodable_file_with_no_raw_match_is_allowed(self):
        (self.work / 'utf16.txt').write_bytes(
            b'\xff\xfe' + 'alpha\nbeta\n'.encode('utf-16-le')
        )
        self.assert_decision(self.claude_edit('utf16.txt', 'beta\n'), 'allow')

    def test_secret_deny_takes_precedence_over_stale_target(self):
        token = 'ghp_' + ('a' * 36)
        payload = self.claude_edit('src.txt', 'missing\n', new_string=f'k = "{token}"')
        reason = self.assert_decision(payload, 'deny')
        self.assertIn('potential secret', reason)
        self.assertNotIn('stale edit target', reason)


if __name__ == '__main__':
    unittest.main()
