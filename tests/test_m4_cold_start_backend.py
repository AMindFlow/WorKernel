"""Independent public-contract acceptance for cold-start knowledge and host MCP setup.

All fixtures, including HOME, are pytest temporary paths. No repository or real
host state is mutated. Expected paths and values derive from v2.2.2 §2.5 and the
confirmed interface contract; this test does not inspect implementation sources.
"""
from pathlib import Path
import json
import os
import stat
import tomllib

import pytest

from workernel.vault.reader import read_vault_knowledge
from workernel.interfaces.setup_ops import register_host_mcp


GLOBAL = '10 - 🧠 Global'
PROJECTS = '20 - 🚀 Projects'
PROJECT = f'{PROJECTS}/accept-sample'
OTHER = f'{PROJECTS}/other-project'


def write(root, rel_path, content):
    path = root / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding='utf-8')
    return path


def snapshot(root):
    entries = {}
    for directory, children, names in os.walk(root, followlinks=False):
        for name in [*children, *names]:
            path = Path(directory) / name
            metadata = path.lstat()
            if path.is_symlink():
                value = os.readlink(path)
            elif path.is_file():
                value = path.read_bytes()
            else:
                value = None
            entries[str(path.relative_to(root))] = (metadata.st_mode, metadata.st_mtime_ns, value)
    return entries


def error(call, code=None):
    with pytest.raises(Exception) as captured:
        call()
    exc = captured.value
    assert type(exc).__name__ == 'WorKernelError', repr(exc)
    assert getattr(exc, 'code', None), repr(exc)
    if code is not None:
        assert exc.code == code, repr(exc)


def note(label, *, tier=None):
    header = ['---', f'summary: {label}', 'read_when:', '  - Acceptance lookup', 'status: active']
    if tier is not None:
        header.append(f'privacy_tier: {tier}')
    return '\n'.join([*header, '---', f'BODY_{label}', ''])


