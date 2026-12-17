import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SKILL_DIR = Path(__file__).resolve().parents[1] / 'skills' / 'code-reviewer'
SCRIPT = SKILL_DIR / 'scripts' / 'standards-slice.py'


def load_slice_module():
    spec = importlib.util.spec_from_file_location('standards_slice', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules['standards_slice'] = module
    spec.loader.exec_module(module)
    return module


def run_slice(args, script_path=SCRIPT):
    proc = subprocess.run(
        [sys.executable, str(script_path), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15,
    )
    return proc.returncode, proc.stdout, proc.stderr


class StandardsSliceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.repo = self.root / 'repo'
        self.repo.mkdir()

    def write(self, rel, content):
        target = self.repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding='utf-8')
        return target

    def test_selects_standards_by_stack_and_detects_signals(self):
        self.write('AGENTS.md', '# Rules\n')
        self.write(
            'src/app.py',
            'import subprocess\n\nasync def run():\n    try:\n        return 1\n    except ValueError:\n        return 0\n',
        )
        self.write('tests/test_app.py', 'def test_ok():\n    assert True\n')
        self.write(
            'web/App.tsx',
            'export function App() { const [x, setX] = useState(0); return null; }\n',
        )

        code, out, err = run_slice(
            [
                '--repo',
                str(self.repo),
                '--format',
                'json',
                'src/app.py',
                'tests/test_app.py',
                'web/App.tsx',
            ]
        )
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertEqual(
            data['selected_standards'],
            [
                'python.md',
                'frontend.md',
                'test-quality.md',
                'code-design.md',
                'code-style.md',
            ],
        )
        self.assertEqual(data['signals'], ['async', 'errors', 'security', 'state'])
        self.assertEqual(data['repo_rules'], ['AGENTS.md'])
        self.assertTrue(data['sections'])

    def test_golang_symfony_agent_config_and_docs_only_selection(self):
        self.write('main.go', 'package main\nfunc main() {}\n')
        code, out, _ = run_slice(
            ['--repo', str(self.repo), '--format', 'json', 'main.go']
        )
        self.assertEqual(code, 0)
        self.assertIn('golang.md', json.loads(out)['selected_standards'])

        self.write('src/Service.java', 'public class Service {}\n')
        self.write('src/Handler.kt', 'class Handler {}\n')
        self.write('src/HandlerTest.kt', 'class HandlerTest {}\n')
        self.write('pom.xml', '<project/>\n')
        self.write('build.gradle.kts', 'plugins {}\n')
        for rel, expected in (
            ('src/Service.java', {'jvm.md', 'code-design.md', 'code-style.md'}),
            ('src/Handler.kt', {'jvm.md', 'code-design.md', 'code-style.md'}),
            (
                'src/HandlerTest.kt',
                {'jvm.md', 'test-quality.md', 'code-design.md', 'code-style.md'},
            ),
            ('pom.xml', {'jvm.md'}),
            ('build.gradle.kts', {'jvm.md', 'code-design.md', 'code-style.md'}),
        ):
            with self.subTest(path=rel):
                code, out, err = run_slice(
                    ['--repo', str(self.repo), '--format', 'json', rel]
                )
                self.assertEqual(code, 0, err)
                self.assertEqual(set(json.loads(out)['selected_standards']), expected)

        self.write(
            'composer.json', '{"require": {"symfony/framework-bundle": "^7.0"}}\n'
        )
        code, out, _ = run_slice(
            ['--repo', str(self.repo), '--format', 'json', 'composer.json']
        )
        self.assertEqual(code, 0)
        self.assertIn('symfony.md', json.loads(out)['selected_standards'])

        self.write('skills/demo/SKILL.md', '---\nname: demo\n---\n')
        code, out, _ = run_slice(
            ['--repo', str(self.repo), '--format', 'json', 'skills/demo/SKILL.md']
        )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)['selected_standards'], ['agent-config.md'])

        self.write('README.md', '# Docs\n')
        code, out, _ = run_slice(
            ['--repo', str(self.repo), '--format', 'json', 'README.md']
        )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)['selected_standards'], [])

    def test_jvm_tokens_produce_async_http_and_sql_signals(self):
        self.write(
            'src/main/kotlin/OrderApi.kt',
            'package app\n'
            '@RestController\n'
            'class OrderApi(private val repo: OrderRepo) {\n'
            '    @Query("select o from Order o")\n'
            '    suspend fun orders(): List<Order> = repo.all()\n'
            '}\n',
        )

        code, out, err = run_slice(
            [
                '--repo',
                str(self.repo),
                '--format',
                'json',
                'src/main/kotlin/OrderApi.kt',
            ]
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)['signals'], ['async', 'http', 'sql'])

    def test_budget_truncation_and_standalone_relocation(self):
        self.write('src/worker.py', 'async def work():\n    await step()\n')
        relocated = self.root / 'code-reviewer'
        shutil.copytree(SKILL_DIR, relocated)
        rel_script = relocated / 'scripts' / 'standards-slice.py'

        code, text_out, err = run_slice(
            ['--repo', str(self.repo), '--max-bytes', '450', 'src/worker.py'],
            script_path=rel_script,
        )
        self.assertEqual(code, 0, err)
        self.assertIn(
            'selected_standards: python.md, code-design.md, code-style.md', text_out
        )
        self.assertIn('... truncated to max-bytes', text_out)

    def test_rejects_path_outside_repo(self):
        outside = self.root / 'outside.py'
        outside.write_text('x = 1\n', encoding='utf-8')
        code, _, _ = run_slice(['--repo', str(self.repo), str(outside)])
        self.assertEqual(code, 2)

    def test_files_from_valid_and_invalid(self):
        self.write('src/app.py', 'def run():\n    return 1\n')
        valid = self.root / 'files.json'
        valid.write_text(json.dumps(['src/app.py']), encoding='utf-8')
        code, out, err = run_slice(
            ['--repo', str(self.repo), '--files-from', str(valid), '--format', 'json']
        )
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertEqual(data['files'], ['src/app.py'])
        self.assertIn('python.md', data['selected_standards'])

        bad_json = self.root / 'bad.json'
        bad_json.write_text('{broken', encoding='utf-8')
        non_list = self.root / 'non_list.json'
        non_list.write_text('{"files": ["src/app.py"]}', encoding='utf-8')
        non_str = self.root / 'non_str.json'
        non_str.write_text('[123]', encoding='utf-8')
        for listing in (bad_json, non_list, non_str):
            with self.subTest(listing=listing.name):
                bad_code, _, bad_err = run_slice(
                    ['--repo', str(self.repo), '--files-from', str(listing)]
                )
                self.assertEqual(bad_code, 2)
                self.assertIn('error', json.loads(bad_err))

    def test_invalid_arguments_and_non_directory_repo_exit_2(self):
        self.write('src/app.py', 'x = 1\n')
        regular_file = self.root / 'not-a-dir.txt'
        regular_file.write_text('x\n', encoding='utf-8')

        for args in (
            ['--repo', str(self.repo), '--max-bytes', '0', 'src/app.py'],
            ['--repo', str(self.repo)],
            ['--repo', str(regular_file), str(regular_file)],
            ['--repo', str(regular_file), 'src/app.py'],
        ):
            with self.subTest(args=args):
                code, _, err = run_slice(args)
                self.assertEqual(code, 2)
                self.assertIn('error', json.loads(err))

    def test_parse_sections_ignores_headings_in_fenced_blocks(self):
        mod = load_slice_module()
        markdown = (
            '# Title\n\n'
            'Intro line.\n\n'
            '```markdown\n'
            '## Fake Backtick Heading\n'
            '```\n\n'
            '## Real Section\n\n'
            'Body line.\n\n'
            '~~~\n'
            '## Fake Tilde Heading\n'
            '~~~\n'
        )
        sections = mod.parse_sections(markdown)
        self.assertEqual(
            [heading for heading, _ in sections], ['Overview', 'Real Section']
        )
        self.assertIn('## Fake Backtick Heading', sections[0][1])
        self.assertIn('## Fake Tilde Heading', sections[1][1])

    def test_rules_index_boosts_priority_of_indexed_sections(self):
        self.write('src/app.py', 'x = 1\n')
        std_dir = self.root / 'custom_standards'
        std_dir.mkdir()
        (std_dir / 'python.md').write_text(
            '## Alpha\n\nPlain text.\n\n## Zeta\n\nPlain rule text.\n',
            encoding='utf-8',
        )

        code_no_idx, out_no_idx, err_no_idx = run_slice(
            [
                '--repo',
                str(self.repo),
                '--standards-dir',
                str(std_dir),
                '--format',
                'json',
                'src/app.py',
            ]
        )
        self.assertEqual(code_no_idx, 0, err_no_idx)
        headings_no_idx = [sec['heading'] for sec in json.loads(out_no_idx)['sections']]
        self.assertEqual(headings_no_idx, ['Alpha', 'Zeta'])

        (std_dir / 'rules-index.json').write_text(
            json.dumps(
                {
                    'python.md': [
                        {'heading': 'Alpha', 'rule_ids': [], 'bytes': 11},
                        {'heading': 'Zeta', 'rule_ids': ['PY-TYPES-1'], 'bytes': 16},
                    ]
                }
            ),
            encoding='utf-8',
        )
        code_idx, out_idx, err_idx = run_slice(
            [
                '--repo',
                str(self.repo),
                '--standards-dir',
                str(std_dir),
                '--format',
                'json',
                'src/app.py',
            ]
        )
        self.assertEqual(code_idx, 0, err_idx)
        sections_idx = json.loads(out_idx)['sections']
        self.assertEqual([sec['heading'] for sec in sections_idx], ['Zeta', 'Alpha'])
        self.assertEqual(sections_idx[0]['priority'], 1)
        self.assertEqual(sections_idx[1]['priority'], 0)


if __name__ == '__main__':
    unittest.main()
