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


