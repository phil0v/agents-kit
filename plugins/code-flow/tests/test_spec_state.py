import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / 'skills'
    / 'spec-flow'
    / 'scripts'
    / 'spec_state.py'
)


def run_cli(*args):
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), *map(str, args)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    return proc.returncode, json.loads(proc.stdout)


class SpecStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state_file = Path(self.tmp.name) / 'spec-state.json'

    def test_init_record_task_check_and_show_roundtrip(self):
        code, init_out = run_cli(
            'init',
            '--state-file',
            self.state_file,
            '--change',
            'add-feature',
            '--tasks',
            json.dumps(['1.1', '1.2']),
        )
        self.assertEqual(code, 0)
        self.assertEqual(init_out['pending_tasks'], ['1.1', '1.2'])

        code, task_out = run_cli(
            'record-task',
            '--state-file',
            self.state_file,
            '--task-id',
            '1.1',
            '--status',
            'done',
            '--files',
            json.dumps(['src/app.py']),
            '--notes',
            'implemented handler',
        )
        self.assertEqual(code, 0)
        self.assertEqual(task_out['pending_tasks'], ['1.2'])
        self.assertEqual(task_out['counts_by_status']['done'], 1)

        code, chk_out = run_cli(
            'record-check',
            '--state-file',
            self.state_file,
            '--command',
            json.dumps(['pytest', '-q']),
            '--exit-status',
            '0',
            '--log-path',
            '/tmp/pytest.log',
        )
        self.assertEqual(code, 0)
        self.assertEqual(chk_out['check_count'], 1)
        self.assertEqual(chk_out['failed_check_count'], 0)

        code, show_out = run_cli('show', '--state-file', self.state_file)
        self.assertEqual(code, 0)
        self.assertEqual(show_out['state']['change'], 'add-feature')
        self.assertEqual(show_out['state']['tasks']['1.1']['files'], ['src/app.py'])
        self.assertEqual(show_out['state']['checks'][0]['command'], ['pytest', '-q'])

    def test_invalid_inputs_return_exit_two_with_json_error(self):
        code, err = run_cli('show', '--state-file', self.state_file)
        self.assertEqual(code, 2)
        self.assertIn('error', err)

        code, _ = run_cli('init', '--state-file', self.state_file, '--change', 'c')
        self.assertEqual(code, 0)
        code, err2 = run_cli(
            'record-check',
            '--state-file',
            self.state_file,
            '--command',
            'pytest',
            '--exit-status',
            '-1',
        )
        self.assertEqual(code, 2)
        self.assertIn('error', err2)

        for raw_tasks in (
            json.dumps([{'id': ''}]),
            json.dumps([{'id': '   '}]),
        ):
            with self.subTest(raw_tasks=raw_tasks):
                code3, err3 = run_cli(
                    'init',
                    '--state-file',
                    self.state_file,
                    '--change',
                    'c',
                    '--tasks',
                    raw_tasks,
                )
                self.assertEqual(code3, 2)
                self.assertIn('error', err3)


if __name__ == '__main__':
    unittest.main()
