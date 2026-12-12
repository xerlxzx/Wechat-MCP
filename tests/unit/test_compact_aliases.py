"""Aliases of compact pages come from the ID itself: stable across pages, unique on one page."""
import hashlib

from wechat_bridge.mcp.compact import compact_attachment_page, compact_page


def conversation(hex_part):
    return 'conversation_' + hex_part.ljust(64, '0')


def contact(hex_part):
    return 'contact_' + hex_part.ljust(64, '0')


def message_page(*pairs):
    return {'items': [{'message_id': f'message_{n:096x}', 'conversation_id': c, 'sender_id': u, 'conversation_display_name': 'Room',
                       'text': 't'} for n, (c, u) in enumerate(pairs)], 'next_cursor': None}


def test_the_same_id_has_the_same_alias_on_every_page_and_every_tool():
    group, other, alice, bob = conversation('3e26f7a1'), conversation('9b01'), contact('8f263f'), contact('11aa')
    first = compact_page(message_page((group, alice), (other, bob)))
    second = compact_page(message_page((other, alice), (group, bob)))
    missing = compact_attachment_page({'items': [{
        'content_trust': 'untrusted_external', 'attachment': {'attachment_id': 'attachment_1', 'message_id': 'message_1', 'kind': 'file'},
        'message': {'message_id': 'message_1'}, 'conversation': {'conversation_id': group, 'display_name': 'Room'},
        'sender': {'contact_id': alice, 'display_name': 'A'}}]}, missing=True)
    assert first['items'][0]['conversation'] == second['items'][1]['conversation'] == missing['items'][0]['conversation'] == 'c3e26f7a1'
    assert first['items'][0]['sender'] == second['items'][0]['sender'] == missing['items'][0]['sender'] == 'u8f263f00'
    for page in (first, second, missing):
        assert page['ids']['c3e26f7a1'] == group and page['ids']['u8f263f00'] == alice


def test_two_ids_of_one_page_never_share_an_alias_and_both_grow_by_two_characters():
    a, b, c = conversation('abcdef0101'), conversation('abcdef0102'), conversation('abcdef010103')
    page = compact_page(message_page((a, None), (b, None)))
    assert page['ids'] == {'cabcdef0101': a, 'cabcdef0102': b}
    # a and c share 10 characters, so both grow again; b differs at 10 and stays at 10.
    page = compact_page(message_page((a, None), (b, None), (c, None)))
    assert page['ids'] == {'cabcdef010100': a, 'cabcdef0102': b, 'cabcdef010103': c}
    # Each longer alias starts with the usual one, and alone on a page, a has its usual alias again.
    assert all(alias.startswith('cabcdef01') for alias in page['ids'])
    assert compact_page(message_page((a, None)))['ids'] == {'cabcdef01': a}


def test_conversations_and_contacts_have_separate_aliases():
    page = compact_page(message_page((conversation('123456'), contact('123456'))))
    assert page['ids'] == {'c12345600': conversation('123456'), 'u12345600': contact('123456')}


def test_every_alias_resolves_to_its_own_id_on_a_large_page():
    ids = [hashlib.sha256(str(n).encode()).hexdigest() for n in range(400)]
    pairs = [(conversation(ids[n % 300][:2] + ids[n]), contact(ids[(n * 7) % 400][:3] + ids[n])) for n in range(400)]
    page = compact_page(message_page(*pairs))
    assert len(set(page['ids'])) == len(page['ids']) == len(set(page['ids'].values()))
    for item, (c, u) in zip(page['items'], pairs):
        assert page['ids'][item['conversation']] == c and page['ids'][item['sender']] == u
        assert c.removeprefix('conversation_').startswith(item['conversation'][1:])


def test_an_id_that_is_not_a_bridge_id_gets_an_alias_from_its_digest():
    page = compact_page(message_page(('room@chatroom', 'conversation_xyz')))
    assert page['ids'] == {'c' + hashlib.sha256(b'room@chatroom').hexdigest()[:8]: 'room@chatroom',
                           'u' + hashlib.sha256(b'conversation_xyz').hexdigest()[:8]: 'conversation_xyz'}
