"""Opaque IDs stay byte-identical: the frozen synthetic account must keep yielding golden_self_ids.json.

golden_self_ids.json was generated once from the v0.4.0 live path and is never regenerated. golden_ids.json was
generated once from the v0.2.0 archive path: its contact, conversation and member IDs must still hold, and its
message and attachment IDs must be refused as IDs from an older version. A change to identity derivation, the
registry or the decoders that moves any ID fails here.
"""
from collections import Counter

import pytest

from tests.support.golden import DIRECT_TABLE, GOLDEN_PATH, frozen, golden_case
from tests.support.schemas import TABLE
from wechat_bridge.adapters.identity import database_prefix
from wechat_bridge.adapters.wechat_4_1 import open_adapter
from wechat_bridge.core.errors import BridgeError


def factory(cfg):
    return open_adapter(cfg, build='270102')


@pytest.mark.parametrize('path', [None, GOLDEN_PATH])
def test_frozen_file_covers_every_id_kind(path):
    golden = frozen() if path is None else frozen(path)
    assert len(golden['contacts']) == 3 and len(golden['conversations']) == 2
    assert len(golden['messages']) == 11 and len(golden['attachments']) == 6
    assert len(golden['group_members']) == 2
    assert sum(1 for m in golden['messages'].values() if m['reply_target_id']) == 1


def test_contact_conversation_and_member_ids_did_not_move_and_the_graph_is_the_same():
    new, old = frozen(), frozen(GOLDEN_PATH)
    for kind in ('contacts', 'conversations', 'group_members'):
        assert new[kind] == old[kind]

    def graph(golden):
        """Each message as (conversation, sender, has a reply target, attachment count), IDs of other kinds only."""
        counts = Counter(golden['attachments'].values())
        return sorted((m['conversation_id'], m['sender_id'] or '', bool(m['reply_target_id']), counts[i])
                      for i, m in golden['messages'].items())
    assert graph(new) == graph(old)
    assert all(m['reply_target_id'] in new['messages'] for m in new['messages'].values() if m['reply_target_id'])
    assert all(message_id in new['messages'] for message_id in new['attachments'].values())


def pages(call, **arguments):
    """Every item of a paged live call, following next_cursor."""
    items, cursor = [], None
    while True:
        result = call(**arguments, cursor=cursor)
        items += result['items']
        cursor = result['next_cursor']
        if cursor is None:
            return items


def live_ids(repository):
    contacts = pages(repository.list_contacts, limit=2)
    conversations = pages(repository.list_conversations, limit=1)
    messages = [m for c in conversations for m in pages(repository.get_messages, conversation_id=c['conversation_id'], limit=3)]
    attachments = pages(repository.list_attachments, limit=2)
    groups = [c for c in conversations if c['kind'] == 'group']
    members = [m for g in groups for m in pages(repository.get_group, conversation_id=g['conversation_id'], limit=1)]
    return contacts, conversations, messages, attachments, members


@pytest.mark.parametrize('cold', [True, False])
def test_live_path_yields_the_frozen_ids(tmp_path, monkeypatch, cold):
    from tests.support.golden import shape
    from wechat_bridge.search.live import LiveRepository
    cfg = golden_case(tmp_path, monkeypatch)
    repository = LiveRepository(cfg, adapter_factory=factory)
    if not cold:
        live_ids(repository)  # warm every cache first
    assert shape(*live_ids(repository)) == frozen()


def test_every_frozen_id_names_its_fixture_row(tmp_path, monkeypatch):
    from wechat_bridge.search.live import LiveRepository
    cfg = golden_case(tmp_path, monkeypatch)
    repository = LiveRepository(cfg, adapter_factory=factory)
    with repository._source() as adapter:
        prefix = {database_prefix(s.database_id): s.relative_path for s in adapter.message_shards()}
        located = [adapter.identities.self_ids.locate('message', i) for i in frozen()['messages']]
        attachments = [adapter.identities.self_ids.locate('attachment', i) for i in frozen()['attachments']]
    rows = sorted((prefix[db], table, local_id) for db, table, local_id, _ in located)
    assert rows == sorted([('message/message_0.db', TABLE, n) for n in range(1, 8)]
                          + [('message/message_0.db', DIRECT_TABLE, n) for n in (1, 2)]
                          + [('message/message_1.db', TABLE, n) for n in (1, 2)])
    markers = sorted((prefix[db], local_id, marker) for db, _, local_id, marker in attachments)
    # Resource rows 301, 302 and 401; message 5 has no resource row, message 6 two info rows, message 7 no detail row.
    assert markers == [('message/message_0.db', 3, '301'), ('message/message_0.db', 3, '302'), ('message/message_0.db', 4, '401'),
                       ('message/message_0.db', 5, 'missing'), ('message/message_0.db', 6, 'conflict'),
                       ('message/message_0.db', 7, 'None')]


def test_every_frozen_id_resolves_live(tmp_path, monkeypatch):
    from wechat_bridge.search.live import LiveRepository
    cfg = golden_case(tmp_path, monkeypatch)
    repository = LiveRepository(cfg, adapter_factory=factory)
    golden = frozen()
    for message_id in golden['messages']:
        assert repository.get_context(message_id, before=0, after=0)['message']['message_id'] == message_id
    for attachment_id, message_id in golden['attachments'].items():
        assert repository.attachment_ref(attachment_id).message_id == message_id


def test_every_old_message_and_attachment_id_is_refused_as_from_an_older_version(tmp_path, monkeypatch):
    from wechat_bridge.search.live import LiveRepository
    cfg = golden_case(tmp_path, monkeypatch)
    repository = LiveRepository(cfg, adapter_factory=factory)
    old = frozen(GOLDEN_PATH)
    calls = [lambda i=i: repository.get_context(i) for i in old['messages']]
    calls += [lambda i=i: repository.list_attachments(i) for i in old['messages']]
    calls += [lambda i=i: repository.attachment_ref(i) for i in old['attachments']]
    for call in calls:
        with pytest.raises(BridgeError) as error:
            call()
        assert (error.value.code, error.value.reason) == ('invalid_id', 'id_from_older_version')
    # Contact and conversation IDs of the old file still work.
    for conversation_id in old['conversations']:
        assert repository.get_conversation(conversation_id)['conversation_id'] == conversation_id
