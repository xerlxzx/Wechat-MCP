"""Bounded decoding; malformed/unsupported records retain their source identity.

Adapted from github.com/ethanyzhang/Wechat-MCP (MIT).
"""
import compression.zstd as zstd
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import re
import unicodedata
import xml.etree.ElementTree as ET

from ..core.errors import BridgeError
from .models import Message
from .wire import parse_fields

MAX_PAYLOAD = 1048576
READABLE_PAYLOAD = 8 * MAX_PAYLOAD


def decode_payload(content: bytes | str | None, flag: int) -> bytes:
    """Return the raw payload, zstd-decompressed when flag is 4; output is capped at 1 MiB.

    Raises invalid_payload, payload_too_large, unsupported_compression or malformed_compression.
    """
    data = content.encode("utf-8") if isinstance(content, str) else content
    if data is None:
        data = b""
    if not isinstance(data, bytes):
        raise BridgeError("invalid_payload")
    if len(data) > MAX_PAYLOAD:
        raise BridgeError("payload_too_large")
    if flag == 0:
        return data
    if flag != 4:
        raise BridgeError("unsupported_compression")
    try:
        decoder = zstd.ZstdDecompressor(options={zstd.DecompressionParameter.window_log_max: 23})
        result = decoder.decompress(data, MAX_PAYLOAD + 1)
        if len(result) > MAX_PAYLOAD:
            raise BridgeError("payload_too_large")
        if not decoder.eof or decoder.unused_data:
            raise BridgeError("malformed_compression")
        return result
    except zstd.ZstdError:
        raise BridgeError("malformed_compression") from None


def readable_payload(content: bytes | str | None, flag: int) -> bytes | None:
    """The bytes that can still be read of a payload that decode_payload refuses, for a reader that only looks for
    texts in it. A payload over 1 MiB is given whole when it is not compressed; a zstd payload is given up to
    READABLE_PAYLOAD bytes of its content; a payload with another flag, or zstd data that cannot be read, is given
    as stored. None when the content is no text and no bytes.
    """
    data = content.encode("utf-8") if isinstance(content, str) else content
    if not isinstance(data, bytes):
        return None
    if flag == 4:
        try:
            decoder = zstd.ZstdDecompressor(options={zstd.DecompressionParameter.window_log_max: 23})
            return decoder.decompress(data, READABLE_PAYLOAD)
        except zstd.ZstdError:
            return data
    return data


def payload_text(data: bytes) -> str:
    """Decode strict UTF-8 without NUL; raises invalid_text_encoding or invalid_text_content."""
    try:
        text = data.decode("utf-8")
    except UnicodeError:
        raise BridgeError("invalid_text_encoding") from None
    if "\0" in text:
        raise BridgeError("invalid_text_content")
    return text


def parse_xml(data: bytes):
    """Parse untrusted XML with DOCTYPE and ENTITY refused, depth at most 32 and 4096 nodes.

    Raises payload_too_large, xml_declaration_denied, xml_structure_limit or malformed_xml.
    """
    if len(data) > MAX_PAYLOAD:
        raise BridgeError("payload_too_large")
    text = payload_text(data)
    if "<!doctype" in text.lower() or "<!entity" in text.lower():
        raise BridgeError("xml_declaration_denied")
    parser = ET.XMLPullParser(events=("start", "end"))
    depth = nodes = 0; root = None
    try:
        for offset in range(0, len(text), 4096):
            parser.feed(text[offset:offset + 4096])
            for event, element in parser.read_events():
                if event == "start":
                    depth += 1; nodes += 1
                    if root is None:
                        root = element
                    if depth > 32 or nodes > 4096:
                        raise BridgeError("xml_structure_limit")
                else:
                    depth -= 1
        parser.close()
        if root is None or depth:
            raise BridgeError("malformed_xml")
        return root
    except ET.ParseError:
        raise BridgeError("malformed_xml") from None


