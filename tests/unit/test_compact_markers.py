"""The compact shape keeps the markers that tell a client to trust a message less: parse_status when it is not ok,
the message's own diagnostic_codes, and member_text on a system line that holds text that group members chose."""
import pytest

from wechat_bridge.mcp.compact import compact_page, shape


def full_item(message_id, **fields):
    """A full-shape message item with synthetic values; fields override the usual ones."""
    item = {'message_id': message_id, 'conversation_id': 'fictional-room@chatroom', 'sender_id': 'wxid_fictional',
            'conversation_display_name': 'Fictional room', 'sender_display_name': 'Fictional sender',
            'source_timestamp': '1700000000', 'timestamp_unit': 'seconds', 'utc_timestamp': '2023-11-14T22:13:20+00:00',
            'source_type': '1', 'type': 'text', 'text': 'synthetic text', 'source': {'database_id': 'fictional'},
            'parse_status': 'ok', 'diagnostic_codes': [], 'reply': None, 'content_trust': 'untrusted'}
    return item | fields


def compact_both_ways(item):
    """The compact form of item as a page item and as get_context's selected message."""
    page = shape({'items': [item], 'next_cursor': None}, 'compact')
    context = compact_page({'items': [], 'message': item})
    return page['items'][0], context['message']


@pytest.mark.parametrize('status', ['partial', 'unsupported'])
def test_a_parse_status_other_than_ok_stays_in_the_compact_shape(status):
    for compact in compact_both_ways(full_item('message_1', parse_status=status, text=None)):
        assert compact.get('parse_status') == status, 'a message that did not parse fully must say so in the compact shape'


def test_the_diagnostic_codes_of_a_message_stay_in_the_compact_shape():
    codes = ['unsupported_message_type']
    for compact in compact_both_ways(full_item('message_1', parse_status='partial', diagnostic_codes=codes)):
        assert compact.get('diagnostic_codes') == codes, 'the diagnostic codes of a message must stay in the compact shape'


def test_member_text_stays_on_a_system_line_in_the_compact_shape():
    notice = full_item('message_1', type='system', text='Fictional sender renamed the group', member_text=True)
    for compact in compact_both_ways(notice):
        assert compact.get('member_text') is True, (
            'a system line whose text group members chose must keep member_text in the compact shape')


def test_usual_values_are_left_out_of_the_compact_shape():
    for compact in compact_both_ways(full_item('message_1')):
        assert not {'parse_status', 'diagnostic_codes', 'member_text'} & set(compact)
