"""A synthetic Moments database (sns/sns.db) for the live fixtures: invented people, posts and secret markers only.

Table shapes and helper layout adapted from github.com/ethanyzhang/Wechat-MCP (MIT); every value is new.

The tables carry the columns the bridge reads plus a few it must never return. Every marker in SECRETS
stands for a value WeChat keeps in the post XML (media keys, tokens, URLs, hashes, file sizes, coordinates,
the street address) or in an unread column; none of them may appear in any tool output.
"""
from tests.support.encrypted import Engine, KEY

SNS = "sns/sns.db"
AUTHOR, FRIEND, STRANGER = "fictional-alice", "fictional-bob", "moments-stranger"
SECRETS = ("SYNTH-AES-KEY", "SYNTH-TOKEN", "https://media.invalid/", "SYNTHMD5", "777001", "12.3456", "65.4321",
           "9 Synthetic Lane", "SYNTH-CLIENT-ID", "SYNTH-PACK-INFO", AUTHOR, FRIEND, STRANGER)
BASE = 1800000000  # an invented epoch in 2027

SNS_SCHEMA = """
CREATE TABLE SnsTimeLine(tid INTEGER, user_name TEXT, content TEXT, pack_info_buf TEXT);
CREATE TABLE SnsTopItem_1(tid INTEGER, username TEXT, summary TEXT, create_time INTEGER, is_read INTEGER, last_read_time INTEGER);
CREATE TABLE SnsMessage_tmp3(local_id INTEGER, create_time INTEGER, type INTEGER, feed_id INTEGER, is_unread INTEGER,
  from_username TEXT, from_nickname TEXT, to_username TEXT, to_nickname TEXT, content TEXT, client_id TEXT,
  del_status INTEGER, is_relative_me INTEGER);
"""


def quote(value):
    return "NULL" if value is None else "'" + str(value).replace("'", "''") + "'"


def media(count):
    return "".join(
        f'<media><id>{i}</id><type>{2 if i % 2 == 0 else 6}</type><enc key="SYNTH-AES-KEY">1</enc>'
        f'<url type="1" key="SYNTH-AES-KEY" token="SYNTH-TOKEN" md5="SYNTHMD5">https://media.invalid/full{i}</url>'
        f'<thumb type="1" token="SYNTH-TOKEN">https://media.invalid/thumb{i}</thumb>'
        f'<size width="640" height="480" totalSize="777001"/></media>' for i in range(count))


def comment(user, nickname, text, when, *, deleted=0, reply=None):
    target = f"<ref_username>{reply}</ref_username>" if reply else ""
    return (f"<user_comment><username>{user}</username><nickname>{nickname}</nickname><content>{text}</content>"
            f"<create_time>{when}</create_time><b_deleted>{deleted}</b_deleted>{target}</user_comment>")


def like(user, nickname, when):
    return (f"<user_comment><username>{user}</username><nickname>{nickname}</nickname>"
            f"<create_time>{when}</create_time><b_deleted>0</b_deleted></user_comment>")


def post(tid, author, text, created, *, comments="", likes="", count=2, venue=True, created_tag=True):
    place = ('<location latitude="12.3456" longitude="65.4321" poiName="Invented Teahouse" poiAddress="9 Synthetic Lane" '
             'city="Sample City"/>' if venue else "")
    when = f"<createTime>{created}</createTime>" if created_tag else ""
    return (f"<SnsDataItem><TimelineObject><id>{tid}</id><username>{author}</username>{when}"
            f"<contentDesc>{text}</contentDesc><private>0</private>{place}"
            f"<ContentObject><type>1</type><title>Invented link title</title><contentUrl>https://media.invalid/page</contentUrl>"
            f"<mediaList>{media(count)}</mediaList></ContentObject></TimelineObject>"
            f"<LocalExtraInfo><nickname>Source nick</nickname><comment_user_list>{comments}</comment_user_list>"
            f"<like_user_list>{likes}</like_user_list></LocalExtraInfo></SnsDataItem>")


MAIN = post(501, AUTHOR, "Morning walk 晨练 by the river", BASE + 500,
            comments=comment(FRIEND, "Bob nick", "Looks great", BASE + 600)
            + comment(STRANGER, "Stranger nick", "Hidden words", BASE + 700, deleted=1)
            + comment(AUTHOR, "Alice nick", "Thank you", BASE + 800, reply=FRIEND),
            likes=like(FRIEND, "Bob nick", BASE + 550) + like(STRANGER, "Stranger nick", BASE + 560))
