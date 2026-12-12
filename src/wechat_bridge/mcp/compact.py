"""The compact shape of message results: the default `detail` of the message tools.

A compact page keeps every message and its text, and drops what repeats or what only the full shape needs:

* Each conversation ID and sender ID is written once, in the page's `ids` table, under a short alias made
  from the ID itself (`c` or `u` and the first 8 hex characters of the ID). Items carry the alias. An ID has the
  same alias on every page except one where it shares those characters with another ID; tools take the full ID
  from `ids`, never the alias.
* Message IDs stay whole in every item, because each one is unique and is the argument of get_context and
  list_attachments.
* The per-item `source` block, `source_timestamp`, `timestamp_unit`, `source_type` and the reply's own
  bookkeeping fields are left out. `detail: "full"` returns them.
* Every item keeps its `content_trust` marker, as in the full shape. The page itself carries one too, because
  its `conversation_names` map holds display names, which are untrusted external text.
* `parse_status`, `diagnostic_codes` and `member_text` appear only when they differ from their usual values.

An ID that is not a bridge ID gets an alias from its SHA-256 digest, so any ID format works.

Attachment lists (list_attachments, list_missing_attachments) use the same `detail` argument and rules:

* attachment_id and message_id stay whole in every item: they are the arguments of get_attachment,
  get_context and list_attachments.
* An attachment item keeps kind, representation, availability and content_trust, and original_filename,
  expected_size and diagnostic_code when they are not null. It leaves out mapping_provenance and
  declared_local, the inputs that availability summarizes, and verification_status, which is always
  "not_checked" in a list. Only `detail: "full"` returns these three.
* A missing-attachment item holds its conversation and sender as page aliases, with the conversation's name in
  `conversation_names` and the sender's name in `sender_display_name`, as message items do. Its attachment
  leaves out the message_id and content_trust that the item already holds; excerpt_is_partial appears only when
  true. The conversation kind is left out; `detail: "full"` and list_conversations give it.
"""

import hashlib

from ..search.query import CONTENT_TRUST

DETAILS = ('compact', 'full')

_DROPPED = frozenset({'source', 'source_timestamp', 'timestamp_unit', 'source_type',
                      'conversation_id', 'sender_id', 'conversation_display_name', 'reply',
                      'parse_status', 'diagnostic_codes', 'member_text'})
_REPLY_KEPT = ('target_message_id', 'quoted_text', 'quoted_sender', 'resolution_status')


ALIAS_DIGITS = 8
_HEX = frozenset('0123456789abcdef')


def _alias_key(value):
    """The characters an alias is cut from: the hex part of a bridge ID, then a digest that makes any ID unique."""
    head, _, tail = value.rpartition('_')
    digest = hashlib.sha256(value.encode()).hexdigest()
    return (tail + digest) if head and tail and set(tail) <= _HEX else digest


class _Aliases:
    """Short names for long IDs, derived from the ID itself.

    An alias is the prefix letter plus the first ALIAS_DIGITS characters of the ID's hex part, so an ID has the same
    alias on every page, except a page where two IDs share those characters: there both get 2 more characters until
    they differ, and the longer alias starts with the usual one. One page never gives one alias to two IDs. No state
    is kept between pages.
    """
    def __init__(self, values):
        self.ids, self.conversation_names = {}, {}
        self._names = {}
        for prefix, found in values.items():
            keys = {v: _alias_key(v) for v in dict.fromkeys(found) if v is not None}
            length = dict.fromkeys(keys, ALIAS_DIGITS)
            while True:
                groups = {}
                for value, key in keys.items():
                    groups.setdefault(key[:length[value]], []).append(value)
                clashes = [group for group in groups.values() if len(group) > 1]
                if not clashes:
                    break
                for group in clashes:
                    for value in group:
                        length[value] += 2
            self._names |= {(prefix, v): prefix + keys[v][:length[v]] for v in keys}

    def alias(self, prefix, value):
        if value is None:
            return None
        name = self._names[(prefix, value)]
        self.ids.setdefault(name, value)
        return name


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
    every = page['items'] + ([page['message']] if isinstance(page.get('message'), dict) else [])
    aliases = _Aliases({'c': [i.get('conversation_id') for i in every], 'u': [i.get('sender_id') for i in every]})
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


_ATTACHMENT_FULL_ONLY = frozenset({'mapping_provenance', 'declared_local', 'verification_status'})
_ATTACHMENT_IF_SET = frozenset({'original_filename', 'expected_size', 'diagnostic_code'})


def compact_attachment(item, nested=False):
    """One attachment item in the compact shape; nested drops what the enclosing missing-attachment item holds."""
    dropped = _ATTACHMENT_FULL_ONLY | ({'message_id', 'content_trust'} if nested else frozenset())
    return {k: v for k, v in item.items() if k not in dropped and not (k in _ATTACHMENT_IF_SET and v is None)}


def _missing_item(item, aliases):
    conversation = item.get('conversation') or {}
    sender = item.get('sender')
    alias = aliases.alias('c', conversation.get('conversation_id'))
    if alias is not None and conversation.get('display_name') is not None:
        aliases.conversation_names.setdefault(alias, conversation['display_name'])
    message = dict(item.get('message') or {})
    if message.get('excerpt_is_partial') is False:
        del message['excerpt_is_partial']
    result = {'content_trust': item.get('content_trust'), 'attachment': compact_attachment(item.get('attachment') or {}, nested=True),
              'message': message, 'conversation': alias,
              'sender': aliases.alias('u', sender.get('contact_id')) if sender else None}
    if sender and sender.get('display_name') is not None:
        result['sender_display_name'] = sender['display_name']
    return result


def compact_attachment_page(page, missing=False):
    """A list_attachments or list_missing_attachments page in the compact shape; other keys stay as they are."""
    if not isinstance(page, dict) or not isinstance(page.get('items'), list):
        return page
    every = page['items'] if missing else []
    aliases = _Aliases({'c': [(i.get('conversation') or {}).get('conversation_id') for i in every],
                        'u': [(i.get('sender') or {}).get('contact_id') for i in every]})
    items = [_missing_item(item, aliases) if missing else compact_attachment(item) for item in page['items']]
    result = {k: items if k == 'items' else v for k, v in page.items()}
    result['detail'] = 'compact'
    if missing:
        result['ids'] = aliases.ids
        result['conversation_names'] = aliases.conversation_names
    result['content_trust'] = CONTENT_TRUST
    return result


def shape_attachments(page, detail, missing=False):
    """The attachment page for the requested detail; full is the page exactly as the repository returned it."""
    if detail not in DETAILS:
        from ..core.errors import BridgeError
        raise BridgeError('invalid_parameters')
    return page if detail == 'full' else compact_attachment_page(page, missing)
