"""The live repository returns the same records in the same order as the v0.2.0 archive path.

get_group and list_missing_attachments are left out: their order changed on purpose. Search is compared as
a set, because live ranking also orders by text length and time.
"""
import pytest

from tests.integration.test_golden_ids import factory
from tests.integration.test_live_repository import pages, without_times
from tests.support.golden import golden_case
from tests.support.live import add_text_index

TYPES = (None, "text", "image", "file", "reply", "unsupported", "voice", "video")


@pytest.fixture
def both(tmp_path, monkeypatch):
    from wechat_bridge.archive.importer import refresh_archive
    from wechat_bridge.search.live import LiveRepository
    from wechat_bridge.search.repository import QueryRepository
    cfg = golden_case(tmp_path, monkeypatch)
    add_text_index(cfg)
    assert refresh_archive(cfg, adapter_factory=factory)["status"] == "complete"
    return QueryRepository(cfg), LiveRepository(cfg, adapter_factory=factory)


# Fields only the live path adds: display names on messages, session activity on conversations.
LIVE_ONLY = {"sender_display_name", "conversation_display_name", "unread_count", "last_timestamp"}


def archive_shape(value):
    """value without observed_at and the LIVE_ONLY fields; activity diagnostic codes are live-only too."""
    value = without_times(value)
    if isinstance(value, dict):
        value = {k: archive_shape(v) for k, v in value.items() if k not in LIVE_ONLY}
        if "diagnostic_codes" in value:
            value["diagnostic_codes"] = [c for c in value["diagnostic_codes"] if not c.startswith("session_activity_")]
        return value
    if isinstance(value, list):
        return [archive_shape(v) for v in value]
    return value


def same(archive_call, live_call, *args, **arguments):
    archived = archive_shape(pages(archive_call, *args, **arguments)[0])
    assert archive_shape(pages(live_call, *args, **arguments)[0]) == archived
    return archived


def test_contacts_and_conversations_match(both):
    archive, live = both
    for query in ("", "fictional", "zzz"):
        same(archive.list_contacts, live.list_contacts, query, limit=1)
        for kind in (None, "direct", "group"):
            same(archive.list_conversations, live.list_conversations, query, kind=kind, limit=1)


def test_timelines_match_for_every_filter(both):
    archive, live = both
    conversations = pages(live.list_conversations, limit=50)[0]
    contacts = [None] + [c["contact_id"] for c in pages(live.list_contacts, limit=50)[0]]
    ranges = ((None, None), ("2023-11-14T22:14:00+00:00", None), (None, "2023-11-14T22:16:00+00:00"),
              ("2023-11-14T22:14:00+00:00", "2023-11-14T22:16:40+00:00"))
    checked = 0
    for conversation in conversations:
        for type in TYPES:
            for sender in contacts:
                for start, end in ranges:
                    checked += len(same(archive.get_messages, live.get_messages, conversation["conversation_id"], type=type,
                                        sender_id=sender, start=start, end=end, limit=2))
    assert checked > 20


def test_context_matches(both):
    archive, live = both
    for conversation in pages(live.list_conversations, limit=50)[0]:
        for message in pages(live.get_messages, conversation["conversation_id"], limit=50)[0]:
            for before, after in ((0, 0), (3, 3), (10, 0), (0, 10)):
                expected = archive.get_context(message["message_id"], before=before, after=after)
                result = live.get_context(message["message_id"], before=before, after=after)
                assert archive_shape(result["items"]) == archive_shape(expected["items"])
                assert archive_shape(result["message"]) == archive_shape(expected["message"])


def test_attachments_match_for_every_filter(both):
    archive, live = both
    for kind in (None, "image", "file"):
        for representation in (None, "original", "thumbnail"):
            for availability in (None, "local_unverified", "not_local", "unsupported_format", "identity_mismatch"):
                same(archive.list_attachments, live.list_attachments, kind=kind, representation=representation,
                     availability=availability, limit=2)
    for conversation in pages(live.list_conversations, limit=50)[0]:
        for message in pages(live.get_messages, conversation["conversation_id"], limit=50)[0]:
            same(archive.list_attachments, live.list_attachments, message["message_id"], limit=1)


def test_search_finds_the_same_messages(both):
    archive, live = both
    for query in ("line", "golden", "same", "direct", "plan"):
        expected = {i["message_id"] for i in pages(archive.search_messages, query, limit=2)[0]}
        assert {i["message_id"] for i in pages(live.search_messages, query, limit=2)[0]} == expected
