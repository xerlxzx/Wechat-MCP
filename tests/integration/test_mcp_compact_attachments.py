"""The compact default shape of the two attachment list tools, through the MCP client."""
import asyncio
import hashlib
import json
from pathlib import Path

import pytest
from mcp import Client

from tests.integration.test_media_access import missing_case
from tests.integration.test_mcp_service import service_case
from wechat_bridge.core.errors import BridgeError
from wechat_bridge.mcp.compact import compact_attachment_page, shape_attachments

LEFT_OUT = {'mapping_provenance', 'declared_local', 'verification_status'}
IF_SET = ('original_filename', 'expected_size', 'diagnostic_code')


def run(case, scenario):
    from wechat_bridge.mcp.server import create_server

    async def main():
        async with Client(create_server(case.config)) as client:
            return await scenario(client)
    return asyncio.run(main())


def without_time(page):
    return {k: v for k, v in page.items() if k != 'observed_at'}


async def both(client, tool, arguments=None):
    compact = await client.call_tool(tool, dict(arguments or {}))
    full = await client.call_tool(tool, dict(arguments or {}) | {'detail': 'full'})
    return compact, full


def restore_attachment(small, whole_message_id=None):
    """The full attachment item from a compact one, for the fields compact keeps or leaves out as null."""
    item = dict(small)
    if whole_message_id is not None:
        item['message_id'] = whole_message_id
    for key in IF_SET:
        item.setdefault(key, None)
    return item


def test_list_attachments_is_compact_by_default_and_full_on_request(tmp_path):
    case, service = service_case(tmp_path)
    compact, full = run(case, lambda client: both(client, 'list_attachments'))
    small, whole = compact.structured_content, full.structured_content
    assert without_time(whole) == without_time(service.queries.list_attachments())
    assert small['detail'] == 'compact' and 'detail' not in whole
    assert small['content_trust'] == 'untrusted_external'
    assert len(small['items']) == len(whole['items']) > 0
    for item, original in zip(small['items'], whole['items']):
        assert item['attachment_id'] == original['attachment_id'] and item['message_id'] == original['message_id']
        assert not LEFT_OUT & set(item) and all(item[k] is not None for k in IF_SET if k in item)
        assert restore_attachment(item) == {k: v for k, v in original.items() if k not in LEFT_OUT}
    assert original['verification_status'] == 'not_checked'
    rest = {'detail', 'content_trust', 'items', 'observed_at'}
    assert {k: v for k, v in small.items() if k not in rest} == {k: v for k, v in whole.items() if k not in rest}


def test_list_missing_attachments_is_compact_by_default_and_full_on_request(tmp_path):
    case, service = missing_case(tmp_path, remove_image=True)
    compact, full = run(case, lambda client: both(client, 'list_missing_attachments'))
    small, whole = compact.structured_content, full.structured_content
    assert without_time(whole) == without_time(service.missing_attachments())
    assert small['detail'] == 'compact' and small['content_trust'] == 'untrusted_external'
    assert len(small['items']) == len(whole['items']) == 2
    for item, original in zip(small['items'], whole['items']):
        message_id = original['message']['message_id']
        assert item['message']['message_id'] == message_id
        assert item['attachment']['attachment_id'] == original['attachment']['attachment_id']
        assert not (LEFT_OUT | {'message_id', 'content_trust'}) & set(item['attachment'])
        restored = restore_attachment(item['attachment'], message_id) | {'content_trust': item['content_trust']}
        assert restored == {k: v for k, v in original['attachment'].items() if k not in LEFT_OUT}
        assert small['ids'][item['conversation']] == original['conversation']['conversation_id']
        assert small['conversation_names'][item['conversation']] == original['conversation']['display_name']
        assert small['ids'][item['sender']] == original['sender']['contact_id']
        assert item['sender_display_name'] == original['sender']['display_name']
        assert item['message'] | {'excerpt_is_partial': item['message'].get('excerpt_is_partial', False)} == original['message']
        assert item['content_trust'] == original['content_trust']
    first = whole['items'][0]
    assert small['items'][0]['conversation'] == 'c' + first['conversation']['conversation_id'].removeprefix('conversation_')[:6]
    assert small['items'][0]['sender'] == 'u' + first['sender']['contact_id'].removeprefix('contact_')[:6]
    rest = {'detail', 'content_trust', 'items', 'ids', 'conversation_names', 'observed_at'}
    assert {k: v for k, v in small.items() if k not in rest} == {k: v for k, v in whole.items() if k not in rest}
    assert small['how_to_get'] and small['open_in_wechat'] == whole['open_in_wechat']


def test_the_full_text_is_the_unchanged_repository_page(tmp_path):
    """detail full serializes the page exactly as the repository returns it: no key added, dropped or reordered."""
    case, service = missing_case(tmp_path, remove_image=True)

    async def scenario(client):
        return [await client.call_tool(tool, {'detail': 'full'}) for tool in ('list_attachments', 'list_missing_attachments')]
    listed, missing = run(case, scenario)
    for reply, direct in ((listed, service.queries.list_attachments()), (missing, service.missing_attachments())):
        text = json.loads(reply.content[0].text)
        assert list(text) == list(direct) and without_time(text) == without_time(direct)
        assert [list(i) for i in text['items']] == [list(i) for i in direct['items']]
        assert reply.content[0].text == json.dumps(reply.structured_content, ensure_ascii=False, separators=(',', ':'))


