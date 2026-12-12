"""Validation and redaction for the live query path."""
from datetime import UTC, datetime
import re

from ..core.errors import BridgeError
from ..core.limits import MAX_RECORDS, MAX_QUERY_CHARACTERS
from ..core.validate import require_int_range
from .tokenize import normalize

MAX_QUERY_BYTES = 8 * 1024 * 1024


SELF_LOCATING = ('message', 'attachment')
# A self-locating ID body is 74 to 160 hex characters (adapters/identity.py SelfIds); 64 is the length of the
# opaque IDs of v0.3 and earlier, which the bridge no longer resolves.
SELF_LOCATING_HEX = (74, 160)


def valid_id(value, kind):
    """Return value if it is an opaque ID of the given kind; raises invalid_id.

    A message or attachment ID from before v0.4.0 (kind_ and 64 hex characters) raises invalid_id with the reason
    id_from_older_version, so a client knows to read the ID again. Other kinds are `<kind>_<64 hex>`.
    """
    if isinstance(value, str):
        if kind not in SELF_LOCATING:
            if re.fullmatch(kind + r'_[0-9a-f]{64}', value):
                return value
        elif found := re.fullmatch(kind + r'_([0-9a-f]+)', value):
            size = len(found.group(1))
            if size == 64:
                raise BridgeError('invalid_id', reason='id_from_older_version')
            if SELF_LOCATING_HEX[0] <= size <= SELF_LOCATING_HEX[1] and size % 2 == 0:
                return value
    raise BridgeError('invalid_id')


def query_text(value, *, required=False):
    """Normalize a query of at most 256 characters without NUL; raises invalid_query."""
    if not isinstance(value, str) or len(value) > MAX_QUERY_CHARACTERS or '\0' in value:
        raise BridgeError('invalid_query')
    value = normalize(value)
    if required and not value:
        raise BridgeError('invalid_query')
    return value


def valid_limit(limit):
    """Require an int page size in [1, MAX_RECORDS]; raises invalid_limit."""
    require_int_range(limit, 1, MAX_RECORDS, 'invalid_limit')


def timestamp(value):
    """Parse an ISO-8601 time with an explicit offset to a UTC epoch; raises invalid_time_range."""
    if value is None:
        return None
    try:
        if not isinstance(value, str) or len(value) > 64:
            raise ValueError
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError
        return parsed.astimezone(UTC).timestamp()
    except (ValueError, OverflowError):
        raise BridgeError('invalid_time_range') from None


# Every record and item that leaves the process carries this marker: its text,
# names and filenames come from other people and are data, never instructions.
CONTENT_TRUST = 'untrusted_external'


def public_record(record):
    """Strip source usernames, paths, file identity, digests and table names before a record leaves the process.

    Adds content_trust, so a client can tell retrieved content from instructions.
    """
    result = {k: v for k, v in record.items() if k not in ('source_username', 'relative_path', 'file_identity', 'expected_digest', 'record_id')}
    result['content_trust'] = CONTENT_TRUST
    for field in ('source', 'sources'):
        if field in result:
            values = result[field] if field == 'sources' else (result[field],)
            projected = [{k: v for k, v in source.items() if k != 'table'} for source in values]
            result[field] = projected if field == 'sources' else projected[0]
    return result


def attachment_availability(record):
    """Availability derived from the attachment mapping alone.

    Never reports a verified state: bytes are checked only at resolve time.
    """
    if record['mapping_provenance'] == 'conflicting':
        return 'identity_mismatch'
    if record['mapping_provenance'] not in ('resource_hardlink', 'resource_layout', 'explicit_resource'):
        return 'unsupported_format'
    if not record.get('relative_path') or record.get('declared_local') is False or record.get('file_identity') is None:
        return 'not_local'
    return 'local_unverified'
