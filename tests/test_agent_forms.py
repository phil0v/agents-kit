import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import (
    FLOW_PACKAGE,
    FORMS_PACKAGE,
    HARNESSES,
    ROLES,
    SYNC_AGENTS,
    copy_repository,
    load_role,
    load_script_module,
    split_frontmatter,
    split_list_frontmatter,
)


class AgentFormsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.roles = {
            path.stem: load_role(path) for path in sorted(ROLES.glob('*.toml'))
        }
        cls.harnesses = json.loads(
            (HARNESSES / 'mapping.json').read_text(encoding='utf-8')
        )
        cls.form_fields = load_script_module(
            SYNC_AGENTS, 'sync_agents_script'
        ).FORM_FIELDS

    def parse_form(self, path):
        frontmatter, body = split_frontmatter(path)
        return frontmatter, body.strip('\n')

    def forms(self, harness):
        return {path.stem: path for path in sorted((HARNESSES / harness).glob('*.md'))}

    def test_every_role_has_a_form_in_every_registry_backed_harness(self):
        for harness in self.form_fields:
            with self.subTest(harness=harness):
                self.assertEqual(set(self.forms(harness)), set(self.roles))

    def test_frontmatter_follows_the_harness_mapping(self):
        for harness, effort_field in (('claude', 'effort'), ('pi', 'thinking')):
            config = self.harnesses[harness]
            forms = self.forms(harness)
            for name, role in self.roles.items():
                with self.subTest(harness=harness, role=name):
                    frontmatter, _ = self.parse_form(forms[name])
                    self.assertEqual(frontmatter['name'], f'"{name}"')
                    self.assertEqual(
                        json.loads(frontmatter['description']), role['description']
                    )
                    expected_tools = ', '.join(
                        config['tool_names'][tool] for tool in role['tools']
                    )
                    self.assertEqual(frontmatter['tools'], expected_tools)
                    self.assertEqual(
                        json.loads(frontmatter[effort_field]),
                        config['roles'][name]['effort'],
                    )
                    for key, value in config.get('frontmatter_defaults', {}).items():
                        self.assertEqual(frontmatter[key], 'true' if value else 'false')

    def roles_by_model(self, harness, pinned):
        return {
            name: entry['model']
            for name, entry in self.harnesses[harness]['roles'].items()
            if (entry['model'] != 'runtime-default') is pinned
        }

    def test_pinned_model_forms_carry_the_mapping_model(self):
        checked = 0
        for harness in ('claude', 'pi'):
            forms = self.forms(harness)
            for name, model in self.roles_by_model(harness, pinned=True).items():
                checked += 1
                with self.subTest(harness=harness, role=name):
                    frontmatter, _ = self.parse_form(forms[name])
                    self.assertEqual(frontmatter['model'], f'"{model}"')
                    result = self.resolve_profile(harness, name)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(json.loads(result.stdout)['model'], model)
        self.assertGreater(checked, 0)

    def test_runtime_default_forms_omit_model(self):
        checked = 0
        for harness in ('claude', 'pi'):
            forms = self.forms(harness)
            for name in self.roles_by_model(harness, pinned=False):
                checked += 1
                with self.subTest(harness=harness, role=name):
                    frontmatter, _ = self.parse_form(forms[name])
                    self.assertNotIn('model', frontmatter)
                    result = self.resolve_profile(harness, name)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(
                        json.loads(result.stdout)['model'], 'runtime-default'
                    )
        self.assertGreater(checked, 0)

    def test_committed_forms_match_regeneration(self):
        result = subprocess.run(
            [sys.executable, str(SYNC_AGENTS), '--check'],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def resolve_profile(self, harness, role, package=FLOW_PACKAGE):
        return subprocess.run(
            [
                sys.executable,
                str(package / 'scripts/role-profile.py'),
                '--harness',
                harness,
                '--role',
                role,
            ],
            capture_output=True,
            text=True,
            env=dict(os.environ, AGENTS_METRICS='off'),
        )

    def copy_fixture(self, directory):
        repository = copy_repository(directory, ('sync-agents.py',))
        return repository, repository / 'plugins/code-flow'

    def sync(self, repository, *arguments):
        return subprocess.run(
            [sys.executable, str(repository / 'tools' / 'sync-agents.py'), *arguments],
            capture_output=True,
            text=True,
        )

    def write_role(self, repository, filename, text):
        for directory in ('roles', 'plugins/code-flow/roles'):
            (repository / directory / filename).write_text(text, encoding='utf-8')

    def snapshot_forms(self, repository):
        return {
            path.relative_to(repository): path.read_bytes()
            for path in (
                *(repository / 'plugins/agy-agents/agents').glob('*.md'),
                *(repository / 'plugins/code-flow/roles').glob('*.toml'),
                *(repository / 'plugins/code-flow/harnesses').rglob('*.md'),
                *(repository / 'plugins/code-flow/harnesses/codex').glob('*.toml'),
            )
        }

    def assert_rejection_preserves_forms(
        self, repository, harness, role, error=None, error_predicate=None
    ):
        package = repository / 'plugins/code-flow'
        forms = package / 'harnesses'
        (forms / 'claude/worker.md').write_text('existing form\n', encoding='utf-8')
        before = self.snapshot_forms(repository)
        result = self.resolve_profile(harness, role, package)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(result.stderr, '')
        self.assert_error_payload(json.loads(result.stdout), error, error_predicate)
        generated = self.sync(repository)
        self.assertEqual(generated.returncode, 2, generated.stderr)
        self.assertEqual(generated.stdout, '')
        self.assert_error_payload(json.loads(generated.stderr), error, error_predicate)
        after = self.snapshot_forms(repository)
        self.assertEqual(after, before)

    def assert_error_payload(self, payload, error, error_predicate):
        self.assertEqual(set(payload), {'error'})
        if error_predicate is None:
            self.assertEqual(payload['error'], error)
        else:
            self.assertTrue(error_predicate(payload['error']), payload['error'])

    def test_missing_or_blank_canonical_fields_fail_before_forms_are_written(self):
        with tempfile.TemporaryDirectory() as directory:
            repository, package = self.copy_fixture(directory)
            for field in (
                'name',
                'description',
                'instructions',
            ):
                for label, replacement in (('missing', {}), ('blank', {field: ' \t '})):
                    with self.subTest(field=field, case=label):
                        role = self.roles['reviewer'].copy()
                        del role[field]
                        role.update(replacement)
                        self.write_role(
                            repository,
                            'reviewer.toml',
                            '\n'.join(
                                f'{key} = {json.dumps(value)}'
                                for key, value in role.items()
                            )
                            + '\n',
                        )
                        self.assert_rejection_preserves_forms(
                            repository,
                            'codex',
                            'reviewer',
                            f'reviewer.toml.{field}: expected a nonempty string',
                        )
            for label, tools in (
                ('missing', None),
                ('empty', []),
                ('non-list', 'read'),
                ('blank item', [' ']),
            ):
                with self.subTest(field='tools', case=label):
                    role = self.roles['reviewer'].copy()
                    if tools is None:
                        del role['tools']
                    else:
                        role['tools'] = tools
                    self.write_role(
                        repository,
                        'reviewer.toml',
                        '\n'.join(
                            f'{key} = {json.dumps(value)}'
                            for key, value in role.items()
                        )
                        + '\n',
                    )
                    self.assert_rejection_preserves_forms(
                        repository,
                        'codex',
                        'reviewer',
                        'reviewer.toml.tools: expected a nonempty list of strings',
                    )

    def test_unexpected_canonical_role_key_and_invalid_codex_effort_fail_before_forms_are_written(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            repository, package = self.copy_fixture(directory)
            role = self.roles['reviewer'] | {'model': 'gpt-6.2-sol'}
            self.write_role(
                repository,
                'reviewer.toml',
                '\n'.join(f'{key} = {json.dumps(value)}' for key, value in role.items())
                + '\n',
            )
            self.assert_rejection_preserves_forms(
                repository,
                'codex',
                'reviewer',
                "reviewer.toml: unexpected role keys ['model']",
            )
        with tempfile.TemporaryDirectory() as directory:
            repository, package = self.copy_fixture(directory)
            mapping_path = package / 'harnesses/mapping.json'
            mapping = json.loads(mapping_path.read_text(encoding='utf-8'))
            mapping['codex']['roles']['reviewer']['effort'] = 'unknown'
            mapping_path.write_text(json.dumps(mapping), encoding='utf-8')
            self.assert_rejection_preserves_forms(
                repository,
                'codex',
                'reviewer',
                'codex.reviewer: invalid explicit effort',
            )

    def test_role_name_mismatch_fails_before_forms_are_written(self):
        with tempfile.TemporaryDirectory() as directory:
            repository, _ = self.copy_fixture(directory)
            role = self.roles['reviewer'] | {'name': 'other'}
            self.write_role(
                repository,
                'reviewer.toml',
                '\n'.join(f'{key} = {json.dumps(value)}' for key, value in role.items())
                + '\n',
            )
            self.assert_rejection_preserves_forms(
                repository,
                'codex',
                'reviewer',
                error_predicate=lambda message: (
                    'role name mismatch:' in message and 'reviewer.toml' in message
                ),
            )

    def test_invalid_toml_syntax_fails_before_forms_are_written(self):
        with tempfile.TemporaryDirectory() as directory:
            repository, _ = self.copy_fixture(directory)
            self.write_role(repository, 'reviewer.toml', 'name = "unterminated\n')
            self.assert_rejection_preserves_forms(
                repository, 'codex', 'reviewer', error_predicate=bool
            )

    def test_empty_roles_directory_fails_before_forms_are_written(self):
        with tempfile.TemporaryDirectory() as directory:
            repository, package = self.copy_fixture(directory)
            for directory_path in (repository / 'roles', package / 'roles'):
                for path in directory_path.glob('*.toml'):
                    path.unlink()
            self.assert_rejection_preserves_forms(
                repository, 'codex', 'reviewer', 'no canonical roles found'
            )

    def test_invalid_frontmatter_defaults_fail_before_forms_are_written(self):
        cases = (
            ('null', None),
            ('array', []),
            ('string', 'true'),
            ('unknown key', {'unknown': True}),
            ('integer value', {'inheritSkills': 1}),
            ('string value', {'inheritSkills': 'true'}),
            ('null value', {'inheritSkills': None}),
        )
        with tempfile.TemporaryDirectory() as directory:
            repository, package = self.copy_fixture(directory)
            mapping_path = package / 'harnesses/mapping.json'
            original = mapping_path.read_text(encoding='utf-8')
            for harness in ('claude', 'pi'):
                for label, defaults in cases:
                    with self.subTest(harness=harness, case=label):
                        mapping = json.loads(original)
                        mapping[harness]['frontmatter_defaults'] = defaults
                        mapping_path.write_text(json.dumps(mapping), encoding='utf-8')
                        self.assert_rejection_preserves_forms(
                            repository,
                            harness,
                            'reviewer',
                            f'{harness}: invalid frontmatter defaults',
                        )

    def test_codex_profiles_use_mapping_model_effort_and_canonical_instructions(self):
        codex_roles = self.harnesses['codex']['roles']
        for name, role in self.roles.items():
            with self.subTest(role=name):
                result = self.resolve_profile('codex', name)
                self.assertEqual(result.returncode, 0, result.stderr)
                profile = json.loads(result.stdout)
                self.assertEqual(profile['name'], name)
                self.assertEqual(profile['instructions'], role['instructions'])
                self.assertEqual(profile['effort_policy'], 'explicit')
                self.assertEqual(profile['model'], codex_roles[name]['model'])
                self.assertEqual(profile['effort'], codex_roles[name]['effort'])
                self.assertNotIn('tools', profile)

    def test_agentic_profiles_leave_model_and_effort_to_the_runtime(self):
        for name, role in self.roles.items():
            with self.subTest(role=name):
                result = self.resolve_profile('agentic', name)
                self.assertEqual(result.returncode, 0, result.stderr)
                profile = json.loads(result.stdout)
                self.assertEqual(profile['name'], name)
                self.assertEqual(profile['instructions'], role['instructions'])
                self.assertEqual(profile['model'], 'runtime-default')
                self.assertIsNone(profile['effort'])
                self.assertEqual(profile['effort_policy'], 'unsupported')
                self.assertNotIn('tools', profile)

    def test_runtime_default_profiles_resolve_with_native_tools(self):
        self.assertEqual(
            set(self.harnesses),
            {'antigravity', 'claude', 'codex', 'delta', 'gigacode', 'pi'},
        )
        explicit_efforts = {('delta', 'reviewer'): 'high'}
        for harness in ('antigravity', 'delta', 'gigacode'):
            config = self.harnesses[harness]
            for name, role in self.roles.items():
                with self.subTest(harness=harness, role=name):
                    result = self.resolve_profile(harness, name)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    profile = json.loads(result.stdout)
                    self.assertEqual(profile['name'], name)
                    self.assertEqual(profile['instructions'], role['instructions'])
                    self.assertEqual(profile['model'], 'runtime-default')
                    expected_effort = explicit_efforts.get((harness, name))
                    self.assertEqual(profile['effort'], expected_effort)
                    self.assertEqual(
                        profile['effort_policy'],
                        'explicit' if expected_effort else 'unsupported',
                    )
                    expected = list(
                        dict.fromkeys(
                            config['tool_names'][tool] for tool in role['tools']
                        )
                    )
                    self.assertEqual(profile['tools'], expected)
                    if harness in ('delta', 'gigacode'):
                        self.assertEqual(
                            profile['profile'], config['roles'][name]['profile']
                        )
                    else:
                        self.assertNotIn('profile', profile)

    def test_every_tool_mapping_harness_maps_all_canonical_tools(self):
        self.assertNotIn('tool_names', self.harnesses['codex'])
        for harness in ('antigravity', 'claude', 'delta', 'gigacode', 'pi'):
            tool_names = self.harnesses[harness]['tool_names']
            for name, role in self.roles.items():
                with self.subTest(harness=harness, role=name):
                    for tool in role['tools']:
                        self.assertIn(tool, tool_names)

    def test_mapping_must_declare_every_bundled_harness(self):
        with tempfile.TemporaryDirectory() as directory:
            repository, package = self.copy_fixture(directory)
            mapping_path = package / 'harnesses/mapping.json'
            mapping = json.loads(mapping_path.read_text(encoding='utf-8'))
            del mapping['delta']
            mapping_path.write_text(json.dumps(mapping), encoding='utf-8')
            self.assert_rejection_preserves_forms(
                repository,
                'codex',
                'reviewer',
                'harness mapping must declare antigravity, claude, codex, delta, gigacode, and pi',
            )

    def test_generator_writes_forms_only_for_registry_backed_harnesses(self):
        with tempfile.TemporaryDirectory() as directory:
            repository, package = self.copy_fixture(directory)
            generated = self.sync(repository)
            self.assertEqual(generated.returncode, 0, generated.stderr)
            self.assertFalse((package / 'harnesses' / 'delta').exists())
            for harness in self.form_fields:
                with self.subTest(harness=harness):
                    forms = {
                        path.stem
                        for path in (package / 'harnesses' / harness).glob('*.md')
                    }
                    self.assertEqual(forms, set(self.roles))

    def test_effective_profiles_match_native_forms_and_canonical_instructions(self):
        for harness, effort_field in (('claude', 'effort'), ('pi', 'thinking')):
            for name, role in self.roles.items():
                with self.subTest(harness=harness, role=name):
                    result = self.resolve_profile(harness, name)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    profile = json.loads(result.stdout)
                    self.assertEqual(profile['name'], name)
                    self.assertEqual(profile['instructions'], role['instructions'])
                    self.assertEqual(profile['effort_policy'], 'explicit')
                    frontmatter, body = self.parse_form(self.forms(harness)[name])
                    self.assertEqual(
                        json.loads(frontmatter[effort_field]), profile['effort']
                    )
                    self.assertEqual(frontmatter['tools'], ', '.join(profile['tools']))
                    self.assertEqual(body, profile['instructions'].strip('\n'))
        for name, role in self.roles.items():
            with self.subTest(harness='codex', role=name):
                result = self.resolve_profile('codex', name)
                self.assertEqual(result.returncode, 0, result.stderr)
                profile = json.loads(result.stdout)
                codex_form = load_role(HARNESSES / 'codex' / f'{name}.toml')
                self.assertEqual(codex_form['name'], profile['name'])
                self.assertEqual(codex_form['description'], profile['description'])
                self.assertEqual(codex_form['model'], profile['model'])
                self.assertEqual(
                    codex_form['model_reasoning_effort'], profile['effort']
                )
                self.assertEqual(
                    codex_form['developer_instructions'], profile['instructions']
                )

    def test_profile_cli_rejects_unknown_harness_or_role_with_json_error(self):
        for harness, role in (
            ('unknown', 'reviewer'),
            ('codex', 'unknown'),
            ('claude', '../reviewer'),
        ):
            with self.subTest(harness=harness, role=role):
                result = self.resolve_profile(harness, role)
                self.assertEqual(result.returncode, 2)
                self.assertIn('error', json.loads(result.stdout))
                self.assertNotIn('Traceback', result.stderr)

    def test_profile_cli_usage_error_is_json(self):
        result = subprocess.run(
            [
                sys.executable,
                str(FLOW_PACKAGE / 'scripts/role-profile.py'),
                '--harness',
                'codex',
            ],
            capture_output=True,
            text=True,
            env=dict(os.environ, AGENTS_METRICS='off'),
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn('error', json.loads(result.stdout))

    def test_profile_cli_reports_invalid_json_mapping(self):
        with tempfile.TemporaryDirectory() as directory:
            repository, package = self.copy_fixture(directory)
            (package / 'harnesses/mapping.json').write_text(
                '{invalid json', encoding='utf-8'
            )
            result = self.resolve_profile('codex', 'worker', package)
            self.assertEqual(result.returncode, 2)
            self.assertIn('error', json.loads(result.stdout))

    def test_relocated_resolver_and_generator_share_harness_model_and_effort(self):
        with tempfile.TemporaryDirectory() as directory:
            repository, package = self.copy_fixture(directory)
            mapping_path = package / 'harnesses/mapping.json'
            mapping = json.loads(mapping_path.read_text(encoding='utf-8'))
            mapping['pi']['roles']['reviewer'].update(
                model='provider/custom-review-model', effort='low'
            )
            mapping_path.write_text(json.dumps(mapping), encoding='utf-8')
            result = self.resolve_profile('pi', 'reviewer', package)
            self.assertEqual(result.returncode, 0, result.stderr)
            profile = json.loads(result.stdout)
            self.assertEqual(profile['model'], 'provider/custom-review-model')
            self.assertEqual(profile['effort'], 'low')
            generated = self.sync(repository)
            self.assertEqual(generated.returncode, 0, generated.stderr)
            frontmatter, _ = self.parse_form(package / 'harnesses/pi/reviewer.md')
            self.assertEqual(json.loads(frontmatter['model']), profile['model'])
            self.assertEqual(json.loads(frontmatter['thinking']), profile['effort'])

    def test_relocated_provider_mapping_forms_match_resolver_output(self):
        with tempfile.TemporaryDirectory() as directory:
            repository, package = self.copy_fixture(directory)
            mapping_path = package / 'harnesses/mapping.json'
            mapping = json.loads(mapping_path.read_text(encoding='utf-8'))
            table = {name: f'acme/{name}-model' for name in mapping['pi']['roles']}
            table['reviewer'] = {'model': 'acme/reviewer-model', 'effort': 'low'}
            mapping['pi'].update(provider='acme', providers={'acme': table})
            mapping_path.write_text(json.dumps(mapping), encoding='utf-8')
            expected = {
                name: (f'acme/{name}-model', role['effort'])
                for name, role in mapping['pi']['roles'].items()
            }
            expected['reviewer'] = ('acme/reviewer-model', 'low')
            generated = self.sync(repository)
            self.assertEqual(generated.returncode, 0, generated.stderr)
            for name, (model, effort) in expected.items():
                with self.subTest(role=name):
                    result = self.resolve_profile('pi', name, package)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    profile = json.loads(result.stdout)
                    self.assertEqual(
                        (profile['model'], profile['effort']), (model, effort)
                    )
                    frontmatter, _ = self.parse_form(
                        package / 'harnesses/pi' / f'{name}.md'
                    )
                    self.assertEqual(json.loads(frontmatter['model']), profile['model'])
                    self.assertEqual(
                        json.loads(frontmatter['thinking']), profile['effort']
                    )

    def test_relocated_check_stays_green_on_committed_providerless_mapping(self):
        self.assertNotIn('provider', self.harnesses['pi'])
        self.assertNotIn('providers', self.harnesses['pi'])
        with tempfile.TemporaryDirectory() as directory:
            repository, package = self.copy_fixture(directory)
            check = self.sync(repository, '--check')
            self.assertEqual(check.returncode, 0, check.stderr)

    def test_unsupported_effort_is_explicit_and_omitted_from_forms(self):
        with tempfile.TemporaryDirectory() as directory:
            repository, package = self.copy_fixture(directory)
            mapping_path = package / 'harnesses/mapping.json'
            mapping = json.loads(mapping_path.read_text(encoding='utf-8'))
            mapping['pi']['roles']['reviewer'].update(
                effort=None, effort_policy='unsupported'
            )
            mapping_path.write_text(json.dumps(mapping), encoding='utf-8')
            result = self.resolve_profile('pi', 'reviewer', package)
            self.assertEqual(result.returncode, 0, result.stderr)
            profile = json.loads(result.stdout)
            self.assertIsNone(profile['effort'])
            self.assertEqual(profile['effort_policy'], 'unsupported')
            generated = self.sync(repository)
            self.assertEqual(generated.returncode, 0, generated.stderr)
            frontmatter, _ = self.parse_form(package / 'harnesses/pi/reviewer.md')
            self.assertNotIn('thinking', frontmatter)
            self.assertNotIn('effort', frontmatter)

    def test_malformed_mapping_fails_before_forms_are_written(self):
        cases = (
            ('missing role', 'roles', {'reviewer': {}}),
            ('unknown tool', 'tool_names', {}),
            ('missing policy', 'roles.reviewer.effort_policy', None),
            ('invalid policy', 'roles.reviewer.effort_policy', 'inherit'),
            ('unsupported with effort', 'roles.reviewer.effort_policy', 'unsupported'),
            ('explicit without effort', 'roles.reviewer.effort', None),
            ('invalid effort', 'roles.reviewer.effort', 'unknown'),
            ('invalid model', 'roles.reviewer.model', ''),
            ('unknown role key', 'roles.reviewer.tools', ['read']),
        )
        with tempfile.TemporaryDirectory() as directory:
            repository, package = self.copy_fixture(directory)
            mapping_path = package / 'harnesses/mapping.json'
            original = mapping_path.read_text(encoding='utf-8')
            for label, key, value in cases:
                with self.subTest(case=label):
                    mapping = json.loads(original)
                    target = mapping['pi']
                    parts = key.split('.')
                    for part in parts[:-1]:
                        target = target[part]
                    target[parts[-1]] = value
                    mapping_path.write_text(json.dumps(mapping), encoding='utf-8')
                    self.assert_rejection_preserves_forms(
                        repository,
                        'pi',
                        'reviewer',
                        error_predicate=bool,
                    )

    def test_malformed_provider_mapping_fails_before_forms_are_written(self):
        acme_table = {
            name: f'acme/{name}-model' for name in self.harnesses['pi']['roles']
        }
        beta_table = {
            name: f'beta/{name}-model' for name in self.harnesses['pi']['roles']
        }
        incomplete = {
            name: model for name, model in acme_table.items() if name != 'tool-runner'
        }
        unknown_role = acme_table | {'archivist': 'acme/archivist-model'}
        effort_outside = acme_table | {
            'worker': {'model': 'acme/worker-model', 'effort': 'ultra'}
        }
        effort_on_unsupported = acme_table | {
            'tool-runner': {'model': 'acme/tool-runner-model', 'effort': 'low'},
        }
        non_string_model = acme_table | {'worker': {'model': 3}}
        unselected = {
            'acme': acme_table,
            'beta': beta_table
            | {'worker': {'model': 'beta/worker-model', 'effort': 'turbo'}},
        }

        def unsupported_policy(mapping):
            mapping['pi']['roles']['tool-runner'].update(
                effort=None, effort_policy='unsupported'
            )
            mapping['pi'].update(
                provider='acme', providers={'acme': effort_on_unsupported}
            )

        cases = (
            (
                'providers without provider',
                lambda mapping: mapping['pi'].update(providers={'acme': acme_table}),
                'pi: providers require provider',
            ),
            (
                'provider missing from providers',
                lambda mapping: mapping['pi'].update(
                    provider='gone', providers={'acme': acme_table}
                ),
                'pi: unknown provider: gone',
            ),
            (
                'incomplete table',
                lambda mapping: mapping['pi'].update(
                    provider='acme', providers={'acme': incomplete}
                ),
                "pi.acme: table mismatch missing=['tool-runner'] extra=[]",
            ),
            (
                'table with unknown role names',
                lambda mapping: mapping['pi'].update(
                    provider='acme', providers={'acme': unknown_role}
                ),
                "pi.acme: table mismatch missing=[] extra=['archivist']",
            ),
            (
                'malformed table that no resolution selects',
                lambda mapping: mapping['pi'].update(
                    provider='acme', providers=unselected
                ),
                'pi.beta.worker: invalid entry effort',
            ),
            (
                'entry effort outside the pi set',
                lambda mapping: mapping['pi'].update(
                    provider='acme', providers={'acme': effort_outside}
                ),
                'pi.acme.worker: invalid entry effort',
            ),
            (
                'entry effort on an unsupported policy role',
                unsupported_policy,
                'pi.acme.tool-runner: unsupported effort must be null',
            ),
            (
                'non-string entry model',
                lambda mapping: mapping['pi'].update(
                    provider='acme', providers={'acme': non_string_model}
                ),
                'pi.acme.worker.model: expected a nonempty string',
            ),
        )
        with tempfile.TemporaryDirectory() as directory:
            repository, package = self.copy_fixture(directory)
            mapping_path = package / 'harnesses/mapping.json'
            original = mapping_path.read_text(encoding='utf-8')
            for label, mutate, error in cases:
                with self.subTest(case=label):
                    mapping = json.loads(original)
                    mutate(mapping)
                    mapping_path.write_text(json.dumps(mapping), encoding='utf-8')
                    self.assert_rejection_preserves_forms(
                        repository, 'pi', 'reviewer', error=error
                    )

    def test_write_mode_and_check_handle_drifted_missing_retired_and_unmanaged_forms(
        self,
    ):
        for harness in ('claude', 'pi'):
            with (
                self.subTest(harness=harness),
                tempfile.TemporaryDirectory() as directory,
            ):
                repository, relocated = self.copy_fixture(directory)
                target_dir = relocated / 'harnesses' / harness
                report_prefix = f'plugins/code-flow/harnesses/{harness}'
                drifted = target_dir / 'reviewer.md'
                missing = target_dir / 'worker.md'
                stale = target_dir / 'retired.md'
                unmanaged = target_dir / 'notes.txt'

                drifted.write_text('drifted\n', encoding='utf-8')
                missing.unlink()
                stale.write_text('---\nname: "retired"\n---\nbody\n', encoding='utf-8')
                unmanaged.write_text('keep me\n', encoding='utf-8')

                stale_check = self.sync(repository, '--check')
                self.assertEqual(stale_check.returncode, 1)
                self.assertIn(f'{report_prefix}/reviewer.md', stale_check.stderr)
                self.assertIn(f'{report_prefix}/worker.md', stale_check.stderr)
                self.assertIn(f'{report_prefix}/retired.md', stale_check.stderr)
                self.assertNotIn('notes.txt', stale_check.stderr)

                result = self.sync(repository)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(stale.exists())
                self.assertTrue(missing.is_file())
                self.assertEqual(
                    drifted.read_text(encoding='utf-8'),
                    (HARNESSES / harness / 'reviewer.md').read_text(encoding='utf-8'),
                )
                self.assertEqual(unmanaged.read_text(encoding='utf-8'), 'keep me\n')
                check = self.sync(repository, '--check')
                self.assertEqual(check.returncode, 0, check.stderr)

    def test_package_role_copies_are_laid_from_the_canonical_roles(self):
        with tempfile.TemporaryDirectory() as directory:
            repository, package = self.copy_fixture(directory)
            package_roles = package / 'roles'
            codex_forms = package / 'harnesses/codex'
            canonical = {
                path.name: path.read_bytes()
                for path in (repository / 'roles').glob('*.toml')
            }
            check = self.sync(repository, '--check')
            self.assertEqual(check.returncode, 0, check.stderr)

            for target_dir in (package_roles, codex_forms):
                for path in target_dir.glob('*.toml'):
                    path.unlink()
                (target_dir / 'reviewer.toml').write_text('drifted\n', encoding='utf-8')
                (target_dir / 'retired.toml').write_text(
                    'name = "retired"\n', encoding='utf-8'
                )
            unmanaged = package_roles / 'README.md'
            unmanaged.write_text('# Unmanaged documentation\n', encoding='utf-8')
            codex_unmanaged = codex_forms / 'README.md'
            codex_unmanaged.write_text('# Unmanaged codex doc\n', encoding='utf-8')

            stale_check = self.sync(repository, '--check')
            self.assertEqual(stale_check.returncode, 1)
            for prefix in (
                'plugins/code-flow/roles',
                'plugins/code-flow/harnesses/codex',
            ):
                for name in ('reviewer.toml', 'retired.toml', 'worker.toml'):
                    self.assertIn(f'{prefix}/{name}', stale_check.stderr)
            self.assertNotIn('README.md', stale_check.stderr)

            sync = self.sync(repository)
            self.assertEqual(sync.returncode, 0, sync.stderr)
            laid = {
                path.name: path.read_bytes() for path in package_roles.glob('*.toml')
            }
            self.assertEqual(laid, canonical)
            self.assertEqual(
                {path.name: path.read_bytes() for path in codex_forms.glob('*.toml')},
                {
                    path.name: path.read_bytes()
                    for path in (HARNESSES / 'codex').glob('*.toml')
                },
            )
            self.assertFalse((package_roles / 'retired.toml').exists())
            self.assertFalse((codex_forms / 'retired.toml').exists())
            self.assertEqual(
                unmanaged.read_text(encoding='utf-8'), '# Unmanaged documentation\n'
            )
            self.assertEqual(
                codex_unmanaged.read_text(encoding='utf-8'), '# Unmanaged codex doc\n'
            )
            check = self.sync(repository, '--check')
            self.assertEqual(check.returncode, 0, check.stderr)

    def test_forms_render_from_canonical_roles_not_package_copies(self):
        with tempfile.TemporaryDirectory() as directory:
            repository, package = self.copy_fixture(directory)
            role = self.roles['reviewer'] | {
                'description': 'Updated reviewer description'
            }
            text = (
                '\n'.join(f'{key} = {json.dumps(value)}' for key, value in role.items())
                + '\n'
            )
            (repository / 'roles/reviewer.toml').write_text(text, encoding='utf-8')
            (package / 'roles/reviewer.toml').write_text(
                self.roles['reviewer']['description'], encoding='utf-8'
            )
            (package / 'harnesses/codex/reviewer.toml').write_text(
                self.roles['reviewer']['description'], encoding='utf-8'
            )
            stale_check = self.sync(repository, '--check')
            self.assertEqual(stale_check.returncode, 1)
            self.assertIn('plugins/code-flow/roles/reviewer.toml', stale_check.stderr)
            self.assertIn(
                'plugins/code-flow/harnesses/codex/reviewer.toml', stale_check.stderr
            )
            sync = self.sync(repository)
            self.assertEqual(sync.returncode, 0, sync.stderr)
            frontmatter, body = self.parse_form(
                package / 'harnesses/claude/reviewer.md'
            )
            self.assertEqual(
                json.loads(frontmatter['description']), 'Updated reviewer description'
            )
            self.assertEqual(body, role['instructions'].strip('\n'))
            self.assertEqual(
                (package / 'roles/reviewer.toml').read_bytes(), text.encode()
            )
            codex_form = load_role(package / 'harnesses/codex/reviewer.toml')
            self.assertEqual(codex_form['description'], 'Updated reviewer description')
            self.assertEqual(codex_form['developer_instructions'], role['instructions'])

    def test_unknown_generator_arguments_preserve_every_form(self):
        cases = (
            ('--chek',),
            ('--chec',),
            ('--check', '--unknown'),
            ('unexpected',),
            ('--check=true',),
            ('--provider', 'acme'),
        )
        for arguments in cases:
            with (
                self.subTest(arguments=arguments),
                tempfile.TemporaryDirectory() as directory,
            ):
                repository, package = self.copy_fixture(directory)
                forms = package / 'harnesses'
                (forms / 'claude/worker.md').write_text(
                    'existing form\n', encoding='utf-8'
                )
                (forms / 'claude/retired.md').write_text(
                    'retired form\n', encoding='utf-8'
                )
                before = {
                    path.relative_to(forms): path.read_bytes()
                    for path in forms.rglob('*')
                    if path.is_file()
                }
                result = self.sync(repository, *arguments)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn('usage:', result.stderr)
                self.assertEqual(result.stdout, '')
                after = {
                    path.relative_to(forms): path.read_bytes()
                    for path in forms.rglob('*')
                    if path.is_file()
                }
                self.assertEqual(after, before)

    def test_antigravity_forms_match_resolved_profiles_and_canonical_bodies(self):
        native = load_script_module(
            FLOW_PACKAGE / 'scripts/native_agent_forms.py', 'native_agent_forms'
        )
        forms_package = FORMS_PACKAGE
        forms = {
            name: native.form_path(forms_package, 'antigravity', name)
            for name in self.roles
        }
        for name, role in self.roles.items():
            with self.subTest(role=name):
                path = forms[name]
                self.assertTrue(path.is_file(), path)
                self.assertEqual(path.parent, forms_package / 'agents')
                self.assertEqual(path.name, f'{name}.md')
                result = self.resolve_profile('antigravity', name)
                self.assertEqual(result.returncode, 0, result.stderr)
                profile = json.loads(result.stdout)
                frontmatter, body = self.parse_form(path)
                self.assertEqual(json.loads(frontmatter['name']), name)
                self.assertEqual(
                    json.loads(frontmatter['description']), role['description']
                )
                self.assertEqual(json.loads(frontmatter['model']), 'inherit')
                self.assertEqual(frontmatter['subagent'], 'true')
                self.assertEqual(frontmatter['mainAgent'], 'false')
                self.assertEqual(
                    json.loads(frontmatter['commandExecutionPolicy']), 'sandbox'
                )
                self.assertNotIn('effort', frontmatter)
                self.assertNotIn('thinking', frontmatter)
                self.assertEqual(json.loads(frontmatter['tools']), profile['tools'])
                self.assertEqual(body, role['instructions'].strip('\n'))

    def test_native_client_check_detects_stale_missing_and_extra_forms_and_preserves_unmanaged_files(
        self,
    ):
        cases = (
            ('antigravity', 'agents', 'reviewer.md', 'retired.md', True),
            (
                'empryo',
                'harnesses/empryo',
                'code-flow-reviewer.md',
                'code-flow-retired.md',
                False,
            ),
            (
                'gigacode',
                'harnesses/gigacode',
                'code-flow-reviewer.md',
                'code-flow-retired.md',
                False,
            ),
            (
                'opencode',
                'harnesses/opencode',
                'code-flow-reviewer.md',
                'code-flow-retired.md',
                False,
            ),
        )
        for client, rel_dir, filename, retired_name, owns_directory in cases:
            with (
                self.subTest(client=client),
                tempfile.TemporaryDirectory() as directory,
            ):
                repository, package = self.copy_fixture(directory)
                target_dir = (
                    repository / 'plugins/agy-agents/agents'
                    if client == 'antigravity'
                    else package / rel_dir
                )
                report_prefix = (
                    'plugins/agy-agents/agents'
                    if client == 'antigravity'
                    else 'plugins/code-flow/' + rel_dir
                )
                toml_before = (package / 'roles/reviewer.toml').read_bytes()
                codex_before = (package / 'harnesses/codex/reviewer.toml').read_bytes()

                check = self.sync(repository, '--check')
                self.assertEqual(check.returncode, 0, check.stderr)

                unmanaged = target_dir / 'README.md'
                unmanaged.write_text('# Unmanaged documentation\n', encoding='utf-8')
                target = target_dir / filename
                target.write_text('drifted\n', encoding='utf-8')
                retired = target_dir / retired_name
                retired.write_text(
                    '---\nname: "retired"\n---\nbody\n', encoding='utf-8'
                )

                stale_check = self.sync(repository, '--check')
                self.assertEqual(stale_check.returncode, 1)
                self.assertIn(f'{report_prefix}/{filename}', stale_check.stderr)
                self.assertIn(f'{report_prefix}/{retired_name}', stale_check.stderr)
                if owns_directory:
                    self.assertIn('README.md', stale_check.stderr)
                else:
                    self.assertNotIn('README.md', stale_check.stderr)

                sync = self.sync(repository)
                self.assertEqual(sync.returncode, 0, sync.stderr)
                self.assertFalse(retired.exists())
                if owns_directory:
                    self.assertFalse(unmanaged.exists())
                else:
                    self.assertEqual(
                        unmanaged.read_text(encoding='utf-8'),
                        '# Unmanaged documentation\n',
                    )
                self.assertEqual(
                    (package / 'roles/reviewer.toml').read_bytes(),
                    toml_before,
                )
                self.assertEqual(
                    (package / 'harnesses/codex/reviewer.toml').read_bytes(),
                    codex_before,
                )
                expected = (
                    FORMS_PACKAGE / 'agents' / filename
                    if client == 'antigravity'
                    else FLOW_PACKAGE / rel_dir / filename
                )
                self.assertEqual(
                    target.read_text(encoding='utf-8'),
                    expected.read_text(encoding='utf-8'),
                )

                target.unlink()
                missing_check = self.sync(repository, '--check')
                self.assertEqual(missing_check.returncode, 1)
                self.assertIn(f'{report_prefix}/{filename}', missing_check.stderr)

    def test_invalid_role_capabilities_or_empryo_mapping_fail_before_writing(self):
        def add_unknown_capability(repository, mapping):
            role = self.roles['reviewer'].copy()
            role['tools'] = [*role['tools'], 'web_search']
            self.write_role(
                repository,
                'reviewer.toml',
                '\n'.join(f'{key} = {json.dumps(value)}' for key, value in role.items())
                + '\n',
            )
            for config in mapping.values():
                if 'tool_names' in config:
                    config['tool_names']['web_search'] = 'web_search'

        def add_unknown_role(repository, mapping):
            reviewer_toml = (repository / 'roles/reviewer.toml').read_text(
                encoding='utf-8'
            )
            self.write_role(
                repository,
                'archivist.toml',
                reviewer_toml.replace('name = "reviewer"', 'name = "archivist"', 1),
            )
            for config in mapping.values():
                config['roles']['archivist'] = dict(config['roles']['reviewer'])
                for table in config.get('providers', {}).values():
                    table['archivist'] = table['reviewer']

        cases = (
            (
                'missing tool_names entry',
                lambda _repo, mapping: mapping['claude']['tool_names'].pop('read'),
                'claude.worker: invalid tool mapping',
            ),
            (
                'unknown empryo capability',
                add_unknown_capability,
                'reviewer: unknown empryo capability: web_search',
            ),
            (
                'unknown empryo role',
                add_unknown_role,
                'unknown empryo role: archivist',
            ),
        )

        for label, mutate, expected_error in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as directory:
                repository, package = self.copy_fixture(directory)
                mapping_path = package / 'harnesses/mapping.json'
                mapping = json.loads(mapping_path.read_text(encoding='utf-8'))
                mutate(repository, mapping)
                mapping_path.write_text(json.dumps(mapping), encoding='utf-8')
                before = self.snapshot_forms(repository)
                sync = self.sync(repository)
                self.assertEqual(sync.returncode, 2, sync.stdout + sync.stderr)
                self.assertEqual(sync.stdout, '')
                payload = json.loads(sync.stderr)
                self.assertEqual(set(payload), {'error'})
                self.assertIn(expected_error, payload['error'])
                after = self.snapshot_forms(repository)
                self.assertEqual(after, before)

    def test_antigravity_provider_table_renders_concrete_model_without_effort(self):
        with tempfile.TemporaryDirectory() as directory:
            repository, package = self.copy_fixture(directory)
            mapping_path = package / 'harnesses/mapping.json'
            mapping = json.loads(mapping_path.read_text(encoding='utf-8'))
            table = {
                name: f'acme/{name}-model' for name in mapping['antigravity']['roles']
            }
            mapping['antigravity'].update(provider='acme', providers={'acme': table})
            mapping_path.write_text(json.dumps(mapping), encoding='utf-8')
            sync = self.sync(repository)
            self.assertEqual(sync.returncode, 0, sync.stderr)
            frontmatter, _ = self.parse_form(
                repository / 'plugins/agy-agents/agents/reviewer.md'
            )
            self.assertEqual(json.loads(frontmatter['model']), 'acme/reviewer-model')
            self.assertNotIn('effort', frontmatter)
            self.assertNotIn('thinking', frontmatter)

    def test_empryo_forms_match_capabilities_modes_and_canonical_bodies(self):
        native = load_script_module(
            FLOW_PACKAGE / 'scripts/native_agent_forms.py', 'native_agent_forms'
        )
        expected_tools = {
            'worker': 'read, edit_file, grep, find, shell',
            'tool-runner': 'read, grep, find, shell, edit_file',
            'reviewer': 'read, grep, find, shell',
            'style-reviewer': 'read, grep, find, shell',
            'design-reviewer': 'read, grep, find, shell',
            'plan-reviewer': 'read, grep, find, shell',
            'spec-reviewer': 'read, grep, find, shell',
        }
        expected_modes = {
            'worker': 'code',
            'tool-runner': 'code',
            'reviewer': 'explore',
            'style-reviewer': 'explore',
            'design-reviewer': 'explore',
            'plan-reviewer': 'explore',
            'spec-reviewer': 'explore',
        }
        self.assertEqual(set(expected_tools), set(self.roles))
        for name, role in self.roles.items():
            with self.subTest(role=name):
                path = native.form_path(FLOW_PACKAGE, 'empryo', name)
                self.assertTrue(path.is_file(), path)
                self.assertEqual(path.parent, FLOW_PACKAGE / 'harnesses/empryo')
                self.assertEqual(path.name, f'code-flow-{name}.md')
                frontmatter, body = self.parse_form(path)
                self.assertEqual(json.loads(frontmatter['name']), f'code-flow-{name}')
                self.assertEqual(
                    json.loads(frontmatter['description']), role['description']
                )
                self.assertEqual(json.loads(frontmatter['model']), 'inherit')
                self.assertEqual(json.loads(frontmatter['mode']), expected_modes[name])
                self.assertEqual(frontmatter['tools'], expected_tools[name])
                self.assertNotIn('effort', frontmatter)
                self.assertNotIn('thinking', frontmatter)
                self.assertEqual(body, role['instructions'].strip('\n'))

    def test_opencode_forms_match_subagent_mode_permissions_and_canonical_bodies(self):
        native = load_script_module(
            FLOW_PACKAGE / 'scripts/native_agent_forms.py', 'native_agent_forms'
        )
        edit_deny = [{'action': 'edit', 'resource': '*', 'effect': 'deny'}]
        editor_keys = {'description', 'mode'}
        reviewer_keys = {'description', 'mode', 'permissions'}
        expected_keys = {
            'worker': editor_keys,
            'tool-runner': editor_keys,
            'reviewer': reviewer_keys,
            'style-reviewer': reviewer_keys,
            'design-reviewer': reviewer_keys,
            'plan-reviewer': reviewer_keys,
            'spec-reviewer': reviewer_keys,
        }
        expected_permissions = {
            'worker': None,
            'tool-runner': None,
            'reviewer': edit_deny,
            'style-reviewer': edit_deny,
            'design-reviewer': edit_deny,
            'plan-reviewer': edit_deny,
            'spec-reviewer': edit_deny,
        }
        self.assertEqual(set(expected_keys), set(self.roles))
        for name, role in self.roles.items():
            with self.subTest(role=name):
                path = native.form_path(FLOW_PACKAGE, 'opencode', name)
                self.assertTrue(path.is_file(), path)
                self.assertEqual(path.parent, FLOW_PACKAGE / 'harnesses/opencode')
                self.assertEqual(path.name, f'code-flow-{name}.md')
                frontmatter, body = self.parse_form(path)
                self.assertEqual(set(frontmatter), expected_keys[name])
                self.assertEqual(
                    json.loads(frontmatter['description']), role['description']
                )
                self.assertEqual(json.loads(frontmatter['mode']), 'subagent')
                self.assertEqual(
                    json.loads(frontmatter.get('permissions', 'null')),
                    expected_permissions[name],
                )
                self.assertEqual(body, role['instructions'].strip('\n'))
        with self.assertRaisesRegex(ValueError, 'unknown opencode role: archivist'):
            native.opencode_fields({**self.roles['reviewer'], 'name': 'archivist'})

    def test_gigacode_forms_match_tools_disallowed_tools_and_canonical_bodies(self):
        native = load_script_module(
            FLOW_PACKAGE / 'scripts/native_agent_forms.py', 'native_agent_forms'
        )
        tool_names = self.harnesses['gigacode']['tool_names']
        write_tools = [tool_names['write'], tool_names['edit']]
        for name, role in self.roles.items():
            with self.subTest(role=name):
                path = native.form_path(FLOW_PACKAGE, 'gigacode', name)
                self.assertTrue(path.is_file(), path)
                self.assertEqual(path.parent, FLOW_PACKAGE / 'harnesses/gigacode')
                self.assertEqual(path.name, f'code-flow-{name}.md')

                parsed, body = split_list_frontmatter(path)

                result = self.resolve_profile('gigacode', name)
                self.assertEqual(result.returncode, 0, result.stderr)
                profile = json.loads(result.stdout)

                self.assertEqual(parsed['name'], f'code-flow-{name}')
                self.assertEqual(parsed['description'], role['description'])
                self.assertEqual(parsed['model'], 'inherit')
                self.assertEqual(parsed['tools'], profile['tools'])
                expected_disallowed = [
                    tool for tool in write_tools if tool not in profile['tools']
                ]
                if name == 'worker':
                    self.assertEqual(expected_disallowed, [])
                if expected_disallowed:
                    self.assertEqual(parsed['disallowedTools'], expected_disallowed)
                else:
                    self.assertNotIn('disallowedTools', parsed)
                self.assertEqual(body.strip('\n'), role['instructions'].strip('\n'))


if __name__ == '__main__':
    unittest.main()
