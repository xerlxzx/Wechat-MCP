"""The CDN download over a real TLS connection: a local HTTPS server signed by a test CA made at run time.

The whole path runs: parse the XML, check the URL, resolve and pin, connect, TLS, HTTP, decrypt, verify
and write. Nothing in the URL or host checks is relaxed. DNS answers a public address, and the injected
connect asserts that it was asked for exactly that address on port 443 before it dials the loopback
server. Every other DNS lookup and connect fails the test. No key or certificate is stored on disk
outside the test's own temporary folder.
"""
import datetime
import functools
import hashlib
import socket
import ssl
import stat
import threading

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from tests.unit.test_cdn import ATTACHMENT, HOST, PUBLIC, encrypt, enable, image_xml, quarantine_of, source_for
from wechat_bridge.attachments import cdn
from wechat_bridge.core.errors import BridgeError

JPEG = b"\xff\xd8\xff\xe0synthetic https image" * 64
_REAL_CONNECT = socket.socket.connect


@pytest.fixture(autouse=True)
def only_the_test_server(monkeypatch):
    """Fail closed: no real DNS, and a socket connect succeeds only to a loopback port that a test opened."""
    allowed = set()

    def refuse(*args, **kwargs):
        raise AssertionError("a real network call was attempted")

    def connect(sock, address):
        if address not in allowed:
            raise AssertionError("a connect outside the test server was attempted")
        return _REAL_CONNECT(sock, address)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    return allowed


@pytest.fixture
def config(tmp_path, source_root):
    from wechat_bridge.core.config import create_config
    return create_config(tmp_path / "state", source_root)


def _name(text):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, text)])


def make_ca(name="Synthetic Test CA"):
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.datetime.now(datetime.UTC)
    cert = (x509.CertificateBuilder().subject_name(_name(name)).issuer_name(_name(name)).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(hours=1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False,
                                         data_encipherment=False, key_agreement=False, key_cert_sign=True,
                                         crl_sign=True, encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .sign(key, hashes.SHA256()))
    return key, cert


def make_leaf(ca_key, ca_cert, host):
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.datetime.now(datetime.UTC)
    cert = (x509.CertificateBuilder().subject_name(_name(host)).issuer_name(ca_cert.subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256()))
    return key, cert


def pem(cert):
    return cert.public_bytes(serialization.Encoding.PEM)


class Server:
    """One-connection-at-a-time HTTPS server on 127.0.0.1 that records each request and sends one fixed reply."""
    def __init__(self, folder, allowed, *, host=HOST, reply, ca=None):
        self.ca_key, self.ca_cert = ca or make_ca()
        key, cert = make_leaf(self.ca_key, self.ca_cert, host)
        chain, key_file = folder / "server-chain.pem", folder / "server-key.pem"
        chain.write_bytes(pem(cert) + pem(self.ca_cert))
        key_file.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()))
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(chain, key_file)
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(4)
        self.address = self.listener.getsockname()
        allowed.add(self.address)
        self.reply, self.requests, self.errors = reply, [], []
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while True:
            try:
                raw, _ = self.listener.accept()
            except OSError:
                return
            try:
                raw.settimeout(10)
                with self.context.wrap_socket(raw, server_side=True) as tls:
                    data = b""
                    while b"\r\n\r\n" not in data:
                        chunk = tls.recv(4096)
                        if not chunk:
                            break
                        data += chunk
                    self.requests.append(data)
                    tls.sendall(self.reply)
            except (OSError, ssl.SSLError) as error:
                self.errors.append(type(error).__name__)
            finally:
                raw.close()

    def close(self):
        self.listener.close()
        self.thread.join(5)

    def client_context(self, folder, ca_cert=None):
        cafile = folder / "client-ca.pem"
        cafile.write_bytes(pem(ca_cert or self.ca_cert))
        return ssl.create_default_context(cafile=str(cafile))


def ok(body):
    return b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % len(body) + body


@pytest.fixture
def serve(tmp_path, only_the_test_server):
    servers = []

    def start(**kwargs):
        server = Server(tmp_path, only_the_test_server, **kwargs)
        servers.append(server)
        return server
    yield start
    for server in servers:
        server.close()


def fetcher_for(server, context, dialled):
    """The real fetch with the resolver, connect and TLS context injected the way the unit tests do."""
    def resolver(host, port, **kwargs):
        assert (host, port) == (HOST, 443)
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (PUBLIC, 443))]

    def connect(address, timeout):
        dialled.append((address, timeout))
        assert address == (PUBLIC, 443)  # the pinned, checked address; only here is it swapped for the server
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        sock.connect(server.address)
        return sock
    return functools.partial(cdn.fetch, resolver=resolver, connect=connect, context=context)


def code_of(call):
    with pytest.raises(BridgeError) as caught:
        call()
    return caught.value.code


def downloads(config):
    folder = config.state_dir / cdn.DOWNLOAD_DIR
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


