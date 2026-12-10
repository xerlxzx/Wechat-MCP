"""next_action in status and archive output; live status needs no archive and no watcher."""
import asyncio
import json

from mcp import Client

from tests.integration.test_mcp_service import archive_case, service_case
from tests.unit.test_next_action import ENVIRONMENT


def test_live_status_needs_no_archive_and_no_watcher(tmp_path, monkeypatch):
    from wechat_bridge.core.errors import BridgeError
    from wechat_bridge.mcp.server import create_server
    monkeypatch.setattr('wechat_bridge.cli.doctor', lambda state_dir: ENVIRONMENT)
    case, _ = service_case(tmp_path)

    async def status(server):
        async with Client(server) as client:
            return (await client.call_tool('status', {})).structured_content

    for watch in (False, True):
        result = asyncio.run(status(create_server(case.config, watch=watch)))
        assert result['next_action'] == 'none' and result['ready_for_local_queries'] is True
        assert result['reading'] == 'live' and result['source_error'] is None
        assert result['legacy_archive_present'] is False
    # Without an archive, serve starts no watcher and creates no archive file.
    assert not (case.config.state_dir / 'archive.sqlite3').exists()
    archived, _ = archive_case(tmp_path / 'archived')
    archive = archived.config.state_dir / 'archive.sqlite3'
    before = archive.stat()
    for watch in (False, True):
        result = asyncio.run(status(create_server(archived.config, watch=watch)))
        assert result['legacy_archive_present'] is True and result['next_action'] == 'none'
    # serve leaves an existing archive alone: no watcher lock, no import, no write.
    assert not (archived.config.state_dir / '.archive-watcher.lock').exists()
    after = archive.stat()
    assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)


def test_mcp_package_never_imports_the_archive():
    import ast
    from pathlib import Path
    import wechat_bridge.mcp as mcp_package
    for path in Path(mcp_package.__file__).parent.rglob('*.py'):
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if isinstance(node, ast.ImportFrom):
                names = [node.module or ''] + [alias.name for alias in node.names]
            elif isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            else:
                continue
            assert not any(name == 'archive' or name.startswith('archive.') or '.archive' in name
                           for name in names), path.name


def test_archive_status_cli_reports_restart_until_a_watcher_holds_the_lock(tmp_path, capsys, monkeypatch):
    import os
    from wechat_bridge.archive.watcher import _try_watcher_lock
    from wechat_bridge.cli import main
    monkeypatch.setattr('wechat_bridge.cli.doctor', lambda state_dir: ENVIRONMENT)
    case, _ = archive_case(tmp_path)
    args = ['--state-dir', str(case.config.state_dir), 'archive-status']
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)['next_action'] == 'restart_server'
    assert not (case.config.state_dir / '.archive-watcher.lock').exists()
    fd = _try_watcher_lock(case.config)
    try:
        assert main(args) == 0
        assert json.loads(capsys.readouterr().out)['next_action'] == 'none'
    finally:
        os.close(fd)
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)['next_action'] == 'restart_server'


def test_failed_archive_refresh_carries_next_action(tmp_path, capsys, monkeypatch):
    from wechat_bridge.cli import main
    case, _ = service_case(tmp_path)
    monkeypatch.setattr('wechat_bridge.archive.importer.refresh_archive',
                        lambda config: {'status': 'failed', 'error': 'source_changed'})
    assert main(['--state-dir', str(case.config.state_dir), 'archive-refresh']) == 2
    assert json.loads(capsys.readouterr().out) == {'status': 'failed', 'error': 'source_changed',
                                                   'next_action': 'retry_later'}


def test_status_and_archive_status_agree_when_only_the_keys_are_missing(tmp_path, capsys, monkeypatch):
    from wechat_bridge.cli import main
    from wechat_bridge.mcp.server import create_server
    monkeypatch.setattr('wechat_bridge.cli.doctor', lambda state_dir: ENVIRONMENT)
    case, _ = archive_case(tmp_path)
    (case.config.state_dir / 'keys.json').unlink()

    async def status():
        async with Client(create_server(case.config, watch=False)) as client:
            return (await client.call_tool('status', {})).structured_content
    result = asyncio.run(status())
    assert result['next_action'] == 'ask_user_consent_for_setup'
    assert result['saved_key_error'] == 'invalid_private_state'  # The reported field is unchanged.
    assert main(['--state-dir', str(case.config.state_dir), 'archive-status']) == 0
    assert json.loads(capsys.readouterr().out)['next_action'] == 'ask_user_consent_for_setup'
    monkeypatch.setattr('wechat_bridge.cli.doctor',
                        lambda state_dir: ENVIRONMENT | {'wechat_version': '4.2.0', 'wechat_build': '270348'})
    assert asyncio.run(status())['next_action'] == 'wait_for_project_update'