LATER = post(502, FRIEND, "Second invented post", BASE + 900, count=0, venue=False)
UNDATED = post(503, FRIEND, "Post whose time comes from the feed", None, count=1, venue=False, created_tag=False)
OVERSIZE = post(504, FRIEND, "big " + "y" * 270000, BASE + 100)
BROKEN = "<SnsDataItem><TimelineObject>"
DECLARED = '<!DOCTYPE d [<!ENTITY e "f">]>' + post(506, FRIEND, "declared", BASE + 200)
BODIES = [(501, AUTHOR, MAIN), (502, FRIEND, LATER), (503, FRIEND, UNDATED), (504, FRIEND, OVERSIZE),
          (505, FRIEND, BROKEN), (506, FRIEND, DECLARED)]
# (tid, username, summary, create_time, is_read): two rows of post 504 disagree on is_read; 507 has no body.
FEED = [(501, AUTHOR, "s", BASE + 500, 1), (501, AUTHOR, "s", BASE + 500, 1), (503, FRIEND, "s", BASE + 300, 0),
        (504, FRIEND, "s", BASE + 100, 1), (504, FRIEND, "s", BASE + 100, 0), (507, FRIEND, "Only the feed summary", BASE + 1000, 1)]
# (local_id, create_time, type, feed_id, is_unread, from, from nickname, content, del_status, is_relative_me)
NOTIFICATIONS = [(1, BASE + 550, 1, 501, 0, FRIEND, "Bob nick", "", 0, 1),
                 (2, BASE + 600, 2, 501, 1, FRIEND, "Bob nick", "Looks great", 0, 1),
                 (3, BASE + 700, 2, 501, 0, STRANGER, "Stranger nick", "Hidden words", 1, 0),
                 (4, BASE + 800, 9, 501, 0, FRIEND, "Bob nick", "", 0, 0)]


def fill(writer, bodies=BODIES, feed=FEED, notifications=NOTIFICATIONS):
    statements = [f"INSERT INTO SnsTimeLine VALUES({tid},{quote(user)},{quote(xml)},'SYNTH-PACK-INFO')" for tid, user, xml in bodies]
    statements += [f"INSERT INTO SnsTopItem_1 VALUES({tid},{quote(user)},{quote(summary)},{when},{read},0)"
                   for tid, user, summary, when, read in feed]
    statements += [f"INSERT INTO SnsMessage_tmp3(local_id,create_time,type,feed_id,is_unread,from_username,from_nickname,"
                   f"to_username,content,client_id,del_status,is_relative_me) VALUES({lid},{when},{kind},{feed_id},{unread},"
                   f"{quote(user)},{quote(nick)},{quote(AUTHOR)},{quote(text)},'SYNTH-CLIENT-ID',{deleted},{mine})"
                   for lid, when, kind, feed_id, unread, user, nick, text, deleted, mine in notifications]
    if statements:
        writer.run(";".join(statements))


def add_moments(cfg, *, schema=SNS_SCHEMA, rows=True, key=KEY, save_key=True):
    """Create sns/sns.db for the account, fill it and save its key as verified (save_key=False leaves it keyless)."""
    from wechat_bridge.source.discovery import discover
    from wechat_bridge.source.keys import KeyEntry, KeyManifest, load_manifest, publish_verified_manifest, verify_keys
    path = cfg.account_root / "db_storage" / SNS
    path.parent.mkdir(parents=True, exist_ok=True)
    with Engine(path, key) as writer:
        writer.run(schema)
        if rows:
            fill(writer)
    if save_key:
        inventory = discover(cfg)
        db = next(d for d in inventory.databases if d.relative_path == SNS)
        existing = load_manifest(cfg.state_dir / "keys.json")
        manifest = KeyManifest(existing.entries + (KeyEntry(db.account_id, db.relative_path, db.database_id, db.salt_hex, key),))
        publish_verified_manifest(manifest, verify_keys(inventory, manifest, cfg), cfg)
    return cfg


def write(cfg, sql):
    with Engine(cfg.account_root / "db_storage" / SNS) as writer:
        writer.run(sql)
