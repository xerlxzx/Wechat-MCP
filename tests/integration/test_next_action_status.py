"""next_action in status and archive output, including restart_server after a first import."""
import asyncio
import json

from mcp import Client

from tests.integration.test_mcp_service import service_case
from tests.unit.test_next_action import ENVIRONMENT


def test_status_needs_no_restart_when_a_watcher_runs_or_watching_is_off(tmp_path, monkeypatch):
    import os
    from wechat_bridge.archive.watcher import _try_watcher_lock
    from wechat_bridge.core.errors import BridgeError
    from wechat_bridge.mcp.server import create_server
    monkeypatch.setattr('wechat_bridge.cli.doctor', lambda state_dir: ENVIRONMENT)
    case, _ = service_case(tmp_path)

    async def status(server):
        async with Client(server) as client:
            return (await client.call_tool('status', {})).structured_content['next_action']

    assert asyncio.run(status(create_server(case.config, watch=True))) == 'none'
    assert asyncio.run(status(create_server(case.config, watch=False))) == 'none'
    # A server started before the first import never started its watcher.
    def not_ready(config):
        raise BridgeError('archive_not_ready')
    monkeypatch.setattr('wechat_bridge.mcp.server.ArchiveWatcher', not_ready)
    assert asyncio.run(status(create_server(case.config, watch=True))) == 'restart_server'
    monkeypatch.undo()
    monkeypatch.setattr('wechat_bridge.cli.doctor', lambda state_dir: ENVIRONMENT)
    # Another session's watcher covers this state directory.
    fd = _try_watcher_lock(case.config)
    try:
        assert asyncio.run(status(create_server(case.config, watch=True))) == 'none'
    finally:
        os.close(fd)


def test_archive_status_cli_reports_restart_until_a_watcher_holds_the_lock(tmp_path, capsys, monkeypatch):
    import os
    from wechat_bridge.archive.watcher import _try_watcher_lock
    from wechat_bridge.cli import main
    monkeypatch.setattr('wechat_bridge.cli.doctor', lambda state_dir: ENVIRONMENT)
    case, _ = service_case(tmp_path)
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
                                                   'next_action': 'run_archive_refresh'}


def test_status_and_archive_status_agree_when_only_the_keys_are_missing(tmp_path, capsys, monkeypatch):
    from wechat_bridge.cli import main
    from wechat_bridge.mcp.server import create_server
    monkeypatch.setattr('wechat_bridge.cli.doctor', lambda state_dir: ENVIRONMENT)
    case, _ = service_case(tmp_path)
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
