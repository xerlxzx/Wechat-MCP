"""Live recipient lookup for the send path: the one place that reads contacts and conversations for a send.

It reads through the live layer (search/live.py) at call time, never a stored copy, so a contact or group added
since the last read is counted. It runs outside the read tools' call budget and retries: a send is never
retried.
"""
from dataclasses import dataclass, field

from ..core.errors import BridgeError
from .names import look_alike_keys, name_keys, unsafe_name


@dataclass(frozen=True)
class Recipient:
    """Display name and kind of one conversation, how many distinct contacts and conversations use that name, and
    the recent texts that only this conversation holds (search/live.py proof_texts), newest first."""
    display_name: str | None = field(repr=False)
    kind: str | None
    name_count: int
    proof: tuple = field(default=(), repr=False)
    # The names that the WeChat window may show for this chat: the display name, then its other names (remark,
    # nickname, the interface label of a system chat) that no other account uses. Empty: the display name alone.
    window_names: tuple = field(default=(), repr=False)


# WeChat's own system chats show a label of its interface in place of the name that the databases hold. English
# interface labels; a label is used only when no other contact or conversation has it or a look-alike of it.
WINDOW_LABELS = {"filehelper": ("File Transfer",)}


def resolve_recipient(config, conversation_id: str, *, repository=None, adapter_factory=None, proof=True) -> Recipient:
    """Resolve one conversation ID from the live databases.

    name_count counts distinct accounts (usernames), not rows: every contact or conversation whose display name,
    remark or nickname is a look-alike (send/names.py look_alike) of the conversation's display
    name, so "Mom" and "Mom" + U+200B count as 2. This includes contacts that have no chat and so never show in
    WeChat's chat list. The target itself counts once, so a unique name gives 1. A name with an empty key
    gives 0, which the sender refuses as ambiguous.
    proof is read only for a name with a count of 1: the window check needs it only then. The names in the
    databases do not cover every title that WeChat shows (a group without a stored name shows its members' names),
    so the name count alone does not tell which chat a window shows; the proof texts do. A caller that needs only
    the name count passes proof=False, and no proof text is read.
    repository is the live layer to read through (the MCP server passes its own, so the caches are shared); without
    it a new one is made. Raises conversation_not_found, plus the live layer's open and read codes.
    """
    if repository is None:
        from ..search.live import LiveRepository
        repository = LiveRepository(config, adapter_factory=adapter_factory)
        try:
            return _resolve(repository, conversation_id, proof)
        finally:
            repository.close()  # One call: keep no connection open after it.
    return _resolve(repository, conversation_id, proof)


def _resolve(repository, conversation_id: str, with_proof: bool) -> Recipient:
    conversations, contacts = repository.directory()
    matches = [c for c in conversations if c["conversation_id"] == conversation_id]
    if len(matches) != 1:
        raise BridgeError("conversation_not_found")
    record = matches[0]
    display = record.get("display_name")
    name = display if isinstance(display, str) and display else None
    count = 0
    keys = name_keys(name) if name is not None else ("", "", "")
    if all(keys):
        def same(value):
            return isinstance(value, str) and bool(value) and look_alike_keys(name_keys(value), keys)
        holders = {c["source_username"] for c in conversations if same(c.get("display_name"))}
        holders |= {c["source_username"] for c in contacts
                    if any(same(c.get(column)) for column in ("display_name", "remark", "nickname"))}
        holders.add(record["source_username"])
        count = len(holders)
    proof = repository.proof_texts(conversation_id) if with_proof and count == 1 else ()
    windows = ()
    if count == 1:
        username = record["source_username"]
        others = [c.get(column) for c in contacts if c.get("source_username") == username
                  for column in ("remark", "nickname", "display_name")]
        others += list(WINDOW_LABELS.get(username, ()))
        labels = []
        for label in others:
            if (isinstance(label, str) and label and label != name and label not in labels and not unsafe_name(label)
                    and _held_only_by(label, username, conversations, contacts)):
                labels.append(label)
        windows = (name, *labels) if labels else ()
    return Recipient(name, record.get("kind"), count, proof, windows)


def _held_only_by(label, username, conversations, contacts) -> bool:
    """True when no account but username has label, or a look-alike of it, as a display name, remark or nickname."""
    keys = name_keys(label)
    def same(value):
        return isinstance(value, str) and bool(value) and look_alike_keys(name_keys(value), keys)
    holders = {c["source_username"] for c in conversations if same(c.get("display_name"))}
    holders |= {c["source_username"] for c in contacts if any(same(c.get(column)) for column in ("display_name", "remark", "nickname"))}
    return holders <= {username}


def message_conversation(config, message_id: str, *, repository=None, adapter_factory=None) -> str:
    """The conversation ID that holds one message, read from the live databases, for the send context check.

    A message ID names its own row, so this needs no list and no name. Raises invalid_id for a malformed ID and
    message_not_found for an ID of another account, a changed ID or a row that is gone.
    """
    if repository is None:
        from ..search.live import LiveRepository
        repository = LiveRepository(config, adapter_factory=adapter_factory)
        try:
            return repository.message_conversation(message_id)
        finally:
            repository.close()
    return repository.message_conversation(message_id)
