import asyncio
import base64
import json
import sys

import pytest

from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client

from tests.integration.test_mcp_service import service_case
from tests.support.images import png
from tests.support.errors import tool_error, tool_error_text

TOOLS = {'status', 'list_conversations', 'list_contacts', 'get_group', 'search_messages',
         'get_messages', 'get_context', 'list_attachments', 'list_missing_attachments', 'get_attachment'}
# Unread counts, recency and recent_messages.
TOOLS |= {'recent_messages'}
# Moments.
TOOLS |= {'list_moments', 'get_moment', 'list_moment_notifications'}
# TOOLS are the read tools. A server lists send_message too, unless it runs read-only.
DEFAULT_TOOLS = TOOLS | {'send_message'}


async def exercise(client):
    tools = await client.list_tools()
    assert {t.name for t in tools.tools} == DEFAULT_TOOLS
    assert all(t.annotations.read_only_hint == (t.name != 'send_message') for t in tools.tools)
    assert 'download_from_cdn' not in client.instructions
    assert 'Keep calling while next_cursor is not null.' in client.instructions
    assert 'On index_building, repeat the same call.' in client.instructions
    assert 'pass full IDs to tools, never aliases' in client.instructions
    search_tool = next(t for t in tools.tools if t.name == 'search_messages')
    assert 'on index_building repeat the same call' in search_tool.description
    status = await client.call_tool('status', {})
    assert status.structured_content['read_only'] is False and status.structured_content['read_only_exceptions'] == ['send']
    assert status.structured_content['ready_for_local_queries']
    contacts = await client.call_tool('list_contacts', {'query': 'Same name'})
    assert len(contacts.structured_content['items']) == 2
    conversations = await client.call_tool('list_conversations', {})
    group = next(c for c in conversations.structured_content['items'] if c['kind'] == 'group')
    members = await client.call_tool('get_group', {'conversation_id': group['conversation_id']})
    assert len(members.structured_content['items']) == 2
    search = await client.call_tool('search_messages', {'query': 'Known message'})
    hit = search.structured_content['items'][0]
    context = await client.call_tool('get_context', {'message_id': hit['message_id']})
    assert context.structured_content['message']['text'] == 'Known message'
    timeline = await client.call_tool('get_messages', {'conversation_id': group['conversation_id'], 'detail': 'full'})
    assert len(timeline.structured_content['items']) == 4
    assert any(m['source']['server_id'] == '9007199254740993' for m in timeline.structured_content['items'])
    attachments = await client.call_tool('list_attachments', {})
    for item in attachments.structured_content['items']:
        result = await client.call_tool('get_attachment', {'attachment_id': item['attachment_id']})
        assert not result.is_error
        metadata = result.structured_content
        assert metadata['representation'] == 'original'
        blocks = [b for b in result.content if b.type in ('image', 'resource')]
        assert len(blocks) == 1
        if item['kind'] == 'file':
            assert base64.b64decode(blocks[0].resource.blob) == b'test'
        else:
            assert base64.b64decode(blocks[0].data) == png()
        resource = await client.read_resource(metadata['resource_uri'])
        assert base64.b64decode(resource.contents[0].blob) == (b'test' if item['kind'] == 'file' else png())
    missing = await client.call_tool('list_missing_attachments', {})
    assert not missing.is_error and missing.structured_content['items'] == []
    file_id = next(i['attachment_id'] for i in attachments.structured_content['items'] if i['kind'] == 'file')
    part = await client.call_tool('get_attachment', {'attachment_id': file_id, 'max_bytes': 3, 'offset': 0})
    assert part.structured_content['next_offset'] == 3
    assert base64.b64decode(next(b for b in part.content if b.type == 'resource').resource.blob) == b'tes'
    for name, arguments in [('get_attachment', {'attachment_id': file_id, 'offset': -1}),
                            ('list_missing_attachments', {'kind': 'image', 'extra': 1}),
                            ('search_messages', {'query': 'Known', 'limit': 201}),
                            ('search_messages', {'query': 'Known', 'limit': True}),
                            ('get_context', {'message_id': hit['message_id'], 'before': 80, 'after': 80}),
                            ('list_contacts', {'shell': 'arbitrary command'})]:
        result = await client.call_tool(name, arguments)
        assert result.is_error
        assert 'Traceback' not in ''.join(b.text for b in result.content if b.type == 'text')