def test_a_cursor_works_across_detail_values(tmp_path):
    case, _ = missing_case(tmp_path, remove_image=True)

    async def scenario(client):
        pages = {}
        for tool in ('list_attachments', 'list_missing_attachments'):
            for first, second in (('compact', 'full'), ('full', 'compact')):
                one = (await client.call_tool(tool, {'limit': 1, 'detail': first})).structured_content
                two = (await client.call_tool(tool, {'limit': 1, 'cursor': one['next_cursor'], 'detail': second})).structured_content
                pages[tool, first] = one, two
        return pages
    pages = run(case, scenario)
    for tool in ('list_attachments', 'list_missing_attachments'):
        compact_first, full_first = pages[tool, 'compact'], pages[tool, 'full']
        assert compact_first[0]['next_cursor'] == full_first[0]['next_cursor'] is not None
        assert compact_first[1]['next_cursor'] is None and full_first[1]['next_cursor'] is None
        key = (lambda i: i['attachment_id']) if tool == 'list_attachments' else (lambda i: i['attachment']['attachment_id'])
        assert key(compact_first[1]['items'][0]) == key(full_first[1]['items'][0])
        assert key(compact_first[0]['items'][0]) != key(compact_first[1]['items'][0])


def test_an_attachment_id_from_a_compact_page_opens_the_attachment(tmp_path):
    case, _ = service_case(tmp_path)

    async def scenario(client):
        page = (await client.call_tool('list_attachments', {'kind': 'file'})).structured_content
        item = page['items'][0]
        opened = await client.call_tool('get_attachment', {'attachment_id': item['attachment_id']})
        context = await client.call_tool('get_context', {'message_id': item['message_id']})
        return opened, context
    opened, context = run(case, scenario)
    assert not opened.is_error and opened.structured_content['availability'] == 'original_available'
    assert not context.is_error


def test_a_compact_attachment_page_without_items_is_left_unchanged():
    page = {'error': 'index_building'}
    assert compact_attachment_page(page) is page and compact_attachment_page(page, missing=True) is page


def test_a_missing_item_without_a_sender_or_names_keeps_none():
    page = {'items': [{'content_trust': 'untrusted_external',
                       'attachment': {'attachment_id': 'attachment_1', 'message_id': 'message_1', 'kind': 'image',
                                      'original_filename': None, 'expected_size': None, 'representation': 'original',
                                      'mapping_provenance': 'resource_layout', 'declared_local': False, 'diagnostic_code': None,
                                      'content_trust': 'untrusted_external', 'availability': 'not_local',
                                      'verification_status': 'not_checked'},
                       'message': {'message_id': 'message_1', 'utc_timestamp': 't', 'type': 'image', 'excerpt': 'x' * 300,
                                   'excerpt_is_partial': True},
                       'conversation': {'conversation_id': 'conversation_1', 'kind': 'direct', 'display_name': None},
                       'sender': None}]}
    small = compact_attachment_page(page, missing=True)
    [item] = small['items']
    assert item['sender'] is None and 'sender_display_name' not in item
    alias = 'c1' + hashlib.sha256(b'conversation_1').hexdigest()[:5]
    assert small['ids'] == {alias: 'conversation_1'} and small['conversation_names'] == {}
    assert item['message']['excerpt_is_partial'] is True
    assert item['attachment'] == {'attachment_id': 'attachment_1', 'kind': 'image', 'representation': 'original',
                                  'availability': 'not_local'}


def matches(doc, real):
    """The docs example agrees with real output: same keys in the same order, and equal values except '…' placeholders."""
    if isinstance(doc, str) and '…' in doc:
        return isinstance(real, str) and real.startswith(doc.split('…')[0])
    if isinstance(doc, dict):
        return isinstance(real, dict) and len(doc) == len(real) and \
            all(matches(d, r) and matches(doc[d], real[r]) for d, r in zip(doc, real))
    if isinstance(doc, list):
        return isinstance(real, list) and all(any(matches(d, r) for r in real) for d in doc)
    return doc == real


def test_the_docs_examples_match_real_compact_pages(tmp_path):
    text = (Path(__file__).parents[2] / 'docs/mcp.md').read_text()
    section = text.split('### Compact and full attachment lists')[1].split('\n## ')[0]
    listed_doc, missing_doc = [json.loads(block.split('```')[0]) for block in section.split('```json\n')[1:3]]
    case, _ = missing_case(tmp_path)

    async def scenario(client):
        return [(await client.call_tool(tool, {})).structured_content for tool in ('list_attachments', 'list_missing_attachments')]
    listed, missing = run(case, scenario)
    listed = {k: v for k, v in listed.items() if k != 'observed_at'}
    missing = {k: v for k, v in missing.items() if k != 'observed_at'}
    assert matches(listed_doc, listed) and matches(missing_doc, missing)


def test_shape_attachments_refuses_an_unknown_detail_and_returns_the_full_page_itself():
    page = {'items': []}
    assert shape_attachments(page, 'full') is page and shape_attachments(page, 'full', missing=True) is page
    with pytest.raises(BridgeError) as caught:
        shape_attachments(page, 'brief')
    assert caught.value.code == 'invalid_parameters'
