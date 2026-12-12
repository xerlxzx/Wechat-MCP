"""Opaque IDs stay byte-identical: the frozen synthetic account must keep yielding golden_ids.json.

golden_ids.json was generated once from the v0.2.0 archive path and is never regenerated. A change to
identity derivation, the registry or the decoders that moves any ID fails here.
"""
import pytest

from tests.support.golden import frozen, golden_case
from wechat_bridge.adapters.wechat_4_1 import open_adapter


def factory(cfg):
    return open_adapter(cfg, build='270102')


def test_frozen_file_covers_every_id_kind():
    golden = frozen()
    assert len(golden['contacts']) == 3 and len(golden['conversations']) == 2
    assert len(golden['messages']) == 11 and len(golden['attachments']) == 6
    assert len(golden['group_members']) == 2
    assert sum(1 for m in golden['messages'].values() if m['reply_target_id']) == 1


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


def test_every_frozen_id_resolves_live(tmp_path, monkeypatch):
    from wechat_bridge.search.live import LiveRepository
    cfg = golden_case(tmp_path, monkeypatch)
    repository = LiveRepository(cfg, adapter_factory=factory)
    golden = frozen()
    for message_id in golden['messages']:
        assert repository.get_context(message_id, before=0, after=0)['message']['message_id'] == message_id
    for attachment_id, message_id in golden['attachments'].items():
        assert repository.attachment_ref(attachment_id).message_id == message_id


def test_the_fast_id_path_derives_every_frozen_attachment_id(tmp_path, monkeypatch):
    """The attachment index is built with StableIds; every frozen attachment ID must be in it, byte for byte."""
    from wechat_bridge.search.live import LiveRepository, prefix
    cfg = golden_case(tmp_path, monkeypatch)
    repository = LiveRepository(cfg, adapter_factory=factory)
    golden = frozen()
    with repository._source() as adapter:
        _, people = repository._people(adapter)
        shards = repository._attachment_index(adapter, people)
    for attachment_id in golden['attachments']:
        assert any(rows.ids.get(prefix(attachment_id)) for rows in shards.values()), attachment_id
