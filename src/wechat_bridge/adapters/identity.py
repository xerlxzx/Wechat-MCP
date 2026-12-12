"""Account-scoped opaque identities; names are never identity evidence."""
from dataclasses import dataclass, field
import hashlib
import hmac
import os
import re

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESSIV

from ..core.config import Config, read_private_json, write_private_json, state_lock
from ..core.errors import BridgeError


def stable_id(kind: str, components: tuple[str, ...], identity_key: bytes) -> str:
    """Keyed HMAC-SHA256 ID over length-prefixed components, so no two inputs share an encoding.

    Changing this derivation changes every stable ID. Raises invalid_identity_key,
    invalid_identity_kind or invalid_identity_components.
    """
    if not isinstance(identity_key, bytes) or len(identity_key) != 32:
        raise BridgeError("invalid_identity_key")
    if not isinstance(kind, str) or not re.fullmatch(r"[a-z_]{1,32}", kind):
        raise BridgeError("invalid_identity_kind")
    if not isinstance(components, tuple) or not all(isinstance(c, str) for c in components):
        raise BridgeError("invalid_identity_components")
    values = (kind, *components)
    encoded = b"wechat-bridge-id-v1\0" + len(values).to_bytes(4, "big")
    for value in values:
        data = value.encode("utf-8")
        encoded += len(data).to_bytes(4, "big") + data
    return kind + "_" + hmac.new(identity_key, encoded, hashlib.sha256).hexdigest()


def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _read_varint(data: bytes, at: int) -> tuple[int, int]:
    n = shift = 0
    while True:
        b = data[at]
        at += 1
        n |= (b & 0x7F) << shift
        shift += 7
        if not b & 0x80:
            return n, at


def _zigzag(n: int) -> int:
    """A signed 64-bit integer as an unsigned one, small magnitudes small: 0, -1, 1, -2 -> 0, 1, 2, 3."""
    return 2 * n if n >= 0 else -2 * n - 1


def _unzigzag(z: int) -> int:
    return z >> 1 if not z & 1 else -(z >> 1) - 1


MARKERS = {"missing": 0, "conflict": 1, "None": 2}
MARKER_NAMES = {v: k for k, v in MARKERS.items()}
MARKER_NUMBER, MARKER_TEXT, MARKER_DIGEST = 3, 4, 5
# A text marker longer than this many UTF-8 bytes is stored as the first 16 bytes of its SHA-256, so every
# marker fits the ID. The marker is never read back for a lookup: the caller compares recomputed IDs.
MAX_TEXT_MARKER = 16
MAX_ID_BYTES = 80  # the longest ID body the bridge makes or accepts: 160 hex characters
_TABLE = re.compile(r"Msg_[0-9a-f]{32}")


def database_prefix(database_id: str) -> str:
    """The 4 bytes (8 hex characters) that name a database incarnation inside a message or attachment ID."""
    return hashlib.sha256(database_id.encode("utf-8")).digest()[:4].hex()


class SelfIds:
    """Self-locating message and attachment IDs for one account: AES-SIV (RFC 5297) over the row they name.

    The text of an ID is the kind, an underscore and the lowercase hex of SIV(database_prefix 4 bytes, table 16
    bytes, local_id as a zigzag varint because SQLite row IDs can be negative[, attachment marker]). The kind and
    the account are the authenticated header, so an ID of another kind or account, or one with a changed byte,
    fails the tag and locates nothing. Equal rows give equal IDs. Changing this layout changes every message and
    attachment ID.
    """
    def __init__(self, account_id: str, identity_key: bytes):
        if not isinstance(identity_key, bytes) or len(identity_key) != 32:
            raise BridgeError("invalid_identity_key")
        if not isinstance(account_id, str):
            raise BridgeError("invalid_identity_components")
        key = (hmac.new(identity_key, b"wechat-bridge-siv-v1\0\x01", hashlib.sha256).digest()
               + hmac.new(identity_key, b"wechat-bridge-siv-v1\0\x02", hashlib.sha256).digest())
        self._siv = AESSIV(key)
        self._account = account_id.encode()

    @staticmethod
    def _row(database_id, table, local_id) -> bytes:
        try:
            number = int(local_id)
        except (TypeError, ValueError):
            number = -1
        if (not isinstance(database_id, str) or not database_id or not isinstance(table, str)
                or not _TABLE.fullmatch(table) or not -(1 << 63) <= number < 1 << 63 or str(number) != str(local_id)):
            raise BridgeError("invalid_identity_components")
        return bytes.fromhex(database_prefix(database_id)) + bytes.fromhex(table[4:]) + _varint(_zigzag(number))

    def _seal(self, kind: str, plain: bytes) -> str:
        sealed = self._siv.encrypt(plain, [kind.encode(), self._account])
        if len(sealed) > MAX_ID_BYTES:
            raise BridgeError("invalid_identity_components")
        return kind + "_" + sealed.hex()

    def message(self, database_id: str, table: str, local_id) -> str:
        return self._seal("message", self._row(database_id, table, local_id))

    def attachment(self, database_id: str, table: str, local_id, marker: str) -> str:
        if marker in MARKERS:
            tail = bytes([MARKERS[marker]])
        elif isinstance(marker, str) and marker.isascii() and marker.isdigit() and str(int(marker)) == marker and int(marker) < 1 << 63:
            tail = bytes([MARKER_NUMBER]) + _varint(int(marker))
        elif isinstance(marker, str) and len(marker.encode("utf-8")) <= MAX_TEXT_MARKER:
            tail = bytes([MARKER_TEXT]) + marker.encode("utf-8")
        elif isinstance(marker, str):
            tail = bytes([MARKER_DIGEST]) + hashlib.sha256(marker.encode("utf-8")).digest()[:16]
        else:
            raise BridgeError("invalid_identity_components")
        return self._seal("attachment", self._row(database_id, table, local_id) + tail)

    def locate(self, kind: str, value: str):
        """(database_prefix hex, table, local_id, marker) of the row an ID names, or None when it does not verify.

        The marker is None for a message ID, and "#" plus 32 hex characters for a long text marker. A hit is only
        a place to look: the caller still reads the row.
        """
        try:
            body = value[len(kind) + 1:] if value.startswith(kind + "_") else ""
            if not body or len(body) > 2 * MAX_ID_BYTES or body != body.lower():
                return None
            plain = self._siv.decrypt(bytes.fromhex(body), [kind.encode(), self._account])
            database, table = plain[:4].hex(), "Msg_" + plain[4:20].hex()
            local_id, at = _read_varint(plain, 20)
            local_id = _unzigzag(local_id)
            if kind == "message":
                return (database, table, local_id, None) if at == len(plain) else None
            code = plain[at]
            if code == MARKER_NUMBER:
                marker, at = _read_varint(plain, at + 1)
                marker = str(marker)
            elif code == MARKER_TEXT:
                marker, at = plain[at + 1:].decode("utf-8"), len(plain)
            elif code == MARKER_DIGEST:
                marker, at = "#" + plain[at + 1:].hex(), len(plain)
            else:
                marker, at = MARKER_NAMES[code], at + 1
            return (database, table, local_id, marker) if at == len(plain) else None
        except (InvalidTag, ValueError, IndexError, KeyError):
            return None


