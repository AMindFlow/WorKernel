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
from workernel.vault.propose import propose_vault_note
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
        f'{GLOBAL}/README.md': 'GLOBAL_INDEX',
        f'{GLOBAL}/standards/preference.md': 'GLOBAL_PREFERENCE',
        f'{PROJECT}/README.md': 'PROJECT',
        f'{PROJECT}/pitfalls/README.md': 'PITFALLS',
        f'{PROJECT}/pitfalls/macos-seatbelt.md': 'DOMAIN',
        f'{PROJECT}/adr/design.md': 'ADR',
        f'{PROJECT}/handoffs/CURRENT.md': 'HANDOFF',
        f'{PROJECT}/inbox/proposal.md': 'INBOX',
    }
    for path, label in allowed.items():
        for vault, prefix, tier in ((cloud, 'CLOUD_', 'cloud-ok'), (local, 'LOCAL_', 'LOCAL_ONLY')):
            declared_tier = tier if path in (f'{PROJECT}/README.md', f'{PROJECT}/handoffs/CURRENT.md') else None
            write(vault, path, note(prefix + label, tier=declared_tier))
    forbidden = [
        f'{OTHER}/pitfalls/secret.md',
        f'{PROJECT}/wiki/README.md', f'{PROJECT}/AGENTS.md',
        f'{PROJECT}/handoffs/archive/old.md', f'{PROJECT}/specs/old.md',
        f'{PROJECT}/_workernel/secret.md',
        '00 - 📪 Inbox/quick-captures/secret.md',
        '.obsidian/settings.md',
        f'{PROJECT}/pitfalls/binary.txt',
        '90 - 📦 Archive/secret.md',
        '99 - 📎 Attachments/secret.md',
    ]
    for path in forbidden:
        for vault in (cloud, local):
            write(vault, path, note('DENIED_CONTENT_' + str(forbidden.index(path))))
    outside = write(tmp_path, 'outside/secret.md', note('OUTSIDE_CONTENT'))
    for vault in (cloud, local):
        (vault / f'{PROJECT}/pitfalls/symlink.md').symlink_to(outside)
        (vault / f'{PROJECT}/pitfalls/symlink-directory').symlink_to(outside.parent, target_is_directory=True)
        (vault / f'{PROJECT}/pitfalls/inside-link.md').symlink_to(vault / f'{PROJECT}/pitfalls/README.md')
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


@pytest.mark.parametrize("tier,prefix", [("cloud-ok", "CLOUD"), ("LOCAL_ONLY", "LOCAL")])
def test_knowledge_index_list_read_and_no_mutation(vaults, tier, prefix):
    root, cloud, local, _, _, allowed, forbidden, _ = vaults
    active = cloud if tier == "cloud-ok" else local
    before = snapshot(root)
    index = read_with(vaults, action='index', privacy_tier=tier)
    assert index['action'] == 'index'
    assert Path(index['active_vault_root']).resolve() == active.resolve()
    assert index['project_slug'] == 'accept-sample'
    assert index['privacy_tier'] == tier
    entries = [*index['entry_points'], *index['global_docs'], *index['project_docs']]
    actual = {entry['rel_path'] for entry in entries if entry['exists']}
    assert set(allowed) == actual
    assert index['specs_authority'] == 'repo'
    assert {entry['rel_path'] for entry in index['entry_points']} == {
        'AGENTS.md', 'Dashboard.md', f'{GLOBAL}/README.md', f'{PROJECT}/README.md',
        f'{PROJECT}/pitfalls/README.md', f'{PROJECT}/handoffs/CURRENT.md',
    }
    assert not actual.intersection(forbidden)
    pitfalls = next(entry for entry in entries if entry['rel_path'] == f'{PROJECT}/pitfalls/README.md')
    assert pitfalls['summary'] == f'{prefix}_PITFALLS'
    assert pitfalls['read_when'] == ['Acceptance lookup']
    assert pitfalls['status'] == 'active'
    assert pitfalls['frontmatter_lines'] == 6
    assert index['truncated'] is False
    listing = read_with(vaults, action='list', scope='all', privacy_tier=tier)
    assert listing['scope'] == 'all'
    paths = {entry['rel_path'] for entry in listing['docs'] if entry['exists']}
    assert paths == set(allowed)
    assert len(listing['docs']) == len(paths)
    assert listing['truncated'] is False
    for rel_path, label in allowed.items():
        result = read_with(vaults, action='read', rel_path=rel_path, privacy_tier=tier)
        assert result['rel_path'] == rel_path
        assert f'BODY_{prefix}_{label}' in result['content']
        assert result['privacy_tier'] == tier
        assert result['truncated'] is False
    assert snapshot(root) == before


