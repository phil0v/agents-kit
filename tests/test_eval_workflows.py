import json
import subprocess
import sys
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'tools' / 'eval-workflows.py'


class EvalWorkflowsTests(unittest.TestCase):
    def test_eval_workflows_json_passes_all_scenarios_with_perfect_guard_scores(self):
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), '--json'],
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data['failed'], 0)
        self.assertGreaterEqual(data['total'], 6)
        by_name = {s['scenario']: s for s in data['scenarios']}
        for name in ('guard_secret_precision_recall', 'guard_rm_precision_recall'):
            self.assertEqual(by_name[name]['precision'], 1.0)
            self.assertEqual(by_name[name]['recall'], 1.0)


if __name__ == '__main__':
    unittest.main()
