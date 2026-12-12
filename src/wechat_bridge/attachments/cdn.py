"""EXPERIMENTAL, DANGEROUS and UNTESTED: download a missing original from the Tencent CDN.

This option was never tested on a real WeChat account and may not work at all.
It is off by default. Only `wechat-bridge enable-cdn-download`, run by the person
in a terminal, turns it on, after it shows the risks and the person types an
exact phrase. No MCP tool, flag or environment variable turns it on.

When it is on, one download does this:

1. Reads the message XML of one image or file attachment from the local source,
   and stops when the original is already on this Mac (the same check as `fetch`).
2. Takes a download URL and an AES key from the XML. Only a field that already
   holds an absolute https URL is used; the bridge never builds a URL from an id.
3. Checks the URL: https only, a host under ALLOWED_HOST_SUFFIXES, no IP literal,
   no user information, no port other than 443.
4. Resolves the host once and refuses private, loopback, link-local, reserved and
   other non-global answers. The connection goes to that checked address only,
   with TLS verified against the host name, no proxy, no cookies and no redirects.
5. Reads at most a fixed number of bytes. Connect and each read have their own
   limits, and one total limit covers DNS, connect, TLS, headers and body.
6. Decrypts with AES-128-ECB and PKCS7 padding, then checks the size and MD5 from
   the XML when they are present.
7. Writes the result to a temporary 0600 file in the same folder, marks it with
   com.apple.quarantine, syncs it, then links it to its final name (or copies it
   to a new name on a volume without hard links). It never overwrites and refuses symlinks.

No result carries the URL, the host, the key or exception text.
"""
import base64
import binascii
import errno
from dataclasses import dataclass, field
import hashlib
import http.client
import io
import ipaddress
import os
from pathlib import Path
import re
import secrets
import socket
import ssl
import stat
import sys
import threading
import time
import urllib.request
from glob import escape as glob_escape
from urllib.parse import urlsplit, urlunsplit

from ..core.clock import now_utc
from ..core.config import Config, ensure_private_dir, read_private_json, reject_symlinks, write_private_json
from ..core.errors import BridgeError

STATE_FILE = "cdn-download.json"
DOWNLOAD_DIR = "cdn-downloads"
# The only host suffix: the iLink CDN host novac2c.cdn.weixin.qq.com sits under it.
ALLOWED_HOST_SUFFIXES = ("cdn.weixin.qq.com",)
CONNECT_TIMEOUT = 10
READ_TIMEOUT = 30
TOTAL_TIMEOUT = 120
MAX_CDN_BYTES = 67108864
MAX_URL_CHARACTERS = 4096
USER_AGENT = "wechat-bridge"
TEMPORARY_PREFIX = ".cdn-partial-"
TEMPORARY_PATTERN = re.compile(r"\.cdn-partial-[0-9a-f]{32}\.part")
STALE_PARTIAL_SECONDS = 600
QUARANTINE_ATTRIBUTE = "com.apple.quarantine"
# flags;download time in hex;agent. 0081 is the value that macOS itself writes when an app sets the
# quarantine properties with type LSQuarantineTypeOtherDownload; NSURL reads this value back with the
# agent name and the time. Apple does not document the flag bits.
QUARANTINE_FORMAT = "0081;{:08x};wechat-bridge;"

WARNING = ("DANGER: experimental CDN download. It was never tested on a real WeChat account and may not work. "
           "It sends requests from this Mac to Tencent servers, which may break the WeChat terms of use and "
           "put the account at risk. Turn it off with `wechat-bridge disable-cdn-download`.")
ENABLE_PHRASE = "I accept the risks of the untested CDN download"
RISKS = (
    "This option was never tested on a real WeChat account. It may not work at all.",
    "The URL and key format come from a different Tencent interface. The fields in your messages may not match it.",
    "Each download sends a request from this Mac to a Tencent server. Tencent can see your IP address, the time "
    "and which file was asked for.",
    "The WeChat terms of use forbid unauthorized third-party tools. Tencent may limit, log out or ban the account.",
    "While this option is on, an agent that uses the MCP server can start downloads without asking you each time.",
    "The bridge is no longer local-only while this option is on. Downloaded files come from the network: treat "
    "them as untrusted.",
    "Each download writes a new file to your disk. Delete the files when you are done with them.",
    "Turn the option off at any time with `wechat-bridge disable-cdn-download`.",
)

