"""Where the experimental CDN download finds the message XML of one attachment.

The archive keeps no message XML, so message_xml reads the one source row that the
archived message points to. This is the only part of the CDN option that knows how
messages are stored; a different storage layer replaces only this function.
"""
import re

from ..adapters.messages import decode_payload
from ..adapters.wechat_4_1 import open_adapter
from ..core.config import Config
from ..core.errors import BridgeError
from ..search.repository import QueryRepository
from ..source.discovery import MESSAGE_SHARD

_MESSAGE_TABLE = re.compile(r"Msg_[0-9a-f]{32}")


def message_xml(config: Config, attachment_id: str):
    """Return (AttachmentRef, decoded message payload bytes) for one archived attachment.

    The archive keeps no message XML, so this reads the one source row that the
    archived message points to. Raises attachment_not_found, message_not_found,
    unsupported_attachment_kind and the source read codes.
    """
    repository = QueryRepository(config)
    ref, generation = repository.attachment_ref(attachment_id)
    if ref.kind not in ("image", "file"):
        raise BridgeError("unsupported_attachment_kind")
    with repository._snapshot(generation=generation) as (db, row, _):
        message = repository._record(db, row["generation"], "messages", ref.message_id)
    source = message.get("source") if isinstance(message.get("source"), dict) else {}
    table, local_id = source.get("table"), source.get("local_id")
    if not isinstance(table, str) or not _MESSAGE_TABLE.fullmatch(table) or not isinstance(local_id, str) \
            or not re.fullmatch(r"[0-9]{1,19}", local_id):
        raise BridgeError("message_not_found")
    adapter = open_adapter(config)
    try:
        schema = next((s for s in adapter.schemas if s.database_id == source.get("database_id")
                       and MESSAGE_SHARD.fullmatch(s.relative_path)), None)
        if schema is None or not schema.table(table):
            raise BridgeError("message_not_found")
        with adapter._open(schema.relative_path) as reader, reader.transaction() as tx:
            rows = tx.query("SELECT local_type,CAST(message_content AS BLOB) AS message_content,WCDB_CT_message_content FROM "
                            + schema.quote_table(table) + " WHERE local_id=? LIMIT 2", (int(local_id),), max_rows=2)
    finally:
        adapter.close()
    if len(rows) != 1:
        raise BridgeError("message_not_found")
    base_type = rows[0]["local_type"] & 0xffffffff if type(rows[0]["local_type"]) is int else None
    if base_type != (3 if ref.kind == "image" else 49):
        raise BridgeError("cdn_fields_missing")
    return ref, decode_payload(rows[0]["message_content"], rows[0]["WCDB_CT_message_content"])
