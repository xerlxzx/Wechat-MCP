"""Where the experimental CDN download finds the message XML of one attachment.

message_xml reads the attachment's message row through the live layer (search/live.py) at call time. This is
the only part of the CDN option that knows how messages are stored; a different storage layer replaces only
this function.
"""
from ..adapters.messages import decode_payload
from ..core.config import Config
from ..core.errors import BridgeError


def message_xml(config: Config, attachment_id: str, *, repository=None):
    """Return (AttachmentRef, decoded message payload bytes) for one attachment, read live.

    repository is the live layer to read through (the MCP service passes its own); without it a new one is made.
    Raises attachment_not_found, message_not_found, unsupported_attachment_kind, cdn_fields_missing and the
    source read codes.
    """
    if repository is None:
        from ..search.live import LiveRepository
        repository = LiveRepository(config)
    ref, row = repository.attachment_message_row(attachment_id)
    if ref.kind not in ("image", "file"):
        raise BridgeError("unsupported_attachment_kind")
    base_type = row["local_type"] & 0xffffffff if type(row["local_type"]) is int else None
    if base_type != (3 if ref.kind == "image" else 49):
        raise BridgeError("cdn_fields_missing")
    return ref, decode_payload(row["message_content"], row["WCDB_CT_message_content"])
