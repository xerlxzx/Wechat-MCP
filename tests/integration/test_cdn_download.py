"""The CDN option end to end on the live synthetic account: service, CLI and MCP tool.

No test reaches the network: DNS and connects fail closed, and the request itself is a fake.
"""
import asyncio
import hashlib
import json
import socket
import stat

import pytest
from mcp import Client

from tests.support.encrypted import Engine
from tests.support.golden import golden_case
from tests.support.schemas import TABLE
from tests.unit.test_cdn import KEY, URL, encrypt
from wechat_bridge.attachments import cdn
from wechat_bridge.core.errors import BridgeError

JPEG = b"\xff\xd8\xff\xe0synthetic cdn image"
# Send times of the golden image (local_id 3) and file (local_id 4) messages.
IMAGE_SENT, FILE_SENT = "2023-11-14T22:15:00+00:00", "2023-11-14T22:16:40+00:00"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a real network call was attempted")
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)


def cdn_case(tmp_path, monkeypatch, *, enabled=True):
    """The frozen live account (tests/support/golden.py) read at call time, with no archive.

    The group image message at local_id 3 gets CDN fields behind its sender prefix, as WeChat stores it.
    """
    from types import SimpleNamespace
    from wechat_bridge.core.config import write_private_json
    from wechat_bridge.mcp.service import ToolService
    case = SimpleNamespace(config=golden_case(tmp_path, monkeypatch))
    xml = (f'fictional-alice:\n<msg><img aeskey="{KEY.hex()}" cdnbigimgurl="{URL}" hdlength="{len(JPEG)}" '
           f'md5="{hashlib.md5(JPEG).hexdigest()}" /></msg>')
    with Engine(case.config.account_root / "db_storage/message/message_0.db") as writer:
        writer.run(f"UPDATE {TABLE} SET message_content='{xml}' WHERE local_id=3")
    if enabled:
        write_private_json(case.config.state_dir / cdn.STATE_FILE, {"version": 1, "enabled": True})
    requests = []

    def fake_fetch(url, *, max_bytes):
        requests.append((url, max_bytes))
        return encrypt(JPEG)
    monkeypatch.setattr(cdn, "fetch", fake_fetch)
    service = ToolService(case.config)
    assert not (case.config.state_dir / "archive.sqlite3").exists()
    ids = {}
    for item in service.queries.list_attachments(representation="original")["items"]:
        sent = service.queries.get_context(item["message_id"], before=0, after=0)["message"]["utc_timestamp"]
        if (item["kind"], sent) in (("image", IMAGE_SENT), ("file", FILE_SENT)):
            ids[item["kind"]] = item["attachment_id"]
    assert set(ids) == {"image", "file"}
    return case, service, ids, requests


def test_service_downloads_into_the_private_state_folder(tmp_path, monkeypatch):
    case, service, ids, requests = cdn_case(tmp_path, monkeypatch)
    result = service.cdn_download(ids["image"])
    assert requests == [(URL, len(JPEG) + 16)]
    path = case.config.state_dir / cdn.DOWNLOAD_DIR / result["file_name"]
    assert path.read_bytes() == JPEG and stat.S_IMODE(path.stat().st_mode) == 0o600
    assert result["verification_basis"] == "md5_and_size" and result["warning"] == cdn.WARNING
    with pytest.raises(BridgeError) as caught:
        service.cdn_download(ids["file"])
    assert caught.value.code == "cdn_fields_missing"  # the synthetic file message has no appattach
    assert service.status()["cdn_download"] == {"enabled": True, "tested": False, "warning": cdn.WARNING}


