"""Name rules for the send path: a skeleton for counting look-alike names, and a check for unsafe names.

name_key(value) is the skeleton two names share when a person could not tell them apart on screen:
NFKC, then case folding, then NFKC again (so full-width letters, ligatures, NFD and NFC forms meet), then every
whitespace, separator, control, format and default-ignorable code point removed. "Mom", "mom", "Mom " (trailing
space), "M om", "Mom" + U+200B and the full-width "Ｍｏｍ" all give "mom". The skeleton only widens the holder
count: it never makes two names equal for the recipient or title checks, which stay exact code point comparisons.

unsafe_name(value) is True for a name that holds a code point which can hide or reorder text: a control (Cc), a
format character (Cf, which includes the bidi controls U+200E, U+200F, U+061C, U+202A..U+202E and U+2066..U+2069,
the zero-width space and the tag characters), a surrogate (Cs), a line or paragraph separator, or a Hangul filler.
One exception: U+200D (zero-width joiner) between two emoji, as in family, profession or flag emoji, where the
character before it is a symbol (So), a skin tone modifier or U+FE0F and the character after it is a symbol (So).
Combining marks that are default-ignorable (variation selectors, Mongolian free variation selectors) are allowed:
they are part of real names, and name_key drops them, so a look-alike that differs only by one still counts.
"""
import unicodedata

# Unicode Default_Ignorable_Code_Point (DerivedCoreProperties.txt).
_DEFAULT_IGNORABLE = ((0x00AD, 0x00AD), (0x034F, 0x034F), (0x061C, 0x061C), (0x115F, 0x1160), (0x17B4, 0x17B5),
                      (0x180B, 0x180F), (0x200B, 0x200F), (0x202A, 0x202E), (0x2060, 0x206F), (0x3164, 0x3164),
                      (0xFE00, 0xFE0F), (0xFEFF, 0xFEFF), (0xFFA0, 0xFFA0), (0xFFF0, 0xFFF8), (0x1BCA0, 0x1BCA3),
                      (0x1D173, 0x1D17A), (0xE0000, 0xE0FFF))
_DROPPED_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Zs", "Zl", "Zp"})
_UNSAFE_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})
_ZWJ = "\u200d"
_SKIN_TONES = range(0x1F3FB, 0x1F400)


def ignorable(c: str) -> bool:
    """True for a Unicode Default_Ignorable_Code_Point; the send text check uses it too."""
    point = ord(c)
    return any(low <= point <= high for low, high in _DEFAULT_IGNORABLE)


def name_key(value: str) -> str:
    """The look-alike skeleton of a name; see the module docstring."""
    folded = unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", value).casefold())
    return "".join(c for c in folded
                   if not (c.isspace() or unicodedata.category(c) in _DROPPED_CATEGORIES or ignorable(c)))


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
        if category in _UNSAFE_CATEGORIES or (ignorable(c) and category != "Mn"):
            return True
    return False