# Longest notice text read: a plain notice body, recall content, template, link text, pat title and the filled
# result. Longer values raise payload_too_large before any pattern runs on them.
MAX_NOTICE_TEXT = 4096
# Longest member nickname read from a template.
MAX_NICKNAME = 256
# Most leading "name:\n" lines removed from a group notice; a bound keeps stacked prefixes linear.
MAX_NOTICE_PREFIXES = 3
# Longest attribute section of an in-notice action link.
MAX_LINK_ATTRIBUTES = 1024
# A template placeholder is $name$; a link name is a word.
PLACEHOLDER = re.compile(r"\$(\w+)\$")
# Leading characters ignored when deciding whether a notice body is XML.
LEADING = "\ufeff \t\r\n"
# Markers of a WeChat XML envelope; readable notice text never contains them, nor leftover link markup.
ENVELOPE = re.compile(r"<(?:sysmsg|msg|appmsg|\?xml)\b|<!\[CDATA\[", re.I)
LINK_OPEN = "<_wc_custom_link_"
LINK_CLOSE = "</_wc_custom_link_>"
LEFTOVER_LINK = re.compile(r"</?_wc_custom_link_\b")


def _bounded(value: str | None, limit: int = MAX_NOTICE_TEXT) -> str:
    """The value, or "" for None; raises payload_too_large past limit characters."""
    value = value or ""
    if len(value) > limit:
        raise BridgeError("payload_too_large")
    return value


def _one_line(value: str) -> str:
    """The value as one line: control and line or paragraph separator characters become spaces, format characters
    (bidi, zero-width, all of category Cf) are dropped, and whitespace runs collapse to one space. Linear time.
    """
    cleaned = []
    for char in value:
        category = unicodedata.category(char)
        if category in ("Cc", "Zl", "Zp"):
            cleaned.append(" ")
        elif category != "Cf":
            cleaned.append(char)
    return " ".join("".join(cleaned).split())


def _looks_like_element(value: str) -> bool:
    """True when the value starts with "<" and ends with ">", so it may be markup; a linear check that fails closed."""
    return value.startswith("<") and value.endswith(">")


def _link_labels(text: str) -> str:
    """Replace each <_wc_custom_link_ ...>label</_wc_custom_link_> with its label in one left-to-right scan.

    WeChat marks an action inside a notice ("Re-edit", "Undo") this way. Attribute values are quote-aware, so a
    quoted ">" ends nothing. A link with no end, an attribute section past MAX_LINK_ATTRIBUTES or an open quote
    is left in place, and the caller refuses it as leftover link markup. Every step moves forward: linear time.
    """
    out, position = [], 0
    while (start := text.find(LINK_OPEN, position)) >= 0:
        cursor = start + len(LINK_OPEN)
        if cursor < len(text) and (text[cursor].isalnum() or text[cursor] == "_"):
            out.append(text[position:cursor]); position = cursor  # a longer tag name, not a link
            continue
        limit, quote, end = min(len(text), cursor + MAX_LINK_ATTRIBUTES), None, -1
        while cursor < limit:
            char = text[cursor]
            if quote:
                if char == quote:
                    quote = None
            elif char in "\"'":
                quote = char
            elif char == ">":
                end = cursor
                break
            cursor += 1
        close = text.find(LINK_CLOSE, end + 1) if end >= 0 else -1
        if close < 0:
            out.append(text[position:])
            return "".join(out)
        out.append(text[position:start]); out.append(text[end + 1:close])
        position = close + len(LINK_CLOSE)
    out.append(text[position:])
    return "".join(out)


def readable(text: str | None) -> str:
    """Notice text as one line (see _one_line) with in-notice action links reduced to their labels.

    The text can hold values that members chose (names, group names), so a line break in one never starts a line
    that looks like a second notice. Raises payload_too_large past MAX_NOTICE_TEXT characters, and
    unsupported_system_variant for an empty value, one that may be wholly an element, or one that still holds an XML
    envelope or link markup, so raw XML never becomes text. The checks run after cleaning, so a dropped format
    character cannot hide markup.
    """
    value = _one_line(_link_labels(_bounded(text)))
    if not value or _looks_like_element(value) or ENVELOPE.search(value) or LEFTOVER_LINK.search(value):
        raise BridgeError("unsupported_system_variant")
    return value