def test_cli_download_writes_to_the_chosen_folder(tmp_path, monkeypatch, capsys):
    from wechat_bridge.cli import main
    case, _, ids, _ = cdn_case(tmp_path, monkeypatch)
    output = tmp_path / "chosen"
    output.mkdir()
    assert main(["--state-dir", str(case.config.state_dir), "cdn-download", ids["image"], "--output", str(output)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["folder"] == "output" and (output / result["file_name"]).read_bytes() == JPEG
    assert str(output) not in json.dumps(result)


def test_mcp_tool_is_not_registered_while_the_option_is_off(tmp_path, monkeypatch):
    from wechat_bridge.mcp.server import create_server
    case, _, ids, requests = cdn_case(tmp_path, monkeypatch, enabled=False)

    async def scenario():
        async with Client(create_server(case.config)) as client:
            tools = (await client.list_tools()).tools
            assert "download_from_cdn" not in {t.name for t in tools}
            assert all(t.annotations.read_only_hint for t in tools)
            assert "download_from_cdn" not in client.instructions
            status = (await client.call_tool("status", {})).structured_content
            assert status["cdn_download"]["enabled"] is False and status["cdn_download"]["warning"] == cdn.WARNING
            assert status["read_only"] is True and status["read_only_exceptions"] == []
            result = await client.call_tool("download_from_cdn", {"attachment_id": ids["image"]})
            assert result.is_error
    asyncio.run(scenario())
    assert requests == [] and not cdn.cdn_download_enabled(case.config)
    assert not (case.config.state_dir / cdn.STATE_FILE).exists()


def test_mcp_tool_is_registered_when_on_but_still_checks_at_each_call(tmp_path, monkeypatch):
    from wechat_bridge.mcp.server import create_server
    case, _, ids, requests = cdn_case(tmp_path, monkeypatch)

    async def scenario():
        async with Client(create_server(case.config)) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            tool = tools["download_from_cdn"]
            assert not tool.annotations.read_only_hint and tool.annotations.open_world_hint
            assert tool.description.startswith("DANGER: EXPERIMENTAL and UNTESTED.")
            assert "download_from_cdn" in client.instructions
            for arguments in ({"attachment_id": ids["image"], "enable": True}, {"attachment_id": "bogus"}):
                bad = await client.call_tool("download_from_cdn", arguments)
                assert bad.is_error and bad.structured_content == {
                    "error": "invalid_arguments", "next_action": "fix_request", "warning": cdn.WARNING}
            # The person turns the option off while the server runs: the tool stays listed and refuses.
            cdn.disable_cdn_download(case.config)
            result = await client.call_tool("download_from_cdn", {"attachment_id": ids["image"]})
            assert result.is_error and result.structured_content == {
                "error": "cdn_download_disabled", "next_action": "ask_user", "warning": cdn.WARNING}
    asyncio.run(scenario())
    assert requests == []


def test_mcp_tool_downloads_when_the_person_turned_it_on(tmp_path, monkeypatch):
    from wechat_bridge.mcp.server import create_server
    case, _, ids, requests = cdn_case(tmp_path, monkeypatch)

    async def scenario():
        async with Client(create_server(case.config)) as client:
            result = await client.call_tool("download_from_cdn", {"attachment_id": ids["image"]})
            assert not result.is_error
            assert result.structured_content["status"] == "downloaded"
            assert result.structured_content["warning"] == cdn.WARNING
            again = await client.call_tool("download_from_cdn", {"attachment_id": ids["image"]})
            assert again.structured_content == {"error": "cdn_output_exists", "next_action": "ask_user",
                                                "warning": cdn.WARNING}
            text = result.content[0].text
            assert URL not in text and KEY.hex() not in text and str(case.config.state_dir) not in text
    asyncio.run(scenario())
    assert len(requests) == 1  # the second call stopped before the network


def test_service_download_runs_through_the_real_fetch(tmp_path, monkeypatch):
    """The real source seam and the real fetch; only DNS, connect and TLS are faked at the socket layer."""
    import ssl
    from tests.unit.test_cdn import HOST, PUBLIC, Connect, Context, answers, http
    real_fetch = cdn.fetch
    case, service, ids, requests = cdn_case(tmp_path, monkeypatch)
    monkeypatch.setattr(cdn, "fetch", real_fetch)  # the real fetch; only the socket layer below is fake
    connect, context = Connect(http(encrypt(JPEG)), step=7), Context()
    monkeypatch.setattr(socket, "getaddrinfo", answers(PUBLIC))
    monkeypatch.setattr(socket, "create_connection", connect)
    monkeypatch.setattr(socket.socket, "connect", lambda *a, **k: (_ for _ in ()).throw(AssertionError("real connect")))
    monkeypatch.setattr(ssl, "create_default_context", lambda: context)
    result = service.cdn_download(ids["image"])
    path = case.config.state_dir / cdn.DOWNLOAD_DIR / result["file_name"]
    assert path.read_bytes() == JPEG and stat.S_IMODE(path.stat().st_mode) == 0o600
    assert result["verification_basis"] == "md5_and_size" and requests == []
    assert connect.calls == [((PUBLIC, 443), cdn.CONNECT_TIMEOUT)] and context.names == [HOST]
    assert connect.sockets[0].closed


def test_the_payload_read_keeps_the_call_budget_and_the_busy_retry(tmp_path, monkeypatch):
    from wechat_bridge.core import budget
    from wechat_bridge.search.live import LiveRepository
    case, service, ids, requests = cdn_case(tmp_path, monkeypatch)
    service._sleep = lambda seconds: None
    real, seen = LiveRepository.message_payload, []

    def flaky(self, attachment_id):
        seen.append(budget.deadline())
        if len(seen) == 1:
            raise BridgeError("source_busy")
        return real(self, attachment_id)
    monkeypatch.setattr(LiveRepository, "message_payload", flaky)
    result = service.cdn_download(ids["image"])
    assert len(seen) == 2 and all(deadline is not None for deadline in seen)
    assert requests == [(URL, len(JPEG) + 16)] and result["size"] == len(JPEG)


def test_a_file_that_is_already_on_this_mac_stops_before_the_network(tmp_path, monkeypatch):
    """The golden file original is on disk and matches its mapping, so the live check refuses the download."""
    from tests.unit.test_cdn import file_xml
    case, service, ids, requests = cdn_case(tmp_path, monkeypatch)
    with Engine(case.config.account_root / "db_storage/message/message_0.db") as writer:
        writer.run(f"UPDATE {TABLE} SET message_content='{file_xml().decode()}' WHERE local_id=4")
    with pytest.raises(BridgeError) as caught:
        service.cdn_download(ids["file"])
    assert caught.value.code == "attachment_already_local" and requests == []

    async def scenario():
        from wechat_bridge.mcp.server import create_server
        async with Client(create_server(case.config)) as client:
            result = await client.call_tool("download_from_cdn", {"attachment_id": ids["file"]})
            assert result.is_error and result.structured_content == {
                "error": "attachment_already_local", "next_action": "fix_request", "warning": cdn.WARNING}
    asyncio.run(scenario())
    assert requests == []
    assert not (case.config.state_dir / cdn.DOWNLOAD_DIR).exists() or not any((case.config.state_dir / cdn.DOWNLOAD_DIR).iterdir())
