"""Every record and item an MCP tool returns carries content_trust: untrusted_external."""
import asyncio

from mcp import Client

from tests.integration.test_mcp_service import service_case
from tests.integration.test_media_access import missing_case

MARK = 'untrusted_external'


def marked(value):
    return isinstance(value, dict) and value.get('content_trust') == MARK


def assert_items_marked(result):
    assert result['items'], 'the fixture must return items so the check means something'
    assert all(marked(item) for item in result['items'])


def test_every_content_tool_marks_items_and_standalone_records(tmp_path):
    from wechat_bridge.mcp.server import create_server
    case, _ = service_case(tmp_path)

    async def scenario():
        async with Client(create_server(case.config, watch=False)) as client:
            async def call(name, arguments):
                result = await client.call_tool(name, arguments)
                assert not result.is_error, (name, result.structured_content)
                return result.structured_content
            contacts = await call('list_contacts', {})
            assert_items_marked(contacts)
            conversations = await call('list_conversations', {})
            assert_items_marked(conversations)
            group_id = next(c['conversation_id'] for c in conversations['items'] if c['kind'] == 'group')
            group = await call('get_group', {'conversation_id': group_id})
            assert_items_marked(group)
            assert marked(group['group'])
            search = await call('search_messages', {'query': 'Known message'})
            assert_items_marked(search)
            context = await call('get_context', {'message_id': search['items'][0]['message_id']})
            assert_items_marked(context)
            assert marked(context['message'])
            assert_items_marked(await call('get_messages', {'conversation_id': group_id}))
            attachments = await call('list_attachments', {})
            assert_items_marked(attachments)
            for item in attachments['items']:
                assert marked(await call('get_attachment', {'attachment_id': item['attachment_id']}))
            # Status describes the bridge itself, not retrieved content, so it carries no marker.
            assert 'content_trust' not in await call('status', {})
    asyncio.run(scenario())


def test_missing_attachment_items_and_their_nested_attachment_are_marked(tmp_path):
    _, service = missing_case(tmp_path)
    [item] = service.missing_attachments()['items']
    assert marked(item) and marked(item['attachment'])