# Extensions kept from a file message; any other extension becomes .bin.
SAFE_EXTENSIONS = frozenset({
    "pdf", "txt", "md", "csv", "json", "rtf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "pages", "numbers",
    "key", "zip", "jpg", "jpeg", "png", "gif", "webp", "heic", "mp3", "m4a", "wav", "mp4", "mov"})
_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")


# --- On and off -------------------------------------------------------------------------------------------

def cdn_download_enabled(config: Config) -> bool:
    """True only after the person turned the option on; a missing or unreadable state file means off."""
    try:
        state = read_private_json(config.state_dir / STATE_FILE)
    except BridgeError:
        return False
    return state.get("version") == 1 and state.get("enabled") is True


def cdn_download_status(config: Config) -> dict:
    """Public state for status and results: on or off, never tested, and the warning."""
    return {"enabled": cdn_download_enabled(config), "tested": False, "warning": WARNING}


def enable_cdn_download(config: Config, *, stdin=None, stdout=None) -> dict:
    """Show the risks in a terminal and turn the option on only when the person types ENABLE_PHRASE.

    Raises cdn_enable_requires_terminal when stdin or stdout is not a terminal, and
    cdn_enable_cancelled when the typed line is not the exact phrase. There is no bypass.
    """
    stdin = sys.stdin if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    try:
        terminal = stdin.isatty() and stdout.isatty()
    except (AttributeError, OSError, ValueError):
        terminal = False
    if not terminal:
        raise BridgeError("cdn_enable_requires_terminal")
    lines = ["DANGER: experimental CDN download for missing originals.", ""]
    lines += [f"{number}. {risk}" for number, risk in enumerate(RISKS, 1)]
    lines += ["", "To turn it on, type this phrase exactly and press Return:", f"    {ENABLE_PHRASE}", "> "]
    stdout.write("\n".join(lines))
    stdout.flush()
    answer = stdin.readline()
    if answer.rstrip("\r\n") != ENABLE_PHRASE:
        raise BridgeError("cdn_enable_cancelled")
    write_private_json(config.state_dir / STATE_FILE, {"version": 1, "enabled": True, "enabled_at": now_utc()})
    return {"cdn_download": cdn_download_status(config)}


def disable_cdn_download(config: Config) -> dict:
    """Turn the option off; needs no confirmation."""
    write_private_json(config.state_dir / STATE_FILE, {"version": 1, "enabled": False})
    return {"cdn_download": cdn_download_status(config)}


# --- Fields from the message XML ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CdnFields:
    """What one download needs from the message XML. Nothing private appears in repr."""
    kind: str
    url: str = field(repr=False)
    key: bytes = field(repr=False)
    expected_size: int | None = None
    expected_md5: str | None = field(default=None, repr=False)
    extension: str | None = None


def decode_aes_key(text: str | None) -> bytes:
    """Return a 16-byte AES key from 32 hex characters, base64 of 16 bytes or base64 of 32 hex characters.

    Raises cdn_fields_missing for any other value.
    """
    if not isinstance(text, str):
        raise BridgeError("cdn_fields_missing")
    text = text.strip()
    if re.fullmatch(r"[0-9a-fA-F]{32}", text):
        return bytes.fromhex(text)
    if not re.fullmatch(r"[A-Za-z0-9+/_-]{16,64}={0,2}", text):
        raise BridgeError("cdn_fields_missing")
    for alphabet in (None, b"-_"):
        try:
            raw = base64.b64decode(text, altchars=alphabet, validate=True)
        except (binascii.Error, ValueError):
            continue
        if len(raw) == 16:
            return raw
        if len(raw) == 32 and re.fullmatch(rb"[0-9a-fA-F]{32}", raw):
            return bytes.fromhex(raw.decode("ascii"))
    raise BridgeError("cdn_fields_missing")


def _size(value) -> int | None:
    if value is None or not re.fullmatch(r"[0-9]{1,12}", value.strip()):
        return None
    return int(value.strip())


