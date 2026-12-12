"""Paged attachment reads, the missing-attachments list, WXGF through the service, and decoder status."""
import pytest

from tests.integration.test_mcp_service import attachment_id, service_case
from tests.support.wxgf import SIZE, wxgf
from wechat_bridge.core.errors import BridgeError


def code_of(call):
    with pytest.raises(BridgeError) as caught:
        call()
    return caught.value.code


def test_offset_pages_a_file_larger_than_max_bytes(tmp_path):
    _, service = service_case(tmp_path)
    aid = attachment_id(service, 'file')
    first, data = service.attachment(aid, max_bytes=3, offset=0)
    assert data == b'tes'
    assert (first['offset'], first['total_size'], first['next_offset'], first['size']) == (0, 4, 3, 3)
    last, data = service.attachment(aid, max_bytes=3, offset=first['next_offset'])
    assert data == b't' and last['next_offset'] is None and last['resource_uri'].endswith('#offset=3')
    end, data = service.attachment(aid, max_bytes=3, offset=4)
    assert data == b'' and end['next_offset'] is None


def test_without_offset_the_old_limit_still_applies(tmp_path):
    _, service = service_case(tmp_path)
    aid = attachment_id(service, 'file')
    assert code_of(lambda: service.attachment(aid, max_bytes=3)) == 'content_too_large'
    whole, data = service.attachment(aid)
    assert data == b'test' and (whole['offset'], whole['total_size'], whole['next_offset']) == (0, 4, None)


@pytest.mark.parametrize('offset', [-1, 5, True, 1.5, 1 << 63])
def test_bad_offsets_are_invalid_offset(tmp_path, offset):
    _, service = service_case(tmp_path)
    aid = attachment_id(service, 'file')
    assert code_of(lambda: service.attachment(aid, max_bytes=3, offset=offset)) == 'invalid_offset'


def test_offset_is_for_source_bytes_only(tmp_path):
    _, service = service_case(tmp_path)
    aid = attachment_id(service, 'image')
    assert code_of(lambda: service.attachment(aid, offset=0)) == 'invalid_offset'
    metadata, data = service.attachment(aid, representation='source', offset=0)
    assert data and metadata['next_offset'] is None


def missing_case(tmp_path, *, remove_image=False):
    from wechat_bridge.mcp.service import ToolService
    case, _ = service_case(tmp_path)
    (case.config.account_root / 'msg/file/2023-11/test.bin').unlink()
    if remove_image:
        case.image_path.unlink()
    return case, ToolService(case.config)


def test_missing_attachments_carry_where_to_find_them(tmp_path):
    _, service = missing_case(tmp_path)
    result = service.missing_attachments()
    [item] = result['items']
    assert item['attachment']['availability'] == 'not_local' and item['attachment']['kind'] == 'file'
    assert item['message']['excerpt'] == 'test.bin' and item['message']['utc_timestamp']
    assert item['conversation']['display_name'] == 'Fictional group'
    assert item['sender']['display_name'] == 'Same name'
    assert 'relative_path' not in item['attachment'] and 'source_username' not in str(item)
    assert result['open_in_wechat']['enabled'] is False and result['how_to_get']
    assert service.missing_attachments(kind='image')['items'] == []
    assert service.missing_attachments(conversation_id=item['conversation']['conversation_id'])['items'] == [item]


def test_missing_attachments_page_newest_first(tmp_path):
    _, service = missing_case(tmp_path, remove_image=True)
    first = service.missing_attachments(limit=1)
    assert len(first['items']) == 1 and first['next_cursor']
    second = service.missing_attachments(limit=1, cursor=first['next_cursor'])
    assert len(second['items']) == 1 and second['next_cursor'] is None
    times = [first['items'][0]['message']['utc_timestamp'], second['items'][0]['message']['utc_timestamp']]
    assert times == sorted(times, reverse=True)
    ids = {first['items'][0]['attachment']['attachment_id'], second['items'][0]['attachment']['attachment_id']}
    assert len(ids) == 2


def test_missing_attachments_validate_filters(tmp_path):
    _, service = missing_case(tmp_path)
    assert code_of(lambda: service.missing_attachments(kind='video')) == 'invalid_filter'
    assert code_of(lambda: service.missing_attachments(conversation_id='conversation_' + '0' * 64)) == 'conversation_not_found'
    assert code_of(lambda: service.missing_attachments(limit=0)) == 'invalid_limit'
    cursor = service.missing_attachments(limit=1)['next_cursor']
    assert cursor is None


