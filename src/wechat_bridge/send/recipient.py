"""Live recipient lookup for the send path: the one place that reads contacts and conversations for a send.

It reads the source databases at call time, never a stored copy, so a contact or group added since the last
read is counted. When the live read layer lands, rebind `resolve_recipient` to it; the sender only needs the
returned `Recipient`.
"""
from dataclasses import dataclass, field

from ..core.errors import BridgeError


@dataclass(frozen=True)
class Recipient:
    """Display name and kind of one conversation, and how many distinct contacts and conversations use that name."""
    display_name: str | None = field(repr=False)
    kind: str | None
    name_count: int


def resolve_recipient(config, conversation_id: str, *, open_adapter=None) -> Recipient:
    """Resolve one conversation ID from the live databases.

    name_count counts distinct accounts (usernames), not rows: every contact or conversation whose display name,
    remark or nickname equals the conversation's display name. This includes contacts that have no chat and so
    never show in WeChat's chat list. The target itself counts once, so a unique name gives 1.
    Raises conversation_not_found, plus the adapter's own open and read codes.
    """
    if open_adapter is None:
        from ..adapters.wechat_4_1 import open_adapter
    adapter = open_adapter(config)
    try:
        conversations = list(adapter.conversations())
        contacts = list(adapter.contacts())
    finally:
        adapter.close()
    matches = [c for c in conversations if c.conversation_id == conversation_id]
    if len(matches) != 1:
        raise BridgeError("conversation_not_found")
    record = matches[0]
    name = record.display_name if isinstance(record.display_name, str) and record.display_name else None
    count = 0
    if name is not None:
        holders = {c.source_username for c in conversations if c.display_name == name}
        holders |= {c.source_username for c in contacts if name in (c.display_name, c.remark, c.nickname)}
        holders.add(record.source_username)
        count = len(holders)
    return Recipient(name, record.kind, count)
