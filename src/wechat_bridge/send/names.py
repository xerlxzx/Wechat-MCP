"""Name rules for the send path: a skeleton for counting look-alike names, and a check for unsafe names.

look_alike(one, other) is True when a person could not tell the two names apart on screen. It compares three
keys of each name, and one equal key is enough:

- name_key(value), the case-blind key: NFKC, case folding, NFKC again (so full-width letters, ligatures, NFD and
  NFC forms meet), every look-alike character of the folded text mapped to its prototype, and every whitespace,
  separator, control, format, private-use, unassigned and default-ignorable code point removed. "Mom", "mom",
  "MOM", "Mom " (trailing space), "M om", "Mom" + U+200B, the full-width form and the Cyrillic look-alike all
  give one key. In this key the digit 0 is the letter o. Small i and small l stay two letters: "Mei" and "Mel"
  are two names.
- cased_key(value), the key of the name as written: the same steps without case folding. Here capital I, small l,
  the digit 1 and the bar are one letter, the digit 0 is capital O, and "rn" is m, as in UTS #39. "Iris" and
  "lris" share this key, and so do "Tom" and "Torn".
- first_key(value), the key of versions 0.3: the small table alone, with capital I, the digit 1 and the bar
  written as l before case folding. It is kept unchanged so that every pair which 0.3 counted still counts, for
  example "IAN" and "LAN", or "Ia" and "lA", which the two keys above do not join.

The keys only widen the holder count: a second holder with a look-alike name makes the send ambiguous, and it is
refused. They never make two names equal for the recipient or title checks, which stay exact code point
comparisons.

The look-alike map has two parts. The first is the Unicode confusables data of UTS #39 (confusables.txt in this
folder, built by scripts/build_confusables.py), for every source character outside ASCII: Cyrillic, Greek,
Armenian, Cherokee, Lisu and the other scripts the standard lists. The second is a small table of lower case
Cyrillic and Greek letters and their Latin targets. Where the standard gives one of these letters a prototype
outside ASCII (often a small capital), that prototype and every character with it go to the Latin letter too.
No ASCII character is a source in the map. A mark
over or under a letter stays a difference: "Jose" and its accented form are two names. The keys are not a proof:
a pair that the data does not list is not caught. The data file is checked against its SHA-256 when it is read: a
changed or shortened file stops the import, and with it every send.

unsafe_name(value) is True for a name that holds a code point which can hide or reorder text: a control (Cc), a
format character (Cf, which includes the bidi controls U+200E, U+200F, U+061C, U+202A..U+202E and U+2066..U+2069,
the zero-width space and the tag characters), a surrogate (Cs), a private-use (Co) or unassigned (Cn) code point, a
line or paragraph separator, a Hangul filler, or a blank-looking character (the Braille blank U+2800).
One exception: U+200D (zero-width joiner) between two emoji, as in family, profession or flag emoji, where the
character before it is a symbol (So), a skin tone modifier or U+FE0F and the character after it is a symbol (So).
Combining marks that are default-ignorable (variation selectors, Mongolian free variation selectors) are allowed:
they are part of real names, and name_key drops them, so a look-alike that differs only by one still counts.
"""
import hashlib
import unicodedata
from functools import lru_cache
from pathlib import Path

# Unicode Default_Ignorable_Code_Point (DerivedCoreProperties.txt).
_DEFAULT_IGNORABLE = ((0x00AD, 0x00AD), (0x034F, 0x034F), (0x061C, 0x061C), (0x115F, 0x1160), (0x17B4, 0x17B5),
                      (0x180B, 0x180F), (0x200B, 0x200F), (0x202A, 0x202E), (0x2060, 0x206F), (0x3164, 0x3164),
                      (0xFE00, 0xFE0F), (0xFEFF, 0xFEFF), (0xFFA0, 0xFFA0), (0xFFF0, 0xFFF8), (0x1BCA0, 0x1BCA3),
                      (0x1D173, 0x1D17A), (0xE0000, 0xE0FFF))
_DROPPED_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zs", "Zl", "Zp"})
_UNSAFE_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})
# Characters that draw as blank but are not in a dropped category (U+3164, U+115F, U+1160 and U+FFA0 are in the
# default-ignorable list above).
_BLANKS = frozenset("\u2800")
# Look-alike letters, lower case source to Latin target.
_CONFUSABLES = {
    # Cyrillic
    "\u0430": "a", "\u0432": "b", "\u0441": "c", "\u0501": "d", "\u0435": "e", "\u0455": "s", "\u0456": "i", "\u0458": "j",
    "\u043a": "k", "\u04cf": "l", "\u043c": "m", "\u043d": "h", "\u043e": "o", "\u0440": "p", "\u051b": "q", "\u0442": "t",
    "\u0443": "y", "\u0445": "x", "\u04bb": "h", "\u051d": "w", "\u044c": "b", "\u0475": "v", "\u1d26": "r", "\u0433": "r",
    "\u0261": "g", "\u0251": "a", "\u0131": "i",
    # Greek
    "\u03b1": "a", "\u03b2": "b", "\u03b5": "e", "\u03b6": "z", "\u03b7": "h", "\u03b9": "i", "\u03ba": "k", "\u03bc": "m",
    "\u03bf": "o", "\u03c1": "p", "\u03c4": "t", "\u03c7": "x", "\u03f2": "c", "\u03f3": "j", "\u03c9": "w",
}


# SHA-256 of confusables.txt; scripts/build_confusables.py prints the value for a new file.
_DATA_SHA256 = "7eb78dc344e7e72adf0931abbd5c4301af297b2d3be032a8bb1e7cc86d47fca5"


