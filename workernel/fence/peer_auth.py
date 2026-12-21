"""Kernel peer credentials plus constant-time principal-specific secrets."""

import ctypes
import hmac
import os
import socket
import struct
import sys

from workernel.errors import WorKernelError

SOL_LOCAL = 0
LOCAL_PEERPID = 0x002


def get_peer_pid(sock) -> int:
    if sys.platform == "darwin":
        return sock.getsockopt(SOL_LOCAL, LOCAL_PEERPID)
    return struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[0]


def get_peer_uid(sock) -> int:
    if sys.platform != "darwin":
        return struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]
    libc = ctypes.CDLL(None, use_errno=True)
    uid, gid = ctypes.c_uint(), ctypes.c_uint()
    libc.getpeereid.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint)]
    libc.getpeereid.restype = ctypes.c_int
    if libc.getpeereid(sock.fileno(), ctypes.byref(uid), ctypes.byref(gid)) != 0:
        raise OSError(ctypes.get_errno(), "getpeereid failed")
    return uid.value


class PrincipalAuthenticator:
    def __init__(self, leader_token, hook_key):
        self.leader_token = leader_token
        self.hook_key = hook_key
        self.attempts = {}

    def register_attempt(self, attempt_id, secret, allowed_pids=None):
        self.attempts[attempt_id] = (secret, frozenset(allowed_pids or ()))

    def authenticate(self, sock, principal_type, token, attempt_id=None) -> dict:
        denied = WorKernelError("AUTH_DENIED", "Peer credentials or principal token denied")
        try:
            pid, uid = get_peer_pid(sock), get_peer_uid(sock)
        except OSError as exc:
            raise denied from exc
        if uid != os.geteuid() or pid <= 0:
            raise denied
        if principal_type == "attempt":
            if attempt_id not in self.attempts:
                raise denied
            expected, pids = self.attempts[attempt_id]
            if pid not in pids:
                raise denied
        elif principal_type in {"leader", "hook"} and attempt_id is None:
            expected = self.leader_token if principal_type == "leader" else self.hook_key
        else:
            raise denied
        if not isinstance(token, str) or not isinstance(expected, str) or not expected:
            raise denied
        if not hmac.compare_digest(token.encode(), expected.encode()):
            raise denied
        return {"principal_type": principal_type, "pid": pid, "uid": uid, "attempt_id": attempt_id}
