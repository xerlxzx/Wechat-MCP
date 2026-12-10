"""Contact names are read from only the interpreted columns and cut in SQL (synthetic data only)."""
from tests.integration.test_live_repository import live_case, write
from wechat_bridge.adapters.wechat_4_1 import MAX_NAME_CHARACTERS


def by_kind(items):
    return {i["kind"]: i for i in items}


def test_names_are_cut_in_sql_and_an_oversized_name_does_not_break_the_listing(tmp_path, monkeypatch):
    cfg, repository = live_case(tmp_path, monkeypatch)
    # About 2 MB of name in one row; WeChat's own limit is not known.
    write(cfg, "contact/contact.db", "UPDATE contact SET nick_name=replace(hex(zeroblob(1000000)),'00','名') WHERE id=1;"
                                     "UPDATE contact SET remark=replace(hex(zeroblob(1000000)),'00','r') WHERE id=2")
    contacts = repository.list_contacts()["items"]
    names = sorted(len(c["display_name"]) for c in contacts if c["display_name"])
    assert names[-1] == MAX_NAME_CHARACTERS
    assert all(len(c["nickname"] or "") <= MAX_NAME_CHARACTERS and len(c["remark"] or "") <= MAX_NAME_CHARACTERS for c in contacts)
    direct = by_kind(repository.list_conversations()["items"])["direct"]
    assert direct["display_name"] == "名" * MAX_NAME_CHARACTERS