def _md5(value) -> str | None:
    return value.strip().lower() if value and re.fullmatch(r"[0-9a-fA-F]{32}", value.strip()) else None


def _url(value) -> str | None:
    # A bare file id (no scheme) is not a download URL; the bridge never builds one from it.
    value = (value or "").strip()
    return value if "://" in value else None


def parse_cdn_fields(data: bytes, kind: str) -> CdnFields:
    """Take the download URL, key, size and MD5 of one image or file message from its XML.

    A group message may start with a "sender:\\n" prefix; it is dropped first. Raises
    cdn_fields_missing when the XML has no absolute URL or no usable key, and
    unsupported_attachment_kind for any other kind.
    """
    from ..adapters.messages import parse_xml
    if kind not in ("image", "file"):
        raise BridgeError("unsupported_attachment_kind")
    if isinstance(data, bytes) and not data.lstrip().startswith(b"<") and b":\n" in data:
        data = data.split(b":\n", 1)[1]
    try:
        root = parse_xml(data)
    except BridgeError:
        raise BridgeError("cdn_fields_missing") from None
    if root.tag != "msg":
        raise BridgeError("cdn_fields_missing")
    if kind == "image":
        img = root.find("img")
        if img is None:
            raise BridgeError("cdn_fields_missing")
        # The full-size original first, then the middle size; the thumbnail is never used.
        for url_name, size_name in (("cdnbigimgurl", "hdlength"), ("cdnmidimgurl", "length")):
            url = _url(img.get(url_name))
            if url:
                return CdnFields("image", url, decode_aes_key(img.get("aeskey")),
                                 _size(img.get(size_name)), _md5(img.get("md5")))
        raise BridgeError("cdn_fields_missing")
    app = root.find("appmsg")
    attach = app.find("appattach") if app is not None else None
    if attach is None:
        raise BridgeError("cdn_fields_missing")
    url = _url(attach.findtext("cdnattachurl"))
    if not url:
        raise BridgeError("cdn_fields_missing")
    extension = (attach.findtext("fileext") or "").strip().lower()
    return CdnFields("file", url, decode_aes_key(attach.findtext("aeskey")), _size(attach.findtext("totallen")),
                     _md5(app.findtext("md5") or attach.findtext("md5")),
                     extension if extension in SAFE_EXTENSIONS else None)


# --- URL and address checks ---------------------------------------------------------------------------------

def check_url(url: str) -> tuple[str, str]:
    """Return (host, rebuilt URL) for an allowed https URL; raises cdn_url_refused otherwise.

    Refuses control characters, whitespace and non-ASCII text, any scheme but https,
    user information, IP literals, numeric hosts, ports other than 443 and hosts
    outside ALLOWED_HOST_SUFFIXES. The URL is rebuilt from the parsed parts.
    """
    if not isinstance(url, str) or not url or len(url) > MAX_URL_CHARACTERS:
        raise BridgeError("cdn_url_refused")
    if any(ord(c) <= 0x20 or ord(c) >= 0x7f for c in url) or "\\" in url:
        raise BridgeError("cdn_url_refused")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise BridgeError("cdn_url_refused") from None
    if parts.scheme.lower() != "https" or "@" in parts.netloc or "[" in parts.netloc:
        raise BridgeError("cdn_url_refused")
    if parts.username is not None or parts.password is not None or port not in (None, 443):
        raise BridgeError("cdn_url_refused")
    host = (parts.hostname or "").lower()
    try:
        ipaddress.ip_address(host)
        raise BridgeError("cdn_url_refused")
    except ValueError:
        pass
    # The last label must be letters, so 127.1, 0x7f.1 and other numeric forms never pass.
    if not _HOST.fullmatch(host) or len(host) > 253:
        raise BridgeError("cdn_url_refused")
    if not any(host == suffix or host.endswith("." + suffix) for suffix in ALLOWED_HOST_SUFFIXES):
        raise BridgeError("cdn_url_refused")
    return host, urlunsplit(("https", host, parts.path or "/", parts.query, ""))


