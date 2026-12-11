"""The tool service runs each query in one call budget and retries transient source states."""

from tests.integration.test_live_repository import code, live_case
from wechat_bridge.core.errors import BridgeError


class Clock:
    def __init__(self):
        self.slept = []

    def sleep(self, seconds):
        self.slept.append(seconds)


def flaky(codes, result="ok"):
    remaining = list(codes)

    def call():
        if remaining:
            raise BridgeError(remaining.pop(0))
        return result
    return call


def test_service_retries_busy_and_changed_sources_twice_within_the_budget(tmp_path, monkeypatch):
    from wechat_bridge.mcp.service import ToolService
    cfg, _ = live_case(tmp_path, monkeypatch)
    clock = Clock()
    service = ToolService(cfg, sleep=clock.sleep, jitter=lambda: 1.0)
    assert service.run(flaky(["source_busy", "source_changed"])) == "ok"
    assert clock.slept == [0.15, 0.6]
    assert code(lambda: service.run(flaky(["source_busy"] * 3))).code == "source_busy"
    clock.slept.clear()
    assert code(lambda: service.run(flaky(["message_not_found"]))).code == "message_not_found"
    assert clock.slept == []
    # Too little budget left for a retry: the first failure is the answer.
    short = ToolService(cfg, sleep=clock.sleep, jitter=lambda: 1.0, call_seconds=1.0)
    assert code(lambda: short.run(flaky(["source_busy"]))).code == "source_busy"
    assert clock.slept == []
    # Tool calls go through the same runner.
    monkeypatch.setattr(service.repository, "list_contacts", flaky(["source_busy"], {"items": []}))
    assert service.queries.list_contacts() == {"items": []}
    assert clock.slept == [0.15]


def test_mcp_replies_carry_live_fields_and_error_reasons(tmp_path):
    import asyncio
    from mcp import Client
    from tests.support.proof import proof_case
    from wechat_bridge.mcp.server import create_server
    from tests.integration.test_mcp_service import service_case
    case, _ = service_case(tmp_path / "indexed")
    bare = proof_case(tmp_path / "bare")  # no text index

    async def scenario():
        async with Client(create_server(case.config)) as client:
            for arguments in ({"query": "Known"}, {"query": "joined", "type": "system"}):
                reply = await client.call_tool("search_messages", arguments)
                assert not reply.is_error
                assert reply.structured_content["scan_incomplete"] is False and reply.structured_content["source"] == "live"
        async with Client(create_server(bare.config)) as client:
            reply = await client.call_tool("search_messages", {"query": "Known"})
            assert not reply.is_error
            assert {k: reply.structured_content[k] for k in ("search_source", "text_index_status", "diagnostic_codes")} == {
                "search_source": "message_scan", "text_index_status": "not_present", "diagnostic_codes": ["text_index_unavailable"]}
            assert not (await client.call_tool("list_contacts", {})).is_error
    asyncio.run(scenario())
