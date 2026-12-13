"""Name rules for the send path: a skeleton for counting look-alike names, and a check for unsafe names.

name_key(value) is the skeleton two names share when a person could not tell them apart on screen:
NFKC, then case folding, then NFKC again (so full-width letters, ligatures, NFD and NFC forms meet), then every
whitespace, separator, control, format, private-use, unassigned and default-ignorable code point removed, and
every look-alike character mapped to its prototype. "Mom", "mom", "Mom " (trailing space), "M om",
"Mom" + U+200B, the full-width form and the Cyrillic look-alike all give one key. The skeleton only
widens the holder count: two names with one skeleton count as 2 holders, so the send is refused as ambiguous. It
never makes two names equal for the recipient or title checks, which stay exact code point comparisons.

The look-alike map has two parts. The first is the Unicode confusables data of UTS #39 (confusables.txt in this
folder, built by scripts/build_confusables.py), for every source character outside ASCII: Cyrillic, Greek,
Armenian, Cherokee, Lisu and the other scripts the standard lists. The second is a small table that is applied on
top: lower case Cyrillic and Greek letters that the standard maps to small capitals, and the ASCII pairs that
depend on case. The standard is case sensitive (capital I looks like small l), and this key also folds case, so
the letters i and l, the digit 1 and the bar share one key, and so do the digit 0 and the letter o. The letter
pair "rn" and the letter m share one key too. A mark over or under a letter stays a difference: "Jose" and its
accented form do not share a key. The key is not a proof: a pair that the data does not list is not caught.

unsafe_name(value) is True for a name that holds a code point which can hide or reorder text: a control (Cc), a
format character (Cf, which includes the bidi controls U+200E, U+200F, U+061C, U+202A..U+202E and U+2066..U+2069,
the zero-width space and the tag characters), a surrogate (Cs), a private-use (Co) or unassigned (Cn) code point, a
line or paragraph separator, a Hangul filler, or a blank-looking character (the Braille blank U+2800).
One exception: U+200D (zero-width joiner) between two emoji, as in family, profession or flag emoji, where the
character before it is a symbol (So), a skin tone modifier or U+FE0F and the character after it is a symbol (So).
Combining marks that are default-ignorable (variation selectors, Mongolian free variation selectors) are allowed:
they are part of real names, and name_key drops them, so a look-alike that differs only by one still counts.
"""
import unicodedata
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
# Look-alike letters, lower case source to Latin target. The upper case of each source maps the same way. Applied
# before case folding, so capital I (and the digit 1) map to l, as in UTS #39, and 0 and capital O map to o.
_CONFUSABLES = {
    # Cyrillic
    "а": "a", "в": "b", "с": "c", "ԁ": "d", "е": "e", "ѕ": "s", "і": "i", "ј": "j", "к": "k", "ӏ": "l", "м": "m",
    "н": "h", "о": "o", "р": "p", "ԛ": "q", "т": "t", "у": "y", "х": "x", "һ": "h", "ԝ": "w", "ь": "b", "ѵ": "v",
    "ᴦ": "r", "г": "r", "ɡ": "g", "ɑ": "a", "ı": "i",
    # Greek
    "α": "a", "β": "b", "ε": "e", "ζ": "z", "η": "h", "ι": "i", "κ": "k", "μ": "m", "ν": "n", "ο": "o", "ρ": "p",
    "τ": "t", "υ": "y", "χ": "x", "ϲ": "c", "ϳ": "j", "ω": "w",
    # Latin
    "0": "o", "1": "l", "|": "l",
}


def _standard_confusables() -> dict:
    """The mappings of confusables.txt: source code point to prototype text."""
    table = {}
    for line in Path(__file__).with_name("confusables.txt").read_text(encoding="ascii").splitlines():
        if line and not line.startswith("#"):
            source, prototype = line.split(";")
            table[int(source, 16)] = "".join(chr(int(point, 16)) for point in prototype.split())
    return table


# The small table wins where both have an entry.
_SKELETON_MAP = (_standard_confusables() | {ord(s): d for s, d in _CONFUSABLES.items()}
                 | {ord(s.upper()): d for s, d in _CONFUSABLES.items() if len(s.upper()) == 1})
_SKELETON_MAP[ord("I")] = "l"
# After case folding: i and l are one letter for the key (capital I is drawn like small l), with or without the dot
# that case folding leaves after a dotted capital I; "rn" is drawn like m.
_FOLDED = (("i\u0307", "l"), ("i", "l"), ("rn", "m"))
_ZWJ = "\u200d"
_SKIN_TONES = range(0x1F3FB, 0x1F400)


def ignorable(c: str) -> bool:
    """True for a Unicode Default_Ignorable_Code_Point; the send text check uses it too."""
    point = ord(c)
    return any(low <= point <= high for low, high in _DEFAULT_IGNORABLE)


def name_key(value: str) -> str:
    """The look-alike skeleton of a name; see the module docstring."""
    mapped = unicodedata.normalize("NFKC", value).translate(_SKELETON_MAP)
    folded = unicodedata.normalize("NFKC", mapped.casefold()).translate(_SKELETON_MAP).casefold()
    key = "".join(c for c in folded if not (c.isspace() or c in _BLANKS or ignorable(c)
                                            or unicodedata.category(c) in _DROPPED_CATEGORIES))
    for looks, like in _FOLDED:
        key = key.replace(looks, like)
    return key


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