def _address_allowed(text: str) -> bool:
    try:
        address = ipaddress.ip_address(text.split("%", 1)[0])
    except ValueError:
        return False
    if address.version == 6 and (address.ipv4_mapped or address.sixtofour or address.teredo):
        return False
    return address.is_global and not (address.is_private or address.is_loopback or address.is_link_local
                                      or address.is_multicast or address.is_reserved or address.is_unspecified)


def _remaining(deadline: float, clock) -> float:
    """Seconds left before the total deadline; raises cdn_request_failed when none are left."""
    left = deadline - clock()
    if left <= 0:
        raise BridgeError("cdn_request_failed")
    return left


def resolve_pinned(host: str, resolver=None, *, timeout: float | None = None) -> str:
    """Resolve host once and return one checked address to pin for the connection.

    Every answer must be a global address; one private, loopback, link-local,
    multicast, reserved, unspecified or mapped answer refuses the whole host.
    With timeout, the lookup runs in a daemon thread and a lookup that is still
    running after timeout seconds fails. Raises cdn_url_refused for a refused
    answer and cdn_request_failed when DNS fails or runs out of time.
    """
    resolver = socket.getaddrinfo if resolver is None else resolver
    outcome = {}

    def lookup():
        try:
            outcome["answers"] = resolver(host, 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
        except BaseException as error:  # handed to the caller below
            outcome["error"] = error
    if timeout is None:
        lookup()
    else:
        # getaddrinfo has no timeout of its own; a stalled lookup is left behind, never waited for.
        thread = threading.Thread(target=lookup, name="wechat-bridge-cdn-dns", daemon=True)
        thread.start()
        thread.join(timeout)
        if thread.is_alive():
            raise BridgeError("cdn_request_failed")
    error = outcome.get("error")
    if isinstance(error, (OSError, UnicodeError)):
        raise BridgeError("cdn_request_failed") from None
    if error is not None:
        raise error
    answers = outcome.get("answers") or []
    addresses = [answer[4][0] for answer in answers[:32] if answer and len(answer) > 4 and answer[4]]
    if not addresses:
        raise BridgeError("cdn_request_failed")
    if not all(isinstance(a, str) and _address_allowed(a) for a in addresses):
        raise BridgeError("cdn_url_refused")
    return addresses[0].split("%", 1)[0]


# --- The request --------------------------------------------------------------------------------------------

class _DeadlineSocket:
    """The TLS socket as http.client sees it: every send and receive first checks the total deadline.

    Each call sets the socket timeout to the smaller of READ_TIMEOUT and the time
    left, so a server that sends headers or body one byte at a time still stops at
    the deadline. A spent deadline raises socket.timeout, which fetch maps to
    cdn_request_failed.
    """
    def __init__(self, sock, deadline, clock):
        self._sock, self._deadline, self._clock = sock, deadline, clock
        # Like socket.makefile: urllib closes the connection's socket right after the
        # headers, so the real socket closes only once the response reader is closed too.
        self._readers, self._close_requested = 0, False

    def _arm(self):
        left = self._deadline - self._clock()
        if left <= 0:
            raise socket.timeout("total time limit")
        self._sock.settimeout(min(READ_TIMEOUT, left))

    def sendall(self, data):
        self._arm()
        return self._sock.sendall(data)

    def recv_into(self, buffer, nbytes=0):
        self._arm()
        return self._sock.recv_into(buffer, nbytes)

    def makefile(self, mode="rb", *args, **kwargs):
        if mode != "rb":
            raise ValueError("read-only")
        self._readers += 1
        return io.BufferedReader(_DeadlineReader(self))

    def _reader_closed(self):
        self._readers -= 1
        if self._close_requested and self._readers <= 0:
            self._sock.close()

    def close(self):
        self._close_requested = True
        if self._readers <= 0:
            self._sock.close()


class _DeadlineReader(io.RawIOBase):
    """Raw reader over _DeadlineSocket; closing it leaves the socket to the connection."""
    def __init__(self, sock):
        super().__init__()
        self._deadline_sock = sock

    def readable(self):
        return True

    def close(self):
        if not self.closed:
            self._deadline_sock._reader_closed()
        super().close()

    def readinto(self, buffer):
        return self._deadline_sock.recv_into(buffer)


class _PinnedConnection(http.client.HTTPSConnection):
    """HTTPS connection that dials only the checked address and verifies TLS against the host name.

    Connect, the TLS handshake and every later read and write fit inside the total deadline.
    """
    def __init__(self, host, *, address, connect, deadline, clock, **kwargs):
        super().__init__(host, **kwargs)
        self._pinned_address, self._connect = address, connect
        self._deadline, self._clock = deadline, clock

    def connect(self):
        left = _remaining(self._deadline, self._clock)
        sock = self._connect((self._pinned_address, 443), min(CONNECT_TIMEOUT, left))
        try:
            # One timeout covers the whole handshake call, so it too ends by the deadline.
            sock.settimeout(min(READ_TIMEOUT, _remaining(self._deadline, self._clock)))
            tls = self._context.wrap_socket(sock, server_hostname=self.host, do_handshake_on_connect=False)
            tls.do_handshake()
            self.sock = _DeadlineSocket(tls, self._deadline, self._clock)
        except BaseException:
            sock.close()
            raise


class _PinnedHandler(urllib.request.HTTPSHandler):
    """The only handler in the opener: https to one host, through _PinnedConnection."""
    def __init__(self, host, address, connect, context, deadline=None, clock=time.monotonic):
        super().__init__(context=context)
        self._host, self._address, self._connect, self._pinned_context = host, address, connect, context
        self._deadline = clock() + TOTAL_TIMEOUT if deadline is None else deadline
        self._clock = clock

    def https_open(self, request):
        if request.host != self._host or request.has_proxy():
            raise BridgeError("cdn_url_refused")
        address, connect, deadline, clock = self._address, self._connect, self._deadline, self._clock

        def connection(host, **kwargs):
            return _PinnedConnection(host, address=address, connect=connect, deadline=deadline, clock=clock, **kwargs)
        return self.do_open(connection, request, context=self._pinned_context)


def _opener(host, address, connect, context, deadline=None, clock=time.monotonic):
    """An opener with one pinned https handler: no proxy, no redirect, no cookie and no other scheme handler."""
    opener = urllib.request.OpenerDirector()
    opener.add_handler(_PinnedHandler(host, address, connect, context, deadline, clock))
    return opener


def fetch(url: str, *, max_bytes: int = MAX_CDN_BYTES, resolver=None, connect=None, context=None,
          clock=time.monotonic) -> bytes:
    """GET one checked URL through a pinned connection and return at most max_bytes of body.

    One TOTAL_TIMEOUT deadline, taken before DNS, covers DNS, connect, the TLS
    handshake, the request, the response headers and the body. Raises
    cdn_url_refused (URL or DNS answer refused), cdn_too_large (declared or read
    size above max_bytes) or cdn_request_failed (DNS, connection, TLS, a status
    other than 200, a redirect, a content encoding, or a time limit).
    """
    host, url = check_url(url)
    deadline = clock() + TOTAL_TIMEOUT
    address = resolve_pinned(host, resolver, timeout=_remaining(deadline, clock))
    _remaining(deadline, clock)
    connect = socket.create_connection if connect is None else connect
    opener = _opener(host, address, connect, context or ssl.create_default_context(), deadline, clock)
    request = urllib.request.Request(url, method="GET", headers={
        "User-Agent": USER_AGENT, "Accept-Encoding": "identity", "Connection": "close"})
    try:
        response = opener.open(request, timeout=min(READ_TIMEOUT, _remaining(deadline, clock)))
        if response is None:
            raise BridgeError("cdn_request_failed")
        with response:
            # Without a redirect handler a 3xx arrives here and is refused like any other non-200.
            if response.status != 200 or response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise BridgeError("cdn_request_failed")
            declared = response.headers.get("Content-Length")
            if declared is not None:
                if not re.fullmatch(r"[0-9]{1,20}", declared.strip()):
                    raise BridgeError("cdn_request_failed")
                if int(declared) > max_bytes:
                    raise BridgeError("cdn_too_large")
            chunks, size = [], 0
            # read1 returns after one socket read; _DeadlineSocket also checks the deadline on each read.
            while chunk := response.read1(65536):
                size += len(chunk)
                if size > max_bytes:
                    raise BridgeError("cdn_too_large")
                _remaining(deadline, clock)
                chunks.append(chunk)
            return b"".join(chunks)
    except BridgeError:
        raise
    except (OSError, http.client.HTTPException, ValueError):
        # URLError, socket timeouts and ssl.SSLError are OSError subclasses; no text leaves.
        raise BridgeError("cdn_request_failed") from None


# --- Decrypt, verify, write ---------------------------------------------------------------------------------

def decrypt(data: bytes, key: bytes) -> bytes:
    """AES-128-ECB with PKCS7 padding; raises cdn_decrypt_failed for a bad length, key or padding."""
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    if len(key) != 16 or not data or len(data) % 16:
        raise BridgeError("cdn_decrypt_failed")
    try:
        decryptor = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
        padded = decryptor.update(data) + decryptor.finalize()
        unpadder = padding.PKCS7(128).unpadder()
        return unpadder.update(padded) + unpadder.finalize()
    except ValueError:
        raise BridgeError("cdn_decrypt_failed") from None


def verify(plain: bytes, fields: CdnFields) -> str:
    """Check the size and MD5 from the XML when present; return the verification basis.

    Raises cdn_decrypt_failed on a mismatch, so a wrong file is never written.
    """
    if fields.expected_size is not None and len(plain) != fields.expected_size:
        raise BridgeError("cdn_decrypt_failed")
    if fields.expected_md5 is not None and hashlib.md5(plain).hexdigest() != fields.expected_md5:
        raise BridgeError("cdn_decrypt_failed")
    basis = [name for name, value in (("md5", fields.expected_md5), ("size", fields.expected_size)) if value is not None]
    return "_and_".join(basis) if basis else "padding_only"


def _image_extension(data: bytes) -> str:
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data.startswith(b"wxgf"):
        return "wxgf"
    return "bin"


_fsetxattr = None


def set_quarantine(fd: int, *, now=time.time) -> None:
    """Mark an open file as downloaded from the network (com.apple.quarantine); raises OSError on failure.

    Uses fsetxattr on the descriptor, so the mark lands on the file that was written, never on a path.
    """
    global _fsetxattr
    if sys.platform != "darwin":
        raise OSError(errno.ENOTSUP, "quarantine needs macOS")
    if _fsetxattr is None:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        function = libc.fsetxattr
        function.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32,
                             ctypes.c_int)
        function.restype = ctypes.c_int
        _fsetxattr = function
    value = QUARANTINE_FORMAT.format(int(now())).encode("ascii")
    if _fsetxattr(fd, QUARANTINE_ATTRIBUTE.encode("ascii"), value, len(value), 0, 0) != 0:
        import ctypes
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


