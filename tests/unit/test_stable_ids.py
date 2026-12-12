"""StableIds gives exactly the IDs and errors of stable_id: it only hashes the shared leading part once."""
import random

import pytest

from wechat_bridge.adapters.identity import IdentityLookup, StableIds, stable_id
from wechat_bridge.adapters.models import SourceRef
from wechat_bridge.core.errors import BridgeError

KEY = bytes(range(32))
TEXTS = ["", "a", "0", "-5", "12345678901234567890", "Msg_" + "0" * 32, "你好", "x" * 300, "\x00", "퟿"]


@pytest.mark.parametrize("kind, leading, rest", [
    ("attachment", ("acct", "db", "Msg_t"), ("7", "missing")), ("attachment", ("acct", "db", "Msg_t"), ("7", "conflict")),
    ("message", ("acct", "db", "Msg_t"), ("-3",)), ("contact", (), ("acct", "user")), ("a", ("",), ("",)),
    ("message", ("你", "", "t"), ("0",))])
def test_ids_equal_stable_id(kind, leading, rest):
    ids = StableIds(kind, leading, len(rest), KEY)
    assert ids(*rest) == stable_id(kind, (*leading, *rest), KEY)
    assert ids(*rest) == ids(*rest)  # the shared state is copied, never consumed


def test_ids_equal_stable_id_for_many_components():
    chooser = random.Random(7)
    for _ in range(500):
        leading = tuple(chooser.choice(TEXTS) for _ in range(chooser.randrange(0, 4)))
        rest = tuple(chooser.choice(TEXTS) for _ in range(chooser.randrange(0, 3)))
        assert StableIds("attachment", leading, len(rest), KEY)(*rest) == stable_id("attachment", (*leading, *rest), KEY)


@pytest.mark.parametrize("kind, leading, key, code", [
    ("message", ("a",), b"short", "invalid_identity_key"), ("message", ("a",), "text" * 8, "invalid_identity_key"),
    ("Message", ("a",), KEY, "invalid_identity_kind"), ("", ("a",), KEY, "invalid_identity_kind"),
    ("message", ("a", 1), KEY, "invalid_identity_components"), ("message", ["a"], KEY, "invalid_identity_components")])
def test_construction_raises_what_stable_id_raises(kind, leading, key, code):
    with pytest.raises(BridgeError) as error:
        stable_id(kind, tuple(leading) + ("x",) if isinstance(leading, tuple) else leading, key)
    assert error.value.code == code
    with pytest.raises(BridgeError) as error:
        StableIds(kind, leading, 1, key)
    assert error.value.code == code


@pytest.mark.parametrize("rest", [(1,), (None,), ("a", "b"), ()])
def test_a_bad_row_component_raises_invalid_identity_components(rest):
    with pytest.raises(BridgeError) as error:
        StableIds("message", ("a",), 1, KEY)(*rest)
    assert error.value.code == "invalid_identity_components"


def test_message_ids_equal_message_id():
    lookup = IdentityLookup("acct", KEY)
    ids = lookup.message_ids("db", "Msg_t")
    for local_id in ("1", "-1", "0", "99999999999"):
        assert ids(local_id) == lookup.message_id(SourceRef("acct", "db", "Msg_t", local_id))
