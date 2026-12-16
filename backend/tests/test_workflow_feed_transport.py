"""Verify the feed reader's TLS hostname, GET headers, size and redirect behavior on loopback."""
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import socket
import ssl
from threading import Thread

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
import pytest

from devicekit.services import feed_transport as transport


@pytest.fixture
def trusted_server(tmp_path, monkeypatch):
    hostname = "reader.example.org"
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)])
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now-timedelta(minutes=5))
            .not_valid_after(now+timedelta(days=1)).add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)]),
                                                                 critical=False).sign(key, hashes.SHA256()))
    crt = tmp_path / "server.pem"
    crt.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    pem = tmp_path / "server.key"
    pem.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()))
    calls = []
    class Endpoint(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_GET(self):
            calls.append((self.path, self.headers.get("Host"), self.headers.get("Authorization")))
            if self.path == "/moved":
                self.send_response(302)
                self.send_header("Location", "/other")
                body = b""
            else:
                self.send_response(200)
                body = (b'{"version":"https://jsonfeed.org/version/1.1","items":[{"id":"1","title":"TLS entry"}]}'
                        if self.path == "/journal" else b"example")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    with ThreadingHTTPServer(("127.0.0.1",0), Endpoint) as server:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(crt, pem)
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        # Only the fixture can choose the destination or trust anchor. Hostname checks stay enabled.
        endpoint = server.server_address
        monkeypatch.setattr(transport, "_addresses", lambda *_: [(socket.AF_INET,socket.SOCK_STREAM,0,"",endpoint)])
        trust = ssl.create_default_context(cafile=str(crt))
        monkeypatch.setattr(transport.ssl, "create_default_context", lambda: trust)
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield hostname, calls
        finally:
            server.shutdown()
            worker.join()


def test_tls_retrieval_uses_selected_origin_and_stops_on_redirect(trusted_server):
    name, calls = trusted_server
    assert transport.fetch("https://"+name+"/feed", "local-test-token") == b"example"
    with pytest.raises(ValueError, match="HTTP 302"):
        transport.fetch("https://"+name+"/moved", "local-test-token")
    with pytest.raises(ValueError, match="verified HTTPS"):
        transport.fetch("https://other.example.org/feed", "local-test-token")
    assert calls == [("/feed", name, "Bearer local-test-token"), ("/moved", name, "Bearer local-test-token")]


def test_feed_finishes_when_final_read_closes_connection(trusted_server, monkeypatch):
    # Some Python patch levels close the HTTP/1.0 socket as soon as the
    # declared number of bytes is consumed, before a second read returns EOF.
    response = transport.http.client.HTTPResponse
    read1 = response.read1

    def close_at_length(self, n=-1):
        data = read1(self, n)
        if self.length == 0:
            self.close()
        return data

    monkeypatch.setattr(response, "read1", close_at_length)
    name, _ = trusted_server
    assert transport.fetch("https://" + name + "/feed") == b"example"


def test_only_public_destinations_and_clean_https_origins(monkeypatch):
    for url in ("http://feed.example.org", "https://user:pass@feed.example.org",
                "https://feed.example.org/feed?token=private", "https://127.0.0.1/"):
        with pytest.raises(ValueError):
            transport.endpoint(url)
    for address in ("127.0.0.1", "192.168.0.1", "::1", "::ffff:127.0.0.1"):
        monkeypatch.setattr(transport.socket, "getaddrinfo", lambda *a, **kw: [
            (socket.AF_INET,socket.SOCK_STREAM,0,"",("1.1.1.1",443)),
            (socket.AF_INET6 if ":" in address else socket.AF_INET,socket.SOCK_STREAM,0,"",(address,443))])
        with pytest.raises(ValueError, match="public Internet"):
            transport._addresses("feed.example.org")
