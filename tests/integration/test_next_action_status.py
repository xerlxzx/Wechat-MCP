"""next_action in status; live status needs no archive, and an old archive only adds optional cleanup."""
import asyncio

from mcp import Client

from tests.integration.test_mcp_service import service_case
from tests.unit.test_next_action import ENVIRONMENT


async def _status(server):
    async with Client(server) as client:
        return (await client.call_tool('status', {})).structured_content


def legacy_archive(cfg):
    """A placeholder where v0.2.0 kept its archive; the bridge only checks that the file exists."""
    path = cfg.state_dir / 'archive.sqlite3'
    path.write_bytes(b'synthetic placeholder')
    return path


def test_live_status_needs_no_archive(tmp_path, monkeypatch):
    from wechat_bridge.mcp.server import create_server
    monkeypatch.setattr('wechat_bridge.environment.doctor', lambda state_dir: ENVIRONMENT)
    case, _ = service_case(tmp_path)
    result = asyncio.run(_status(create_server(case.config)))
    assert result['next_action'] == 'none' and result['ready_for_local_queries'] is True
    assert result['reading'] == 'live' and result['source_error'] is None
    assert result['legacy_archive_present'] is False and 'legacy_archive_hint' not in result
    assert sorted(p.name for p in case.config.state_dir.iterdir() if 'archive' in p.name) == []


def test_an_old_archive_gets_a_hint_but_no_next_action_and_is_left_alone(tmp_path, monkeypatch):
    from wechat_bridge.mcp.server import create_server
    monkeypatch.setattr('wechat_bridge.environment.doctor', lambda state_dir: ENVIRONMENT)
    case, _ = service_case(tmp_path)
    archive = legacy_archive(case.config)
    before = archive.stat()
    result = asyncio.run(_status(create_server(case.config)))
    assert result['legacy_archive_present'] is True and result['next_action'] == 'none'
    assert 'archive-remove' in result['legacy_archive_hint']
    assert result['ready_for_local_queries'] is True
    after = archive.stat()
    assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)
    assert sorted(p.name for p in case.config.state_dir.iterdir() if 'archive' in p.name) == ['archive.sqlite3']


def test_the_archive_code_is_gone():
    from pathlib import Path
    import wechat_bridge
    package = Path(wechat_bridge.__file__).parent
    # A __pycache__ folder can outlive a checkout; only source files count.
    assert not list((package / 'archive').glob('*.py'))
    assert not (package / 'search/repository.py').exists() and not (package / 'search/index.py').exists()


def test_a_blocking_step_wins_over_the_optional_archive_cleanup(tmp_path, monkeypatch):
    from wechat_bridge.mcp.server import create_server
    monkeypatch.setattr('wechat_bridge.environment.doctor', lambda state_dir: ENVIRONMENT)
    case, _ = service_case(tmp_path)
    legacy_archive(case.config)
    (case.config.state_dir / 'keys.json').unlink()
    result = asyncio.run(_status(create_server(case.config)))
    assert result['next_action'] == 'ask_user_consent_for_setup'
    assert result['saved_key_error'] == 'invalid_private_state'  # The reported field is unchanged.
    assert result['legacy_archive_present'] is True
    monkeypatch.setattr('wechat_bridge.environment.doctor',
                        lambda state_dir: ENVIRONMENT | {'wechat_version': '4.2.0', 'wechat_build': '270348'})
    assert asyncio.run(_status(create_server(case.config)))['next_action'] == 'wait_for_project_update'