# Errors that mean "this volume cannot do it", not "something is wrong": a missing hard link or extended
# attribute support (FAT, exFAT, some network shares). Any other error still fails the write.
_UNSUPPORTED = frozenset({errno.ENOTSUP, errno.EOPNOTSUPP, errno.EPERM, errno.EXDEV, errno.EMLINK, errno.ENOSYS})
_ACTIVE_TEMPORARY = set()  # names of temporary files that this process writes now; never removed as stale
_ACTIVE_LOCK = threading.Lock()


def _mark(fd: int) -> bool:
    """Set the quarantine mark; False when the volume cannot hold extended attributes, OSError otherwise."""
    try:
        set_quarantine(fd)
    except OSError as error:
        if error.errno in (errno.ENOTSUP, errno.EOPNOTSUPP):
            return False
        raise
    return True


def remove_stale_partials(folder: int, *, now=time.time) -> int:
    """Remove temporary files that an earlier, crashed download left in one folder; return how many.

    Only a name of the exact TEMPORARY_PATTERN form, a regular file (never a symlink), owned by this user,
    last changed more than STALE_PARTIAL_SECONDS ago and not written by this process now. Errors are ignored:
    a leftover never blocks a download, because its name is outside the "<attachment_id>.*" pattern.
    """
    removed = 0
    try:
        entries = [entry.name for entry in os.scandir(folder)]
    except OSError:
        return 0
    with _ACTIVE_LOCK:
        active = set(_ACTIVE_TEMPORARY)
    for entry in entries:
        if not TEMPORARY_PATTERN.fullmatch(entry) or entry in active:
            continue
        try:
            info = os.stat(entry, dir_fd=folder, follow_symlinks=False)
            if (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                    and now() - info.st_mtime > STALE_PARTIAL_SECONDS):
                os.unlink(entry, dir_fd=folder)
                removed += 1
        except OSError:
            continue
    return removed


