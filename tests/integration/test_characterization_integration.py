"""Integration characterization tests pinning public limits and schema bounds before the
behavior-preserving refactor. Added in Commit 0.
"""
import asyncio

from mcp import Client

from tests.integration.test_mcp_service import service_case


def test_status_limits_are_pinned(tmp_path):
    _, service = service_case(tmp_path)
    assert service.status()['limits'] == {
        'default_records': 50, 'moments_default_records': 20, 'maximum_records': 200, 'context_neighbors': 100,
        'query_characters': 256, 'default_content_bytes': 1048576, 'maximum_content_bytes': 8388608,
        'call_seconds': 10.0}


def test_tool_input_schema_bounds_are_pinned(tmp_path):
    from wechat_bridge.mcp.server import create_server
    case, _ = service_case(tmp_path)

    async def scenario():
        async with Client(create_server(case.config, enable_sql=True)) as client:
            return {t.name: t.input_schema for t in (await client.list_tools()).tools}

    schemas = asyncio.run(scenario())
    contacts = schemas['list_contacts']['properties']
    assert contacts['limit']['maximum'] == 200
    assert contacts['limit']['minimum'] == 1
    assert contacts['limit']['default'] == 50
    context = schemas['get_context']['properties']
    assert (context['before']['maximum'], context['before']['minimum'], context['before']['default']) == (100, 0, 10)
    assert context['after']['maximum'] == 100
    attachment = schemas['get_attachment']['properties']
    assert attachment['max_bytes']['maximum'] == 8388608
    assert attachment['max_bytes']['default'] == 1048576
    offset = next(o for o in attachment['offset']['anyOf'] if o.get('type') == 'integer')
    assert offset['minimum'] == 0 and attachment['offset']['default'] is None
    missing = schemas['list_missing_attachments']['properties']
    assert set(missing) == {'conversation_id', 'kind', 'limit', 'cursor', 'detail'} and missing['limit']['maximum'] == 200
    assert missing['detail']['default'] == 'compact' and missing['detail']['enum'] == ['compact', 'full']
    search = schemas['search_messages']['properties']
    assert search['query']['maxLength'] == 256
    assert search['limit']['maximum'] == 200
    sql = schemas['sql']['properties']
    assert set(sql) == {'query', 'database', 'conversation_id', 'raw'} and sql['query']['maxLength'] == 65536
    assert schemas['sql']['required'] == ['query'] and sql['raw']['default'] is False
