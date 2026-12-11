"""NFKC/casefolded literal matching, the map from a normalized match back to the original text, and the search prefilter."""
import functools
import unicodedata


def normalize(text):
    """NFKC, casefold and collapse whitespace; the same form is indexed and queried."""
    return ' '.join(unicodedata.normalize('NFKC', unicodedata.normalize('NFKC', text).casefold()).split())


def _source_chunks(text):
    """Canonical composition units with their original source start offset.

    Compatibility expansion can produce several units from one source character.
    Combining marks and composable Hangul Jamo stay with their starter, so NFC
    and case folding do not split a source composition across chunk boundaries.
    Only one composition unit is buffered, rather than a map for the whole text.
    """
    pending, start = [], 0
    for index, char in enumerate(text):
        for part in unicodedata.normalize('NFKD', char):
            if pending and unicodedata.combining(part) == 0:
                composed = unicodedata.normalize('NFC', ''.join(pending))
                joins = len(composed) == 1 and len(unicodedata.normalize('NFC', composed + part)) == 1
                if not joins:
                    yield unicodedata.normalize('NFKC', composed.casefold()), start
                    pending = []
            if not pending:
                start = index
            pending.append(part)
    if pending:
        yield unicodedata.normalize('NFKC', unicodedata.normalize('NFC', ''.join(pending)).casefold()), start


def source_offset(text, normalized_offset):
    """Map a normalized code-point position to its original composition unit."""
    position, whitespace, seen = 0, None, False
    for chunk, start in _source_chunks(text):
        for char in chunk:
            if char.isspace():
                if whitespace is None:
                    whitespace = start
                continue
            if whitespace is not None and seen:
                if position == normalized_offset:
                    return whitespace
                position += 1
            whitespace = None
            if position == normalized_offset:
                return start
            position += 1
            seen = True
    return len(text)


# ---- search prefilter -----------------------------------------------------------------------------------------------
# A text whose normalized form contains a character c holds c itself or a code point whose forms contain c (one of its
# preimages). So a search can let SQL keep only the rows that contain one of them (instr) before Python normalizes the
# rest. Composition can join a sequence into a new character, so only a character without any decomposition is chosen.

# A query whose best character has more literal forms than this is not filtered: so many instr() calls cost more.
MAX_FILTER_TERMS = 128


def _forms(char):
    """Every character that the normalized forms of one code point can hold, decomposed too: an over-approximation.

    Its decomposed parts case folded (a part can end up in another composition) and its own normalized form.
    """
    return (set(unicodedata.normalize('NFKD', unicodedata.normalize('NFKD', char).casefold()))
            | set(unicodedata.normalize('NFKD', normalize(char))))


@functools.cache
def _preimages():
    """{c: the code points other than c whose forms hold c}; built once per process, in about 0.2 s.

    A code point without a decomposition whose case folding is itself has no other form, so it is skipped.
    Hangul syllables decompose by rule, not by table, so they are expanded too.
    """
    table, decomposition = {}, unicodedata.decomposition
    for code in range(0x110000):
        if 0xD800 <= code <= 0xDFFF:
            continue
        char = chr(code)
        if not decomposition(char) and char.casefold() == char and not 0xAC00 <= code <= 0xD7A3:
            continue
        for part in _forms(char):
            if part != char:
                table.setdefault(part, set()).add(char)
    return {part: frozenset(chars) for part, chars in table.items()}


def filter_ready():
    """True once this process has built the table that filter_terms reads (its first build costs about 0.15 s)."""
    return _preimages.cache_info().currsize > 0


def filter_terms(normalized):
    """Strings of which a text holds at least one if its normalized form contains `normalized`; None: no filter.

    Takes the character of the normalized query with the fewest literal forms (itself and its preimages). Gives
    None when no character qualifies (white space, control characters and characters with a decomposition do
    not) or when the best one has more than MAX_FILTER_TERMS forms.
    """
    table, best = _preimages(), None
    for char in sorted(set(normalized)):
        if (char.isspace() or unicodedata.category(char) in ('Cc', 'Cs')
                or unicodedata.normalize('NFKD', char) != char):
            continue
        terms = table.get(char, frozenset()) | {char}
        if best is None or len(terms) < len(best):
            best = terms
    if best is None or len(best) > MAX_FILTER_TERMS:
        return None
    return tuple(sorted(best))
