"""Adapter reads behind the live layer: key streams, decode by local_id, resource IDs and the text index."""
from dataclasses import asdict

import pytest

from tests.support.golden import DIRECT, golden_case
from tests.support.schemas import CHAT, TABLE
from wechat_bridge.adapters.wechat_4_1 import ATTACHMENT_TYPE_SQL, NO_TIME, RAW_TYPE_SQL, open_adapter


def adapter_of(tmp_path, monkeypatch):
    return open_adapter(golden_case(tmp_path, monkeypatch), build='270102')


def shard(adapter, n):
    return next(s for s in adapter.schemas if s.relative_path == f'message/message_{n}.db')


def strip(message):
    record = asdict(message)
    record['source'].pop('observed_at')
    return record


def test_key_streams_put_invalid_times_first_ascending_and_last_descending(tmp_path, monkeypatch):
    with adapter_of(tmp_path, monkeypatch) as adapter:
        schema = shard(adapter, 0)
        keys = list(adapter.message_keys(schema, TABLE))
        assert keys[0] == (NO_TIME, 2)
        assert keys[1:] == sorted(keys[1:]) and len(keys) == 7
        assert list(adapter.message_keys(schema, TABLE, descending=True)) == keys[::-1]
        assert list(adapter.message_keys(schema, TABLE, batch_size=2)) == keys


def test_key_streams_push_start_time_sender_and_type_into_sql(tmp_path, monkeypatch):
    with adapter_of(tmp_path, monkeypatch) as adapter:
        schema = shard(adapter, 0)
        assert [k for _, k in adapter.message_keys(schema, TABLE, start=1700000300)] == [5, 6, 7]
        assert [k for _, k in adapter.message_keys(schema, TABLE, start=1700000100, descending=True)] == [3, 1, 2]
        assert [k for _, k in adapter.message_keys(schema, TABLE, lower=1700000100, upper=1700000300)] == [3, 4, 5]
        assert [k for _, k in adapter.message_keys(schema, TABLE, senders=(2,))] == [2, 4, 6]
        assert list(adapter.message_keys(schema, TABLE, senders=())) == []
        assert [k for _, k in adapter.message_keys(schema, TABLE, type_sql=RAW_TYPE_SQL['image'])] == [3, 5, 6, 7]
        assert [k for _, k in adapter.message_keys(schema, TABLE, type_sql=ATTACHMENT_TYPE_SQL)] == [3, 4, 5, 6, 7]


def test_decode_by_local_id_equals_the_archive_decoder(tmp_path, monkeypatch):
    with adapter_of(tmp_path, monkeypatch) as adapter:
        conversation = next(c for c in adapter.conversations() if c.source_username == CHAT)
        batches = [strip(m) for batch in adapter.message_batches(conversation.conversation_id) for m in batch]
        live = []
        for schema, table in adapter.message_tables(CHAT):
            ids = [k for _, k in adapter.message_keys(schema, table)]
            found = adapter.messages_at(schema, table, CHAT, ids + [999])
            assert 999 not in found
            live += [strip(found[i]) for i in ids]
        key = lambda r: (r['source']['database_id'], r['source']['local_id'])
        assert sorted(live, key=key) == sorted(batches, key=key)
        assert any(r['reply'] and r['reply']['resolution_status'] == 'resolved' for r in live)


def test_local_ids_resume_above_a_high_water_mark(tmp_path, monkeypatch):
    with adapter_of(tmp_path, monkeypatch) as adapter:
        schema = shard(adapter, 0)
        assert list(adapter.local_ids(schema, TABLE)) == [1, 2, 3, 4, 5, 6, 7]
        assert list(adapter.local_ids(schema, TABLE, above=5)) == [6, 7]
        assert list(adapter.local_ids(schema, TABLE, where=ATTACHMENT_TYPE_SQL, above=4)) == [5, 6, 7]
        assert adapter.max_local_id(schema, TABLE) == 7
        assert adapter.shard_names(schema) == {1: 'fictional-alice', 2: 'fictional-bob', 3: CHAT}


def test_resource_ids_list_details_and_bare_info_rows(tmp_path, monkeypatch):
    with adapter_of(tmp_path, monkeypatch) as adapter:
        rows = sorted(adapter.resource_ids(), key=repr)
    assert rows == sorted([(CHAT, 3, 301), (CHAT, 3, 302), (CHAT, 4, 401), (CHAT, 6, 601), (CHAT, 6, 611), (CHAT, 7, None)], key=repr)


def test_text_index_is_not_present_without_its_database(tmp_path, monkeypatch):
    with adapter_of(tmp_path, monkeypatch) as adapter:
        assert adapter.bind_text_index() == 'not_present'
        assert adapter.message_tables(DIRECT) and len(adapter.all_message_tables()) == 3