def test_full_path_over_real_tls(config, tmp_path, serve):
    enable(config)
    server = serve(reply=ok(encrypt(JPEG)))
    dialled = []
    xml = image_xml(md5=hashlib.md5(JPEG).hexdigest(), length=len(JPEG), prefix=b"fictional-alice:\n")
    result = cdn.download(config, ATTACHMENT, source=source_for(xml),
                          fetcher=fetcher_for(server, server.client_context(tmp_path), dialled))
    path = config.state_dir / cdn.DOWNLOAD_DIR / result["file_name"]
    assert path.read_bytes() == JPEG and result["verification_basis"] == "md5_and_size"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and path.stat().st_nlink == 1
    assert quarantine_of(path).startswith("0081;") and quarantine_of(path).endswith(";wechat-bridge;")
    assert result["sha256"] == hashlib.sha256(JPEG).hexdigest() and downloads(config) == [path.name]
    assert dialled == [((PUBLIC, 443), cdn.CONNECT_TIMEOUT)] and server.errors == []
    request = server.requests[0]
    assert request.startswith(b"GET /c2c/download?encrypted_query_param=synthetic-token HTTP/1.1\r\n")
    assert b"\r\nHost: " + HOST.encode() + b"\r\n" in request and b"Cookie" not in request
    assert b"Accept-Encoding: identity" in request and b"User-Agent: wechat-bridge" in request


def test_a_certificate_for_another_host_is_refused(config, tmp_path, serve):
    enable(config)
    server = serve(host="other.example.com", reply=ok(encrypt(JPEG)))
    fetcher = fetcher_for(server, server.client_context(tmp_path), [])
    assert code_of(lambda: cdn.download(config, ATTACHMENT, source=source_for(image_xml()), fetcher=fetcher)) \
        == "cdn_request_failed"
    assert server.requests == [] and downloads(config) == []


def test_a_certificate_from_an_untrusted_ca_is_refused(config, tmp_path, serve):
    enable(config)
    server = serve(reply=ok(encrypt(JPEG)))
    _, stranger = make_ca("Another Synthetic CA")
    fetcher = fetcher_for(server, server.client_context(tmp_path, stranger), [])
    assert code_of(lambda: cdn.download(config, ATTACHMENT, source=source_for(image_xml()), fetcher=fetcher)) \
        == "cdn_request_failed"
    assert server.requests == [] and downloads(config) == []


def test_the_default_context_does_not_trust_the_test_ca(config, serve):
    enable(config)
    server = serve(reply=ok(encrypt(JPEG)))
    fetcher = fetcher_for(server, None, [])  # fetch falls back to ssl.create_default_context()
    assert code_of(lambda: cdn.download(config, ATTACHMENT, source=source_for(image_xml()), fetcher=fetcher)) \
        == "cdn_request_failed"
    assert server.requests == [] and downloads(config) == []


def test_a_redirect_over_real_tls_is_not_followed(config, tmp_path, serve):
    enable(config)
    reply = (b"HTTP/1.1 302 Found\r\nLocation: https://" + HOST.encode() + b"/elsewhere\r\nContent-Length: 0\r\n"
             b"Connection: close\r\n\r\n")
    server = serve(reply=reply)
    dialled = []
    fetcher = fetcher_for(server, server.client_context(tmp_path), dialled)
    assert code_of(lambda: cdn.download(config, ATTACHMENT, source=source_for(image_xml()), fetcher=fetcher)) \
        == "cdn_request_failed"
    assert len(server.requests) == 1 and len(dialled) == 1 and downloads(config) == []


def test_a_wrong_key_over_real_tls_writes_nothing(config, tmp_path, serve):
    enable(config)
    server = serve(reply=ok(encrypt(JPEG, bytes(16))))
    fetcher = fetcher_for(server, server.client_context(tmp_path), [])
    xml = image_xml(md5=hashlib.md5(JPEG).hexdigest(), length=len(JPEG))
    assert code_of(lambda: cdn.download(config, ATTACHMENT, source=source_for(xml), fetcher=fetcher)) \
        == "cdn_decrypt_failed"
    assert downloads(config) == []


def test_a_body_above_the_expected_size_is_cut_off(config, tmp_path, serve):
    enable(config)
    server = serve(reply=ok(encrypt(JPEG)))
    fetcher = fetcher_for(server, server.client_context(tmp_path), [])
    xml = image_xml(length=16)
    assert code_of(lambda: cdn.download(config, ATTACHMENT, source=source_for(xml), fetcher=fetcher)) == "cdn_too_large"
    assert downloads(config) == []


def test_the_host_allowlist_still_runs_before_any_connect(config, tmp_path, serve):
    enable(config)
    server = serve(host="media.example.com", reply=ok(encrypt(JPEG)))
    dialled = []
    fetcher = fetcher_for(server, server.client_context(tmp_path), dialled)
    xml = image_xml(url="https://media.example.com/c2c/download?encrypted_query_param=synthetic-token")
    assert code_of(lambda: cdn.download(config, ATTACHMENT, source=source_for(xml), fetcher=fetcher)) == "cdn_url_refused"
    assert dialled == [] and server.requests == []
