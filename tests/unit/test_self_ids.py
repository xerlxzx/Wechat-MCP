"""Self-locating message and attachment IDs: round trip, tamper, wrong account or kind, and the ID shape."""
import random

import pytest

from wechat_bridge.adapters.identity import IdentityLookup, MAX_ID_BYTES, SelfIds, database_prefix
from wechat_bridge.adapters.models import SourceRef
from wechat_bridge.core.errors import BridgeError
from wechat_bridge.search.query import valid_id

KEY = bytes(range(32))
DB = "11111111-2222-4333-8444-555555555555"
TABLE = "Msg_" + "ab" * 16


def ids(account="acct"):
    return SelfIds(account, KEY)


def test_a_message_id_names_its_row_and_round_trips():
    made = ids().message(DB, TABLE, "42")
    assert made == ids().message(DB, TABLE, 42)  # deterministic, and an int or its text give one ID
    assert ids().locate("message", made) == (database_prefix(DB), TABLE, 42, None)
    assert 8 + 74 <= len(made) <= 8 + 160


@pytest.mark.parametrize("marker", ["missing", "conflict", "None", "7", "9223372036854775807", "007", "-3", "résumé"])
def test_an_attachment_id_round_trips_with_its_marker(marker):
    made = ids().attachment(DB, TABLE, 5, marker)
    assert ids().locate("attachment", made) == (database_prefix(DB), TABLE, 5, marker)


def test_ids_differ_by_row_marker_database_and_kind():
    one = ids()
    seen = {one.message(DB, TABLE, 1), one.message(DB, TABLE, 2), one.message(DB.replace("1", "2"), TABLE, 1),
            one.message(DB, "Msg_" + "cd" * 16, 1), one.attachment(DB, TABLE, 1, "missing"), one.attachment(DB, TABLE, 1, "conflict")}
    assert len(seen) == 6


def test_another_account_another_key_or_another_kind_locates_nothing():
    made = ids().message(DB, TABLE, 3)
    assert ids("other").locate("message", made) is None
    assert SelfIds("acct", bytes(32)).locate("message", made) is None
    assert ids().locate("attachment", "attachment_" + made[len("message_"):]) is None
    assert ids().locate("message", ids().attachment(DB, TABLE, 3, "missing").replace("attachment", "message")) is None


def test_every_changed_digit_truncation_or_extension_fails_the_tag():
    made = ids().attachment(DB, TABLE, 123456, "12345")
    body = made[len("attachment_"):]
    for at in range(len(body)):
        flipped = body[:at] + ("0" if body[at] != "0" else "1") + body[at + 1:]
        assert ids().locate("attachment", "attachment_" + flipped) is None
    assert ids().locate("attachment", "attachment_" + body[:-2]) is None
    assert ids().locate("attachment", "attachment_" + body + "00") is None
    assert ids().locate("attachment", "attachment_" + body.upper()) is None
    assert ids().locate("attachment", "attachment_") is None and ids().locate("attachment", "") is None
    assert ids().locate("attachment", "attachment_" + "zz" * 40) is None


def test_random_rows_round_trip():
    chooser = random.Random(5)
    for _ in range(300):
        db = f"{chooser.getrandbits(32):08x}-" + "x" * chooser.randrange(1, 30)
        table = "Msg_" + f"{chooser.getrandbits(128):032x}"
        local_id = chooser.choice([0, 1, -1, 63, -64, 64, 127, 128, chooser.getrandbits(40), -chooser.getrandbits(40),
                                   (1 << 63) - 1, -(1 << 63)])
        assert ids().locate("message", ids().message(db, table, local_id)) == (database_prefix(db), table, local_id, None)


@pytest.mark.parametrize("db, table, local_id", [("", TABLE, 1), (DB, "Msg_x", 1), (DB, TABLE, "-0"), (DB, TABLE, "01"), (DB, TABLE, "x"),
                                                 (DB, TABLE, 1 << 63), (DB, TABLE, -(1 << 63) - 1), (None, TABLE, 1),
                                                 (DB, None, 1)])
def test_a_bad_row_raises_invalid_identity_components(db, table, local_id):
    with pytest.raises(BridgeError) as error:
        ids().message(db, table, local_id)
    assert error.value.code == "invalid_identity_components"


def test_a_negative_local_id_names_its_own_row():
    # SQLite row IDs can be negative; such a row has an ID of its own and is never refused.
    made = {ids().message(DB, TABLE, n) for n in (-5, -1, 0, 1, 5)}
    assert len(made) == 5
    assert ids().locate("message", ids().message(DB, TABLE, "-5")) == (database_prefix(DB), TABLE, -5, None)
    assert ids().locate("attachment", ids().attachment(DB, TABLE, -2, "9")) == (database_prefix(DB), TABLE, -2, "9")


def test_a_long_text_marker_is_stored_as_a_digest_and_the_ID_stays_short():
    long_marker, other = "x" * 600, "x" * 599 + "y"
    made = ids().attachment(DB, TABLE, -(1 << 63), long_marker)
    assert len(made) <= len("attachment_") + 2 * MAX_ID_BYTES
    located = ids().locate("attachment", made)
    assert located[:3] == (database_prefix(DB), TABLE, -(1 << 63)) and located[3].startswith("#") and len(located[3]) == 33
    assert made == ids().attachment(DB, TABLE, -(1 << 63), long_marker) != ids().attachment(DB, TABLE, -(1 << 63), other)
    assert ids().locate("attachment", ids().attachment(DB, TABLE, 1, "x" * 16))[3] == "x" * 16


def test_construction_raises_for_a_bad_key_or_account():
    for account, key in (("a", b"short"), ("a", "text" * 8), (None, KEY)):
        with pytest.raises(BridgeError):
            SelfIds(account, key)


def test_identity_lookup_message_id_equals_the_self_id():
    lookup = IdentityLookup("acct", KEY)
    assert lookup.message_id(SourceRef("acct", DB, TABLE, "9")) == ids().message(DB, TABLE, 9)
    assert lookup.attachment_id(SourceRef("acct", DB, TABLE, "9"), 77) == ids().attachment(DB, TABLE, 9, "77")


def test_valid_id_accepts_the_new_shape_and_names_an_old_message_or_attachment_ID():
    assert valid_id(ids().message(DB, TABLE, 1), "message")
    assert valid_id(ids().attachment(DB, TABLE, 1, "missing"), "attachment")
    for kind in ("message", "attachment"):
        with pytest.raises(BridgeError) as error:
            valid_id(kind + "_" + "0" * 64, kind)
        assert (error.value.code, error.value.reason) == ("invalid_id", "id_from_older_version")
    for bad in ("message_" + "0" * 63, "message_" + "0" * 72, "message_" + "0" * 75, "message_" + "0" * 162, "message_" + "G" * 80,
                "attachment_" + "0" * 80, "", None, 5):
        with pytest.raises(BridgeError) as error:
            valid_id(bad, "message")
        assert (error.value.code, error.value.reason) == ("invalid_id", None)
    assert valid_id("conversation_" + "0" * 64, "conversation") and valid_id("contact_" + "a" * 64, "contact")
    with pytest.raises(BridgeError) as error:
        valid_id("conversation_" + "0" * 80, "conversation")
    assert error.value.reason is None
