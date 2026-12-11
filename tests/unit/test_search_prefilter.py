"""The search prefilter never drops a text that can match: every code point, plus seeded random texts."""
import functools
import random
import unicodedata

from wechat_bridge.search import tokenize
from wechat_bridge.search.tokenize import MAX_FILTER_TERMS, filter_terms, normalize


@functools.cache
def terms_of(query):
    return filter_terms(query)


def admits(text, query):
    terms = terms_of(query)
    return terms is None or any(term in text for term in terms)


def test_the_fast_table_equals_a_table_of_every_code_point():
    full = {}
    for code in range(0x110000):
        if 0xD800 <= code <= 0xDFFF:
            continue
        char = chr(code)
        for part in tokenize._forms(char):
            if part != char:
                full.setdefault(part, set()).add(char)
    assert tokenize._preimages() == {part: frozenset(chars) for part, chars in full.items()}


def test_every_code_point_and_its_decompositions_pass_the_filter_of_each_character_they_normalize_to():
    misses = []
    for code in range(0x110000):
        if 0xD800 <= code <= 0xDFFF:
            continue
        char = chr(code)
        for text in {char, unicodedata.normalize("NFD", char), unicodedata.normalize("NFKD", char)}:
            for target in set(normalize(text)):
                if not admits(text, target):
                    misses.append((code, target))
    assert misses == []


POOLS = [
    [chr(c) for c in range(0x20, 0x7F)],                   # ASCII
    [chr(c) for c in range(0x4E00, 0x4E00 + 400)],         # CJK unified ideographs
    [chr(c) for c in range(0xFF01, 0xFF5F)],               # full-width forms
    [chr(c) for c in range(0x0300, 0x0370)],               # combining marks
    [chr(c) for c in range(0x1100, 0x1200)],               # Hangul jamo
    [chr(c) for c in range(0xAC00, 0xAC00 + 200)],         # Hangul syllables
    [chr(c) for c in range(0x2F00, 0x2FD6)],               # Kangxi radicals
    [chr(c) for c in range(0xF900, 0xFA6E)],               # compatibility ideographs
    [chr(c) for c in range(0x1D400, 0x1D4FF)],             # mathematical letters
    [chr(c) for c in range(0x3300, 0x3358)],               # squared units
    [chr(c) for c in range(0x1F00, 0x1FFF)],               # Greek with ypogegrammeni and other marks
    list("ßẞİıſﬅﬃΩΩKÅÅµµΣσςǅǄǆᾳᾼ\u0345ﬀ①⑳㊀㋿²₂ªº"),    # case folding and compatibility specials
    [" ", "\u3000", "\u00a0", "\t", "\n", "\u2028"],       # white space
]


def random_text(rng):
    pools = rng.sample(POOLS, rng.randint(1, 4))
    text = "".join(rng.choice(rng.choice(pools)) for _ in range(rng.randint(1, 24)))
    if rng.random() < 0.3:
        code = rng.randrange(0x20, 0x30000)
        if not 0xD800 <= code <= 0xDFFF:
            text += chr(code)
    return text


def test_every_part_of_a_normalized_text_lets_that_text_pass():
    rng, checked = random.Random(20261211), 0
    for _ in range(20000):
        text = random_text(rng)
        folded = normalize(text)
        if not folded:
            continue
        start = rng.randrange(len(folded))
        query = folded[start:start + rng.randint(1, 6)]
        if normalize(query) != query or not query.strip():
            continue
        assert admits(text, query), (text, query)
        checked += 1
    assert checked > 10000


def test_the_filter_takes_the_character_with_the_fewest_forms():
    assert filter_terms("的") == ("的",)
    assert len(filter_terms("发票")) == 1
    terms = filter_terms("invoice")
    assert "v" in terms and "V" in terms and "ｖ" in terms and len(terms) <= MAX_FILTER_TERMS
    assert filter_terms(" ") is None
    assert filter_terms("한") is None  # a Hangul syllable has a decomposition: no character qualifies
    assert filter_terms("a\x00") == filter_terms("a")  # control characters never qualify


def test_a_mark_that_composition_leaves_apart_is_found_through_its_decomposed_source():
    """NFKC reorders the marks of 'ǆ' plus a dot below: the dot joins the z and the caron stays apart.

    Only the decomposed form of 'ǆ' holds that caron, which is why the preimages include decomposed forms.
    """
    text = "\u01c6\u0323"
    assert "\u030c" in normalize(text) and "\u030c" not in normalize("\u01c6") and admits(text, "\u030c")
