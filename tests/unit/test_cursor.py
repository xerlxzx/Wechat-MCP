import base64
import hmac
import json

import pytest

KEY = b"k" * 32


def test_binding_changes_with_method_filters_and_limit():
    from wechat_bridge.search.cursor import binding
    base = binding("m", {"a": 1}, 5)
    assert len({base, binding("n", {"a": 1}, 5), binding("m", {"a": 2}, 5), binding("m", {"a": 1}, 6)}) == 4
    assert binding("m", {"a": 1, "b": 2}, 5) == binding("m", {"b": 2, "a": 1}, 5)


def forge(payload, key=KEY):
    """A live (v2) token over any payload, validly signed."""
    raw = json.dumps(payload, separators=(",", ":")).encode()
    sig = hmac.digest(key, b"wechat-cursor-v2\0" + raw, "sha256")
    return base64.urlsafe_b64encode(raw + sig).decode().rstrip("=")


def test_live_cursor_hides_the_query_text():
    from wechat_bridge.search.cursor import binding, decode_live_cursor, encode_live_cursor
    bound = binding("search", {"q": "发票"}, 10)
    token = encode_live_cursor(KEY, bound, [1.5, "id"])
    assert decode_live_cursor(token, KEY, bound) == [1.5, "id"]
    assert "发票" not in base64.urlsafe_b64decode(token + "==").decode("latin-1")


@pytest.mark.parametrize("mutate", [
    lambda t: t[:-2] + ("AA" if t[-2:] != "AA" else "BB"),   # signature bit-flip
    lambda t: t[: len(t) // 2],                              # truncated
    lambda t: "",
    lambda t: "!!!not-base64!!!",
    lambda t: "A" * 5000,                                    # over the 4096 bound
    lambda t: None,
    lambda t: 12,
    lambda t: "发" + t,                                      # non-ascii
])
def test_tampered_or_malformed_tokens_are_invalid_cursor(mutate):
    from wechat_bridge.core.errors import BridgeError
    from wechat_bridge.search.cursor import decode_live_cursor, encode_live_cursor
    token = encode_live_cursor(KEY, "bound", [1])
    with pytest.raises(BridgeError) as info:
        decode_live_cursor(mutate(token), KEY, "bound")
    assert info.value.code == "invalid_cursor" and info.value.__cause__ is None


@pytest.mark.parametrize("payload", [
    {"v": 1, "b": "bound", "last": [1]},
    {"v": 2, "b": "bound", "last": []},
    {"v": 2, "b": "bound", "last": [1, 2, 3, 4, 5]},
    {"v": 2, "b": "bound", "last": "x"},
    {"v": 2, "b": "bound"},
    {"v": 2, "last": [1]},
])
def test_validly_signed_but_ill_shaped_payloads_are_rejected(payload):
    from wechat_bridge.core.errors import BridgeError
    from wechat_bridge.search.cursor import decode_live_cursor
    with pytest.raises(BridgeError, match="invalid_cursor"):
        decode_live_cursor(forge(payload), KEY, "bound")


def test_forge_helper_accepts_a_valid_payload():
    from wechat_bridge.search.cursor import decode_live_cursor
    assert decode_live_cursor(forge({"v": 2, "b": "bound", "last": [1, 2, 3, 4]}), KEY, "bound") == [1, 2, 3, 4]


def test_live_cursor_round_trips_and_refuses_another_contract():
    from wechat_bridge.core.errors import BridgeError
    from wechat_bridge.search.cursor import binding, decode_live_cursor, encode_live_cursor
    key = b'k' * 32
    bound = binding('timeline', {'conversation_id': None}, 50)
    token = encode_live_cursor(key, bound, [1700000000, 'message_' + 'a' * 64])
    assert decode_live_cursor(token, key, bound) == [1700000000, 'message_' + 'a' * 64]
    for other in (binding('timeline', {'conversation_id': None}, 51), 'x'):
        with pytest.raises(BridgeError, match='invalid_cursor'):
            decode_live_cursor(token, key, other)
    with pytest.raises(BridgeError, match='invalid_cursor'):
        decode_live_cursor(token, b'j' * 32, bound)
    with pytest.raises(BridgeError, match='invalid_cursor'):
        decode_live_cursor(token[:-2], key, bound)


def test_a_v0_2_0_archive_cursor_is_expired_not_invalid():
    from tests.support.cursors import v1_cursor
    from wechat_bridge.core.errors import BridgeError
    from wechat_bridge.search.cursor import binding, decode_live_cursor
    key = b'k' * 32
    bound = binding('contacts', {'query': ''}, 50)
    with pytest.raises(BridgeError, match='cursor_expired'):
        decode_live_cursor(v1_cursor(key, 3, bound, ['contact_' + 'a' * 64]), key, bound)
    with pytest.raises(BridgeError, match='invalid_cursor'):
        decode_live_cursor(v1_cursor(b'j' * 32, 3, bound, ['contact_' + 'a' * 64]), key, bound)
