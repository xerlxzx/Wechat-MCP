"""A cursor in the v0.2.0 archive format, signed the way v0.2.0 signed it, for the cursor_expired checks."""
import base64
import hmac
import json


def v1_cursor(key, generation, bound, last):
    """The token v0.2.0 returned as next_cursor: {"v": 1, "g", "b", "last"} plus HMAC-SHA256 (wechat-cursor-v1)."""
    raw = json.dumps({"v": 1, "g": generation, "b": bound, "last": last}, separators=(",", ":")).encode()
    signature = hmac.digest(key, b"wechat-cursor-v1\0" + raw, "sha256")
    return base64.urlsafe_b64encode(raw + signature).decode().rstrip("=")