def _fill_template(content) -> tuple[str, bool]:
    """Fill a sysmsgtemplate's template from its link_list in one pass over the template.

    Every placeholder needs exactly one link of a known kind whose names are all present; anything else raises
    unsupported_system_template, so a name is never guessed. Each member value is made one line (see _one_line)
    before it is checked or used. Output is bounded by MAX_NOTICE_TEXT characters. Returns the text and whether it
    holds a member-chosen value, which is true when any placeholder was filled.
    """
    template = _bounded(content.findtext("template"))
    links = {}
    for link in content.findall("link_list/link"):
        name = link.get("name")
        links[name] = None if name in links else link
    values = {}
    for name in set(PLACEHOLDER.findall(template)):
        link = links.get(name)
        if link is None:
            raise BridgeError("unsupported_system_template")
        kind = link.get("type")
        if kind == "link_profile":
            names = [_one_line(_bounded(member.findtext("nickname"), MAX_NICKNAME)) for member in link.findall("memberlist/member")]
            if not names or not all(names) or any(_looks_like_element(n) for n in names):
                raise BridgeError("unsupported_system_template")
            separator = _bounded(link.findtext("separator")) or "、"
            if sum(map(len, names)) + len(separator) * (len(names) - 1) > MAX_NOTICE_TEXT:
                raise BridgeError("payload_too_large")
            values[name] = separator.join(names)
        elif kind == "link_plain":
            values[name] = readable(link.findtext("plain"))
        else:
            raise BridgeError("unsupported_system_template")
    pieces = PLACEHOLDER.split(template)
    # split alternates literal text and placeholder names: even indexes are literal, odd are names.
    size = sum(len(piece) if index % 2 == 0 else len(values[piece]) for index, piece in enumerate(pieces))
    if size > MAX_NOTICE_TEXT:
        raise BridgeError("payload_too_large")
    filled = "".join(piece if index % 2 == 0 else values[piece] for index, piece in enumerate(pieces))
    return readable(filled), bool(values)


def system_notice(data: bytes) -> tuple[str, bool]:
    """Readable text of an XML system notice (local_type 10000 body starting with "<") and its member_text flag.

    Supports recall notices (revokemsg) and filled templates (sysmsgtemplate). Recall text can name a member and
    cannot be split from WeChat's own words, so it is always marked. Raises unsupported_system_message for a root
    other than sysmsg, unsupported_system_type for any other sysmsg type, and the parse_xml codes.
    """
    root = parse_xml(data)
    if root.tag != "sysmsg":
        raise BridgeError("unsupported_system_message")
    kind = root.get("type")
    if kind == "revokemsg":
        return readable(root.findtext("revokemsg/content")), True
    if kind == "sysmsgtemplate":
        content = root.find("sysmsgtemplate/content_template")
        if content is None:
            raise BridgeError("unsupported_system_template")
        return _fill_template(content)
    raise BridgeError("unsupported_system_type")


def pat_text(title: str | None) -> str:
    """One line of pat text from the appmsg title, which WeChat renders and a member can extend with a pat suffix.

    The text is member-written in part, so it is never typed as a system notice. Control, format and line or
    paragraph separator characters become spaces or are dropped, and runs of spaces collapse. Raises
    payload_too_large past MAX_NOTICE_TEXT characters and unsupported_pat_variant for an empty value or one that
    holds markup.
    """
    value = _one_line(_bounded(title))
    if not value or _looks_like_element(value) or ENVELOPE.search(value) or LEFTOVER_LINK.search(value):
        raise BridgeError("unsupported_pat_variant")
    return value


def _is_username(head: str, username: str | None, shard_usernames) -> bool:
    """True when a "head:\\n" line names a source username: the conversation's own, a shard's, or one by shape."""
    if head == username or head in shard_usernames:
        return True
    return (bool(head) and not any(c.isspace() for c in head)
            and (head.startswith("wxid_") or head.endswith(("@chatroom", "@openim"))))


def notice_parts(text: str, kind: str, username: str | None, shard_usernames=()) -> tuple[str, bool]:
    """Readable one-line text of a local_type 10000 notice body and its member_text flag.

    In a group, at most MAX_NOTICE_PREFIXES leading "name:\\n" lines that name a source username are removed. An
    XML body is read by system_notice; XML behind any other prefix raises unsupported_system_prefix; plain text goes
    through readable. Plain text (for example a group rename) can hold member-chosen values that cannot be split
    from WeChat's own words, so it is always marked.
    """
    body = text.lstrip(LEADING)
    for _ in range(MAX_NOTICE_PREFIXES if kind == "group" else 0):
        head, sep, rest = body.partition(":\n")
        if not sep or not _is_username(head, username, shard_usernames):
            break
        body = rest.lstrip(LEADING)
    if body.startswith("<"):
        return system_notice(body.encode())
    if ENVELOPE.search(body):
        raise BridgeError("unsupported_system_prefix")
    return readable(body), True


