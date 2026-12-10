"""Live-read fixtures: WeChat's own text index emulated for synthetic accounts.

Adapted from github.com/ethanyzhang/Wechat-MCP (MIT).

WeChat keeps message/message_fts.db current as messages arrive. The fixture builds the same plain content
tables from the synthetic message tables: text messages index their text, app messages their title plus the
rest of the payload, other types are not indexed. Session and sender columns point at the index's name2id.
"""
import hashlib
import re

from tests.support.encrypted import Engine, KEY

TEXT_INDEX = "message/message_fts.db"
INDEX_SCHEMA = """
CREATE TABLE name2id(username TEXT PRIMARY KEY);
CREATE TABLE message_fts_v4_0_content(id INTEGER PRIMARY KEY, c0, c1, c2, c3, c4, c5, c6);
CREATE TABLE message_fts_v4_1_content(id INTEGER PRIMARY KEY, c0, c1, c2, c3, c4, c5, c6);
"""


def _quote(value):
    return "NULL" if value is None else "'" + str(value).replace("'", "''") + "'"


def add_text_index(cfg, *, sync=True, key=KEY):
    """Create message_fts.db for the account, save its key as verified and fill it from the message tables."""
    from wechat_bridge.source.discovery import discover
    from wechat_bridge.source.keys import KeyEntry, KeyManifest, load_manifest, publish_verified_manifest, verify_keys
    path = cfg.account_root / "db_storage" / TEXT_INDEX
    with Engine(path, key) as writer:
        writer.run(INDEX_SCHEMA)
    inventory = discover(cfg)
    db = next(d for d in inventory.databases if d.relative_path == TEXT_INDEX)
    existing = load_manifest(cfg.state_dir / "keys.json")
    manifest = KeyManifest(existing.entries + (KeyEntry(db.account_id, db.relative_path, db.database_id, db.salt_hex, key),))
    publish_verified_manifest(manifest, verify_keys(inventory, manifest, cfg), cfg)
    if sync:
        sync_text_index(cfg)
    return cfg


def sync_text_index(cfg):
    """Rebuild the emulated index from the current message tables, as WeChat keeps its own index current."""
    root = cfg.account_root / "db_storage"
    names, rows = {}, []
    for shard in sorted((root / "message").glob("message_[0-9]*.db")):
        with Engine(shard, readonly=True) as reader:
            senders = {int(r["rowid"]): r["user_name"] for r in reader.run("SELECT rowid,user_name FROM Name2Id")}
            tables = [r["name"] for r in reader.run("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Msg_%'")]
            for table in tables:
                owner = next((u for u in senders.values() if "Msg_" + hashlib.md5(u.encode()).hexdigest() == table), None)
                if owner is None:
                    continue
                for row in reader.run(f'SELECT local_id,sort_seq,local_type,real_sender_id,create_time,'
                                      f'hex(CAST(message_content AS BLOB)) AS hex,WCDB_CT_message_content AS ct FROM "{table}"'):
                    if row["ct"] not in (None, "0") or row["local_type"] is None:
                        continue
                    raw = int(row["local_type"])
                    text = bytes.fromhex(row["hex"] or "").decode("utf-8", "replace")
                    if owner.endswith("@chatroom") and ":\n" in text:
                        text = text.split(":\n", 1)[1]
                    if raw == 1:
                        indexed = text
                    elif raw & 0xffffffff == 49:
                        title = re.search(r"<title>(.*?)</title>", text, re.S)
                        indexed = (title.group(1) if title else "") + " " + re.sub(r"<[^>]+>", " ", text)
                    else:
                        continue
                    sender = senders.get(int(row["real_sender_id"])) if row["real_sender_id"] is not None else None
                    names.setdefault(owner, len(names) + 1)
                    if sender:
                        names.setdefault(sender, len(names) + 1)
                    rows.append((indexed, row["local_id"], row["sort_seq"], raw, owner, sender, row["create_time"]))
    with Engine(root / TEXT_INDEX) as writer:
        statements = ["DELETE FROM name2id", "DELETE FROM message_fts_v4_0_content", "DELETE FROM message_fts_v4_1_content"]
        if names:
            statements.append("INSERT INTO name2id(rowid,username) VALUES" + ",".join(f"({i},{_quote(u)})" for u, i in names.items()))
        for part in (0, 1):
            values = [f"({_quote(text)},{local_id},{sort_seq or 'NULL'},{raw},{names[owner]},{names[sender] if sender else 'NULL'},{created or 'NULL'})"
                      for i, (text, local_id, sort_seq, raw, owner, sender, created) in enumerate(rows) if i % 2 == part]
            if values:
                statements.append(f"INSERT INTO message_fts_v4_{part}_content(c0,c1,c2,c3,c4,c5,c6) VALUES" + ",".join(values))
        writer.run(";".join(statements))
