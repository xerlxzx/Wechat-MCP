"""The experimental CDN download: off by default, terminal-only enable, and every network guard.

No test reaches the network. An autouse fixture makes DNS and socket connects fail,
so a missed mock fails the test instead of sending a request.
"""
import errno
import hashlib
import io
import json
import os
import secrets
import socket
import stat
import time

import pytest
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from wechat_bridge.attachments import cdn
from wechat_bridge.core.errors import BridgeError

KEY = bytes(range(16))
HOST = "media.cdn.weixin.qq.com"
URL = f"https://{HOST}/c2c/download?encrypted_query_param=synthetic-token"
PUBLIC = "1.1.1.1"  # Only ever passed to the fake connect below.
ATTACHMENT = "attachment_" + "a" * 64
MESSAGE = "message_" + "b" * 64


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Fail closed: real DNS and real connects raise inside every test of this module."""
    def refuse(*args, **kwargs):
        raise AssertionError("a real network call was attempted")
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)


@pytest.fixture
def config(tmp_path, source_root):
    from wechat_bridge.core.config import create_config
    return create_config(tmp_path / "state", source_root)


def code_of(call):
    with pytest.raises(BridgeError) as caught:
        call()
    return caught.value.code


def encrypt(plain, key=KEY):
    padder = padding.PKCS7(128).padder()
    data = padder.update(plain) + padder.finalize()
    encryptor = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return encryptor.update(data) + encryptor.finalize()


def image_xml(url=URL, *, key=KEY.hex(), md5=None, length=None, field="cdnbigimgurl", prefix=b""):
    attributes = f'aeskey="{key}" {field}="{url}"'
    if md5:
        attributes += f' md5="{md5}"'
    if length is not None:
        attributes += f' {"hdlength" if field == "cdnbigimgurl" else "length"}="{length}"'
    return prefix + f"<msg><img {attributes} /></msg>".encode()


def file_xml(url=URL, *, key=KEY.hex(), md5=None, size=None, ext="pdf"):
    attach = f"<cdnattachurl>{url}</cdnattachurl><aeskey>{key}</aeskey><fileext>{ext}</fileext>"
    if size is not None:
        attach += f"<totallen>{size}</totallen>"
    md5_element = f"<md5>{md5}</md5>" if md5 else ""
    return f"<msg><appmsg><type>6</type><title>report.pdf</title>{md5_element}<appattach>{attach}</appattach></appmsg></msg>".encode()


# A mapped original that is not on disk: the state the CDN download is for.
IMAGE_PATH = "msg/attach/" + "0" * 32 + "/2023-11/Img/" + "c" * 32 + ".dat"
FILE_PATH = "msg/file/2023-11/report.pdf"


def ref_for(attachment_id, kind="image", **changes):
    from wechat_bridge.attachments.models import AttachmentRef
    fields = {"relative_path": IMAGE_PATH if kind == "image" else FILE_PATH,
              "mapping_provenance": "resource_layout" if kind == "image" else "resource_hardlink"} | changes
    return AttachmentRef(attachment_id, MESSAGE, kind, **fields)


def source_for(xml, kind="image", **changes):
    calls = []

    def source(config, attachment_id):
        calls.append(attachment_id)
        return ref_for(attachment_id, kind, **changes), xml
    source.calls = calls
    return source


class Fetcher:
    def __init__(self, body=b""):
        self.body, self.calls = body, []

    def __call__(self, url, *, max_bytes):
        self.calls.append((url, max_bytes))
        return self.body


def enable(config):
    from wechat_bridge.core.config import write_private_json
    write_private_json(config.state_dir / cdn.STATE_FILE, {"version": 1, "enabled": True})


# --- On and off --------------------------------------------------------------------------------------------

class Terminal(io.StringIO):
    def __init__(self, text="", tty=True):
        super().__init__(text)
        self.tty = tty

    def isatty(self):
        return self.tty


def test_option_is_off_by_default_and_a_download_stops_before_any_read(config):
    assert cdn.cdn_download_status(config) == {"enabled": False, "tested": False, "warning": cdn.WARNING}
    source, fetcher = source_for(image_xml()), Fetcher()
    assert code_of(lambda: cdn.download(config, ATTACHMENT, source=source, fetcher=fetcher)) == "cdn_download_disabled"
    assert source.calls == [] and fetcher.calls == []


@pytest.mark.parametrize("stdin_tty, stdout_tty", [(False, True), (True, False), (False, False)])
def test_enable_refuses_without_a_terminal(config, stdin_tty, stdout_tty):
    stdin, stdout = Terminal(cdn.ENABLE_PHRASE + "\n", stdin_tty), Terminal(tty=stdout_tty)
    assert code_of(lambda: cdn.enable_cdn_download(config, stdin=stdin, stdout=stdout)) == "cdn_enable_requires_terminal"
    assert stdout.getvalue() == "" and not cdn.cdn_download_enabled(config)


@pytest.mark.parametrize("answer", ["", "yes\n", cdn.ENABLE_PHRASE.lower() + "\n", " " + cdn.ENABLE_PHRASE + "\n",
                                    cdn.ENABLE_PHRASE + ".\n"])
def test_enable_needs_the_exact_phrase(config, answer):
    stdout = Terminal()
    assert code_of(lambda: cdn.enable_cdn_download(config, stdin=Terminal(answer), stdout=stdout)) == "cdn_enable_cancelled"
    assert not cdn.cdn_download_enabled(config)


def test_enable_shows_every_risk_then_turns_on_and_disable_needs_no_confirmation(config):
    stdout = Terminal()
    result = cdn.enable_cdn_download(config, stdin=Terminal(cdn.ENABLE_PHRASE + "\n"), stdout=stdout)
    shown = stdout.getvalue()
    assert all(risk in shown for risk in cdn.RISKS) and "never tested" in shown and cdn.ENABLE_PHRASE in shown
    assert result == {"cdn_download": {"enabled": True, "tested": False, "warning": cdn.WARNING}}
    state = config.state_dir / cdn.STATE_FILE
    assert stat.S_IMODE(state.stat().st_mode) == 0o600
    assert cdn.disable_cdn_download(config)["cdn_download"]["enabled"] is False
    assert not cdn.cdn_download_enabled(config)


@pytest.mark.parametrize("content", ['{"version": 1, "enabled": "true"}', '{"version": 2, "enabled": true}',
                                     '[true]', 'not json'])
def test_a_malformed_state_file_reads_as_off(config, content):
    path = config.state_dir / cdn.STATE_FILE
    path.write_text(content)
    path.chmod(0o600)
    assert not cdn.cdn_download_enabled(config)


def test_a_group_readable_state_file_reads_as_off(config):
    enable(config)
    (config.state_dir / cdn.STATE_FILE).chmod(0o644)
    assert not cdn.cdn_download_enabled(config)


def test_cli_enable_refuses_under_a_pipe_and_has_no_bypass_flag(config, capsys, monkeypatch):
    from wechat_bridge.cli import build_parser, main
    monkeypatch.setattr("sys.stdin", Terminal(cdn.ENABLE_PHRASE + "\n", tty=False))
    assert main(["--state-dir", str(config.state_dir), "enable-cdn-download"]) == 2
    assert json.loads(capsys.readouterr().out) == {"error": "cdn_enable_requires_terminal", "next_action": "ask_user"}
    assert not cdn.cdn_download_enabled(config)
    with pytest.raises(SystemExit):
        build_parser().parse_args(["enable-cdn-download", "--yes"])
    assert main(["--state-dir", str(config.state_dir), "disable-cdn-download"]) == 0
    assert json.loads(capsys.readouterr().out)["cdn_download"]["enabled"] is False


def test_cli_download_error_carries_the_warning(config, capsys):
    from wechat_bridge.cli import main
    assert main(["--state-dir", str(config.state_dir), "cdn-download", ATTACHMENT]) == 2
    assert json.loads(capsys.readouterr().out) == {"error": "cdn_download_disabled", "next_action": "ask_user",
                                                   "warning": cdn.WARNING}


# --- Fields from crafted XML --------------------------------------------------------------------------------

def test_image_fields_prefer_the_original_and_drop_a_group_prefix():
    xml = b'synthetic-sender:\n<msg><img aeskey="' + KEY.hex().encode() + b'" cdnmidimgurl="https://mid.cdn.weixin.qq.com/m" length="7" ' \
          b'cdnbigimgurl="' + URL.encode() + b'" hdlength="9" md5="' + b"A" * 32 + b'" cdnthumburl="https://t.cdn.weixin.qq.com/t" /></msg>'
    fields = cdn.parse_cdn_fields(xml, "image")
    assert (fields.url, fields.key, fields.expected_size, fields.expected_md5) == (URL, KEY, 9, "a" * 32)
    assert URL not in repr(fields) and KEY.hex() not in repr(fields)
    middle = cdn.parse_cdn_fields(image_xml(field="cdnmidimgurl", length=7), "image")
    assert middle.expected_size == 7


def test_file_fields_keep_only_a_safe_extension():
    fields = cdn.parse_cdn_fields(file_xml(md5="c" * 32, size=12), "file")
    assert (fields.url, fields.expected_size, fields.expected_md5, fields.extension) == (URL, 12, "c" * 32, "pdf")
    assert cdn.parse_cdn_fields(file_xml(ext="command"), "file").extension is None
    assert cdn.parse_cdn_fields(file_xml(ext="../x"), "file").extension is None


@pytest.mark.parametrize("xml, kind", [
    (b"<msg><img /></msg>", "image"),
    (image_xml(url="3057020100044b304902010002"), "image"),  # a bare file id, never turned into a URL
    (image_xml(field="cdnthumburl"), "image"),
    (image_xml(key=""), "image"),
    (image_xml(key="zz" * 16), "image"),
    (image_xml(key="AAAA"), "image"),
    (b"<msg><appmsg><type>6</type></appmsg></msg>", "file"),
    (file_xml(url=""), "file"),
    (file_xml(key="not-a-key"), "file"),
    (b"<msg><img", "image"),
    (b'<!DOCTYPE x><msg><img aeskey="00" /></msg>', "image"),
    (b"<other />", "image"),
])
def test_missing_or_unusable_fields(xml, kind):
    assert code_of(lambda: cdn.parse_cdn_fields(xml, kind)) == "cdn_fields_missing"


def test_other_attachment_kinds_are_refused():
    assert code_of(lambda: cdn.parse_cdn_fields(image_xml(), "video")) == "unsupported_attachment_kind"


def test_key_formats():
    import base64
    assert cdn.decode_aes_key(KEY.hex().upper()) == KEY
    assert cdn.decode_aes_key(base64.b64encode(KEY).decode()) == KEY
    assert cdn.decode_aes_key(base64.urlsafe_b64encode(bytes([251] * 16)).decode()) == bytes([251] * 16)
    assert cdn.decode_aes_key(base64.b64encode(KEY.hex().encode()).decode()) == KEY
    for bad in (None, "", base64.b64encode(b"x" * 24).decode(), base64.b64encode(b"g" * 32).decode()):
        assert code_of(lambda: cdn.decode_aes_key(bad)) == "cdn_fields_missing"


# --- URL guards, each through a crafted message --------------------------------------------------------------

REFUSED_URLS = [
    "http://media.cdn.weixin.qq.com/x",                   # not https
    "ftp://media.cdn.weixin.qq.com/x",
    "file:///etc/hosts",
    "https://user:pass@media.cdn.weixin.qq.com/x",       # userinfo
    "https://user@media.cdn.weixin.qq.com/x",
    "https://media.cdn.weixin.qq.com@evil.example/x",
    "https://127.0.0.1/x",                                # IP literals and numeric hosts
    "https://[::1]/x",
    "https://[::ffff:127.0.0.1]/x",
    "https://2130706433/x",
    "https://127.1/x",
    "https://0x7f.0.0.1/x",
    "https://media.cdn.weixin.qq.com:8443/x",             # non-default ports
    "https://media.cdn.weixin.qq.com:80/x",
    "https://media.cdn.weixin.qq.com:0/x",
    "https://media.cdn.weixin.qq.com:99999/x",
    "https://evil.example/x",                             # outside the allowlist
    "https://cdn.weixin.qq.com.evil.example/x",
    "https://evilcdn.weixin.qq.com/x",
    "https://weixin.qq.com/x",
    "https://media.cdn.weixin.qq.com./x",                 # trailing dot
    "https://media.cdn.weixin.qq.com/a b",               # whitespace and control characters
    "https://media.cdn.weixin.qq.com/\x7f",
    "https://media.cdn.weixin.qq.com\t/x",
    "https://médià.cdn.weixin.qq.com/x",                  # non-ASCII host
    "https://media.cdn.weixin.qq.com\\@evil.example/x",
    "https:///x",
    "https://" + "a" * 4100 + ".cdn.weixin.qq.com/",
]


@pytest.mark.parametrize("url", REFUSED_URLS)
def test_each_url_guard_refuses_a_crafted_message(config, url):
    enable(config)
    from xml.sax.saxutils import quoteattr
    xml = f"<msg><img aeskey=\"{KEY.hex()}\" cdnbigimgurl={quoteattr(url)} /></msg>".encode("utf-8")
    fetcher = Fetcher()
    code = code_of(lambda: cdn.download(config, ATTACHMENT, source=source_for(xml), fetcher=fetcher))
    assert code == "cdn_url_refused", url
    assert fetcher.calls == []


@pytest.mark.parametrize("url", REFUSED_URLS + ["https://media.cdn.weixin.qq.com/\x00", "https://media.cdn.weixin.qq.com/\n"])
def test_fetch_itself_refuses_before_dns(url):
    def resolver(*args, **kwargs):
        raise AssertionError("DNS reached")
    assert code_of(lambda: cdn.fetch(url, resolver=resolver, connect=resolver)) == "cdn_url_refused"


def test_allowed_url_is_rebuilt_from_its_parts():
    assert cdn.check_url("HTTPS://Media.CDN.Weixin.QQ.com:443/c2c/download?a=1#frag") == (
        HOST, f"https://{HOST}/c2c/download?a=1")
    assert cdn.check_url("https://cdn.weixin.qq.com")[1] == "https://cdn.weixin.qq.com/"


# --- DNS answers and the pinned connection --------------------------------------------------------------------

def answers(*addresses):
    def resolver(host, port, **kwargs):
        resolver.calls.append((host, port, kwargs))
        return [(socket.AF_INET6 if ":" in a else socket.AF_INET, socket.SOCK_STREAM, 6, "",
                 (a, port, 0, 0) if ":" in a else (a, port)) for a in addresses]
    resolver.calls = []
    return resolver


@pytest.mark.parametrize("address", ["127.0.0.1", "10.1.2.3", "172.16.0.9", "192.168.1.1", "169.254.169.254",
                                     "100.64.0.1", "0.0.0.0", "224.0.0.1", "240.0.0.1", "198.18.0.1", "192.0.2.1",
                                     "::1", "fe80::1%en0", "fc00::1", "::ffff:10.0.0.1", "::", "ff02::1",
                                     "2002:0a00:0001::1", "64:ff9b::a00:1", "2001:0000:4136:e378:8000:63bf:3fff:fdd2", "bogus"])
def test_a_private_or_special_dns_answer_refuses_the_host(config, address):
    enable(config)
    connect = Connect(b"")
    fetcher = lambda url, *, max_bytes: cdn.fetch(url, max_bytes=max_bytes, resolver=answers(address), connect=connect)
    assert code_of(lambda: cdn.download(config, ATTACHMENT, source=source_for(image_xml()), fetcher=fetcher)) == "cdn_url_refused"
    assert connect.calls == []


def test_one_bad_answer_among_good_ones_refuses_the_host():
    connect = Connect(b"")
    assert code_of(lambda: cdn.fetch(URL, resolver=answers(PUBLIC, "10.0.0.1"), connect=connect)) == "cdn_url_refused"
    assert connect.calls == []


def test_default_resolver_and_connect_are_looked_up_at_call_time(monkeypatch):
    resolver, connect = answers(PUBLIC), Connect(http(b"body"))
    monkeypatch.setattr(socket, "getaddrinfo", resolver)
    monkeypatch.setattr(socket, "create_connection", connect)
    assert cdn.fetch(URL, context=Context()) == b"body"
    assert resolver.calls and connect.calls == [((PUBLIC, 443), cdn.CONNECT_TIMEOUT)]


def test_dns_failure_and_empty_answers_are_request_failures():
    def failing(*args, **kwargs):
        raise socket.gaierror(8, "synthetic")
    assert code_of(lambda: cdn.fetch(URL, resolver=failing, connect=Connect(b""))) == "cdn_request_failed"
    assert code_of(lambda: cdn.fetch(URL, resolver=answers(), connect=Connect(b""))) == "cdn_request_failed"


class FakeSocket:
    """A connected socket that serves canned bytes; step limits the bytes per receive, and
    on_receive runs before each receive (a test uses it to move a fake clock)."""
    def __init__(self, response, *, step=None, on_receive=None):
        self.stream, self.step, self.on_receive = io.BytesIO(response), step, on_receive
        self.sent, self.timeouts, self.closed, self.receives, self.handshakes = b"", [], False, 0, 0

    def settimeout(self, value):
        self.timeouts.append(value)

    def sendall(self, data):
        self.sent += bytes(data)

    def recv_into(self, buffer, nbytes=0):
        if self.closed:
            raise OSError(9, "synthetic: read after close")
        self.receives += 1
        if self.on_receive:
            self.on_receive(self)
        size = min(len(buffer), nbytes or len(buffer), self.step or len(buffer))
        data = self.stream.read(size)
        buffer[:len(data)] = data
        return len(data)

    def do_handshake(self):
        self.handshakes += 1

    def close(self):
        self.closed = True


class Connect:
    """Stand-in for socket.create_connection that serves one canned HTTP response."""
    def __init__(self, response, raises=None, **socket_options):
        self.response, self.raises, self.calls, self.sockets = response, raises, [], []
        self.socket_options = socket_options

    def __call__(self, address, timeout):
        self.calls.append((address, timeout))
        if self.raises:
            raise self.raises
        sock = FakeSocket(self.response, **self.socket_options)
        self.sockets.append(sock)
        return sock


class Context:
    """Stand-in for an SSL context; records the name TLS verifies against."""
    def __init__(self):
        self.names = []

    def wrap_socket(self, sock, server_hostname=None, do_handshake_on_connect=True):
        self.names.append(server_hostname)
        return sock


def http(body, status="200 OK", headers=None):
    lines = [f"HTTP/1.1 {status}"] + [f"{k}: {v}" for k, v in (headers if headers is not None else {"Content-Length": str(len(body))}).items()]
    return ("\r\n".join(lines) + "\r\n\r\n").encode() + body


def test_connection_is_pinned_to_the_checked_address_with_tls_for_the_host(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setenv("https_proxy", "http://proxy.invalid:3128")
    resolver, connect, context = answers(PUBLIC, "1.0.0.1"), Connect(http(b"ciphertext")), Context()
    assert cdn.fetch(URL, resolver=resolver, connect=connect, context=context) == b"ciphertext"
    assert [call[:2] for call in resolver.calls] == [(HOST, 443)]
    assert connect.calls == [((PUBLIC, 443), cdn.CONNECT_TIMEOUT)]
    assert context.names == [HOST]
    sock = connect.sockets[0]
    assert sock.timeouts[0] == cdn.READ_TIMEOUT
    request = sock.sent.decode()
    assert request.startswith("GET /c2c/download?encrypted_query_param=synthetic-token HTTP/1.1\r\n")
    assert f"Host: {HOST}\r\n" in request and "Cookie" not in request and "Authorization" not in request
    assert "proxy.invalid" not in request


def test_opener_has_no_redirect_proxy_or_cookie_handler():
    import urllib.request
    opener = cdn._opener(HOST, PUBLIC, Connect(b""), Context())
    assert [type(h) for h in opener.handlers] == [cdn._PinnedHandler]
    assert not any(isinstance(h, (urllib.request.HTTPRedirectHandler, urllib.request.ProxyHandler,
                                  urllib.request.HTTPCookieProcessor, urllib.request.HTTPHandler)) for h in opener.handlers)


@pytest.mark.parametrize("status", ["301 Moved Permanently", "302 Found", "307 Temporary Redirect", "308 Permanent Redirect"])
def test_redirects_are_never_followed(status):
    connect = Connect(http(b"", status, {"Location": "https://127.0.0.1/", "Content-Length": "0"}))
    assert code_of(lambda: cdn.fetch(URL, resolver=answers(PUBLIC), connect=connect, context=Context())) == "cdn_request_failed"
    assert len(connect.calls) == 1


@pytest.mark.parametrize("response", [http(b"no", "404 Not Found"), http(b"no", "500 Internal Server Error"),
                                      http(b"x", headers={"Content-Length": "1", "Content-Encoding": "gzip"}),
                                      http(b"x", headers={"Content-Length": "abc"}), b"not http at all\r\n\r\n"])
def test_bad_responses_are_request_failures(response):
    assert code_of(lambda: cdn.fetch(URL, resolver=answers(PUBLIC), connect=Connect(response), context=Context())) == "cdn_request_failed"


@pytest.mark.parametrize("error", [socket.timeout("synthetic"), ConnectionRefusedError(61, "synthetic"),
                                   OSError(65, "synthetic")])
def test_connect_failures_and_timeouts_are_request_failures(error):
    connect = Connect(b"", raises=error)
    assert code_of(lambda: cdn.fetch(URL, resolver=answers(PUBLIC), connect=connect, context=Context())) == "cdn_request_failed"
    assert connect.calls == [((PUBLIC, 443), cdn.CONNECT_TIMEOUT)]


def test_tls_failure_is_a_request_failure():
    import ssl

    class Failing(Context):
        def wrap_socket(self, sock, server_hostname=None, do_handshake_on_connect=True):
            raise ssl.SSLCertVerificationError("synthetic")
    connect = Connect(http(b"x"))
    assert code_of(lambda: cdn.fetch(URL, resolver=answers(PUBLIC), connect=connect, context=Failing())) == "cdn_request_failed"
    assert connect.sockets[0].closed


def test_declared_size_above_the_cap_is_refused_before_reading():
    response = http(b"", headers={"Content-Length": str(cdn.MAX_CDN_BYTES + 1)})
    assert code_of(lambda: cdn.fetch(URL, resolver=answers(PUBLIC), connect=Connect(response), context=Context())) == "cdn_too_large"


def test_undeclared_body_above_the_cap_is_cut_off():
    response = http(b"x" * 100, headers={"Connection": "close"})
    assert code_of(lambda: cdn.fetch(URL, max_bytes=64, resolver=answers(PUBLIC), connect=Connect(response),
                                     context=Context())) == "cdn_too_large"
    chunked = http(b"40\r\n" + b"y" * 64 + b"\r\n40\r\n" + b"y" * 64 + b"\r\n0\r\n\r\n", headers={"Transfer-Encoding": "chunked"})
    assert code_of(lambda: cdn.fetch(URL, max_bytes=64, resolver=answers(PUBLIC), connect=Connect(chunked),
                                     context=Context())) == "cdn_too_large"


class Clock:
    """A fake monotonic clock that only moves when a test moves it."""
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def drip(clock, seconds):
    """on_receive hook: each receive takes `seconds`, under the per-read limit but adding up."""
    def hook(sock):
        clock.now += seconds
    return hook


def test_total_time_limit_stops_a_server_that_stalls_in_the_header_phase():
    clock = Clock()
    # One header byte per receive, 25 s each: no single read passes READ_TIMEOUT (30 s).
    connect = Connect(http(b"body"), step=1, on_receive=drip(clock, 25))
    assert code_of(lambda: cdn.fetch(URL, resolver=answers(PUBLIC), connect=connect, context=Context(),
                                     clock=clock)) == "cdn_request_failed"
    sock = connect.sockets[0]
    # The deadline stopped it within the header phase, after about TOTAL_TIMEOUT / 25 receives.
    assert sock.receives == cdn.TOTAL_TIMEOUT // 25 + 1
    assert clock.now - 1000.0 <= cdn.TOTAL_TIMEOUT + 25
    # Every socket timeout fits in the time that was left, and never passes READ_TIMEOUT.
    assert all(0 < t <= cdn.READ_TIMEOUT for t in sock.timeouts)
    assert sock.timeouts[-1] <= cdn.TOTAL_TIMEOUT - 25 * (sock.receives - 1)


def test_total_time_limit_stops_a_slow_body():
    clock = Clock()
    body = b"x" * 400
    response = http(body)
    header_size = len(response) - len(body)

    def slow_body(sock):
        if sock.stream.tell() >= header_size:
            clock.now += 25
    connect = Connect(response, step=8, on_receive=slow_body)
    assert code_of(lambda: cdn.fetch(URL, resolver=answers(PUBLIC), connect=connect, context=Context(),
                                     clock=clock)) == "cdn_request_failed"
    assert clock.now - 1000.0 <= cdn.TOTAL_TIMEOUT + 25


def test_dns_that_uses_up_the_time_stops_before_connect():
    clock = Clock()

    def slow(host, port, **kwargs):
        clock.now += cdn.TOTAL_TIMEOUT + 1
        return answers(PUBLIC)(host, port, **kwargs)
    connect = Connect(http(b"x"))
    assert code_of(lambda: cdn.fetch(URL, resolver=slow, connect=connect, context=Context(), clock=clock)) == "cdn_request_failed"
    assert connect.calls == []


def test_connect_timeout_is_cut_to_the_time_left():
    clock = Clock()

    def slow(host, port, **kwargs):
        clock.now += cdn.TOTAL_TIMEOUT - 4
        return answers(PUBLIC)(host, port, **kwargs)
    connect = Connect(http(b"x"))
    assert cdn.fetch(URL, resolver=slow, connect=connect, context=Context(), clock=clock) == b"x"
    assert connect.calls == [((PUBLIC, 443), 4)]
    assert all(t <= 4 for t in connect.sockets[0].timeouts)


def test_a_stalled_dns_lookup_is_abandoned_at_the_deadline(monkeypatch):
    import threading
    import time
    monkeypatch.setattr(cdn, "TOTAL_TIMEOUT", 0.2)
    release = threading.Event()

    def stalled(*args, **kwargs):
        release.wait(10)
        return []
    started = time.monotonic()
    try:
        assert code_of(lambda: cdn.fetch(URL, resolver=stalled, connect=Connect(b""), context=Context())) == "cdn_request_failed"
        assert time.monotonic() - started < 5
    finally:
        release.set()


def test_body_in_many_receives_outlives_the_early_socket_close_and_then_closes():
    # urllib closes the connection's socket right after the headers; the reader must keep it open.
    body = b"x" * 100000
    connect = Connect(http(body), step=4096)
    assert cdn.fetch(URL, resolver=answers(PUBLIC), connect=connect, context=Context()) == body
    sock = connect.sockets[0]
    assert sock.receives > 20 and sock.closed


def test_handshake_runs_with_a_bounded_timeout():
    connect = Connect(http(b"x"))
    assert cdn.fetch(URL, resolver=answers(PUBLIC), connect=connect, context=Context()) == b"x"
    sock = connect.sockets[0]
    assert sock.handshakes == 1 and 0 < sock.timeouts[0] <= cdn.READ_TIMEOUT


def test_download_runs_end_to_end_through_the_real_fetch(config, monkeypatch):
    """No fetcher stand-in: the real fetch runs with DNS, connect and TLS faked at the socket layer."""
    import ssl
    enable(config)
    connect, context = Connect(http(encrypt(JPEG))), Context()
    monkeypatch.setattr(socket, "getaddrinfo", answers(PUBLIC))
    monkeypatch.setattr(socket, "create_connection", connect)
    monkeypatch.setattr(ssl, "create_default_context", lambda: context)
    xml = image_xml(md5=hashlib.md5(JPEG).hexdigest(), length=len(JPEG))
    result = cdn.download(config, ATTACHMENT, source=source_for(xml))
    path = config.state_dir / cdn.DOWNLOAD_DIR / f"{ATTACHMENT}.jpg"
    assert path.read_bytes() == JPEG and stat.S_IMODE(path.stat().st_mode) == 0o600
    assert result["file_name"] == path.name and result["verification_basis"] == "md5_and_size"
    assert connect.calls == [((PUBLIC, 443), cdn.CONNECT_TIMEOUT)] and context.names == [HOST]
    assert connect.sockets[0].sent.startswith(b"GET /c2c/download?encrypted_query_param=synthetic-token HTTP/1.1\r\n")


def test_download_caps_the_read_at_the_expected_size(config):
    enable(config)
    fetcher = Fetcher(encrypt(b"x" * 10))
    with pytest.raises(BridgeError):
        cdn.download(config, ATTACHMENT, source=source_for(image_xml(length=10, md5="0" * 32)), fetcher=fetcher)
    assert fetcher.calls == [(URL, 26)]
    big = Fetcher(b"z" * 64)
    assert code_of(lambda: cdn.download(config, ATTACHMENT, source=source_for(image_xml(length=10)), fetcher=big)) == "cdn_too_large"


# --- Decrypt and verify --------------------------------------------------------------------------------------

def test_decrypt_round_trip_and_failures():
    assert cdn.decrypt(encrypt(b"synthetic original"), KEY) == b"synthetic original"
    for data, key in ((b"", KEY), (b"x" * 15, KEY), (encrypt(b"abc")[:-1], KEY), (encrypt(b"abc"), b"short"),
                      (encrypt(b"abc", bytes(16)), KEY)):
        assert code_of(lambda: cdn.decrypt(data, key)) == "cdn_decrypt_failed"


def test_size_or_md5_mismatch_writes_nothing(config):
    enable(config)
    plain = b"synthetic image bytes"
    for xml in (image_xml(md5="0" * 32), image_xml(length=len(plain) + 1)):
        assert code_of(lambda: cdn.download(config, ATTACHMENT, source=source_for(xml),
                                            fetcher=Fetcher(encrypt(plain)))) == "cdn_decrypt_failed"
    assert not (config.state_dir / cdn.DOWNLOAD_DIR).exists() or not any((config.state_dir / cdn.DOWNLOAD_DIR).iterdir())


# --- Writing -------------------------------------------------------------------------------------------------

JPEG = b"\xff\xd8\xff\xe0synthetic jpeg"


def test_download_writes_a_new_private_file_and_never_overwrites(config):
    enable(config)
    xml = image_xml(md5=hashlib.md5(JPEG).hexdigest(), length=len(JPEG))
    result = cdn.download(config, ATTACHMENT, source=source_for(xml), fetcher=Fetcher(encrypt(JPEG)))
    path = config.state_dir / cdn.DOWNLOAD_DIR / f"{ATTACHMENT}.jpg"
    assert path.read_bytes() == JPEG and stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert result == {"status": "downloaded", "attachment_id": ATTACHMENT, "message_id": MESSAGE, "kind": "image",
                      "folder": "state_cdn_downloads", "file_name": path.name, "size": len(JPEG),
                      "sha256": hashlib.sha256(JPEG).hexdigest(), "verification_basis": "md5_and_size",
                      "quarantine": True, "tested": False, "warning": cdn.WARNING}
    assert URL not in json.dumps(result) and KEY.hex() not in json.dumps(result)
    again = Fetcher(encrypt(b"\xff\xd8\xff other"))
    assert code_of(lambda: cdn.download(config, ATTACHMENT, source=source_for(image_xml()), fetcher=again)) == "cdn_output_exists"
    assert again.calls == [] and path.read_bytes() == JPEG


def test_file_download_to_an_output_folder_uses_the_safe_extension(config, tmp_path):
    enable(config)
    output = tmp_path / "chosen"
    output.mkdir()
    plain = b"%PDF-synthetic"
    result = cdn.download(config, ATTACHMENT, source=source_for(file_xml(size=len(plain)), "file"),
                          fetcher=Fetcher(encrypt(plain)), output_dir=output)
    assert result["folder"] == "output" and result["verification_basis"] == "size"
    assert (output / f"{ATTACHMENT}.pdf").read_bytes() == plain
    other = tmp_path / "other"
    other.mkdir()
    result = cdn.download(config, ATTACHMENT, source=source_for(file_xml(ext="app"), "file"),
                          fetcher=Fetcher(encrypt(plain)), output_dir=other)
    assert result["file_name"] == f"{ATTACHMENT}.bin" and result["verification_basis"] == "padding_only"


def test_symlinked_output_folder_or_target_is_refused(config, tmp_path):
    enable(config)
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    fetch = Fetcher(encrypt(JPEG))
    assert code_of(lambda: cdn.download(config, ATTACHMENT, source=source_for(image_xml()), fetcher=fetch,
                                        output_dir=link)) == "cdn_output_refused"
    victim = tmp_path / "victim"
    victim.write_bytes(b"keep")
    (real / f"{ATTACHMENT}.jpg").symlink_to(victim)
    assert code_of(lambda: cdn.download(config, ATTACHMENT, source=source_for(image_xml()), fetcher=fetch,
                                        output_dir=real)) == "cdn_output_exists"
    assert victim.read_bytes() == b"keep" and fetch.calls == []
    # The final link alone also refuses a symlink planted after the check, and leaves no temporary file.
    assert code_of(lambda: cdn.write_new_file(real, f"{ATTACHMENT}.jpg", JPEG)) == "cdn_output_exists"
    assert victim.read_bytes() == b"keep"
    assert code_of(lambda: cdn.download(config, ATTACHMENT, source=source_for(image_xml()), fetcher=fetch,
                                        output_dir=tmp_path / "missing")) == "cdn_output_refused"


def test_write_new_file_refuses_names_with_a_folder(tmp_path):
    for name in ("", ".", "..", "a/b", cdn.TEMPORARY_PREFIX + "x.part"):
        assert code_of(lambda: cdn.write_new_file(tmp_path, name, b"x")) == "cdn_output_refused"


def test_a_failed_write_leaves_no_file_at_all(tmp_path, monkeypatch):
    def broken(fd, data):
        raise OSError("disk full")
    monkeypatch.setattr(os, "write", broken)
    assert code_of(lambda: cdn.write_new_file(tmp_path, "a.jpg", JPEG)) == "cdn_write_failed"
    assert list(tmp_path.iterdir()) == []


def test_a_file_that_appears_before_the_link_is_kept(tmp_path, monkeypatch):
    real_link, seen = os.link, []

    def racing(source, target, **kwargs):
        seen.append(os.stat(source, dir_fd=kwargs["src_dir_fd"]))
        (tmp_path / target).write_bytes(b"other")
        return real_link(source, target, **kwargs)
    monkeypatch.setattr(os, "link", racing)
    assert code_of(lambda: cdn.write_new_file(tmp_path, "a.jpg", JPEG)) == "cdn_output_exists"
    assert [p.name for p in tmp_path.iterdir()] == ["a.jpg"] and (tmp_path / "a.jpg").read_bytes() == b"other"
    # The temporary file was complete and private before the link.
    assert seen[0].st_size == len(JPEG) and stat.S_IMODE(seen[0].st_mode) == 0o600


@pytest.mark.parametrize("code", [errno.ENOTSUP, errno.EPERM, errno.EXDEV])
def test_a_volume_without_hard_links_gets_a_copy(tmp_path, monkeypatch, code):
    def unsupported(*args, **kwargs):
        raise OSError(code, "no hard links here")
    monkeypatch.setattr(os, "link", unsupported)
    assert cdn.write_download(tmp_path, "a.jpg", JPEG) == ("a.jpg", True)
    path = tmp_path / "a.jpg"
    assert [p.name for p in tmp_path.iterdir()] == ["a.jpg"] and path.read_bytes() == JPEG
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and quarantine_of(path).endswith(";wechat-bridge;")


def test_the_copy_fallback_never_overwrites_or_follows_a_symlink(tmp_path, monkeypatch):
    def unsupported(*args, **kwargs):
        raise OSError(errno.ENOTSUP, "no hard links here")
    monkeypatch.setattr(os, "link", unsupported)
    victim = tmp_path / "victim"
    victim.write_bytes(b"keep")
    (tmp_path / "a.jpg").symlink_to(victim)
    (tmp_path / "b.jpg").write_bytes(b"other")
    assert code_of(lambda: cdn.write_new_file(tmp_path, "a.jpg", JPEG)) == "cdn_output_exists"
    assert code_of(lambda: cdn.write_new_file(tmp_path, "b.jpg", JPEG)) == "cdn_output_exists"
    assert victim.read_bytes() == b"keep" and (tmp_path / "b.jpg").read_bytes() == b"other"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.jpg", "b.jpg", "victim"]


def test_a_failed_copy_removes_only_its_own_file(tmp_path, monkeypatch):
    def unsupported(*args, **kwargs):
        raise OSError(errno.ENOTSUP, "no hard links here")
    real_pread = os.pread

    def broken(fd, size, offset):
        if offset > 0:
            raise OSError(errno.EIO, "disk gone")
        return real_pread(fd, 4, offset)
    monkeypatch.setattr(os, "link", unsupported)
    monkeypatch.setattr(os, "pread", broken)
    assert code_of(lambda: cdn.write_new_file(tmp_path, "a.jpg", JPEG)) == "cdn_write_failed"
    assert list(tmp_path.iterdir()) == []


def test_another_link_error_still_fails_closed(tmp_path, monkeypatch):
    def broken(*args, **kwargs):
        raise OSError(errno.EIO, "disk gone")
    monkeypatch.setattr(os, "link", broken)
    assert code_of(lambda: cdn.write_new_file(tmp_path, "a.jpg", JPEG)) == "cdn_write_failed"
    assert list(tmp_path.iterdir()) == []


def test_the_written_file_has_one_link_and_no_leftover(tmp_path):
    assert cdn.write_new_file(tmp_path, "a.jpg", JPEG) == "a.jpg"
    path = tmp_path / "a.jpg"
    assert [p.name for p in tmp_path.iterdir()] == ["a.jpg"]
    assert path.read_bytes() == JPEG and path.stat().st_nlink == 1 and stat.S_IMODE(path.stat().st_mode) == 0o600


def test_a_leftover_temporary_file_does_not_block_a_download(config):
    enable(config)
    folder = config.state_dir / cdn.DOWNLOAD_DIR
    folder.mkdir(mode=0o700)
    (folder / (cdn.TEMPORARY_PREFIX + "0" * 32 + ".part")).write_bytes(b"partial")
    xml = image_xml(md5=hashlib.md5(JPEG).hexdigest(), length=len(JPEG))
    result = cdn.download(config, ATTACHMENT, source=source_for(xml), fetcher=Fetcher(encrypt(JPEG)))
    assert (folder / result["file_name"]).read_bytes() == JPEG


def test_an_original_already_on_this_mac_stops_before_the_network(config):
    enable(config)
    original = config.account_root / IMAGE_PATH
    original.parent.mkdir(parents=True)
    original.write_bytes(JPEG)
    fetcher = Fetcher(encrypt(JPEG))
    assert code_of(lambda: cdn.download(config, ATTACHMENT, source=source_for(image_xml()), fetcher=fetcher)) \
        == "attachment_already_local"
    # A file at the mapped path that does not match (for example one WeChat is still writing) also stops it.
    source = source_for(image_xml(), expected_size=len(JPEG) + 1)
    assert code_of(lambda: cdn.download(config, ATTACHMENT, source=source, fetcher=fetcher)) == "attachment_already_local"
    assert fetcher.calls == [] and original.read_bytes() == JPEG


def test_a_mapped_path_that_cannot_be_read_stops_before_the_network(config):
    enable(config)
    original = config.account_root / IMAGE_PATH
    original.parent.mkdir(parents=True)
    original.mkdir()  # not a regular file
    fetcher = Fetcher(encrypt(JPEG))
    assert code_of(lambda: cdn.download(config, ATTACHMENT, source=source_for(image_xml()), fetcher=fetcher)) \
        == "attachment_already_local"
    assert fetcher.calls == []


def test_an_original_too_large_to_hash_counts_as_local(config, monkeypatch):
    from wechat_bridge.attachments import resolver
    enable(config)

    def too_large(*args, **kwargs):
        raise BridgeError("content_too_large")
    monkeypatch.setattr(resolver, "resolve_attachment", too_large)
    fetcher = Fetcher(encrypt(JPEG))
    assert code_of(lambda: cdn.download(config, ATTACHMENT, source=source_for(image_xml()), fetcher=fetcher)) \
        == "attachment_already_local"
    assert fetcher.calls == []


def test_a_thumbnail_reference_is_refused(config):
    enable(config)
    fetcher = Fetcher(encrypt(JPEG))
    source = source_for(image_xml(), representation="thumbnail", relative_path=IMAGE_PATH[:-4] + "_t.dat")
    assert code_of(lambda: cdn.download(config, ATTACHMENT, source=source, fetcher=fetcher)) == "unsupported_representation"
    assert fetcher.calls == []


@pytest.mark.parametrize("changes", [{"relative_path": None, "mapping_provenance": "unsupported"},
                                     {"relative_path": None, "mapping_provenance": "conflicting"},
                                     {"declared_local": False}, {}])
def test_an_absent_or_unmapped_original_may_be_downloaded(config, changes):
    enable(config)
    fetcher = Fetcher(encrypt(JPEG))
    result = cdn.download(config, ATTACHMENT, source=source_for(image_xml(), **changes), fetcher=fetcher)
    assert result["status"] == "downloaded" and len(fetcher.calls) == 1


def test_disable_between_parse_and_request_stops_the_request(config, monkeypatch):
    enable(config)
    states = iter([True, False])
    monkeypatch.setattr(cdn, "cdn_download_enabled", lambda cfg: next(states))
    fetcher = Fetcher()
    assert code_of(lambda: cdn.download(config, ATTACHMENT, source=source_for(image_xml()), fetcher=fetcher)) == "cdn_download_disabled"
    assert fetcher.calls == []


def test_every_cdn_code_has_a_next_action_and_none_is_retry():
    from wechat_bridge.core.next_action import ERROR_ACTIONS
    codes = {"cdn_download_disabled", "cdn_fields_missing", "cdn_url_refused", "cdn_request_failed", "cdn_too_large",
             "cdn_decrypt_failed", "cdn_enable_requires_terminal", "cdn_enable_cancelled", "cdn_output_exists",
             "cdn_output_refused", "cdn_write_failed", "attachment_already_local", "unsupported_representation"}
    assert codes <= set(ERROR_ACTIONS)
    assert all(ERROR_ACTIONS[c] in ("ask_user", "stop_and_report", "fix_request") for c in codes)
    assert ERROR_ACTIONS["cdn_download_disabled"] == "ask_user"


# --- Quarantine ----------------------------------------------------------------------------------------------

def quarantine_of(path):
    """Read the mark through the system xattr tool, a path independent of the code under test."""
    import subprocess
    done = subprocess.run(["/usr/bin/xattr", "-p", cdn.QUARANTINE_ATTRIBUTE, str(path)], capture_output=True, text=True)
    return done.stdout.strip() if done.returncode == 0 else None


def test_each_download_carries_the_quarantine_mark(config):
    import re
    import time
    enable(config)
    before = int(time.time())
    xml = image_xml(md5=hashlib.md5(JPEG).hexdigest(), length=len(JPEG))
    result = cdn.download(config, ATTACHMENT, source=source_for(xml), fetcher=Fetcher(encrypt(JPEG)))
    mark = quarantine_of(config.state_dir / cdn.DOWNLOAD_DIR / result["file_name"])
    assert mark is not None and re.fullmatch(r"0081;[0-9a-f]{8};wechat-bridge;", mark)
    assert before <= int(mark.split(";")[1], 16) <= int(time.time())
    assert URL not in mark and HOST not in mark


@pytest.mark.parametrize("code", [errno.ENOTSUP, errno.EOPNOTSUPP])
def test_a_volume_without_extended_attributes_gets_an_unmarked_file_and_says_so(config, tmp_path, monkeypatch, code):
    def unsupported(fd, **kwargs):
        raise OSError(code, "no extended attributes here")
    monkeypatch.setattr(cdn, "set_quarantine", unsupported)
    enable(config)
    xml = image_xml(md5=hashlib.md5(JPEG).hexdigest(), length=len(JPEG))
    result = cdn.download(config, ATTACHMENT, source=source_for(xml), fetcher=Fetcher(encrypt(JPEG)), output_dir=tmp_path)
    assert result["quarantine"] is False and (tmp_path / result["file_name"]).read_bytes() == JPEG
    assert quarantine_of(tmp_path / result["file_name"]) is None


@pytest.mark.parametrize("code", [errno.EIO, errno.EACCES, errno.ENOSPC])
def test_any_other_mark_failure_writes_nothing(tmp_path, monkeypatch, code):
    def refused(fd, **kwargs):
        raise OSError(code, "mark failed")
    monkeypatch.setattr(cdn, "set_quarantine", refused)
    assert code_of(lambda: cdn.write_new_file(tmp_path, "a.jpg", JPEG)) == "cdn_write_failed"
    assert list(tmp_path.iterdir()) == []


# --- Stale temporary files ---------------------------------------------------------------------------------

def stale(folder, name=None, age=cdn.STALE_PARTIAL_SECONDS + 60):
    path = folder / (name or cdn.TEMPORARY_PREFIX + secrets.token_hex(16) + ".part")
    path.write_bytes(b"partial")
    old = time.time() - age
    os.utime(path, (old, old))
    return path


def test_stale_partials_are_removed_on_the_next_write(tmp_path):
    old = stale(tmp_path)
    young = stale(tmp_path, age=5)
    assert cdn.write_new_file(tmp_path, "a.jpg", JPEG) == "a.jpg"
    assert not old.exists() and young.exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(["a.jpg", young.name])


def test_only_exact_regular_partials_are_removed(tmp_path):
    keep = [stale(tmp_path, name) for name in (
        cdn.TEMPORARY_PREFIX + "0" * 31 + ".part", cdn.TEMPORARY_PREFIX + "0" * 32 + ".part.jpg",
        cdn.TEMPORARY_PREFIX + "G" * 32 + ".part", "x" + cdn.TEMPORARY_PREFIX + "0" * 32 + ".part",
        ATTACHMENT + ".jpg")]
    victim = stale(tmp_path, "victim")
    link = tmp_path / (cdn.TEMPORARY_PREFIX + "1" * 32 + ".part")
    link.symlink_to(victim)
    os.utime(link, (0, 0), follow_symlinks=False)
    folder = tmp_path / (cdn.TEMPORARY_PREFIX + "2" * 32 + ".part")
    folder.mkdir()
    os.utime(folder, (0, 0))
    descriptor = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        assert cdn.remove_stale_partials(descriptor) == 0
    finally:
        os.close(descriptor)
    assert all(path.exists() for path in keep) and link.is_symlink() and victim.read_bytes() == b"partial"
    assert folder.is_dir()


def test_a_partial_of_another_user_is_kept(tmp_path, monkeypatch):
    old = stale(tmp_path)
    monkeypatch.setattr(os, "getuid", lambda: os.stat(tmp_path).st_uid + 1)
    descriptor = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        assert cdn.remove_stale_partials(descriptor) == 0
    finally:
        os.close(descriptor)
    assert old.exists()


def test_a_partial_that_this_process_writes_now_is_kept(tmp_path):
    old = stale(tmp_path)
    with cdn._ACTIVE_LOCK:
        cdn._ACTIVE_TEMPORARY.add(old.name)
    try:
        descriptor = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            assert cdn.remove_stale_partials(descriptor) == 0
        finally:
            os.close(descriptor)
    finally:
        with cdn._ACTIVE_LOCK:
            cdn._ACTIVE_TEMPORARY.discard(old.name)
    assert old.exists()


def test_the_mark_is_set_through_the_descriptor(tmp_path):
    path = tmp_path / "plain"
    path.write_bytes(b"x")
    fd = os.open(path, os.O_RDONLY)
    try:
        cdn.set_quarantine(fd, now=lambda: 0x12345678)
    finally:
        os.close(fd)
    assert quarantine_of(path) == "0081;12345678;wechat-bridge;"