@pytest.mark.parametrize('path', [
    f'{OTHER}/pitfalls/secret.md', f'{PROJECT}/_workernel/secret.md',
    f'{PROJECT}/wiki/README.md', f'{PROJECT}/AGENTS.md',
    f'{PROJECT}/handoffs/archive/old.md', f'{PROJECT}/specs/old.md',
    '00 - 📪 Inbox/quick-captures/secret.md', '.obsidian/settings.md',
    f'{PROJECT}/pitfalls/binary.txt', '90 - 📦 Archive/secret.md',
    '99 - 📎 Attachments/secret.md', f'{PROJECT}/pitfalls/symlink.md',
    f'{PROJECT}/pitfalls/inside-link.md', f'{PROJECT}/pitfalls/symlink-directory/secret.md',
    f'{PROJECT}/pitfalls/../../../outside/secret.md',
    f'{PROJECT}/pitfalls/../pitfalls/README.md',
])
@pytest.mark.parametrize("tier", ["cloud-ok", "LOCAL_ONLY"])
def test_knowledge_read_scope_denials(vaults, path, tier):
    error(lambda: read_with(vaults, action='read', rel_path=path, privacy_tier=tier), 'PATH_SCOPE_VIOLATION')


def test_knowledge_absolute_path_denial(vaults):
    *_, outside = vaults
    error(lambda: read_with(vaults, action='read', rel_path=str(outside)), 'PATH_SCOPE_VIOLATION')


def test_knowledge_active_privacy_separation_and_repo_conflict(vaults):
    root, cloud, local, coco, repo, _, _, _ = vaults
    before = snapshot(root)
    private = read_with(vaults, action='read', privacy_tier='LOCAL_ONLY', rel_path=f'{PROJECT}/pitfalls/README.md')
    assert Path(private['active_vault_root']).resolve() == local.resolve()
    assert 'BODY_LOCAL_PITFALLS' in private['content']
    index = read_with(vaults, action='index', privacy_tier='LOCAL_ONLY')
    assert 'LOCAL_DASHBOARD' in json.dumps(index)
    assert 'CLOUD_' not in json.dumps(index)
    error(lambda: read_with(vaults, action='index', repo_root=str(repo), privacy_tier='LOCAL_ONLY'), 'PRIVACY_TIER_CONFLICT')
    assert snapshot(root) == before

@pytest.mark.parametrize("relative", ["README.md", "handoffs/CURRENT.md"])
@pytest.mark.parametrize("tier", ["cloud-ok", "LOCAL_ONLY"])
@pytest.mark.parametrize("padding", [0, 20])
def test_knowledge_project_declaration_mismatch(vaults, relative, tier, padding):
    root, cloud, local, *_ = vaults
    vault = cloud if tier == "cloud-ok" else local
    other_tier = "LOCAL_ONLY" if tier == "cloud-ok" else "cloud-ok"
    content = note('WRONG_TIER', tier=other_tier).replace('privacy_tier:', '# padding\n' * padding + 'privacy_tier:')
    write(vault, f'{PROJECT}/{relative}', content)
    before = snapshot(root)
    for action in ('index', 'list', 'read'):
        error(lambda: read_with(vaults, action=action, privacy_tier=tier, rel_path='AGENTS.md'),
              'PRIVACY_TIER_CONFLICT')
    assert snapshot(root) == before


@pytest.mark.parametrize("binding", [
    '"privacy_tier": LOCAL_ONLY', "'privacy_tier': LOCAL_ONLY",
    "privacy_tier : LOCAL_ONLY", "  privacy_tier: LOCAL_ONLY",
    "{privacy_tier: LOCAL_ONLY}", r'"privacy\u005ftier": LOCAL_ONLY',
    "summary: |\n  ---\nprivacy_tier: LOCAL_ONLY",
    "&root {privacy_tier: LOCAL_ONLY}",
])
def test_knowledge_rejects_noncanonical_conflicting_privacy_keys(vaults, binding):
    _, cloud, *_ = vaults
    write(cloud, f'{PROJECT}/README.md', f"---\n{binding}\n---\n")
    error(lambda: read_with(vaults), "PRIVACY_TIER_CONFLICT")


def test_knowledge_rejects_configured_cloud_private_overlap(vaults):
    root, cloud, _, coco, *_ = vaults
    write(coco, "config.json", json.dumps({"vault_path": str(cloud),
                                           "local_private_vault_path": str(cloud / "private")}))
    before = snapshot(root)
    error(lambda: read_vault_knowledge(coco_home=coco, privacy_tier="LOCAL_ONLY"),
          "PRIVACY_TIER_CONFLICT")
    assert snapshot(root) == before


