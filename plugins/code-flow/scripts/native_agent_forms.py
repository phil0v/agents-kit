from pathlib import Path

CLIENT_DIRS = {
    'antigravity': Path('agents'),
    'empryo': Path('harnesses/empryo'),
    'gigacode': Path('harnesses/gigacode'),
    'opencode': Path('harnesses/opencode'),
}
ANTIGRAVITY_METADATA = {
    'subagent': True,
    'mainAgent': False,
    'commandExecutionPolicy': 'sandbox',
}
EMPRYO_TOOL_NAMES = {
    'read': 'read',
    'write': 'edit_file',
    'edit': 'edit_file',
    'grep': 'grep',
    'glob': 'find',
    'bash': 'shell',
}
EMPRYO_MODES = {
    'worker': 'code',
    'tool-runner': 'code',
    'reviewer': 'explore',
    'style-reviewer': 'explore',
    'design-reviewer': 'explore',
    'plan-reviewer': 'explore',
    'spec-reviewer': 'explore',
}
OPENCODE_EDIT_DENY = ({'action': 'edit', 'resource': '*', 'effect': 'deny'},)
OPENCODE_PERMISSIONS = {
    'worker': (),
    'tool-runner': (),
    'reviewer': OPENCODE_EDIT_DENY,
    'style-reviewer': OPENCODE_EDIT_DENY,
    'design-reviewer': OPENCODE_EDIT_DENY,
    'plan-reviewer': OPENCODE_EDIT_DENY,
    'spec-reviewer': OPENCODE_EDIT_DENY,
}
GIGACODE_WRITE_TOOLS = ('write_file', 'edit')


def agent_name(role):
    return f'code-flow-{role}'


def form_filename(role, client):
    if client == 'antigravity':
        return f'{role}.md'
    if client in ('empryo', 'gigacode', 'opencode'):
        return f'{agent_name(role)}.md'
    raise ValueError(f'unknown native client: {client}')


def form_dir(package_root, client):
    if client not in CLIENT_DIRS:
        raise ValueError(f'unknown native client: {client}')
    return Path(package_root) / CLIENT_DIRS[client]


def form_path(package_root, client, role):
    return form_dir(package_root, client) / form_filename(role, client)


def expected_forms(package_root, client, roles):
    return [form_path(package_root, client, role) for role in sorted(roles)]


def role_capabilities(profiles):
    return {
        role: list(profiles.roles[role]['tools']) for role in sorted(profiles.roles)
    }


def antigravity_fields(profile):
    model = 'inherit' if profile['model'] == 'runtime-default' else profile['model']
    fields = [
        ('name', profile['name']),
        ('description', profile['description']),
        ('model', model),
        *ANTIGRAVITY_METADATA.items(),
    ]
    if 'tools' in profile:
        fields.append(('tools', list(profile['tools'])))
    return fields


def empryo_tools(role_name, capabilities):
    translated = []
    for capability in capabilities:
        if capability not in EMPRYO_TOOL_NAMES:
            raise ValueError(f'{role_name}: unknown empryo capability: {capability}')
        translated.append(EMPRYO_TOOL_NAMES[capability])
    return list(dict.fromkeys(translated))


def empryo_mode(role_name):
    if role_name not in EMPRYO_MODES:
        raise ValueError(f'unknown empryo role: {role_name}')
    return EMPRYO_MODES[role_name]


def empryo_fields(role, capabilities):
    return [
        ('name', agent_name(role['name'])),
        ('description', role['description']),
        ('model', 'inherit'),
        ('mode', empryo_mode(role['name'])),
        ('tools', empryo_tools(role['name'], capabilities)),
    ]


def opencode_permissions(role_name):
    if role_name not in OPENCODE_PERMISSIONS:
        raise ValueError(f'unknown opencode role: {role_name}')
    return OPENCODE_PERMISSIONS[role_name]


def opencode_fields(role):
    fields = [
        ('description', role['description']),
        ('mode', 'subagent'),
    ]
    permissions = opencode_permissions(role['name'])
    if permissions:
        fields.append(('permissions', list(permissions)))
    return fields


def gigacode_fields(profile):
    model = 'inherit' if profile['model'] == 'runtime-default' else profile['model']
    fields = [
        ('name', profile.get('profile', agent_name(profile['name']))),
        ('description', profile['description']),
        ('model', model),
    ]
    if 'tools' in profile:
        tools = list(profile['tools'])
        fields.append(('tools', tools))
        disallowed = [tool for tool in GIGACODE_WRITE_TOOLS if tool not in tools]
        if disallowed:
            fields.append(('disallowedTools', disallowed))
    return fields


def is_managed_form(path, client):
    if path.suffix != '.md':
        return False
    if client == 'antigravity':
        return True
    return path.name.startswith('code-flow-')
