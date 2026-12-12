"""A rule that links two arguments is written at each argument it limits, not only in the tool description."""
import asyncio

from mcp import Client

from wechat_bridge.mcp.server import create_server

# tool -> argument -> text its description must hold, because the rule limits that argument.
LINKED_RULES = {
    'get_context': {'before': 'before + after: at most 100', 'after': 'before + after: at most 100'},
    'sql': {'database': 'conversation_id, not both', 'conversation_id': 'database, not both'},
    'get_attachment': {'offset': 'not decoded'},
}


def test_each_linked_argument_rule_is_in_the_description_of_every_argument_it_limits(tmp_path):
    async def tools():
        async with Client(create_server(None, state_dir=tmp_path, enable_sql=True)) as client:
            return {tool.name: tool for tool in (await client.list_tools()).tools}
    listed = asyncio.run(tools())
    for tool, arguments in LINKED_RULES.items():
        properties = listed[tool].input_schema['properties']
        for argument, text in arguments.items():
            assert text in properties[argument]['description'], (tool, argument)
    assert 'at most 100 ' in listed['get_context'].description