def test_knowledge_index_rejects_legacy_spec_authority(vaults):
    root, _, _, _, repo, *_ = vaults
    contract = repo / "manakit.toml"
    contract.write_text(contract.read_text().replace('specs_authority = "repo"', 'specs_authority = "vault"'))
    before = snapshot(root)
    error(lambda: read_with(vaults, repo_root=repo), "SPEC_AUTHORITY_INVALID")
    assert snapshot(root) == before


@pytest.mark.parametrize("scope", ["global", "project"])
@pytest.mark.parametrize("explicit", [True, False])
def test_local_only_proposal_configured_root_and_cloud_firewall(tmp_path, scope, explicit):
    workspace = tmp_path / "workspace"
    cloud = workspace / "Cloud"
    local = workspace / "Vault"
    explicit_cloud = tmp_path / "other-cloud"
    coco = tmp_path / "coco"
    write(coco, "config.json", json.dumps({"workspace_home": str(workspace)}))
    write(cloud, "sentinel.md", "cloud untouched")
    write(explicit_cloud, "sentinel.md", "other cloud untouched")
    payload = dict(project_slug="sample", scope=scope, slug="local-note", action="create",
                   suggested_target="pitfalls/macos.md", summary="Local note",
                   read_when=["Working on macOS"], body="# Local memory",
                   source_harness="codex", source_device="test", privacy_tier="LOCAL_ONLY",
                   coco_home=coco)
    before = snapshot(tmp_path)
    for cloud_root in (cloud, explicit_cloud):
        for bad in (cloud_root, cloud_root / "nested", cloud_root.parent):
            error(lambda: propose_vault_note(**payload, vault_root=bad,
                                             cloud_vault_path=explicit_cloud),
                  "PRIVACY_TIER_CONFLICT")
    error(lambda: propose_vault_note(**payload, vault_root=cloud, local_private_vault_path=local),
          "PRIVACY_TIER_CONFLICT")
    error(lambda: propose_vault_note(**payload, cloud_vault_path=local),
          "PRIVACY_TIER_CONFLICT")
    assert snapshot(tmp_path) == before
    assert not local.exists()
    routing = {"cloud_vault_path": explicit_cloud} if explicit else {}
    result = propose_vault_note(**payload, **routing)
    parent = local / ("00 - 📪 Inbox/proposals" if scope == "global"
                      else f"{PROJECTS}/sample/inbox")
    path = parent / "local-note.md"
    original = path.read_bytes()
    inode = path.stat().st_ino
    assert Path(result["proposal_path"]) == path
    assert b"# Local memory" in original
    error(lambda: propose_vault_note(**(payload | {"body": "Revised note"}),
                                     **routing), "VAULT_IMMUTABLE_CONFLICT")
    assert path.read_bytes() == original and path.stat().st_ino == inode
    assert list(parent.iterdir()) == [path]
    assert not (workspace / "Codesktop").exists()
    assert not (workspace / "Cleanroom").exists()
    assert snapshot(cloud) == {"sentinel.md": before["workspace/Cloud/sentinel.md"]}
    assert snapshot(explicit_cloud) == {"sentinel.md": before["other-cloud/sentinel.md"]}


def test_workspace_rebase_preserves_configured_cloud_firewall(tmp_path, monkeypatch):
    original = tmp_path / "original"
    effective = tmp_path / "effective"
    coco = tmp_path / "coco"
    cloud = original / "Cloud"
    write(coco, "config.json", json.dumps({"workspace_home": str(original), "vault_path": str(cloud)}))
    write(cloud, "sentinel.md", "cloud untouched")
    monkeypatch.setenv("COCO_WORKSPACE_HOME", str(effective))
    before = snapshot(tmp_path)
    for root in (cloud, effective / "Cloud"):
        error(lambda: propose_vault_note(project_slug="sample", scope="global", slug="local-note",
                                         action="create", suggested_target="10 - 🧠 Global/README.md",
                                         summary="Local note", read_when=["Working locally"], body="# Local",
                                         source_harness="codex", source_device="test",
                                         privacy_tier="LOCAL_ONLY", coco_home=coco, vault_root=root),
              "PRIVACY_TIER_CONFLICT")
        error(lambda: read_vault_knowledge(coco_home=coco, privacy_tier="LOCAL_ONLY", vault_root=root),
              "PRIVACY_TIER_CONFLICT")
    assert snapshot(tmp_path) == before