def _copy_to_new_name(source: int, folder: int, name: str, size: int) -> bool:
    """Fallback for a volume without hard links: create name with O_EXCL and copy the synced temporary file.

    Returns whether the quarantine mark was set. The mark is set before the first byte, so the name never
    holds data without it when the volume supports it. On a failure after the create, the new file is removed
    only when it is still the file that this call created. Raises cdn_output_exists or OSError.
    """
    try:
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=folder)
    except FileExistsError:
        raise BridgeError("cdn_output_exists") from None
    created = os.fstat(fd)
    try:
        os.fchmod(fd, 0o600)
        marked = _mark(fd)
        offset = 0
        while offset < size:
            chunk = os.pread(source, min(1048576, size - offset), offset)
            if not chunk:
                raise OSError(errno.EIO, "short read")
            view = memoryview(chunk)
            while view:
                view = view[os.write(fd, view):]
            offset += len(chunk)
        os.fsync(fd)
    except BaseException:
        try:
            now = os.stat(name, dir_fd=folder, follow_symlinks=False)
            if (now.st_dev, now.st_ino) == (created.st_dev, created.st_ino):
                os.unlink(name, dir_fd=folder)
        except OSError:
            pass
        raise
    finally:
        os.close(fd)
    return marked


def write_download(directory: Path, name: str, data: bytes) -> tuple[str, bool]:
    """Write data as a new 0600 file in an existing directory; return (name, quarantine mark set).

    Never overwrites and never follows a symlink. The bytes go to a new hidden temporary file in the same
    directory (O_EXCL, O_NOFOLLOW), which gets the com.apple.quarantine mark, is synced and is then
    hard-linked to name; link refuses an existing name, a symlink included, so the file at name is complete or
    absent. On a volume without hard links, name is created with O_EXCL and the synced bytes are copied into
    it; a crash during that copy can leave a partial file at name. On a volume without extended attributes
    the file is written without the mark and the second value is False. The temporary name is removed in
    every case, and stale temporary files of crashed downloads are removed first (remove_stale_partials).
    Raises cdn_output_refused (the folder or a parent is a symlink, or it is not a folder),
    cdn_output_exists (a file with that name exists) or cdn_write_failed.
    """
    if "/" in name or name in ("", ".", "..") or name.startswith(TEMPORARY_PREFIX):
        raise BridgeError("cdn_output_refused")
    reject_symlinks(directory, "cdn_output_refused")
    try:
        folder = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise BridgeError("cdn_output_refused") from None
    try:
        remove_stale_partials(folder)
        # A hidden name outside the "<attachment_id>.*" pattern: a leftover never blocks a later download.
        temporary = TEMPORARY_PREFIX + secrets.token_hex(16) + ".part"
        with _ACTIVE_LOCK:
            _ACTIVE_TEMPORARY.add(temporary)
        fd = None
        try:
            try:
                fd = os.open(temporary, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600,
                             dir_fd=folder)
            except OSError:
                raise BridgeError("cdn_write_failed") from None
            os.fchmod(fd, 0o600)
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError(errno.EINVAL, "not a regular file")
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
            marked = _mark(fd)
            os.fsync(fd)
            try:
                os.link(temporary, name, src_dir_fd=folder, dst_dir_fd=folder, follow_symlinks=False)
            except FileExistsError:
                raise BridgeError("cdn_output_exists") from None
            except OSError as error:
                if error.errno not in _UNSUPPORTED:
                    raise
                marked = _copy_to_new_name(fd, folder, name, len(data))
        except OSError:
            raise BridgeError("cdn_write_failed") from None
        finally:
            if fd is not None:
                # Clear fd first: a close that raises must not be followed by a second close.
                done, fd = fd, None
                try:
                    os.close(done)
                except OSError:
                    pass
            try:
                os.unlink(temporary, dir_fd=folder)
            except OSError:
                pass
            with _ACTIVE_LOCK:
                _ACTIVE_TEMPORARY.discard(temporary)
        try:
            os.fsync(folder)  # the new name survives a crash; the file itself is complete already
        except OSError:
            pass
    finally:
        os.close(folder)
    return name, marked


