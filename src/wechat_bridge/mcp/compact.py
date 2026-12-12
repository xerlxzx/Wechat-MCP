"""The compact shape of message results: the default `detail` of the message tools.

A compact page keeps every message and its text, and drops what repeats or what only the full shape needs:

* Each conversation ID and sender ID is written once, in the page's `ids` table, under a short alias
  (`c1`, `c2`, ... for conversations, `u1`, `u2`, ... for senders). Items carry the alias. An alias is
  valid only inside the page that defines it: tools take the full ID from `ids`, never the alias.
* Message IDs stay whole in every item, because each one is unique and is the argument of get_context and
  list_attachments.
* The per-item `source` block, `source_timestamp`, `timestamp_unit`, `source_type` and the reply's own
  bookkeeping fields are left out. `detail: "full"` returns them.
* Every item keeps its `content_trust` marker, as in the full shape. The page itself carries one too, because
  its `conversation_names` map holds display names, which are untrusted external text.
* `parse_status`, `diagnostic_codes` and `member_text` appear only when they differ from their usual values.

The aliases treat an ID as an opaque string, so any ID format works.
"""

from ..search.query import CONTENT_TRUST

DETAILS = ('compact', 'full')

_DROPPED = frozenset({'source', 'source_timestamp', 'timestamp_unit', 'source_type',
                      'conversation_id', 'sender_id', 'conversation_display_name', 'reply',
                      'parse_status', 'diagnostic_codes', 'member_text'})
_REPLY_KEPT = ('target_message_id', 'quoted_text', 'quoted_sender', 'resolution_status')


class _Aliases:
    """Short per-page names for long IDs; the same ID always gets the same alias inside one page."""
    def __init__(self):
        self.ids, self.conversation_names = {}, {}
        self._by_id, self._counts = {}, {'c': 0, 'u': 0}

    def alias(self, prefix, value):
        if value is None:
            return None
        key = (prefix, value)
        if key not in self._by_id:
            self._counts[prefix] += 1
            name = f'{prefix}{self._counts[prefix]}'
            self._by_id[key] = name
            self.ids[name] = value
        return self._by_id[key]


def _reply(reply):
    if reply is None:
        return None
    result = {k: reply.get(k) for k in _REPLY_KEPT}
    if reply.get('diagnostic_codes'):
        result['diagnostic_codes'] = reply['diagnostic_codes']
    return result


def compact_message(item, aliases):
    """One full message item in the compact shape; its IDs go into aliases."""
    conversation = aliases.alias('c', item.get('conversation_id'))
    if conversation is not None and item.get('conversation_display_name') is not None:
        aliases.conversation_names.setdefault(conversation, item['conversation_display_name'])
    result = {'message_id': item.get('message_id'), 'conversation': conversation,
              'sender': aliases.alias('u', item.get('sender_id'))}
    result |= {k: v for k, v in item.items() if k not in _DROPPED and k != 'message_id'}
    if item.get('reply') is not None:
        result['reply'] = _reply(item['reply'])
    if item.get('parse_status', 'ok') != 'ok':
        result['parse_status'] = item['parse_status']
    if item.get('diagnostic_codes'):
        result['diagnostic_codes'] = item['diagnostic_codes']
    if item.get('member_text'):
        result['member_text'] = True
    return result


def compact_page(page):
    """A message page (items, and get_context's `message`) in the compact shape; other keys stay as they are."""
    if not isinstance(page, dict) or not isinstance(page.get('items'), list):
        return page
    aliases = _Aliases()
    result = {k: v for k, v in page.items() if k not in ('items', 'message')}
    result['items'] = [compact_message(item, aliases) for item in page['items']]
    if isinstance(page.get('message'), dict):
        result['message'] = compact_message(page['message'], aliases)
    result['detail'] = 'compact'
    result['ids'] = aliases.ids
    result['conversation_names'] = aliases.conversation_names
    result['content_trust'] = CONTENT_TRUST
    return result


def shape(page, detail):
    """The page for the requested detail; full is the page exactly as the repository returned it."""
    if detail not in DETAILS:
        from ..core.errors import BridgeError
        raise BridgeError('invalid_parameters')
    return page if detail == 'full' else compact_page(page)
