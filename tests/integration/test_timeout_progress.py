"""A call cut by the call deadline answers index_building only when it kept progress for the next identical call.

A call that kept nothing answers call_timeout: index_building tells the client to repeat the same call, and a
repeat that starts from the same place would end the same way, so the client could repeat it for ever.
"""
import pytest

from tests.integration.test_attachment_paging import tied_case
from tests.integration.test_live_repository import code, factory, until_done, without_times
from tests.integration.test_search_fallback import RANKED, alpha_case
from wechat_bridge.adapters.wechat_4_1 import Wechat41Adapter
from wechat_bridge.core.errors import BridgeError
from wechat_bridge.search.live import LiveRepository

REPEATS = 3


def outcome(call):
    try:
        call()
    except BridgeError as error:
        return error.code
    return "returned"


@pytest.mark.parametrize("read", ["text_index_bounds", "text_index_rows"])
def test_a_search_cut_before_it_reads_an_index_row_is_call_timeout(tmp_path, monkeypatch, read):
    cfg, _ = alpha_case(tmp_path, monkeypatch)
    cold = LiveRepository(cfg, adapter_factory=factory)

    def deadline(self, *arguments, **keywords):
        raise BridgeError("call_timeout")  # the statement hits the call deadline before it returns a row
    with monkeypatch.context() as patch:
        patch.setattr(Wechat41Adapter, read, deadline)
        for _ in range(REPEATS):
            assert outcome(lambda: cold.search_messages("alpha")) == "call_timeout", (
                "a search call that kept no index row must answer call_timeout, not ask for the same call again")
    assert [i["excerpt"] for i in cold.search_messages("alpha", limit=10)["items"]] == RANKED


def test_a_search_cut_after_it_kept_an_index_row_is_index_building_and_ends_by_repeating(tmp_path, monkeypatch):
    cfg, _ = alpha_case(tmp_path, monkeypatch)
    cold = LiveRepository(cfg, adapter_factory=factory)
    real = Wechat41Adapter.text_index_rows

    def one_row(self, **arguments):
        for count, row in enumerate(real(self, **arguments)):
            if count == 1:
                raise BridgeError("call_timeout")  # the call deadline after one row was read
            yield row
    with monkeypatch.context() as patch:
        patch.setattr(Wechat41Adapter, "text_index_rows", one_row)
        assert outcome(lambda: cold.search_messages("alpha", limit=10)) == "index_building", (
            "a search call that kept an index row must ask for the same call again")
    result, error = until_done(lambda fn: fn(), lambda: cold.search_messages("alpha", limit=10))
    assert error is None and [i["excerpt"] for i in result["items"]] == RANKED


@pytest.mark.parametrize("tool", ["list_attachments", "list_missing_attachments"])
def test_an_attachment_list_cut_before_it_opens_a_table_is_call_timeout(tmp_path, monkeypatch, tool):
    cfg, repository = tied_case(tmp_path, monkeypatch)
    expected = getattr(repository, tool)(limit=50)
    cold = LiveRepository(cfg, adapter_factory=factory)

    def deadline(self, *arguments, **keywords):
        raise BridgeError("call_timeout")  # the first read of a message table hits the call deadline
    with monkeypatch.context() as patch:
        patch.setattr(Wechat41Adapter, "message_keys", deadline)
        patch.setattr(Wechat41Adapter, "newest_rows", deadline)
        for _ in range(REPEATS):
            assert outcome(lambda: getattr(cold, tool)(limit=50)) == "call_timeout", (
                "an attachment list call that opened no table must answer call_timeout, not ask for the same call again")
    result = getattr(cold, tool)(limit=50)
    assert without_times(result["items"]) == without_times(expected["items"])


@pytest.mark.parametrize("tool", ["list_attachments", "list_missing_attachments"])
def test_an_attachment_list_cut_after_it_opened_a_table_is_index_building_and_ends_by_repeating(tmp_path, monkeypatch, tool):
    cfg, repository = tied_case(tmp_path, monkeypatch)
    expected = getattr(repository, tool)(limit=50)
    cold = LiveRepository(cfg, adapter_factory=factory)
    real, opens = Wechat41Adapter.message_keys, [0]

    def one_open(self, schema, table, **arguments):
        opens[0] += 1
        if opens[0] > 1:  # the call deadline during the second table open
            raise BridgeError("call_timeout")
        return real(self, schema, table, **arguments)
    with monkeypatch.context() as patch:
        patch.setattr(Wechat41Adapter, "message_keys", one_open)
        assert outcome(lambda: getattr(cold, tool)(limit=50)) == "index_building", (
            "an attachment list call that kept an opened table must ask for the same call again")
    result, error = until_done(lambda fn: fn(), lambda: getattr(cold, tool)(limit=50))
    assert error is None and without_times(result["items"]) == without_times(expected["items"])
