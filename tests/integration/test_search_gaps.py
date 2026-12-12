"""Search that stays right after WeChat rewrites its index, and flags what it cannot cover."""
import hashlib

from tests.integration.test_live_repository import COLUMNS, conversation, write
from tests.integration.test_search_fallback import RANKED, alpha_case
from tests.support.golden import DIRECT_TABLE, TABLE_SQL
from tests.support.live import TEXT_INDEX, sync_text_index

TABLE = "message_fts_v4_1_content"


def test_ranked_search_sees_a_row_written_at_a_reused_index_rowid(tmp_path, monkeypatch):
    cfg, repository = alpha_case(tmp_path, monkeypatch)
    assert [i["excerpt"] for i in repository.search_messages("alpha", limit=10)["items"]] == RANKED
    # WeChat deletes the newest row of each content table and then adds a message: SQLite hands the new row
    # the rowid of the deleted one, which the kept scan has already passed.
    write(cfg, TEXT_INDEX, "CREATE TEMP TABLE keep AS SELECT c4,c5 FROM message_fts_v4_0_content WHERE c0='alpha one'"
          " UNION ALL SELECT c4,c5 FROM message_fts_v4_1_content WHERE c0='alpha one';"
          "DELETE FROM message_fts_v4_0_content WHERE id=(SELECT max(id) FROM message_fts_v4_0_content);"
          f"DELETE FROM {TABLE} WHERE id=(SELECT max(id) FROM {TABLE});"
          f"INSERT INTO {TABLE}(c0,c1,c2,c3,c4,c5,c6) SELECT 'alpha five',8,NULL,1,c4,c5,1700001500 FROM keep LIMIT 1")
    write(cfg, "message/message_0.db", f"INSERT INTO {DIRECT_TABLE}({COLUMNS}) VALUES(8,2008,1,1,1700001500,'alpha five',0)")
    again = repository.search_messages("alpha", limit=10)
    assert "alpha five" in [i["excerpt"] for i in again["items"]] and again["scan_incomplete"] is False
    # A new server reads the same index from the start.
    from wechat_bridge.search.live import LiveRepository
    from tests.integration.test_live_repository import factory
    cold = LiveRepository(cfg, adapter_factory=factory).search_messages("alpha", limit=10)
    assert [i["excerpt"] for i in again["items"]] == [i["excerpt"] for i in cold["items"]]


def test_voice_and_video_filters_match_their_raw_types(tmp_path, monkeypatch):
    cfg, repository = alpha_case(tmp_path, monkeypatch)
    write(cfg, "message/message_0.db", f"INSERT INTO {DIRECT_TABLE}({COLUMNS}) VALUES"
          "(20,2020,34,1,1700002000,'v',0),(21,2021,43,1,1700002100,'m',0),(22,2022,{0},1,1700002200,'w',0)".format((7 << 32) | 43))
    direct = conversation(repository, "direct")
    voice = repository.get_messages(direct, type="voice")["items"]
    video = repository.get_messages(direct, type="video", limit=10)["items"]
    assert [i["source_type"] for i in voice] == ["34"]
    assert sorted((i["source_type"] for i in video), key=int) == ["43", str((7 << 32) | 43)]
    assert all(i["type"] == "unsupported" for i in voice + video)
    assert repository.get_messages(direct, type="image")["items"] == []


def test_a_page_flags_message_tables_without_a_known_conversation(tmp_path, monkeypatch):
    cfg, repository = alpha_case(tmp_path, monkeypatch)
    assert "unmapped_message_tables" not in repository.search_messages("alpha")
    stranger = "Msg_" + hashlib.md5(b"fictional-stranger").hexdigest()
    write(cfg, "message/message_0.db", TABLE_SQL.format(stranger) + f";INSERT INTO {stranger}({COLUMNS}) VALUES(1,1,1,1,1700003000,'alpha lost',0)")
    sync_text_index(cfg)
    for result in (repository.search_messages("alpha", limit=10), repository.search_messages("alpha", limit=10, type="system")):
        assert result["unmapped_message_tables"] is True
    scan = repository.search_messages("alpha", limit=10, type="system")
    assert scan["search_source"] == "message_scan"
    assert "alpha lost" not in [i["excerpt"] for i in repository.search_messages("alpha", limit=10)["items"]]


def test_a_page_names_two_candidates_it_could_not_tell_apart(tmp_path, monkeypatch):
    cfg, repository = alpha_case(tmp_path, monkeypatch)
    # The same local ID, type and second in two shards: the index names no shard, so neither is returned.
    for shard, text in (("message_0", "zebra one"), ("message_1", "zebra two")):
        write(cfg, f"message/{shard}.db", f"INSERT INTO Msg_{{}}({COLUMNS}) VALUES(30,3030,1,1,1700004000,'fictional-alice:\n{text}',0)".format(
            hashlib.md5(b"fictional-room@chatroom").hexdigest()))
    sync_text_index(cfg)
    result = repository.search_messages("zebra", limit=10)
    assert result["items"] == [] and result["diagnostic_codes"] == ["search_candidate_ambiguous"]
    assert "diagnostic_codes" not in repository.search_messages("alpha", limit=10)