def test_official_client_in_memory_exercises_all_tools_and_binary_resources(tmp_path):
    from wechat_bridge.mcp.server import create_server
    case, _ = service_case(tmp_path)
    async def scenario():
        async with Client(create_server(case.config)) as client:
            await exercise(client)
    asyncio.run(scenario())


def test_sql_tool_is_listed_only_when_the_server_starts_with_enable_sql(tmp_path):
    from wechat_bridge.mcp.server import create_server
    case, _ = service_case(tmp_path)
    call = {'query': 'SELECT 1 AS n', 'database': 'contact/contact.db'}
    async def scenario():
        async with Client(create_server(case.config)) as client:
            assert 'sql' not in {t.name for t in (await client.list_tools()).tools}
            assert (await client.call_tool('status', {})).structured_content['sql'] == {'enabled': False}
            refused = await client.call_tool('sql', call)
            assert refused.is_error and refused.structured_content == tool_error('invalid_arguments', 'fix_request')
        async with Client(create_server(case.config, enable_sql=True, read_only=True)) as client:   # sql alone keeps read_only true
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert set(tools) == TOOLS | {'sql'}
            assert tools['sql'].annotations.read_only_hint and not tools['sql'].annotations.destructive_hint
            status = (await client.call_tool('status', {})).structured_content
            assert status['sql'] == {'enabled': True} and status['read_only'] is True
            result = await client.call_tool('sql', call)
            assert not result.is_error and result.structured_content['results'][0]['rows'] == [{'n': 1}]
    asyncio.run(scenario())


def test_invalid_argument_values_are_normalized_without_echoing_input(tmp_path):
    from wechat_bridge.mcp.server import create_server
    case, _ = service_case(tmp_path)
    async def scenario():
        async with Client(create_server(case.config)) as client:
            for arguments in ({'query': 'x', 'limit': 201}, {'query': 'x', 'limit': True},
                              {'query': 'x', 'before': 1}, {'max_bytes': 0}):
                tool = 'get_attachment' if 'max_bytes' in arguments else 'search_messages'
                result = await client.call_tool(tool, arguments | ({'attachment_id': 'attachment_' + '0' * 64} if tool == 'get_attachment' else {}))
                assert result.is_error
                assert result.structured_content == tool_error('invalid_arguments', 'fix_request')
                text = ''.join(b.text for b in result.content if b.type == 'text')
                assert text == tool_error_text('invalid_arguments', 'fix_request')
                assert 'pydantic' not in text and 'input_value' not in text
    asyncio.run(scenario())


def test_real_stdio_subprocess_handshake_delivery_and_reconnect(tmp_path):
    case, _ = service_case(tmp_path)
    parameters = StdioServerParameters(command=sys.executable,
        args=['-m', 'wechat_bridge.cli', '--state-dir', str(case.config.state_dir), 'serve', '--no-watch'])
    async def scenario():
        async with asyncio.timeout(20):
            async with Client(stdio_client(parameters)) as client:
                await exercise(client)
            async with Client(stdio_client(parameters)) as client:
                assert len((await client.list_tools()).tools) == len(DEFAULT_TOOLS)
                assert (await client.call_tool('status', {})).structured_content['reading'] == 'live'
    asyncio.run(scenario())


def test_metadata_response_budget_and_unready_source_are_safe(tmp_path, monkeypatch):
    from wechat_bridge.mcp.server import create_server
    from wechat_bridge.search.live import LiveRepository
    from tests.support.accounts import import_case
    case, _ = service_case(tmp_path)
    huge = {'contact_id': 'contact_' + '0' * 64, 'display_name': 'x' * 600000, 'search_text': ''}
    monkeypatch.setattr(LiveRepository, '_contacts', lambda self, adapter: {'records': [huge, huge]})
    empty = import_case(tmp_path / 'empty')
    (empty.state_dir / 'keys.json').unlink()
    async def scenario():
        async with Client(create_server(case.config)) as client:
            response = await client.call_tool('list_contacts', {'limit': 1})
            assert response.is_error and response.structured_content['error'] == 'content_too_large'
        async with Client(create_server(empty)) as client:
            status = await client.call_tool('status', {})
            assert status.structured_content['ready_for_local_queries'] is False
            assert status.structured_content['source_error'] is not None
            response = await client.call_tool('search_messages', {'query': 'anything'})
            assert response.is_error
    asyncio.run(scenario())


