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