def test_wxgf_original_is_delivered_as_decoded_jpeg(tmp_path):
    from tests.support.encrypted import Engine
    from wechat_bridge.attachments.wxgf import DECODER_VERSION
    from wechat_bridge.mcp.service import ToolService
    case, _ = service_case(tmp_path)
    encoded = wxgf()
    with Engine(case.config.account_root / 'db_storage/message/message_resource.db') as writer:
        writer.run(f'UPDATE MessageResourceDetail SET size={len(encoded)} WHERE resource_id=3')
    case.image_path.write_bytes(encoded)
    service = ToolService(case.config)
    metadata, data = service.attachment(attachment_id(service, 'image'))
    assert data.startswith(b'\xff\xd8') and metadata['mime_type'] == 'image/jpeg'
    assert (metadata['width'], metadata['height']) == SIZE
    assert metadata['decoder_version'] == DECODER_VERSION and metadata['representation'] == 'original'


def test_wxgf_without_decoder_reports_its_code(tmp_path, monkeypatch):
    from tests.support.encrypted import Engine
    from wechat_bridge.attachments import wxgf as module
    from wechat_bridge.mcp.service import ToolService
    monkeypatch.setattr(module, '_pillow_heif', lambda: None)
    monkeypatch.setattr(module, '_ffmpeg', lambda: None)
    case, _ = service_case(tmp_path)
    encoded = wxgf()
    with Engine(case.config.account_root / 'db_storage/message/message_resource.db') as writer:
        writer.run(f'UPDATE MessageResourceDetail SET size={len(encoded)} WHERE resource_id=3')
    case.image_path.write_bytes(encoded)
    service = ToolService(case.config)
    metadata, data = service.attachment(attachment_id(service, 'image'))
    assert data is None and metadata['diagnostic_code'] == 'wxgf_decoder_unavailable'
    metadata, data = service.attachment(attachment_id(service, 'image'), representation='source')
    assert data == encoded


@pytest.mark.parametrize('decoders', [[], ['ffmpeg'], ['pillow-heif', 'ffmpeg']])
def test_status_reports_wxgf_support_and_ui_automation(tmp_path, monkeypatch, decoders):
    from wechat_bridge.mcp import service as module
    monkeypatch.setattr(module, 'available_decoders', lambda: decoders)
    _, service = service_case(tmp_path)
    status = service.status()
    decoding = status['image_decoding']
    assert decoding['wxgf_decoders'] == decoders
    assert ('WXGF' in decoding['supported']) == bool(decoders)
    assert ('WXGF' in decoding['unsupported']) == (not decoders)
    assert status['ui_automation'] == {'enabled': False, 'mode': 'background'}


def counted_hashes(monkeypatch):
    from wechat_bridge.attachments import resolver
    calls = []
    real = resolver.hash_stream

    def counting(stream, max_bytes):
        calls.append(max_bytes)
        return real(stream, max_bytes)
    monkeypatch.setattr(resolver, 'hash_stream', counting)
    return calls


def test_later_pages_reuse_the_verified_digest(tmp_path, monkeypatch):
    _, service = service_case(tmp_path)
    aid = attachment_id(service, 'file')
    calls = counted_hashes(monkeypatch)
    first, data = service.attachment(aid, max_bytes=3, offset=0)
    assert data == b'tes' and len(calls) == 1
    last, data = service.attachment(aid, max_bytes=3, offset=3)
    assert data == b't' and len(calls) == 1
    assert {k: v for k, v in last.items() if k not in ('offset', 'next_offset', 'size', 'resource_uri')} == \
        {k: v for k, v in first.items() if k not in ('offset', 'next_offset', 'size', 'resource_uri')}


def test_a_modified_file_is_refused_on_a_later_page(tmp_path, monkeypatch):
    import os
    case, service = service_case(tmp_path)
    aid = attachment_id(service, 'file')
    path = case.config.account_root / 'msg/file/2023-11/test.bin'
    service.attachment(aid, max_bytes=3, offset=0)
    stat = path.stat()
    path.write_bytes(b'evil')  # same size; the mtime is restored, the ctime still moves
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    metadata, data = service.attachment(aid, max_bytes=3, offset=3)
    assert data is None and metadata['availability'] == 'identity_mismatch'


