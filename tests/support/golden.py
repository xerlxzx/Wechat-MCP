"""Frozen synthetic account for the golden-ID test: every opaque ID it yields is pinned in golden_ids.json.

The registry UUIDs and the identity key are fixed, so contact, conversation, message and attachment IDs are
the same on every run. The data is fictional. The account covers two shards that share a local_id, a row
without a valid time, a reply, a direct chat, and attachments with real resource rows plus the missing,
conflict and no-detail markers.
"""
import hashlib
import json
from pathlib import Path
import uuid

from tests.support.samples import IDENTITY_KEY, QUOTE
from tests.support.schemas import CHAT, TABLE, account_case

GOLDEN_PATH = Path(__file__).with_name("golden_ids.json")
DIRECT = "fictional-alice"
DIRECT_TABLE = "Msg_" + hashlib.md5(DIRECT.encode()).hexdigest()
COLUMNS = "local_id,server_id,local_type,real_sender_id,create_time,message_content,WCDB_CT_message_content"
IMAGE_RESOURCE = "cd" * 16
IMAGE_INFO = b"\x12\x22\x0a\x20" + IMAGE_RESOURCE.encode()
FILE_INNER = b"\x0a\x08plan.txt\x12\x08plan.txt"
FILE_DETAIL = b"\x0a" + bytes([len(FILE_INNER)]) + FILE_INNER
FILE_DIGEST = hashlib.md5(b"plan").hexdigest()
FILE_TYPE = (6 << 32) | 49
REPLY_TYPE = (57 << 32) | 49
TABLE_SQL = ("CREATE TABLE {}(local_id INTEGER PRIMARY KEY, server_id INTEGER, local_type INTEGER, sort_seq INTEGER, "
             "real_sender_id INTEGER, create_time INTEGER, message_content TEXT, compress_content TEXT, "
             "packed_info_data BLOB, WCDB_CT_message_content INTEGER)")

CHANGES = {
    "message/message_0.db": ";".join((
        f"INSERT INTO {TABLE}({COLUMNS}) VALUES"
        "(1,9007199254740993,1,1,1700000000,'fictional-alice:\nFirst golden line',0),"
        "(2,1002,99,2,NULL,'fictional-bob:\nundated unknown',0),"
        f"(3,1003,3,1,1700000100,'fictional-alice:\n<msg><img /></msg>',0),"
        f"(4,1004,{FILE_TYPE},2,1700000200,'fictional-bob:\n<msg><appmsg><type>6</type><title>plan.txt</title></appmsg></msg>',0),"
        "(5,1005,3,1,1700000300,'fictional-alice:\n<msg><img /></msg>',0),"
        "(6,1006,3,2,1700000400,'fictional-bob:\n<msg><img /></msg>',0),"
        "(7,1007,3,1,1700000500,'fictional-alice:\n<msg><img /></msg>',0)",
        TABLE_SQL.format(DIRECT_TABLE),
        f"INSERT INTO {DIRECT_TABLE}({COLUMNS}) VALUES"
        "(1,2001,1,1,1700000050,'Direct hello',0),(2,2002,1,1,1700000050,'Same second',0)",
    )),
    "message/message_1.db": (
        f"INSERT INTO {TABLE}({COLUMNS}) VALUES"
        f"(1,3001,{REPLY_TYPE},1,1700000150,x'{('fictional-bob:' + chr(10)).encode().hex()}{QUOTE.hex()}',0),"
        "(2,3002,1,1,1700000150,'fictional-bob:\nSecond shard line',0)"
    ),
    "message/message_resource.db": ";".join((
        f"INSERT INTO ChatName2Id(rowid,user_name) VALUES(1,'{CHAT}')",
        "INSERT INTO MessageResourceInfo(message_id,chat_id,message_local_id,message_svr_id,message_local_type,"
        "message_create_time,packed_info) VALUES"
        f"(30,1,3,1003,3,1700000100,x'{IMAGE_INFO.hex()}'),"
        f"(40,1,4,1004,{FILE_TYPE},1700000200,NULL),"
        f"(60,1,6,1006,3,1700000400,x'{IMAGE_INFO.hex()}'),(61,1,6,1006,3,1700000400,x'{IMAGE_INFO.hex()}'),"
        f"(70,1,7,1007,3,1700000500,x'{IMAGE_INFO.hex()}')",
        "INSERT INTO MessageResourceDetail(resource_id,message_id,type,size,status,packed_info) VALUES"
        "(301,30,131073,5,1,NULL),(302,30,262145,3,0,NULL),"
        f"(401,40,3342339,4,1,x'{FILE_DETAIL.hex()}'),(601,60,131073,5,1,NULL),(611,61,131073,5,1,NULL)",
    )),
    "hardlink/hardlink.db": (
        "INSERT INTO dir2id(rowid,username) VALUES(1,'2023-11');"
        f"INSERT INTO file_hardlink_info_v4(md5,type,file_name,file_size,dir1,dir2) VALUES('{FILE_DIGEST}',1,'plan.txt',4,1,0)"
    ),
}


class _Sequence:
    """Stands in for the uuid module inside source.discovery: UUIDs 1, 2, 3, ... in call order."""
    def __init__(self):
        self.count = 0

    def uuid4(self):
        self.count += 1
        return uuid.UUID(int=self.count)


def golden_case(tmp_path, monkeypatch):
    """The frozen account with pinned registry UUIDs and identity key; returns its Config."""
    from wechat_bridge.core.config import write_private_json
    from wechat_bridge.source import discovery
    monkeypatch.setattr(discovery, "uuid", _Sequence())
    cfg = account_case(tmp_path, changes=CHANGES)
    write_private_json(cfg.state_dir / "identity.json", {"version": 1, "secret_hex": IDENTITY_KEY.hex()})
    file = cfg.account_root / "msg/file/2023-11/plan.txt"
    file.parent.mkdir(parents=True)
    file.write_bytes(b"plan")
    return cfg


def archive_ids(cfg):
    """Every opaque ID the v0.2.0 archive path holds for the account, in the frozen JSON shape."""
    from wechat_bridge.archive.store import Archive
    rows = {}
    with Archive(cfg).connection() as db:
        for kind in ("contacts", "conversations", "messages", "attachments", "membership"):
            rows[kind] = [json.loads(r["data"]) for r in db.execute(
                f"SELECT data FROM {kind} WHERE generation=(SELECT active_generation FROM archive_state)")]
    return shape(rows["contacts"], rows["conversations"], rows["messages"], rows["attachments"], rows["membership"])


def shape(contacts, conversations, messages, attachments, members):
    """IDs only: lists sorted, each message with its conversation, sender and reply target."""
    return {
        "contacts": sorted(c["contact_id"] for c in contacts),
        "conversations": sorted(c["conversation_id"] for c in conversations),
        "messages": {m["message_id"]: {"conversation_id": m["conversation_id"], "sender_id": m["sender_id"],
                                       "reply_target_id": (m.get("reply") or {}).get("target_message_id")}
                     for m in messages},
        "attachments": {a["attachment_id"]: a["message_id"] for a in attachments},
        "group_members": sorted(m["contact_id"] for m in members if m["contact_id"]),
    }


def frozen():
    return json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
