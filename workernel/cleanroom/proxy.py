"""Per-attempt authenticated HTTP forwarding on an ephemeral loopback socket."""

import hmac
import http.client
import json
import re
import socketserver
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit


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
                 allowed_models=None, max_requests=None):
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
        self._upstream_handler = upstream_handler
        self.audit_flags = ("DEGRADED_CREDENTIAL_EXPOSURE",) if degraded_mode else ()
        self.host = "127.0.0.1"
        self.port = 0
        self._server = None

    @property
    def url(self):
        return f"http://{self.host}:{self.port}"

    def __enter__(self):
        if self._server is not None:
            raise RuntimeError("Proxy already running")
        if not self._authorization:
            raise RuntimeError("Attempt token has been revoked")
        owner = self

        class Handler(BaseHTTPRequestHandler):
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
                auth = self.headers.get_all("Authorization", [])
                if not owner._authorization or len(auth) != 1 or not hmac.compare_digest(auth[0].encode("latin-1"), owner._authorization):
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
                    body = self.rfile.read(length)
                    if len(body) != length:
                        return self.reply(400)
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