def decode_message(row, source, identities) -> Message:
    """Decode one source row into a Message; never raises for bad content.

    Unsupported or malformed rows keep their identity and carry a status and diagnostic code with text=None.
    """
    conversation_id, username, kind = identities.conversation(source.database_id, source.table)
    raw_type = row.get("local_type")
    # A system notice (local_type 10000) is WeChat's, not a member's: it has no sender and no sender diagnostic.
    notice = raw_type == 10000
    sender = None if notice else identities.sender(source.database_id, row.get("real_sender_id"))
    codes = [] if notice or sender.status == "ok" else ["sender_" + sender.status]
    value = row.get("create_time"); unit = row.get("timestamp_unit")
    utc = None
    try:
        if type(value) is not int or unit not in ("seconds", "milliseconds"):
            raise BridgeError("invalid_timestamp")
        utc = (datetime(1970, 1, 1, tzinfo=UTC) + timedelta(microseconds=value * (1000000 if unit == "seconds" else 1000))).isoformat()
    except (OverflowError, ValueError, BridgeError):
        codes.append("invalid_timestamp")
    message = Message(identities.message_id(source), conversation_id, None if notice else sender.contact_id, str(value), str(unit), utc,
                      str(raw_type), "unsupported", None, source, "partial" if codes else "ok", tuple(codes))
    try:
        data = decode_payload(row.get("message_content"), row.get("WCDB_CT_message_content"))
        text = payload_text(data)
        if notice:
            text, member_text = notice_parts(text, kind, username, row.get("bridge_shard_usernames", ()))
        elif kind == "group" and ":\n" in text:
            prefix, rest = text.split(":\n", 1)
            if sender.status == "ok" and prefix == sender.source_username:
                text = rest; data = rest.encode()
            else:
                codes.append("sender_prefix_conflict")
        packed = row.get("packed_info_data")
        if packed:
            try:
                parse_fields(packed)
            except BridgeError as error:
                codes.append(error.code)
        base_type = raw_type & 0xffffffff if type(raw_type) is int else None
        if notice:
            # member_text: the text holds values that members chose, so it is never proof that WeChat wrote it.
            message = replace(message, type="system", text=text, member_text=member_text)
        elif raw_type == 1:
            message = replace(message, type="text", text=text)
        elif base_type == 3:
            root = parse_xml(data)
            if root.tag != "msg" or root.find("img") is None:
                raise BridgeError("unsupported_image_message")
            message = replace(message, type="image")
        elif base_type == 49:
            root = parse_xml(data)
            if root.tag != "msg" or root.find("appmsg") is None:
                raise BridgeError("unsupported_app_message")
            app = root.find("appmsg"); subtype = app.findtext("type")
            source_subtype = raw_type >> 32
            if source_subtype and subtype != str(source_subtype):
                raise BridgeError("appmsg_type_mismatch")
            if subtype == "57":
                from .replies import parse_reply
                message = replace(message, type="reply", text=app.findtext("title") or None)
                reply = parse_reply(message, data)
                message = replace(message, reply=reply)
                if reply is None or reply.resolution_status == "unsupported":
                    codes.append("reply_variant_unsupported")
            elif subtype == "62" and app.find("patinfo") is not None:
                # A pat: its own type with the member who sent it, never "system", because a member can
                # write part of the title. patinfo holds only usernames, so the rendered title is the text.
                message = replace(message, type="pat", text=pat_text(app.findtext("title")))
            elif subtype == "6":
                message = replace(message, type="file", text=app.findtext("title") or None)
            else:
                raise BridgeError("unsupported_app_message")
        else:
            raise BridgeError("unsupported_message_type")
        return replace(message, parse_status="partial" if codes else "ok", diagnostic_codes=tuple(codes))
    except BridgeError as error:
        codes.append(error.code)
        status = "unsupported" if error.code.startswith("unsupported_") else "malformed"
        return replace(message, text=None, parse_status=status, diagnostic_codes=tuple(codes))
