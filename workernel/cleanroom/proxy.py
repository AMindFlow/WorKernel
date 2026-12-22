"""Per-attempt authenticated HTTP forwarding on an ephemeral loopback socket."""

import base64
import binascii
import hmac
import http.client
import json
import os
import re
import select
import socket
import socketserver
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, unquote, urlsplit


class _LoopbackHTTPServer(ThreadingHTTPServer):
    def server_bind(self):
        # Avoid blocking reverse-DNS lookups via socket.getfqdn("127.0.0.1") on CI VMs.
        socketserver.TCPServer.server_bind(self)
        self.server_name = "127.0.0.1"
        self.server_port = self.server_address[1]


def _authority(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9.-]+(?::[0-9]+)?", value):
        raise ValueError("Invalid host authority")
    parsed = urlsplit("https://" + value)
    if not parsed.hostname or parsed.port not in (None, 443):
        raise ValueError("Only HTTPS upstream authorities are supported")
    return parsed.hostname.lower()


class AttemptLoopbackProxy:
    def __init__(self, allowed_hosts, token, *, upstream_handler=None, degraded_mode=False,
                 allowed_methods=("GET", "POST"), allowed_path_prefixes=None,
                 allowed_models=None, max_requests=None, allow_connect=False,
                 inherit_upstream_proxy=True, upstream_proxy_url=None):
        self.allowed_hosts = frozenset(_authority(host) for host in allowed_hosts)
        if not isinstance(token, str) or not token or not token.isascii() or any(ord(c) <= 32 or ord(c) == 127 for c in token):
            raise ValueError("A nonempty ASCII bearer token is required")
        self.allowed_methods = frozenset(allowed_methods)
        self.allowed_path_prefixes = None if allowed_path_prefixes is None else tuple(allowed_path_prefixes)
        self.allowed_models = None if allowed_models is None else frozenset(allowed_models)
        if max_requests is not None and (type(max_requests) is not int or max_requests < 0):
            raise ValueError("max_requests must be a nonnegative integer")
        self.max_requests = max_requests
        self._requests = 0
        self._request_lock = threading.Lock()
        self._authorization = ("Bearer " + token).encode("ascii")
        if type(allow_connect) is not bool or type(inherit_upstream_proxy) is not bool:
            raise ValueError("allow_connect and inherit_upstream_proxy must be booleans")
        if allow_connect and (allowed_models is not None or allowed_path_prefixes is not None):
            raise ValueError("CONNECT tunneling cannot enforce allowed_models or allowed_path_prefixes")
        self.allow_connect = allow_connect
        self.upstream_proxy = None
        if allow_connect:
            if upstream_proxy_url is not None:
                if not isinstance(upstream_proxy_url, str) or not upstream_proxy_url.strip():
                    raise ValueError("upstream_proxy_url must be a nonempty HTTP proxy URL")
                candidates = [upstream_proxy_url]
            else:
                candidates = ([os.environ.get(key) for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy")]
                              if inherit_upstream_proxy else [])
            for candidate in candidates:
                if not candidate:
                    continue
                try:
                    parsed = urlsplit(candidate)
                    if (parsed.scheme != "http" or not parsed.hostname or parsed.username is not None
                            or parsed.password is not None or parsed.path not in ("", "/")
                            or parsed.query or parsed.fragment
                            or (upstream_proxy_url is None and parsed.hostname not in {"127.0.0.1", "localhost"})):
                        raise ValueError("Invalid upstream HTTP proxy")
                    port = parsed.port if parsed.port is not None else 80
                    if not 1 <= port <= 65535:
                        raise ValueError("Invalid upstream proxy port")
                except ValueError:
                    if upstream_proxy_url is not None:
                        raise
                    continue
                self.upstream_proxy = (parsed.hostname, port)
                break
        self._upstream_handler = upstream_handler
        self.audit_flags = ("DEGRADED_CREDENTIAL_EXPOSURE",) if degraded_mode else ()
        self.host = "127.0.0.1"
        self.port = 0
        self._server = None

    @property
    def url(self):
        return f"http://{self.host}:{self.port}"

    def authenticated_url(self, token):
        return f"http://workernel:{quote(token, safe='')}@{self.host}:{self.port}"

    def __enter__(self):
        if self._server is not None:
            raise RuntimeError("Proxy already running")
        if not self._authorization:
            raise RuntimeError("Attempt token has been revoked")
        owner = self

        class Handler(BaseHTTPRequestHandler):
            # Leave bytes following CONNECT headers on the socket for the relay.
            rbufsize = 0

            def log_message(self, *args):
                pass  # Never log attempt credentials or response bodies.

            def setup(self):
                super().setup()
                self.connection.settimeout(5)

            def reply(self, status, headers=None, body=b""):
                self.send_response(status)
                for key, value in (headers or {}).items():
                    if key.lower() not in {"content-length", "connection", "transfer-encoding"}:
                        self.send_header(key, value)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)
                self.close_connection = True

            def handle_request(self):
                if self.command == "CONNECT" and owner.allow_connect:
                    return self.handle_connect()
                expected = owner._authorization
                auth = self.headers.get_all("Authorization", [])
                if not expected or len(auth) != 1 or not hmac.compare_digest(auth[0].encode("latin-1"), expected):
                    return self.reply(401)
                if self.command == "CONNECT" or self.command not in owner.allowed_methods:
                    return self.reply(405)
                try:
                    hosts = self.headers.get_all("Host", [])
                    if len(hosts) != 1:
                        raise ValueError("Single Host required")
                    host = _authority(hosts[0])
                    if host not in owner.allowed_hosts:
                        raise ValueError("Host not allowed")
                    target = urlsplit(self.path)
                    if target.fragment or "\\" in self.path or any(ord(c) <= 32 for c in self.path):
                        raise ValueError("Invalid target")
                    if target.scheme or target.netloc:
                        if target.scheme not in ("http", "https") or _authority(target.netloc) != host:
                            raise ValueError("Cross-host target")
                    elif not self.path.startswith("/") or self.path.startswith("//"):
                        raise ValueError("Invalid origin target")
                except ValueError:
                    return self.reply(403)
                if owner.allowed_path_prefixes is not None:
                    try:
                        path = unquote(target.path or "/", errors="strict")
                    except UnicodeError:
                        return self.reply(403)
                    # Reject traversal and ambiguous re-decoding before prefix authorization.
                    if ("\\" in path or "%" in path or any(part in {".", ".."} for part in path.split("/"))
                            or not any(path.startswith(prefix) for prefix in owner.allowed_path_prefixes)):
                        return self.reply(403)
                lengths = self.headers.get_all("Content-Length", [])
                if self.headers.get_all("Transfer-Encoding") or len(lengths) > 1:
                    return self.reply(400)
                if lengths and (not lengths[0].isascii() or not lengths[0].isdigit()):
                    return self.reply(400)
                length = int(lengths[0]) if lengths else 0
                if length > 16 * 1024 * 1024:
                    return self.reply(413)
                try:
                    body = bytearray()
                    while len(body) < length:
                        chunk = self.rfile.read(length - len(body))
                        if not chunk:
                            return self.reply(400)
                        body.extend(chunk)
                    body = bytes(body)
                    if owner.allowed_models is not None:
                        try:
                            document = json.loads(body)
                        except (ValueError, UnicodeError):
                            return self.reply(403)
                        if (not isinstance(document, dict) or not isinstance(document.get("model"), str)
                                or document["model"] not in owner.allowed_models):
                            return self.reply(403)
                    with owner._request_lock:
                        if owner.max_requests is not None and owner._requests >= owner.max_requests:
                            return self.reply(429)
                        owner._requests += 1
                    path = target.path or "/"
                    if target.query:
                        path += "?" + target.query
                    connection_fields = {v.strip().lower() for header in self.headers.get_all("Connection", []) for v in header.split(",")}
                    excluded = connection_fields | {"authorization", "proxy-authorization", "connection", "proxy-connection", "keep-alive", "transfer-encoding", "te", "trailer", "upgrade", "host", "content-length"}
                    headers = {k: v for k, v in self.headers.items() if k.lower() not in excluded}
                    headers["Host"] = host
                    status, response_headers, response_body = owner._forward(self.command, host, path, headers, body)
                    if 300 <= status < 400:
                        # WK-CLEAN-003 forbids redirects, including same-host ones.
                        return self.reply(403)
                    return self.reply(status, response_headers, response_body)
                except ValueError:
                    return self.reply(403)
                except (OSError, http.client.HTTPException):
                    return self.reply(502)

            def handle_connect(self):
                expected = owner._authorization
                expected_token = expected[len(b"Bearer "):] if expected.startswith(b"Bearer ") else b""
                authenticated = False
                if expected_token:
                    for name in ("Proxy-Authorization", "Authorization"):
                        values = self.headers.get_all(name, [])
                        if len(values) != 1:
                            continue
                        scheme, _, value = values[0].partition(" ")
                        try:
                            if scheme.lower() == "bearer":
                                token = value.encode("ascii")
                            elif scheme.lower() == "basic":
                                credentials = base64.b64decode(value, validate=True)
                                _, separator, token = credentials.partition(b":")
                                if not separator:
                                    continue
                            else:
                                continue
                        except (ValueError, UnicodeError, binascii.Error):
                            continue
                        authenticated |= hmac.compare_digest(token, expected_token)
                if not authenticated:
                    return self.reply(407, {"Proxy-Authenticate": 'Basic realm="workernel"'})
                try:
                    host, separator, port = self.path.rpartition(":")
                    if not separator or ":" in host or port != "443":
                        raise ValueError("CONNECT requires port 443")
                    host = _authority(host)
                    if host not in owner.allowed_hosts:
                        raise ValueError("Host not allowed")
                except ValueError:
                    return self.reply(403)
                with owner._request_lock:
                    if owner.max_requests is not None and owner._requests >= owner.max_requests:
                        return self.reply(429)
                    owner._requests += 1
                upstream = None
                established = False
                self.close_connection = True
                try:
                    upstream = socket.create_connection(owner.upstream_proxy or (host, 443), timeout=15)
                    if owner.upstream_proxy:
                        upstream.sendall(f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\n\r\n".encode("ascii"))
                        headers = bytearray()
                        while not headers.endswith(b"\r\n\r\n"):
                            if not owner._authorization:
                                raise OSError("Attempt token revoked")
                            chunk = upstream.recv(1)
                            if not chunk or len(headers) >= 65536:
                                raise OSError("Invalid upstream CONNECT response")
                            headers.extend(chunk)
                        status = bytes(headers).split(b"\r\n", 1)[0].split()
                        if len(status) < 2 or status[0] not in (b"HTTP/1.0", b"HTTP/1.1") or status[1] != b"200":
                            raise OSError("Upstream CONNECT rejected")
                    self.connection.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                    established = True
                    open_readers = [self.connection, upstream]
                    while owner._authorization and open_readers:
                        readable, _, _ = select.select(open_readers, [], [], .5)
                        for source in readable:
                            destination = upstream if source is self.connection else self.connection
                            data = source.recv(65536)
                            if not data:
                                open_readers.remove(source)
                                try:
                                    destination.shutdown(socket.SHUT_WR)
                                except OSError:
                                    pass
                                continue
                            destination.sendall(data)
                except OSError:
                    if not established:
                        self.reply(502)
                finally:
                    if upstream is not None:
                        upstream.close()
                    self.connection.close()

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = do_CONNECT = handle_request

        self._server = _LoopbackHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = False
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def _forward(self, method, host, path, headers, body):
        if self._upstream_handler is not None:
            return self._upstream_handler(method=method, host=host, path=path, headers=headers, body=body)
        connection = http.client.HTTPSConnection(host, timeout=10)
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def __exit__(self, *exc):
        self._authorization = b""
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()
        self._server = None
