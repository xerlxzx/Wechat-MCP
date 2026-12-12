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


def test_message_shards_are_the_shards_of_all_message_tables(tmp_path):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = account_case(tmp_path, changes={"message/message_0.db": insert_sql([(1, 1700000000)])})
    with open_adapter(cfg, build="270102") as adapter:
        seen = {}
        for schema, _ in adapter.all_message_tables():  # the computation that _shards did at every call
            seen.setdefault(schema.relative_path, schema)
        shards = adapter.message_shards()
        assert shards == tuple(seen.values()) and len(shards) >= 2 and adapter.message_shards() is shards
        adapter.schemas = adapter.schemas[:1]
        assert adapter.message_shards() == tuple(s for s in shards if s is adapter.schemas[0])