@pytest.fixture
def vaults(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.delenv('COCO_HOME', raising=False)
    cloud = tmp_path / 'cloud'
    local = tmp_path / 'Vault'
    coco = home / '.agents/.coco'
    write(coco, 'config.json', json.dumps({
        'schema_version': 1,
        'workspace_home': str(tmp_path / 'workspace'),
        'vault_path': str(cloud),
        'local_private_vault_path': str(local),
        'vault_dirs': {'inbox': '00 - 📪 Inbox', 'global': GLOBAL,
                       'projects': PROJECTS, 'archive': '90 - 📦 Archive',
                       'attachments': '99 - 📎 Attachments'},
    }))
    allowed = {
        'AGENTS.md': 'ROOT',
        'Dashboard.md': 'DASHBOARD',
        f'{GLOBAL}/00-Index.md': 'GLOBAL_INDEX',
        f'{GLOBAL}/standards/preference.md': 'GLOBAL_PREFERENCE',
        f'{PROJECT}/AGENTS.md': 'PROJECT',
        f'{PROJECT}/wiki/README.md': 'WIKI',
        f'{PROJECT}/wiki/adr/design.md': 'ADR',
        f'{PROJECT}/handoffs/CURRENT.md': 'HANDOFF',
        f'{PROJECT}/inbox/proposal.md': 'INBOX',
    }
    for path, label in allowed.items():
        write(cloud, path, note('CLOUD_' + label, tier='cloud-ok' if path == f'{PROJECT}/AGENTS.md' else None))
        if path != 'Dashboard.md':
            write(local, path, note('LOCAL_' + label, tier='LOCAL_ONLY' if path == f'{PROJECT}/AGENTS.md' else None))
    # A private Dashboard must still remain outside the allowed local surface.
    write(local, 'Dashboard.md', note('PRIVATE_DASHBOARD_DENIED'))
    forbidden = [
        f'{OTHER}/wiki/secret.md',
        f'{PROJECT}/_workernel/secret.md',
        '00 - 📪 Inbox/quick-captures/secret.md',
        '.obsidian/settings.md',
        f'{PROJECT}/wiki/binary.txt',
        '90 - 📦 Archive/secret.md',
        '99 - 📎 Attachments/secret.md',
    ]
    for path in forbidden:
        write(cloud, path, note('DENIED_CONTENT_' + str(forbidden.index(path))))
    outside = write(tmp_path, 'outside/secret.md', note('OUTSIDE_CONTENT'))
    (cloud / f'{PROJECT}/wiki/symlink.md').symlink_to(outside)
    (cloud / f'{PROJECT}/wiki/symlink-directory').symlink_to(outside.parent, target_is_directory=True)
    (cloud / f'{PROJECT}/wiki/inside-link.md').symlink_to(cloud / f'{PROJECT}/wiki/README.md')
    repo = tmp_path / 'repo'
    # The repository's binding is an authority for selecting the current project.
    write(repo, 'manakit.toml', 'project_slug = "accept-sample"\nprivacy_tier = "cloud-ok"\nspecs_authority = "repo"\n')
    return tmp_path, cloud, local, coco, repo, allowed, forbidden, outside


def read_with(vaults, **kwargs):
    _, cloud, local, coco, _, _, _, _ = vaults
    defaults = dict(coco_home=str(coco), cloud_vault_path=str(cloud),
                    local_private_vault_path=str(local), project_slug='accept-sample',
                    privacy_tier='cloud-ok')
    return read_vault_knowledge(**(defaults | kwargs))


def test_knowledge_index_list_read_and_no_mutation(vaults):
    root, cloud, _, _, _, allowed, forbidden, _ = vaults
    before = snapshot(root)
    index = read_with(vaults, action='index')
    assert index['action'] == 'index'
    assert Path(index['active_vault_root']).resolve() == cloud.resolve()
    assert index['project_slug'] == 'accept-sample'
    assert index['privacy_tier'] == 'cloud-ok'
    entries = [*index['entry_points'], *index['global_docs'], *index['project_docs']]
    actual = {entry['rel_path'] for entry in entries if entry['exists']}
    assert set(allowed) <= actual
    assert not actual.intersection(forbidden)
    wiki = next(entry for entry in entries if entry['rel_path'] == f'{PROJECT}/wiki/README.md')
    assert wiki['summary'] == 'CLOUD_WIKI'
    assert wiki['read_when'] == ['Acceptance lookup']
    assert wiki['status'] == 'active'
    assert wiki['frontmatter_lines'] == 6
    assert index['truncated'] is False
    listing = read_with(vaults, action='list', scope='all')
    assert listing['scope'] == 'all'
    paths = {entry['rel_path'] for entry in listing['docs'] if entry['exists']}
    assert paths == set(allowed)
    assert listing['truncated'] is False
    for rel_path, label in allowed.items():
        result = read_with(vaults, action='read', rel_path=rel_path)
        assert result['rel_path'] == rel_path
        assert f'BODY_CLOUD_{label}' in result['content']
        assert result['privacy_tier'] == 'cloud-ok'
        assert result['truncated'] is False
    assert snapshot(root) == before


@pytest.mark.parametrize('path', [
    f'{OTHER}/wiki/secret.md', f'{PROJECT}/_workernel/secret.md',
    '00 - 📪 Inbox/quick-captures/secret.md', '.obsidian/settings.md',
    f'{PROJECT}/wiki/binary.txt', '90 - 📦 Archive/secret.md',
    '99 - 📎 Attachments/secret.md', f'{PROJECT}/wiki/symlink.md',
    f'{PROJECT}/wiki/inside-link.md', f'{PROJECT}/wiki/symlink-directory/secret.md',
    f'{PROJECT}/wiki/../../../outside/secret.md',
    f'{PROJECT}/wiki/../wiki/README.md',
])
def test_knowledge_read_scope_denials(vaults, path):
    error(lambda: read_with(vaults, action='read', rel_path=path), 'PATH_SCOPE_VIOLATION')


def test_knowledge_absolute_path_denial(vaults):
    *_, outside = vaults
    error(lambda: read_with(vaults, action='read', rel_path=str(outside)), 'PATH_SCOPE_VIOLATION')


def test_knowledge_active_privacy_separation_and_repo_conflict(vaults):
    root, cloud, local, coco, repo, _, _, _ = vaults
    before = snapshot(root)
    private = read_with(vaults, action='read', privacy_tier='LOCAL_ONLY', rel_path=f'{PROJECT}/wiki/README.md')
    assert Path(private['active_vault_root']).resolve() == local.resolve()
    assert 'BODY_LOCAL_WIKI' in private['content']
    index = read_with(vaults, action='index', privacy_tier='LOCAL_ONLY')
    assert 'DASHBOARD' not in json.dumps(index)
    assert 'CLOUD_' not in json.dumps(index)
    error(lambda: read_with(vaults, action='read', privacy_tier='LOCAL_ONLY', rel_path='Dashboard.md'), 'PATH_SCOPE_VIOLATION')
    error(lambda: read_with(vaults, action='index', repo_root=str(repo), privacy_tier='LOCAL_ONLY'), 'PRIVACY_TIER_CONFLICT')
    assert snapshot(root) == before
    # A conflicting declaration in the bound project's AGENTS.md must fail closed.
    write(cloud, f'{PROJECT}/AGENTS.md', note('WRONG_TIER', tier='LOCAL_ONLY'))
    error(lambda: read_vault_knowledge(action='index', repo_root=str(repo), coco_home=str(coco)), 'PRIVACY_TIER_CONFLICT')


def test_knowledge_missing_private_root_does_not_create_it(vaults):
    root, _, _, _, _, _, _, _ = vaults
    missing = root / 'first-time' / 'Vault'
    before = snapshot(root)
    for action in ('index', 'list', 'read'):
        kwargs = {'rel_path': f'{PROJECT}/wiki/README.md'} if action == 'read' else {}
        error(lambda: read_with(vaults, action=action, privacy_tier='LOCAL_ONLY',
                                local_private_vault_path=str(missing), **kwargs), 'VAULT_NOT_FOUND')
    assert not missing.parent.exists()
    assert snapshot(root) == before


def test_knowledge_line_limits_and_preview_bounds(vaults):
    _, cloud, *_ = vaults
    long_path = f'{PROJECT}/wiki/long.md'
    lines = [f'LINE_{number:04}' for number in range(1, 601)]
    write(cloud, long_path, '\n'.join(lines) + '\n')
    for count in (1, 500):
        result = read_with(vaults, action='read', rel_path=long_path, max_lines=count)
        assert result['content'].splitlines() == lines[:count]
        assert result['line_count'] == count
        assert result['truncated'] is True
    for count in (0, 501, -1):
        error(lambda: read_with(vaults, action='read', rel_path=long_path, max_lines=count))
    big_path = f'{PROJECT}/wiki/oversize.md'
    write(cloud, big_path, 'x' * (256 * 1024 + 1))
    error(lambda: read_with(vaults, action='read', rel_path=big_path))
    at_limit = f'{PROJECT}/wiki/limit.md'
    beyond_limit = f'{PROJECT}/wiki/beyond-limit.md'
    for path, padding, summary in ((at_limit, 17, 'HEADER_VALID'), (beyond_limit, 18, 'HEADER_BEYOND_LIMIT')):
        # opener + summary + N one-line YAML comments + closer = 20 or 21 lines.
        header = ['---', f'summary: {summary}', *['# padding'] * padding, '---']
        write(cloud, path, '\n'.join([*header, 'BODY_END', '']))
    result = read_with(vaults, action='read', rel_path=at_limit, frontmatter_only=True)
    assert 'HEADER_VALID' in json.dumps(result['frontmatter'])
    assert 'BODY_END' not in result['content']
    result = read_with(vaults, action='read', rel_path=beyond_limit, frontmatter_only=True)
    assert 'HEADER_BEYOND_LIMIT' not in json.dumps(result['frontmatter'])
    assert not result['content']
    index = read_with(vaults, action='index')
    docs = {entry['rel_path']: entry for entry in index['project_docs']}
    assert docs[at_limit]['summary'] == 'HEADER_VALID'
    assert docs[at_limit]['frontmatter_lines'] == 20
    assert 'HEADER_BEYOND_LIMIT' not in json.dumps(docs[beyond_limit])


@pytest.fixture
def host_fixture(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    for variable in ('CODEX_HOME', 'GEMINI_HOME', 'AGY_HOME', 'XDG_CONFIG_HOME', 'COCO_HOME'):
        monkeypatch.delenv(variable, raising=False)
    coco = home / '.agents/.coco'
    binary = write(coco, 'bin/workernel-mcp', '#!/bin/sh\nexit 0\n')
    binary.chmod(0o700)
    return home, coco, binary


def register(host_fixture, **kwargs):
    _, coco, binary = host_fixture
    defaults = dict(host='all', coco_home=str(coco), mcp_bin=str(binary), dry_run=False)
    return register_host_mcp(**(defaults | kwargs))


def test_host_registration_preserving_existing_config_and_idempotent(host_fixture):
    home, _, binary = host_fixture
    codex = write(home, '.codex/config.toml', '''# unrelated user comment
model = "test-model"
[mcp_servers.example]
command = "/nonexistent/other-tool"
args = ["--unrelated"]
[mcp_servers.workernel]
command = "/old/workernel-mcp"
args = ["--old"]
[profiles.example]
model = "another-model"
''')
    agy_original = {'otherSetting': {'nested': True}, 'mcpServers': {
        'example': {'command': '/nonexistent/other-tool', 'args': ['--unrelated']},
        'workernel': {'command': '/old/workernel-mcp', 'args': ['--old']},
    }}
    agy = write(home, '.gemini/config/mcp_config.json', json.dumps(agy_original))
    codex.chmod(0o644)
    agy.chmod(0o644)
    before_codex = tomllib.loads(codex.read_text())
    before_snapshot = snapshot(home)
    register(host_fixture, dry_run=True)
    assert snapshot(home) == before_snapshot
    register(host_fixture)
    codex_data = tomllib.loads(codex.read_text())
    assert codex_data['mcp_servers']['workernel'] == {'command': str(binary), 'args': []}
    expected_codex = before_codex.copy()
    expected_codex['mcp_servers'] = dict(before_codex['mcp_servers'], workernel={'command': str(binary), 'args': []})
    assert codex_data == expected_codex
    assert '# unrelated user comment' in codex.read_text()
    agy_data = json.loads(agy.read_text())
    agy_original['mcpServers']['workernel'] = {'command': str(binary), 'args': []}
    assert agy_data == agy_original
    assert stat.S_IMODE(codex.stat().st_mode) == 0o600
    assert stat.S_IMODE(agy.stat().st_mode) == 0o600
    first_content = (codex.read_bytes(), agy.read_bytes())
    register(host_fixture)
    assert (codex.read_bytes(), agy.read_bytes()) == first_content


def test_host_registration_dry_run_missing_configs_and_create(host_fixture):
    home, _, binary = host_fixture
    before = snapshot(home)
    register(host_fixture, dry_run=True)
    assert snapshot(home) == before
    register(host_fixture)
    codex = home / '.codex/config.toml'
    agy = home / '.gemini/config/mcp_config.json'
    assert tomllib.loads(codex.read_text())['mcp_servers']['workernel'] == {'command': str(binary), 'args': []}
    assert json.loads(agy.read_text())['mcpServers']['workernel'] == {'command': str(binary), 'args': []}
    for path in (codex, agy):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize('host,relative_path', [('codex', '.codex/config.toml'), ('agy', '.gemini/config/mcp_config.json')])
@pytest.mark.parametrize('symlink_directory', [False, True])
def test_host_registration_denies_symlink(host_fixture, host, relative_path, symlink_directory):
    home, _, _ = host_fixture
    target = write(home, 'outside-target/config', 'protect this file\n')
    path = home / relative_path
    if symlink_directory:
        path.parent.parent.mkdir(parents=True, exist_ok=True)
        path.parent.symlink_to(target.parent, target_is_directory=True)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(target)
    before = snapshot(home)
    error(lambda: register(host_fixture, host=host))
    assert snapshot(home) == before


def test_knowledge_caps_and_nested_scope_fences(vaults):
    _, cloud, _, _, _, _, _, outside = vaults
    for number in range(101):
        write(cloud, f'{PROJECT}/wiki/notes/{number:03}.md', note(str(number)))
    for path in (f'{PROJECT}/wiki/_workernel/private.md',
                 f'{GLOBAL}/.git/secret.md', f'{PROJECT}/wiki/99 - 📎 Attachments/file.md'):
        write(cloud, path, note('DENIED_NESTED'))
        error(lambda: read_with(vaults, action='read', rel_path=path), 'PATH_SCOPE_VIOLATION')
    fifo = cloud / PROJECT / 'wiki/pipe.md'
    os.mkfifo(fifo)
    linked = cloud / PROJECT / 'wiki/hardlink.md'
    os.link(outside, linked)
    for path in (fifo, linked):
        error(lambda: read_with(vaults, action='read', rel_path=str(path.relative_to(cloud))),
              'PATH_SCOPE_VIOLATION')
    result = read_with(vaults, action='list', scope='project')
    assert result['truncated'] and len(result['docs']) == 100
    index = read_with(vaults)
    assert index['truncated'] and len(index['project_docs']) == 100
    assert 'DENIED_NESTED' not in json.dumps(index)


def test_knowledge_configured_path_overlap_and_repo_symlink(vaults):
    _, cloud, local, coco, repo, *_ = vaults
    error(lambda: read_with(vaults, privacy_tier='LOCAL_ONLY', local_private_vault_path=cloud),
          'PRIVACY_TIER_CONFLICT')
    error(lambda: read_with(vaults, vault_root=local), 'PRIVACY_TIER_CONFLICT')
    config = repo / 'manakit.toml'
    config.rename(repo / 'outside.toml')
    config.symlink_to(repo / 'outside.toml')
    error(lambda: read_vault_knowledge(repo_root=repo, coco_home=coco), 'PATH_SCOPE_VIOLATION')


def test_host_registration_status_and_cli_dry_run(host_fixture, capsys):
    from workernel.interfaces.cli import main
    from workernel.interfaces.setup_ops import _mcp_registration_status

    home, coco, binary = host_fixture
    before = snapshot(home)
    assert not any(host['configured'] for host in _mcp_registration_status().values())
    assert main(['setup', 'register-mcp', '--host', 'codex', '--coco-home', str(coco),
                 '--dry-run']) == 0
    planned = json.loads(capsys.readouterr().out)
    assert planned['dry_run'] and planned['mcp_bin'] == str(binary)
    assert snapshot(home) == before
    register(host_fixture, host='codex')
    before = snapshot(home)
    status = _mcp_registration_status()
    assert status['codex']['configured'] and not status['agy']['configured']
    assert snapshot(home) == before


@pytest.mark.parametrize('owned', [
    b'mcp_servers.workernel.command = "old"\r\n',
    b'[mcp_servers]\r\nworkernel = {command = "old"}\r\n',
    b'[mcp_servers."workernel"]\r\ncommand = "old"\r\n',
])
def test_codex_registration_preserves_unrelated_toml_verbatim(host_fixture, owned):
    home, _, binary = host_fixture
    prefix = b'# keep spacing and line endings\r\nprofile =   "sample"\r\n'
    suffix = b'# another server\r\n[mcp_servers.other]\r\ncommand = "other"\r\n'
    path = home / '.codex/config.toml'
    path.parent.mkdir()
    path.write_bytes(prefix + owned + suffix)
    register(host_fixture, host='codex')
    content = path.read_bytes()
    assert content.startswith(prefix) and suffix in content
    parsed = tomllib.loads(content.decode())
    assert parsed['mcp_servers'] == {'other': {'command': 'other'},
                                     'workernel': {'command': str(binary), 'args': []}}


def test_registration_preflights_both_configs(host_fixture):
    home, _, _ = host_fixture
    write(home, '.gemini/config/mcp_config.json', '{"mcpServers": {}, "mcpServers": {}}')
    before = snapshot(home)
    for dry_run in (True, False):
        error(lambda: register(host_fixture, dry_run=dry_run), 'CONFIG_INVALID')
        assert snapshot(home) == before


def test_repo_bound_vault_paths_resolve_relative_to_repo(vaults):
    _, _, _, coco, repo, *_ = vaults
    root = repo / 'bound-vault'
    write(root, 'AGENTS.md', note('REPO_BOUND'))
    write(repo, 'manakit.toml',
          'project_slug = "accept-sample"\nprivacy_tier = "cloud-ok"\nvault_path = "bound-vault"\n')
    result = read_vault_knowledge(repo_root=repo, coco_home=coco, action='read', rel_path='AGENTS.md')
    assert result['active_vault_root'] == str(root)
    assert 'BODY_REPO_BOUND' in result['content']