def load_identity_key(config: Config) -> bytes:
    """Return the 32-byte account secret, creating it once under the state lock; raises invalid_identity_key."""
    with state_lock(config):
        path = config.state_dir / "identity.json"
        if not path.exists():
            write_private_json(path, {"version": 1, "secret_hex": os.urandom(32).hex()})
        data = read_private_json(path)
        if data.get("version") != 1 or not isinstance(data.get("secret_hex"), str) or not re.fullmatch("[0-9a-f]{64}", data["secret_hex"]):
            raise BridgeError("invalid_identity_key")
        return bytes.fromhex(data["secret_hex"])


@dataclass(frozen=True)
class IdentityResult:
    """Sender resolution: ok, missing or conflicting. The source username stays out of repr."""
    contact_id: str | None
    source_username: str | None = field(repr=False)
    status: str


# Bound of each per-username HMAC result cache; a full cache is emptied, so memory stays bounded. The
# derivation is unchanged: a cache miss computes the same ID again.
MAX_CACHED_IDS = 65536


class IdentityLookup:
    """Resolves source rows to opaque IDs for one account; a sender with several usernames is conflicting, never guessed."""
    def __init__(self, account_id: str, identity_key: bytes):
        self.account_id = account_id
        self._key = identity_key
        self._senders: dict[tuple[str, int], set[str]] = {}
        self._conversations: dict[str, tuple[str, str]] = {}
        # Per-username caches of the HMAC results; filled only after stable_id succeeds.
        self._contact_ids: dict[str, str] = {}
        self._conversation_ids: dict[str, str] = {}
        self.self_ids = SelfIds(account_id, identity_key)

    def contact_id(self, username: str) -> str:
        if type(username) is str and (cached := self._contact_ids.get(username)) is not None:
            return cached
        value = stable_id("contact", (self.account_id, username), self._key)
        if type(username) is str:
            if len(self._contact_ids) >= MAX_CACHED_IDS:
                self._contact_ids.clear()
            self._contact_ids[username] = value
        return value

    def conversation_id(self, username: str) -> str:
        if type(username) is str and (cached := self._conversation_ids.get(username)) is not None:
            return cached
        value = stable_id("conversation", (self.account_id, username), self._key)
        if type(username) is str:
            if len(self._conversation_ids) >= MAX_CACHED_IDS:
                self._conversation_ids.clear()
            self._conversation_ids[username] = value
        return value

    def message_id(self, source) -> str:
        """Self-locating message ID from the database incarnation, table and local row."""
        return self.self_ids.message(source.database_id, source.table, source.local_id)

    def attachment_id(self, source, marker) -> str:
        """Self-locating attachment ID of a message row and a resource ID or the missing/conflict marker."""
        return self.self_ids.attachment(source.database_id, source.table, source.local_id, str(marker))

    def add_sender(self, database_id: str, row_id: int, username: str) -> None:
        if type(row_id) is not int or not isinstance(username, str) or not username:
            raise BridgeError("source_identity_invalid")
        self._senders.setdefault((database_id, row_id), set()).add(username)

    def sender(self, database_id: str, row_id: int) -> IdentityResult:
        values = self._senders.get((database_id, row_id), set())
        if len(values) != 1:
            return IdentityResult(None, None, "missing" if not values else "conflicting")
        username = next(iter(values))
        return IdentityResult(self.contact_id(username), username, "ok")

    def clear_sender(self, database_id: str, row_id: int) -> None:
        self._senders.pop((database_id, row_id), None)

    def add_conversation(self, database_id: str, table: str, username: str) -> None:
        self._conversations[database_id + ":" + table] = (username, "group" if username.endswith("@chatroom") else "direct")

    def conversation(self, database_id: str, table: str) -> tuple[str, str, str]:
        """Return (conversation_id, source username, kind); raises conversation_mapping_missing."""
        value = self._conversations.get(database_id + ":" + table)
        if value is None:
            raise BridgeError("conversation_mapping_missing")
        return self.conversation_id(value[0]), value[0], value[1]