def _standard_confusables() -> dict:
    """The mappings of confusables.txt: source code point to prototype text. Raises ValueError for a file that is
    not the one this module was written for, so a damaged file cannot make the count of look-alikes smaller."""
    data = Path(__file__).with_name("confusables.txt").read_bytes()
    if hashlib.sha256(data).hexdigest() != _DATA_SHA256:
        raise ValueError("confusables.txt is not the expected file")
    table = {}
    for line in data.decode("ascii").splitlines():
        if line and not line.startswith("#"):
            source, prototype = line.split(";")
            table[int(source, 16)] = "".join(chr(int(point, 16)) for point in prototype.split())
    return table


def _look_alike_map() -> dict:
    """The standard's map with the small table on top; see the module docstring.

    The standard writes an m-like character as "rn"; here it is m, and cased_key turns a written "rn" into m."""
    standard = _standard_confusables()
    # A prototype outside ASCII that the small table sends to a Latin letter takes its whole class along. A
    # prototype can also be a letter of the small table itself.
    moved = {standard[ord(source)]: target for source, target in _CONFUSABLES.items()
             if len(standard.get(ord(source), "")) == 1 and not standard[ord(source)].isascii()}
    moved |= _CONFUSABLES
    table = {point: "".join(moved.get(c, c) for c in prototype).replace("rn", "m")
             for point, prototype in standard.items()}
    return table | {ord(source): target for source, target in moved.items()}


_MAP = _look_alike_map()
# The case-blind key reads folded text: 0 is o.
_FOLDED_MAP = _MAP | {ord("0"): "o"}
# The key of the name as written follows UTS #39: capital I, the digit 1 and the bar are l, and 0 is capital O.
_CASED_MAP = _MAP | {ord("I"): "l", ord("1"): "l", ord("|"): "l", ord("0"): "O"}
# The map of versions 0.3: the small table with Greek nu and upsilon as n and y, the upper case of each source,
# and capital I, the digit 1 and the bar as l, the digit 0 as o.
_FIRST = _CONFUSABLES | {"\u03bd": "n", "\u03c5": "y", "0": "o", "1": "l", "|": "l"}
_FIRST_MAP = ({ord(s): d for s, d in _FIRST.items()} | {ord(s.upper()): d for s, d in _FIRST.items() if len(s.upper()) == 1}
              | {ord("I"): "l"})
_ZWJ = "\u200d"
_SKIN_TONES = range(0x1F3FB, 0x1F400)


def ignorable(c: str) -> bool:
    """True for a Unicode Default_Ignorable_Code_Point; the send text check uses it too."""
    point = ord(c)
    return any(low <= point <= high for low, high in _DEFAULT_IGNORABLE)


def _bare(text: str) -> str:
    """text without the code points that draw as nothing: spaces, separators, controls and ignorable code points."""
    return "".join(c for c in text if not (c.isspace() or c in _BLANKS or ignorable(c)
                                           or unicodedata.category(c) in _DROPPED_CATEGORIES))


def _mapped(text: str, table: dict) -> str:
    """The look-alike map over bare text. Nothing is removed after the map except a space that it wrote: a
    prototype can be newer than the Unicode tables of this Python, and such a character must stay in the key."""
    return "".join(c for c in _bare(text).translate(table) if not c.isspace())


def name_key(value: str) -> str:
    """The case-blind look-alike key of a name; see the module docstring."""
    folded = unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", value).casefold())
    mapped = unicodedata.normalize("NFKC", _mapped(folded, _FOLDED_MAP).casefold())
    # Case folding turns a dotted capital I into i and a combining dot, which draws as a plain i.
    return mapped.replace("i\u0307", "i")


def cased_key(value: str) -> str:
    """The look-alike key of a name as written, with its case kept; see the module docstring."""
    mapped = unicodedata.normalize("NFKC", _mapped(unicodedata.normalize("NFKC", value), _CASED_MAP))
    return mapped.replace("rn", "m")


def first_key(value: str) -> str:
    """The look-alike key of versions 0.3, step for step; see the module docstring."""
    mapped = unicodedata.normalize("NFKC", value).translate(_FIRST_MAP)
    return _bare(unicodedata.normalize("NFKC", mapped.casefold()).translate(_FIRST_MAP))


@lru_cache(maxsize=1 << 16)
def name_keys(value: str) -> tuple:
    """The three keys of a name, for look_alike_keys. One send reads every name of the account four times, so the
    results are kept."""
    return name_key(value), cased_key(value), first_key(value)


def look_alike_keys(one: tuple, other: tuple) -> bool:
    """True when two results of name_keys share a key."""
    return any(mine == theirs for mine, theirs in zip(one, other, strict=True))


def look_alike(one: str, other: str) -> bool:
    """True when a person could not tell the two names apart on screen; see the module docstring."""
    return look_alike_keys(name_keys(one), name_keys(other))


def emoji_joiner(value: str, index: int) -> bool:
    """True when value[index] sits between two emoji (see the module docstring); the send text check uses it too."""
    if index == 0 or index + 1 >= len(value):
        return False
    before, after = value[index - 1], value[index + 1]
    return ((unicodedata.category(before) == "So" or ord(before) in _SKIN_TONES or before == "️")
            and unicodedata.category(after) == "So")


def unsafe_name(value: str) -> bool:
    """True when the name holds a code point that can hide or reorder text; see the module docstring."""
    for index, c in enumerate(value):
        if c == _ZWJ and emoji_joiner(value, index):
            continue
        category = unicodedata.category(c)
        if category in _UNSAFE_CATEGORIES or c in _BLANKS or (ignorable(c) and category != "Mn"):
            return True
    return False
