"""The small synthetic account most read tests share, and the adapter factory pinned to a supported build."""
from tests.support.samples import QUOTE
from tests.support.schemas import TABLE, account_case
from wechat_bridge.adapters.wechat_4_1 import open_adapter


def factory(cfg):
    return open_adapter(cfg, build='270102')


def import_case(tmp_path):
    """Two shards: a text row, an undated unknown row, and a reply in the second shard."""
    return account_case(tmp_path, changes={
        'message/message_0.db': f"INSERT INTO {TABLE}(local_id,server_id,local_type,real_sender_id,create_time,message_content,WCDB_CT_message_content) VALUES(1,123,1,1,1700000000,'发票 invoice',0),(2,124,99,4,NULL,'unknown',0)",
        'message/message_1.db': f"INSERT INTO {TABLE}(local_id,server_id,local_type,real_sender_id,create_time,message_content,WCDB_CT_message_content) VALUES(1,125,{(57<<32)|49},1,1700000001,x'{QUOTE.hex()}',0)",
    })


def decoded_messages(adapter, conversation_id):
    """Every decoded message of one conversation through the live read path (message_keys, then messages_at).

    Each table keeps the adapter's (time valid, time, local_id) order; tables of different shards are merged
    on (sort, database_id, local_id), the order the v0.2.0 importer used.
    """
    username = adapter.conversation(conversation_id).source_username
    merged = []
    for schema, table in adapter.message_tables(username):
        keys = list(adapter.message_keys(schema, table))
        found = adapter.messages_at(schema, table, username, [local_id for _, local_id in keys])
        merged += [((sort, schema.database_id, local_id), found[local_id]) for sort, local_id in keys if local_id in found]
    return [message for _, message in sorted(merged, key=lambda item: item[0])]
