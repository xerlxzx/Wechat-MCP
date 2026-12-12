"""plain() and plain_record() give exactly what the JSON round trip gives, value and container type."""
from dataclasses import asdict, dataclass, field
import enum
import json
import math

import pytest

from wechat_bridge.search.live import plain, plain_record


def round_trip(value):
    return json.loads(json.dumps(value, ensure_ascii=False))


def same(a, b):
    """Equal values with equal types at every level (1 == True == 1.0 and [1] != (1,) are told apart)."""
    if type(a) is not type(b):
        return False
    if isinstance(a, float) and math.isnan(a):
        return math.isnan(b)
    if isinstance(a, dict):
        return list(a) == list(b) and all(same(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    return a == b


class Level(enum.IntEnum):
    ONE = 1


class Name(str):
    pass


@dataclass
class Inner:
    code: str
    parts: tuple = (1, 2)


@dataclass
class Outer:
    record_id: str
    count: int
    ratio: float
    flag: bool
    missing: None
    inner: Inner
    items: tuple
    table: dict = field(default_factory=dict)


VALUES = [
    None, True, False, 0, -1, 2**63, -(2**63), 2**64 - 1, 2**64, 2**70, 1.5, -0.0, float("nan"), float("inf"), "", "text", "你好", "\ud800",
    [], (), [1, (2, 3)], {"a": (1, [2, {"b": ()}])}, {1: "int key"}, {True: "bool key"}, {None: "x"}, {"a": 1, 1: "a"},
    {"k": Level.ONE}, Level.ONE, Name("sub"), {"k": Name("sub")}, {"k": float("-inf")}, [[[[]]]],
]


@pytest.mark.parametrize("value", VALUES, ids=repr)
def test_plain_equals_the_json_round_trip(value):
    assert same(plain(value), round_trip(value))


def test_plain_raises_what_the_json_round_trip_raises():
    for value in ({"k": object()}, [Inner("x")], {(1, 2): "tuple key"}, b"bytes"):
        with pytest.raises(TypeError):
            round_trip(value)
        with pytest.raises(TypeError):
            plain(value)
    for value in (10 ** 5000, {"k": [-(10 ** 5000)]}):  # past Python's int-to-text digit limit
        with pytest.raises(ValueError):
            round_trip(value)
        with pytest.raises(ValueError):
            plain(value)


RECORDS = [
    Inner("x"), Inner("y", ()), Inner("z", ((1, 2), [3])),
    Outer("id", 3, 0.25, True, None, Inner("i"), ("a", ("b",)), {"t": (1,), "u": {"v": Inner("w")}}),
    Outer("id", 3, float("nan"), False, None, Inner("i"), (), {}),
    Outer("id", 3, 1.0, False, None, Inner("i"), (), {1: "non-text key"}),
    Outer("id", Level.ONE, 1.0, False, None, Inner(Name("n")), (), {}),
]


def test_plain_handles_nesting_like_the_json_round_trip():
    deep = []
    for _ in range(5000):
        deep = [deep]
    try:
        expected = round_trip(deep)
    except RecursionError:
        expected = RecursionError
    if expected is RecursionError:
        with pytest.raises(RecursionError):
            plain(deep)
    else:
        assert plain(deep) == expected
    looped = []
    looped.append(looped)
    with pytest.raises(ValueError):
        round_trip(looped)
    with pytest.raises(ValueError):
        plain(looped)


@pytest.mark.parametrize("record", RECORDS, ids=repr)
def test_plain_record_equals_plain_of_asdict(record):
    assert same(plain_record(record), round_trip(asdict(record)))


def test_plain_record_raises_what_asdict_and_json_raise():
    record = Outer("id", 3, 1.0, False, None, Inner("i"), (object(),), {})
    with pytest.raises(TypeError):
        round_trip(asdict(record))
    with pytest.raises(TypeError):
        plain_record(record)


def test_live_records_equal_the_json_round_trip(tmp_path, monkeypatch):
    from tests.integration.test_live_repository import live_case
    from wechat_bridge.adapters import wechat_4_1
    cfg, _ = live_case(tmp_path, monkeypatch)
    adapter = wechat_4_1.open_adapter(cfg, build="270102")
    try:
        records = list(adapter.contacts()) + list(adapter.conversations())
        rooms = [c for c in records if getattr(c, "kind", None) == "group"]
        for room in rooms:
            records += list(adapter.memberships(room.conversation_id))
        assert len(records) > 5 and rooms
        for record in records:
            assert same(plain_record(record), round_trip(asdict(record)))
    finally:
        adapter.close()
