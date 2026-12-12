"""The list of every message table is built once for each schemas tuple of an adapter."""
from tests.integration.test_adapter_reads import insert_sql
from tests.support.schemas import account_case


def test_all_message_tables_is_built_once_per_schemas_tuple(tmp_path):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = account_case(tmp_path, changes={"message/message_0.db": insert_sql([(1, 1700000000)])})
    with open_adapter(cfg, build="270102") as adapter:
        first = adapter.all_message_tables()
        assert first and adapter.all_message_tables() is first
        adapter.schemas = adapter.schemas[:1]  # a new tuple is read again, never served from the old one
        assert adapter.all_message_tables() == tuple(pair for pair in first if pair[0] is adapter.schemas[0])