def test_default_stdio_serve_with_an_archive_closes_cleanly_and_leaves_it_alone(tmp_path):
    case, _ = service_case(tmp_path)
    archive = case.config.state_dir / 'archive.sqlite3'
    archive.write_bytes(b'synthetic placeholder')  # where an earlier version kept its archive
    before = archive.stat()
    parameters = StdioServerParameters(command=sys.executable,
        args=['-m', 'wechat_bridge.cli', '--state-dir', str(case.config.state_dir), 'serve'])
    async def scenario():
        async with asyncio.timeout(12):
            async with Client(stdio_client(parameters)) as client:
                status = (await client.call_tool('status', {})).structured_content
                assert status['ready_for_local_queries'] and status['legacy_archive_present']
    asyncio.run(scenario())
    after = archive.stat()
    assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)
    assert sorted(p.name for p in case.config.state_dir.iterdir() if 'archive' in p.name) == ['archive.sqlite3']


def test_resource_failures_keep_safe_codes_without_traceback_or_private_path(tmp_path, monkeypatch, caplog):
    import errno
    from mcp.shared.exceptions import MCPError
    from wechat_bridge.mcp.server import create_server
    import wechat_bridge.mcp.service as service_module
    case, _ = service_case(tmp_path)
    async def scenario():
        async with Client(create_server(case.config)) as client:
            listed = (await client.call_tool('list_attachments', {})).structured_content['items']
            file = next(a for a in listed if a['kind'] == 'file')
            image = next(a for a in listed if a['kind'] == 'image')
            file_uri = (await client.call_tool('get_attachment', {'attachment_id': file['attachment_id']})).structured_content['resource_uri']
            image_uri = (await client.call_tool('get_attachment', {'attachment_id': image['attachment_id']})).structured_content['resource_uri']
            private_path = str(case.config.state_dir / 'decoded' / 'private-cache')
            real_resolve = service_module.resolve_attachment
            def failed_resolve(ref, *args, **kwargs):
                if ref.kind == 'image':
                    raise OSError(errno.ENOSPC, 'disk full', private_path)
                return real_resolve(ref, *args, **kwargs)
            monkeypatch.setattr(service_module, 'resolve_attachment', failed_resolve)
            with pytest.raises(MCPError, match='internal_error') as issue:
                await client.read_resource(image_uri)
            assert private_path not in str(issue.value)
            (case.config.account_root / 'msg/file/2023-11/test.bin').unlink()
            with pytest.raises(MCPError, match='attachment_not_local'):
                await client.read_resource(file_uri)
            # The v0.2.0 URI form with a generation segment is gone.
            old_form = file_uri.replace('content/', 'content/7/', 1)
            with pytest.raises(MCPError) as gone:
                await client.read_resource(old_form)
            assert 'Traceback' not in str(gone.value)
            with pytest.raises(MCPError, match='attachment_not_found'):
                await client.read_resource(file_uri.replace(file['attachment_id'], 'attachment_' + '0' * 80))
        assert private_path not in caplog.text
        assert 'Traceback' not in caplog.text
    asyncio.run(scenario())


def test_server_version_comes_from_package_metadata(tmp_path):
    import tomllib
    from importlib import metadata
    from pathlib import Path
    from wechat_bridge.mcp.server import create_server
    case, _ = service_case(tmp_path)
    pyproject = tomllib.loads((Path(__file__).parents[2] / 'pyproject.toml').read_text(encoding='utf-8'))

    async def scenario():
        async with Client(create_server(case.config)) as client:
            return client.server_info.version
    assert asyncio.run(scenario()) == metadata.version('wechat-bridge') == pyproject['project']['version']