def test_knowledge_missing_private_root_does_not_create_it(vaults):
    root, _, _, _, _, _, _, _ = vaults
    missing = root / 'first-time' / 'Vault'
    before = snapshot(root)
    for action in ('index', 'list', 'read'):
        kwargs = {'rel_path': f'{PROJECT}/pitfalls/README.md'} if action == 'read' else {}
        error(lambda: read_with(vaults, action=action, privacy_tier='LOCAL_ONLY',
                                local_private_vault_path=str(missing), **kwargs), 'VAULT_NOT_FOUND')
    assert not missing.parent.exists()
    assert snapshot(root) == before


def test_knowledge_line_limits_and_preview_bounds(vaults):
    _, cloud, *_ = vaults
    long_path = f'{PROJECT}/pitfalls/long.md'
    lines = [f'LINE_{number:04}' for number in range(1, 601)]
    write(cloud, long_path, '\n'.join(lines) + '\n')
    for count in (1, 500):
        result = read_with(vaults, action='read', rel_path=long_path, max_lines=count)
        assert result['content'].splitlines() == lines[:count]
        assert result['line_count'] == count
        assert result['truncated'] is True
    for count in (0, 501, -1):
        error(lambda: read_with(vaults, action='read', rel_path=long_path, max_lines=count))
    big_path = f'{PROJECT}/pitfalls/oversize.md'
    write(cloud, big_path, 'x' * (256 * 1024 + 1))
    error(lambda: read_with(vaults, action='read', rel_path=big_path))
    at_limit = f'{PROJECT}/pitfalls/limit.md'
    beyond_limit = f'{PROJECT}/pitfalls/beyond-limit.md'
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
        write(cloud, f'{PROJECT}/pitfalls/notes/{number:03}.md', note(str(number)))
    for path in (f'{PROJECT}/pitfalls/_workernel/private.md',
                 f'{GLOBAL}/.git/secret.md', f'{PROJECT}/pitfalls/99 - 📎 Attachments/file.md'):
        write(cloud, path, note('DENIED_NESTED'))
        error(lambda: read_with(vaults, action='read', rel_path=path), 'PATH_SCOPE_VIOLATION')
    fifo = cloud / PROJECT / 'pitfalls/pipe.md'
    os.mkfifo(fifo)
    linked = cloud / PROJECT / 'pitfalls/hardlink.md'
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


def test_cross_review_vault_v2_rebase_firewall_and_block_scalar_frontmatter(vaults, monkeypatch):
    from workernel.vault.ledger import resolve_project_vault_root

    tmp, cloud, local, coco, repo, *_ = vaults
    rebased = tmp / 'rebased-workspace'
    monkeypatch.setenv('COCO_WORKSPACE_HOME', str(rebased))
    # 1. Under COCO_WORKSPACE_HOME rebasing, cloud-ok still blocks targeting stored private Vault or rebasing into stored vaults.
    error(lambda: read_vault_knowledge(
        coco_home=coco, privacy_tier='cloud-ok', vault_root=str(local),
        action='index', project_slug='accept-sample'), 'PRIVACY_TIER_CONFLICT')
    error(lambda: read_vault_knowledge(
        coco_home=coco, privacy_tier='cloud-ok', vault_root=str(cloud / '20 - 🚀 Projects/other-project'),
        action='index', project_slug='accept-sample'), 'PATH_SCOPE_VIOLATION')
    error(lambda: resolve_project_vault_root(
        'cloud-ok', cloud_vault_path=str(local), coco_home=coco), 'PRIVACY_TIER_CONFLICT')
    # 2. Conflicting vault_root vs local_private_vault_path under LOCAL_ONLY fails closed.
    error(lambda: read_vault_knowledge(
        coco_home=coco, privacy_tier='LOCAL_ONLY', vault_root=str(cloud),
        local_private_vault_path=str(local), action='index', project_slug='accept-sample'),
          'PRIVACY_TIER_CONFLICT')
    # 3. Indented example inside a YAML block scalar does not trigger false PRIVACY_TIER_CONFLICT.
    monkeypatch.delenv('COCO_WORKSPACE_HOME', raising=False)
    write(cloud, f'{PROJECT}/README.md',
          '---\nprivacy_tier: cloud-ok\nsummary: |\n  example:\n  privacy_tier: LOCAL_ONLY\n---\n# Hub\n')
    res = read_with(vaults, action='read', rel_path=f'{PROJECT}/README.md')
    assert '# Hub' in res['content']
