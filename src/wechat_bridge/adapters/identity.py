"""Account-scoped opaque identities; names are never identity evidence."""
from dataclasses import dataclass, field
import hashlib
import hmac
import os
import re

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


class StableIds:
    """stable_id(kind, (*leading, *rest), identity_key) for many `rest` of `trailing` components each.

    HMAC is a stream, so the shared part (header, kind and leading components) is hashed once and each ID hashes
    only its own components: the same IDs, and the same errors, as stable_id.
    """
    def __init__(self, kind: str, leading: tuple[str, ...], trailing: int, identity_key: bytes):
        if not isinstance(identity_key, bytes) or len(identity_key) != 32:
            raise BridgeError("invalid_identity_key")
        if not isinstance(kind, str) or not re.fullmatch(r"[a-z_]{1,32}", kind):
            raise BridgeError("invalid_identity_kind")
        if not isinstance(leading, tuple) or not all(isinstance(c, str) for c in leading):
            raise BridgeError("invalid_identity_components")
        values = (kind, *leading)
        encoded = b"wechat-bridge-id-v1\0" + (len(values) + trailing).to_bytes(4, "big")
        for value in values:
            data = value.encode("utf-8")
            encoded += len(data).to_bytes(4, "big") + data
        self._state = hmac.new(identity_key, encoded, hashlib.sha256)
        self._trailing, self._prefix = trailing, kind + "_"

    def __call__(self, *rest: str) -> str:
        if len(rest) != self._trailing:
            raise BridgeError("invalid_identity_components")
        tail = bytearray()
        for value in rest:
            if not isinstance(value, str):
                raise BridgeError("invalid_identity_components")
            data = value.encode("utf-8")
            tail += len(data).to_bytes(4, "big")
            tail += data
        state = self._state.copy()
        state.update(tail)  # one update call: the same bytes as one update per component
        return self._prefix + state.hexdigest()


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
        """Message ID from the database incarnation, table and local row."""
        return stable_id("message", (source.account_id, source.database_id, source.table, source.local_id), self._key)

    def message_ids(self, database_id: str, table: str) -> StableIds:
        """message_id for many rows of one table: ids(local_id) equals message_id(SourceRef(account, database_id, table, local_id))."""
        return StableIds("message", (self.account_id, database_id, table), 1, self._key)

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
