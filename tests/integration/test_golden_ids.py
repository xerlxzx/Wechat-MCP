"""Opaque IDs stay byte-identical: the frozen synthetic account must keep yielding golden_ids.json.

golden_ids.json was generated once from the v0.2.0 archive path and is never regenerated. A change to
identity derivation, the registry or the decoders that moves any ID fails here.
"""
from tests.support.golden import archive_ids, frozen, golden_case
from wechat_bridge.adapters.wechat_4_1 import open_adapter


def factory(cfg):
    return open_adapter(cfg, build='270102')


def test_frozen_file_covers_every_id_kind():
    golden = frozen()
    assert len(golden['contacts']) == 3 and len(golden['conversations']) == 2
    assert len(golden['messages']) == 11 and len(golden['attachments']) == 6
    assert len(golden['group_members']) == 2
    assert sum(1 for m in golden['messages'].values() if m['reply_target_id']) == 1


def test_archive_path_yields_the_frozen_ids(tmp_path, monkeypatch):
    from wechat_bridge.archive.importer import refresh_archive
    cfg = golden_case(tmp_path, monkeypatch)
    assert refresh_archive(cfg, adapter_factory=factory)['status'] == 'complete'
    assert archive_ids(cfg) == frozen()
