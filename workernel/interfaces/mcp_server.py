"""Dependency-free stdio MCP server with per-message framing detection."""

import argparse
import json
import os
import re
import sys

from workernel import __version__
from workernel.interfaces.service import TOOL_DEFINITIONS, WorKernelService


MAX_MESSAGE_BYTES = 16 * 1024 * 1024
MAX_HEADER_BYTES = 16 * 1024
MAX_HEADERS = 32


def _reject_constant(value):
    raise ValueError("Non-finite JSON number")


def _error(request_id, code, message):
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def _dispatch(service, request):
    if (not isinstance(request, dict) or request.get("jsonrpc") != "2.0" or
            not isinstance(request.get("method"), str) or
            ("id" in request and (isinstance(request["id"], bool) or
                                  not isinstance(request["id"], (str, int, type(None)))))):
        return _error(None, -32600, "Invalid Request")
    # All notifications, including initialized, are one-way.
    if "id" not in request:
        return None
    request_id = request["id"]
    params = request.get("params", {})
    if not isinstance(params, dict):
        return _error(request_id, -32602, "Invalid params")
    method = request["method"]
    if method == "initialize":
        result = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                  "serverInfo": {"name": "workernel-mcp", "version": __version__}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOL_DEFINITIONS}
    elif method == "tools/call":
        if not isinstance(params.get("name"), str) or not isinstance(params.get("arguments", {}), dict):
            return _error(request_id, -32602, "Invalid tool call params")
        envelope = service.call(params["name"], params.get("arguments", {}))
        result = {"content": [{"type": "text", "text": json.dumps(envelope, ensure_ascii=False, allow_nan=False)}],
                  "structuredContent": envelope, "isError": not envelope["ok"]}
    else:
        return _error(request_id, -32601, "Method not found")
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _write(stream, response, framed):
    try:
        encoded = json.dumps(response, ensure_ascii=False, allow_nan=False,
                             separators=(",", ":")).encode("utf-8")
    except (ValueError, UnicodeError, RecursionError):
        # A malformed result or request ID must not break the transport.
        encoded = json.dumps(_error(None, -32603, "Internal error"), allow_nan=False).encode("utf-8")
    try:
        if framed:
            stream.write(f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii") + encoded)
        else:
            stream.write(encoded + b"\n")
        stream.flush()
    except BrokenPipeError:
        return False
    return True


def serve(service, source, destination):
    while True:
        line = source.readline(MAX_HEADER_BYTES + 1)
        if not line:
            return
        framed = not line.lstrip().startswith((b"{", b"[")) and b":" in line
        try:
            if len(line) > MAX_MESSAGE_BYTES:
                raise ValueError("Message too large")
            if not line.strip():
                continue
            if framed:
                length = None
                header_bytes = 0
                header_count = 0
                while line not in (b"\r\n", b"\n"):
                    header_bytes += len(line)
                    header_count += 1
                    if (not line or header_bytes > MAX_HEADER_BYTES or
                            header_count > MAX_HEADERS or b":" not in line):
                        raise ValueError("Invalid headers")
                    name, val = line.rstrip(b"\r\n").split(b":", 1)
                    if not re.fullmatch(rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name):
                        raise ValueError("Invalid header name")
                    if name.lower() == b"content-length":
                        val = val.strip()
                        if length is not None or re.fullmatch(rb"[0-9]+", val) is None:
                            raise ValueError("Invalid content length")
                        length = int(val)
                        if not 0 <= length <= MAX_MESSAGE_BYTES:
                            raise ValueError("Message too large")
                    line = source.readline(MAX_HEADER_BYTES - header_bytes + 1)
                if header_bytes + len(line) > MAX_HEADER_BYTES or length is None:
                    raise ValueError("Invalid headers")
                chunks = []
                remaining = length
                while remaining:
                    chunk = source.read(remaining)
                    if not chunk:
                        raise EOFError
                    chunks.append(chunk)
                    remaining -= len(chunk)
                raw = b"".join(chunks)
            else:
                if not line.endswith(b"\n"):
                    line += source.readline(MAX_MESSAGE_BYTES - len(line) + 1)
                if len(line) > MAX_MESSAGE_BYTES:
                    raise ValueError("Message too large")
                raw = line
        except (ValueError, EOFError):
            return _write(destination, _error(None, -32700, "Invalid message framing"), framed)
        try:
            request = json.loads(raw, parse_constant=_reject_constant)
            # JSON escapes can decode to unpaired UTF-16 surrogates.
            json.dumps(request, ensure_ascii=False, allow_nan=False).encode("utf-8")
            response = _dispatch(service, request)
        except (ValueError, UnicodeError, RecursionError):
            response = _error(None, -32700, "Parse error")
        if response is not None and not _write(destination, response, framed):
            return False


def main(argv=None):
    parser = argparse.ArgumentParser(prog="workernel-mcp")
    parser.add_argument("--coco-home", metavar="PATH")
    args = parser.parse_args(argv)
    if serve(WorKernelService(args.coco_home), sys.stdin.buffer, sys.stdout.buffer) is False:
        # Prevent interpreter shutdown from retrying a failed buffered pipe flush.
        fd = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(fd, sys.stdout.fileno())
        finally:
            os.close(fd)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
