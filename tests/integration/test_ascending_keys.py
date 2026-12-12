"""The one-scan ascending key reader gives exactly the keys of the two streams it replaces, in the same order."""
import pytest

from tests.integration.test_adapter_reads import insert_sql, message_rows
from tests.support.schemas import account_case, CHAT


def two_streams(adapter, schema, table, where, params, batch_size):
    """The ascending order before the one-scan reader: every invalid time by local_id, then every valid time."""
    args = (schema, table, where, params, False, None, None, None, batch_size)
    return list(adapter._invalid_keys(*args)) + list(adapter._valid_keys(*args))


@pytest.mark.parametrize("batch_size", [1, 2, 7, 200])
@pytest.mark.parametrize("where, params", [
    ([], []), (["real_sender_id IN (?)"], [1]), (["real_sender_id IN (?)"], [2]), (["(local_type=1)"], []),
    (["(local_type=3)"], [])])
def test_ascending_keys_equal_the_two_streams(tmp_path, batch_size, where, params):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = account_case(tmp_path, changes={"message/message_0.db": insert_sql(message_rows())})
    with open_adapter(cfg, build="270102") as adapter:
        schema, table = adapter.message_tables(CHAT)[0]
        expected = two_streams(adapter, schema, table, where, params, batch_size)
        assert list(adapter._ascending_keys(schema, table, where, params, batch_size)) == expected
        if where == [] or params == [1]:
            assert expected  # the case reads rows, so an empty result cannot pass by accident


@pytest.mark.parametrize("rows", [
    [], [(1, None)], [(1, 1700000000)], [(3, None), (2, None), (1, None)], [(1, 1700000001), (2, 1700000000)],
    [(i, None if i % 2 else 1700000000) for i in range(-3, 9)]])
def test_ascending_keys_at_the_page_edges(tmp_path, rows):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = account_case(tmp_path, changes={"message/message_0.db": insert_sql(rows)} if rows else {})
    with open_adapter(cfg, build="270102") as adapter:
        schema, table = adapter.message_tables(CHAT)[0]
        for batch_size in (1, 2, 3, len(rows) or 1, 200):
            assert (list(adapter._ascending_keys(schema, table, [], [], batch_size))
                    == two_streams(adapter, schema, table, [], [], batch_size))


def test_message_keys_take_the_one_scan_reader_only_when_unbounded_ascending(tmp_path, monkeypatch):
    from wechat_bridge.adapters import wechat_4_1
    from wechat_bridge.adapters.wechat_4_1 import NO_TIME, open_adapter
    cfg = account_case(tmp_path, changes={"message/message_0.db": insert_sql(message_rows())})
    with open_adapter(cfg, build="270102") as adapter:
        schema, table = adapter.message_tables(CHAT)[0]
        calls = []
        real = wechat_4_1.Wechat41Adapter._ascending_keys

        def counted(self, *args):
            calls.append(1)
            return real(self, *args)
        monkeypatch.setattr(wechat_4_1.Wechat41Adapter, "_ascending_keys", counted)
        for kwargs, used in (({}, 1), ({"start": NO_TIME}, 1), ({"descending": True}, 0), ({"start": 1700000050}, 0),
                             ({"lower": 1700000000}, 0), ({"upper": 1700000100}, 0), ({"senders": ()}, 0)):
            calls.clear()
            list(adapter.message_keys(schema, table, **kwargs))
            assert len(calls) == used, kwargs
