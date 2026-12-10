"""Authenticated cursors reveal no query text and bind its complete contract.

Live cursors (v2) adapted from github.com/ethanyzhang/Wechat-MCP (MIT).
"""
import base64
import hashlib
import hmac
import json

from ..core.errors import BridgeError


def binding(method, filters, limit):
    """Digest of the query contract; a cursor only works with the exact method, filters and limit that issued it."""
    raw = json.dumps([method, filters, limit], ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    return hashlib.sha256(raw).hexdigest()


def encode_cursor(key, generation, bound, last):
    """Return a URL-safe token: JSON payload plus HMAC-SHA256, pinned to a generation."""
    raw = json.dumps({'v': 1, 'g': generation, 'b': bound, 'last': last}, separators=(',', ':'), allow_nan=False).encode()
    signature = hmac.digest(key, b'wechat-cursor-v1\0' + raw, 'sha256')
    return base64.urlsafe_b64encode(raw + signature).decode().rstrip('=')


def decode_cursor(token, key, bound):
    """Verify the signature before parsing; return (generation, last).

    Token length is at most 4096 and last holds 1 to 4 items. Every failure raises invalid_cursor.
    """
    try:
        if not isinstance(token, str) or not 1 <= len(token) <= 4096:
            raise ValueError
        data = base64.b64decode(token.encode('ascii') + b'=' * (-len(token) % 4), altchars=b'-_', validate=True)
        raw, signature = data[:-32], data[-32:]
        if not hmac.compare_digest(signature, hmac.digest(key, b'wechat-cursor-v1\0' + raw, 'sha256')):
            raise ValueError
        payload = json.loads(raw)
        if (payload['v'] != 1 or type(payload['g']) is not int or payload['g'] < 1
                or payload['b'] != bound or not isinstance(payload['last'], list) or not 1 <= len(payload['last']) <= 4):
            raise ValueError
        return payload['g'], payload['last']
    except (ValueError, KeyError, TypeError, UnicodeError):
        raise BridgeError('invalid_cursor') from None


# Live cursors (v2) carry no generation: a page is current at call time. The archive keeps minting v1.
def encode_live_cursor(key, bound, last):
    """Return a URL-safe token over the query contract and the last keyset position, signed for live reads."""
    raw = json.dumps({'v': 2, 'b': bound, 'last': last}, separators=(',', ':'), allow_nan=False).encode()
    signature = hmac.digest(key, b'wechat-cursor-v2\0' + raw, 'sha256')
    return base64.urlsafe_b64encode(raw + signature).decode().rstrip('=')


def decode_live_cursor(token, key, bound):
    """Verify a live cursor and return last, its keyset position.

    A token signed as a v0.2.0 archive cursor raises cursor_expired, so an old client restarts paging.
    Every other failure raises invalid_cursor. Token length is at most 4096; last holds 1 to 4 items.
    """
    try:
        if not isinstance(token, str) or not 1 <= len(token) <= 4096:
            raise ValueError
        data = base64.b64decode(token.encode('ascii') + b'=' * (-len(token) % 4), altchars=b'-_', validate=True)
        raw, signature = data[:-32], data[-32:]
        if not hmac.compare_digest(signature, hmac.digest(key, b'wechat-cursor-v2\0' + raw, 'sha256')):
            if len(data) > 32 and hmac.compare_digest(signature, hmac.digest(key, b'wechat-cursor-v1\0' + raw, 'sha256')):
                raise BridgeError('cursor_expired')
            raise ValueError
        payload = json.loads(raw)
        if payload['v'] != 2 or payload['b'] != bound or not isinstance(payload['last'], list) or not 1 <= len(payload['last']) <= 4:
            raise ValueError
        return payload['last']
    except (ValueError, KeyError, TypeError, UnicodeError):
        raise BridgeError('invalid_cursor') from None