def write_new_file(directory: Path, name: str, data: bytes) -> str:
    """write_download without the quarantine flag: return the name of the new file."""
    return write_download(directory, name, data)[0]


# --- One download -------------------------------------------------------------------------------------------

def require_missing_original(config: Config, ref) -> None:
    """Refuse a request for an original that is already on this Mac; the check reads no network.

    resolve_attachment reads the mapped file, as `fetch` does. When the mapping names a path, the call goes
    on only when no file is there (not_local): a verified original, one too large to hash, and a file that
    does not match its mapping (for example one that WeChat is still writing) all stop the call with
    attachment_already_local. A reference without a path cannot be checked on disk and goes on. A
    thumbnail reference says nothing about its original, so it is refused with unsupported_representation.
    """
    from .resolver import resolve_attachment
    if ref.representation != "original":
        raise BridgeError("unsupported_representation")
    try:
        with resolve_attachment(ref, config, decode=False) as result:
            availability = result.availability
    except BridgeError as error:
        if error.code != "content_too_large":
            raise
        availability = "original_available"
    if ref.relative_path is not None and availability != "not_local":
        raise BridgeError("attachment_already_local")


def download(config: Config, attachment_id: str, *, source, output_dir: Path | None = None, fetcher=None) -> dict:
    """Download, decrypt, verify and save one attachment from the CDN; the result carries the warning.

    source(config, attachment_id) returns (AttachmentRef, decoded message payload bytes);
    ToolService.cdn_download passes LiveRepository.message_payload. Without output_dir the file goes to the private
    cdn-downloads folder of the state directory. An earlier download of the same id
    stops the call before the network, and so does an original that is already on this Mac.
    Raises cdn_download_disabled first when the option is off, then cdn_fields_missing,
    cdn_url_refused, cdn_output_refused, cdn_output_exists, unsupported_representation (a
    thumbnail reference), attachment_already_local, cdn_request_failed, cdn_too_large, cdn_decrypt_failed or
    cdn_write_failed.
    """
    if not cdn_download_enabled(config):
        raise BridgeError("cdn_download_disabled")
    ref, data = source(config, attachment_id)
    fields = parse_cdn_fields(data, ref.kind)
    check_url(fields.url)
    if output_dir is None:
        directory = config.state_dir / DOWNLOAD_DIR
        ensure_private_dir(directory)
        folder = "state_cdn_downloads"
    else:
        directory = Path(output_dir).expanduser().absolute()
        folder = "output"
    reject_symlinks(directory, "cdn_output_refused")
    if not directory.is_dir():
        raise BridgeError("cdn_output_refused")
    # The image extension is known only after decrypt, so any earlier download of this id stops the request.
    if any(directory.glob(glob_escape(ref.attachment_id) + ".*")):
        raise BridgeError("cdn_output_exists")
    require_missing_original(config, ref)
    budget = MAX_CDN_BYTES if fields.expected_size is None else min(MAX_CDN_BYTES, fields.expected_size + 16)
    # Read the state again right before the network: a disable in between stops the request.
    if not cdn_download_enabled(config):
        raise BridgeError("cdn_download_disabled")
    encrypted = (fetch if fetcher is None else fetcher)(fields.url, max_bytes=budget)
    if len(encrypted) > budget:
        raise BridgeError("cdn_too_large")
    plain = decrypt(encrypted, fields.key)
    basis = verify(plain, fields)
    extension = _image_extension(plain) if ref.kind == "image" else fields.extension or "bin"
    name, marked = write_download(directory, f"{ref.attachment_id}.{extension}", plain)
    return {"status": "downloaded", "attachment_id": ref.attachment_id, "message_id": ref.message_id,
            "kind": ref.kind, "folder": folder, "file_name": name, "size": len(plain),
            "sha256": hashlib.sha256(plain).hexdigest(), "verification_basis": basis,
            "quarantine": marked, "tested": False, "warning": WARNING}