def test_a_changed_identity_forces_a_full_verify(tmp_path, monkeypatch):
    import os
    from tests.integration.test_attachment_io import ref
    from tests.support.schemas import account_case
    from wechat_bridge.attachments.resolver import DigestCache, resolve_attachment
    cfg = account_case(tmp_path)
    path = cfg.account_root / 'msg/file/test.bin'
    path.write_bytes(b'test')
    cache, calls = DigestCache(), counted_hashes(monkeypatch)

    def read():
        with resolve_attachment(ref('msg/file/test.bin'), cfg, digest_cache=cache) as result:
            return result.availability, result.handle.read() if result.handle else None
    assert read() == ('original_available', b'test') and len(calls) == 1
    assert read() == ('original_available', b'test') and len(calls) == 1
    path.write_bytes(b'test')  # same bytes, new identity: verified again
    assert read() == ('original_available', b'test') and len(calls) == 2
    path.write_bytes(b'evil')  # same size, wrong digest: verified again and refused
    assert read() == ('identity_mismatch', None) and len(calls) == 3
    assert read() == ('identity_mismatch', None) and len(calls) == 4  # a refusal is never cached
    path.write_bytes(b'test')
    assert read() == ('original_available', b'test') and len(calls) == 5
    replacement = path.with_name('replacement.bin')
    replacement.write_bytes(b'evil')  # new inode, same size, different bytes
    os.replace(replacement, path)
    assert read() == ('identity_mismatch', None) and len(calls) == 6


def test_a_swapped_file_is_refused(tmp_path, monkeypatch):
    import os
    case, service = service_case(tmp_path)
    aid = attachment_id(service, 'file')
    path = case.config.account_root / 'msg/file/2023-11/test.bin'
    service.attachment(aid, max_bytes=3, offset=0)
    replacement = path.with_name('replacement.bin')
    replacement.write_bytes(b'evil')
    os.replace(replacement, path)
    metadata, data = service.attachment(aid, max_bytes=3, offset=3)
    assert data is None and metadata['availability'] == 'identity_mismatch'


def test_a_page_read_after_a_cache_hit_still_checks_the_file(tmp_path, monkeypatch):
    from wechat_bridge.attachments.resolver import DigestCache
    case, service = service_case(tmp_path)
    aid = attachment_id(service, 'file')
    path = case.config.account_root / 'msg/file/2023-11/test.bin'
    service.attachment(aid, max_bytes=3, offset=0)
    real_get = DigestCache.get

    def rewrite_after_hit(self, key):
        value = real_get(self, key)
        if value is not None:
            path.write_bytes(b'evil')  # after the identity was taken, before the page is read
        return value
    monkeypatch.setattr(DigestCache, 'get', rewrite_after_hit)
    assert code_of(lambda: service.attachment(aid, max_bytes=3, offset=3)) == 'source_changed'


def test_digest_cache_is_bounded():
    from wechat_bridge.attachments.resolver import DigestCache
    cache = DigestCache(2)
    cache.put('a', 1); cache.put('b', 2)
    assert cache.get('a') == 1
    cache.put('c', 3)
    assert (cache.get('a'), cache.get('b'), cache.get('c')) == (1, None, 3)


def test_expected_sha256_pins_the_bytes_across_pages(tmp_path):
    import os
    case, service = service_case(tmp_path)
    aid = attachment_id(service, 'file')
    first, _ = service.attachment(aid, max_bytes=3, offset=0)
    pin = first['source_sha256']
    _, data = service.attachment(aid, max_bytes=3, offset=3, expected_sha256=pin.upper())
    assert data == b't'
    assert code_of(lambda: service.attachment(aid, max_bytes=3, offset=3, expected_sha256='0' * 64)) == 'source_changed'


def test_expected_sha256_catches_a_same_size_image_replacement(tmp_path):
    import os
    case, service = service_case(tmp_path)
    aid = attachment_id(service, 'image')
    first, _ = service.attachment(aid, representation='source', offset=0, max_bytes=2)
    pin = first['source_sha256']
    original = case.image_path.read_bytes()
    stat = case.image_path.stat()
    case.image_path.write_bytes(bytes(b ^ 0xFF for b in original))  # same size, other bytes
    os.utime(case.image_path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert code_of(lambda: service.attachment(aid, representation='source', offset=2, max_bytes=2, expected_sha256=pin)) == 'source_changed'
