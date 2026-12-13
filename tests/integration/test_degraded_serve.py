"""serve without config.json: the same tools, the blocking code and its next_action."""
import asyncio
import sys

import pytest

from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client

from tests.integration.test_mcp import DEFAULT_TOOLS
from tests.integration.test_mcp_service import service_case
from tests.support.errors import tool_error
from tests.unit.test_next_action import ENVIRONMENT


ZERO = '0' * 64
BLOCKED = tool_error('invalid_private_state', 'run_discover')
# One valid call per tool other than status.
CALLS = [('list_conversations', {}), ('list_contacts', {}), ('get_group', {'conversation_id': 'conversation_' + ZERO}),
         ('search_messages', {'query': 'x'}), ('get_messages', {'conversation_id': 'conversation_' + ZERO}),
         ('get_context', {'message_id': 'message_' + ZERO}), ('list_attachments', {}),
         ('list_missing_attachments', {}), ('get_attachment', {'attachment_id': 'attachment_' + ZERO}),
         ('sql', {'query': 'SELECT 1', 'database': 'contact/contact.db'})]
CALLS += [('recent_messages', {'start': '2023-11-14T00:00:00Z'})]


def schemas(tools):
    return {t.name: t.input_schema for t in tools.tools}


@pytest.mark.parametrize('enable_sql', [False, True])
def test_degraded_server_keeps_every_tool_and_reports_the_blocking_code(tmp_path, monkeypatch, enable_sql):
    from wechat_bridge.mcp.server import create_server
    monkeypatch.setattr('wechat_bridge.environment.doctor', lambda state_dir: dict(ENVIRONMENT, configured=False))
    case, _ = service_case(tmp_path)
    state = case.config.state_dir
    (state / 'config.json').rename(state / 'config.moved')

    async def scenario():
        async with Client(create_server(case.config, enable_sql=enable_sql)) as client:
            expected = schemas(await client.list_tools())
        async with Client(create_server(None, state_dir=state, enable_sql=enable_sql)) as client:
            tools = await client.list_tools()
            assert {t.name for t in tools.tools} == DEFAULT_TOOLS | ({'sql'} if enable_sql else set()) and schemas(tools) == expected
            status = await client.call_tool('status', {})
            assert status.is_error
            assert status.structured_content == BLOCKED | {'ready_for_local_queries': False, 'read_only': False,
                                                           'read_only_exceptions': ['send'],
                                                           'source': 'local_mac_history',
                                                           'send': {'enabled': True, 'reason': 'default'},
                                                           'sql': {'enabled': enable_sql},
                                                           'environment': dict(ENVIRONMENT, configured=False)}
            for name, arguments in CALLS:
                if name == 'sql' and not enable_sql:
                    continue
                result = await client.call_tool(name, arguments)
                assert result.is_error and result.structured_content == BLOCKED, name
            # Setup finishes in the same session: tools read live at once; no restart is needed.
            (state / 'config.moved').rename(state / 'config.json')
            status = await client.call_tool('status', {})
            assert not status.is_error and status.structured_content['ready_for_local_queries']
            assert status.structured_content['next_action'] == 'none'
            assert not (await client.call_tool('list_contacts', {})).is_error
            assert not (state / '.archive-watcher.lock').exists()
    asyncio.run(scenario())


def test_degraded_stdio_server_connects_without_config(tmp_path):
    state = tmp_path.resolve() / 'missing'
    parameters = StdioServerParameters(command=sys.executable,
                                       args=['-m', 'wechat_bridge.cli', '--state-dir', str(state), 'serve'])

    async def scenario():
        async with asyncio.timeout(20):
            async with Client(stdio_client(parameters)) as client:
                assert {t.name for t in (await client.list_tools()).tools} == DEFAULT_TOOLS
                status = await client.call_tool('status', {})
                assert status.is_error and status.structured_content['error'] == 'invalid_private_state'
                assert status.structured_content['next_action'] == 'run_discover'
                result = await client.call_tool('search_messages', {'query': 'x'})
                assert result.structured_content == BLOCKED
    asyncio.run(scenario())
