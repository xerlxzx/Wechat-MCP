"""The optional, user-edited send allowlist in config.json. This module only reads it; nothing in the package writes it.

`send_allowed_conversations` is a list of conversation IDs. A missing key or an empty list means no restriction.
A key that is present with any other value (null, a string, a number, an object, a list with a non-string item or
a malformed ID, or more than MAX_ENTRIES items) refuses every send (fail closed) and leaves the read tools working.
"""
import re

from ..core.config import read_private_json
from ..core.errors import BridgeError

KEY = "send_allowed_conversations"
CONVERSATION_ID = re.compile(r"conversation_[0-9a-f]{64}")
MAX_ENTRIES = 1000


def allowed_conversations(config) -> frozenset | None:
    """The allowed IDs, or None when no list is set. Raises invalid_send_allowlist for a malformed value."""
    try:
        data = read_private_json(config.state_dir / "config.json")
    except BridgeError:
        raise BridgeError("invalid_send_allowlist") from None
    if KEY not in data:
        return None
    value = data[KEY]
    if (not isinstance(value, list) or len(value) > MAX_ENTRIES
            or not all(isinstance(v, str) and CONVERSATION_ID.fullmatch(v) for v in value)):
        raise BridgeError("invalid_send_allowlist")
    return frozenset(value) or None


def check_allowed(config, conversation_id: str) -> None:
    """Raise refused_recipient_not_allowed when a list is set and does not hold the conversation."""
    allowed = allowed_conversations(config)
    if allowed is not None and conversation_id not in allowed:
        raise BridgeError("refused_recipient_not_allowed")


def allowlist_status(config) -> dict:
    """Public shape for status: whether a list is set and how many entries it has; never the IDs."""
    try:
        allowed = allowed_conversations(config)
    except BridgeError as error:
        return {"allowlist": "invalid", "allowed_conversation_count": None, "error": error.code}
    if allowed is None:
        return {"allowlist": "none", "allowed_conversation_count": None}
    return {"allowlist": "set", "allowed_conversation_count": len(allowed)}
