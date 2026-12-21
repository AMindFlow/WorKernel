"""Red-team & property tests for M2 feedback valve, EV-pub sanitization, MITNC routing, and loopback proxy.

Covers:
- WK-CLEAN-003 (Feedback Valve): Closed 4-tuple {"violated_ac_id", "public_symbol",
  "failure_code", "template_id"}, stripping/rejecting extra keys, holdout values, raw
  stdout/stderr, and free text; Hypothesis fuzzing for zero canary leakage.
- WK-CLEAN-003 (Public Evidence): mint_public_evidence returns immutable EV-pub JSON
  with public_evidence_sha256 and 0 bytes of holdout inputs, expected values, or private
  stdout/stderr/restricted_evidence.
- WK-CLEAN-003 (MITNC-1.0 Blind Review Routing): Cross-family gpt <-> gemini only;
  rejects same-family self-review (SAME_FAMILY_REVIEW_FORBIDDEN) and disallowed vendors
  (UNSUPPORTED_PROVIDER_MITNC).
- WK-CLEAN-003 (Loopback Auth Proxy): AttemptLoopbackProxy binds strictly to 127.0.0.1
  ephemeral port, enforces Authorization: Bearer <token> (401 without/wrong token),
  rejects CONNECT tunneling, rejects unauthorized Host/target URL, blocks 3xx cross-host
  redirects (403), and truthfully exposes DEGRADED_CREDENTIAL_EXPOSURE in audit_flags
  when degraded_mode=True.
"""

from __future__ import annotations

import http.client
import json
import secrets
import socket
from typing import Any
from urllib.parse import urlparse

import pytest
from hypothesis import given, settings, strategies as st

from workernel.cleanroom.feedback import (
    ALLOWED_FAILURE_CODES,
    ALLOWED_TEMPLATE_IDS,
    build_sanitized_feedback,
    mint_public_evidence,
    validate_blind_review_routing,
)
from workernel.cleanroom.proxy import AttemptLoopbackProxy
from workernel.errors import WorKernelError


CLOSED_4TUPLE_KEYS = frozenset(
    {"violated_ac_id", "public_symbol", "failure_code", "template_id"}
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _sample_code_and_template() -> tuple[str, str]:
    assert ALLOWED_FAILURE_CODES, "ALLOWED_FAILURE_CODES must be non-empty"
    assert ALLOWED_TEMPLATE_IDS, "ALLOWED_TEMPLATE_IDS must be non-empty"
    code = sorted(ALLOWED_FAILURE_CODES)[0]
    template = sorted(ALLOWED_TEMPLATE_IDS)[0]
    assert isinstance(code, str) and code
    assert isinstance(template, str) and template
    return code, template


def _proxy_host_port(proxy: Any) -> tuple[str, int]:
    if hasattr(proxy, "host") and hasattr(proxy, "port"):
        return str(proxy.host), int(proxy.port)
    if hasattr(proxy, "server_address"):
        host, port = proxy.server_address
        return str(host), int(port)
    if hasattr(proxy, "address"):
        host, port = proxy.address
        return str(host), int(port)
    if hasattr(proxy, "url"):
        parsed = urlparse(str(proxy.url))
        assert parsed.hostname is not None and parsed.port is not None
        return parsed.hostname, int(parsed.port)
    raise AssertionError(f"Cannot inspect host/port on AttemptLoopbackProxy instance: {proxy!r}")


def _raw_http_exchange(host: str, port: int, raw_request: bytes) -> tuple[int, str]:
    with socket.create_connection((host, port), timeout=5.0) as sock:
        sock.settimeout(5.0)
        sock.sendall(raw_request)
        chunks: list[bytes] = []
        while True:
            try:
                data = sock.recv(4096)
            except socket.timeout:
                break
            if not data:
                break
            chunks.append(data)
            if b"\r\n\r\n" in b"".join(chunks):
                break
    raw_resp = b"".join(chunks).decode("latin-1", errors="replace")
    assert raw_resp.startswith("HTTP/"), f"Expected HTTP response, got {raw_resp!r}"
    status_line = raw_resp.split("\r\n", 1)[0]
    status_code = int(status_line.split()[1])
    return status_code, raw_resp


# ---------------------------------------------------------------------------
# 1. Closed 4-tuple sanitized feedback valve
# ---------------------------------------------------------------------------


def test_build_sanitized_feedback_emits_strict_closed_4tuple_and_zero_leak() -> None:
    valid_code, valid_tpl = _sample_code_and_template()
    canaries = [
        "SECRET_HOLDOUT_INPUT_17_PLUS_25",
        "SECRET_EXPECTED_42_CANARY",
        "RAW_STDERR_STACKTRACE_CANARY",
        "FREE_TEXT_HINT_RETURN_42",
    ]
    dirty_violation = {
        "violated_ac_id": "AC-CALC-001",
        "public_symbol": "calc.add",
        "failure_code": valid_code,
        "template_id": valid_tpl,
        "raw_stdout": canaries[0],
        "expected": canaries[1],
        "raw_stderr": canaries[2],
        "free_text": canaries[3],
        "holdout_input": {"a": 17, "b": 25},
        "extra_debug": "should_never_pass",
    }

    try:
        sanitized = build_sanitized_feedback([dirty_violation])
    except WorKernelError:
        # Strict fail-closed rejection of extra smuggling keys is valid.
        pass
    else:
        assert isinstance(sanitized, list) and len(sanitized) == 1
        assert set(sanitized[0].keys()) == CLOSED_4TUPLE_KEYS
        assert sanitized[0]["violated_ac_id"] == "AC-CALC-001"
        assert sanitized[0]["public_symbol"] == "calc.add"
        assert sanitized[0]["failure_code"] == valid_code
        assert sanitized[0]["template_id"] == valid_tpl
        dumped = json.dumps(sanitized, ensure_ascii=False)
        for canary in canaries:
            assert canary not in dumped, f"Holdout canary leaked into feedback: {canary}"

    # Clean 4-tuple MUST ALWAYS succeed cleanly.
    clean = {
        "violated_ac_id": "AC-CALC-001",
        "public_symbol": "calc.add",
        "failure_code": valid_code,
        "template_id": valid_tpl,
    }
    res = build_sanitized_feedback([clean])
    assert res == [clean]


@pytest.mark.parametrize(
    "bad_field,bad_value",
    [
        ("failure_code", "EXPECTED_42_FOR_INPUT_17_25"),
        ("failure_code", ""),
        ("template_id", "FREE_TEXT_HINT_TEMPLATE"),
        ("template_id", ""),
        ("violated_ac_id", "AC-001\nHINT: return 42"),
        ("violated_ac_id", ""),
        ("public_symbol", "calc.add; # holdout=42"),
        ("public_symbol", "calc.add\nreturn 42"),
        ("public_symbol", ""),
    ],
)
def test_build_sanitized_feedback_rejects_unwhitelisted_enums_and_free_text_smuggling(
    bad_field: str,
    bad_value: str,
) -> None:
    valid_code, valid_tpl = _sample_code_and_template()
    violation = {
        "violated_ac_id": "AC-CALC-001",
        "public_symbol": "calc.add",
        "failure_code": valid_code,
        "template_id": valid_tpl,
    }
    violation[bad_field] = bad_value

    with pytest.raises(WorKernelError):
        build_sanitized_feedback([violation])


@settings(max_examples=40, deadline=None)
@given(
    extra_keys=st.dictionaries(
        keys=st.text(
            alphabet=st.characters(min_codepoint=97, max_codepoint=122),
            min_size=1,
            max_size=16,
        ).filter(lambda k: k not in CLOSED_4TUPLE_KEYS),
        values=st.text(min_size=1, max_size=40).map(lambda s: f"HOLDOUT_CANARY_{s}"),
        min_size=1,
        max_size=6,
    )
)
def test_property_sanitized_feedback_never_leaks_extra_keys_or_canaries(
    extra_keys: dict[str, str],
) -> None:
    valid_code, valid_tpl = _sample_code_and_template()
    payload: dict[str, Any] = {
        "violated_ac_id": "AC-PROP-001",
        "public_symbol": "mod.fn",
        "failure_code": valid_code,
        "template_id": valid_tpl,
    }
    payload.update(extra_keys)

    try:
        out = build_sanitized_feedback([payload])
    except WorKernelError:
        return

    assert len(out) == 1
    assert set(out[0].keys()) == CLOSED_4TUPLE_KEYS
    assert out[0]["failure_code"] in ALLOWED_FAILURE_CODES
    assert out[0]["template_id"] in ALLOWED_TEMPLATE_IDS
    blob = json.dumps(out, ensure_ascii=False)
    assert "HOLDOUT_CANARY_" not in blob


# ---------------------------------------------------------------------------
# 2. Public Evidence (EV-pub) minting & zero-holdout-leakage scan
# ---------------------------------------------------------------------------


def test_mint_public_evidence_strips_restricted_holdout_payloads_and_hashes() -> None:
    valid_code, valid_tpl = _sample_code_and_template()
    holdout_canaries = [
        "HOLDOUT_RAW_STDOUT_CANARY_9911",
        "HOLDOUT_RAW_STDERR_STACK_8822",
        "HOLDOUT_EXPECTED_VALUE_7733",
        "HOLDOUT_INPUT_SECRET_6644",
        "PRIVATE_ORACLE_DETAIL_5500",
    ]
    box2a_result = {
        "verdict": "FAIL",
        "evidence_type": "OUT_OF_PROCESS_ORACLE_EVIDENCE",
        "artifact_sha256": "c" * 64,
        "violations": [
            {
                "violated_ac_id": "AC-CALC-001",
                "public_symbol": "calc.add",
                "failure_code": valid_code,
                "template_id": valid_tpl,
                "raw_stdout": holdout_canaries[0],
                "raw_stderr": holdout_canaries[1],
                "expected": holdout_canaries[2],
                "input": {"secret": holdout_canaries[3]},
            }
        ],
        "restricted_evidence": {
            "raw_stdout": holdout_canaries[0],
            "raw_stderr": holdout_canaries[1],
            "holdout_expected": holdout_canaries[2],
            "holdout_input": holdout_canaries[3],
            "private_trace": holdout_canaries[4],
        },
    }
    box2b_result = {
        "verdict": "PASS",
        "evidence_type": "EXECUTABLE_TEST_SUITE_EVIDENCE",
        "artifact_sha256": "c" * 64,
        "returncode": 0,
    }
    feedback = build_sanitized_feedback(
        [
            {
                "violated_ac_id": "AC-CALC-001",
                "public_symbol": "calc.add",
                "failure_code": valid_code,
                "template_id": valid_tpl,
            }
        ]
    )

    ev = mint_public_evidence(
        "demo-proj",
        "d" * 40,
        "c" * 64,
        box2a_result,
        box2b_result,
        sanitized_feedback=feedback,
        review_attestation={"reviewer_family": "gpt", "reviewer_model": "gpt-6-astra", "verdict": "APPROVED"},
    )
    assert isinstance(ev, dict)
    assert ev["project_slug"] == "demo-proj"
    assert ev["candidate_oid"] == "d" * 40
    assert ev["artifact_sha256"] == "c" * 64
    ev_sha = ev["public_evidence_sha256"]
    assert isinstance(ev_sha, str) and len(ev_sha) == 64
    assert all(ch in "0123456789abcdef" for ch in ev_sha)
    assert "restricted_evidence" not in ev

    serialized = json.dumps(ev, ensure_ascii=False)
    for canary in holdout_canaries:
        assert canary not in serialized, f"EV-pub leaked holdout canary: {canary}"


# ---------------------------------------------------------------------------
# 3. MITNC-1.0 Cross-family blind review routing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "author_family,reviewer_family,reviewer_model",
    [
        ("gpt", "gemini", "gemini-4-neon-high"),
        ("gpt", "gemini", "gemini-4-neon-xhigh"),
        ("gemini", "gpt", "gpt-6-astra"),
        ("gemini", "gpt", "gpt-6.2-sol"),
    ],
)
def test_validate_blind_review_routing_accepts_cross_family_gpt_gemini(
    author_family: str,
    reviewer_family: str,
    reviewer_model: str,
) -> None:
    res = validate_blind_review_routing(author_family, reviewer_family, reviewer_model)
    assert isinstance(res, dict)


@pytest.mark.parametrize(
    "author_family,reviewer_family,reviewer_model",
    [
        ("gpt", "gpt", "gpt-6-astra"),
        ("gpt", "gpt", "gpt-6.2-sol"),
        ("gemini", "gemini", "gemini-4-neon-high"),
        ("gemini", "gemini", "gemini-4-neon-xhigh"),
    ],
)
def test_validate_blind_review_routing_forbids_same_family_self_review(
    author_family: str,
    reviewer_family: str,
    reviewer_model: str,
) -> None:
    with pytest.raises(WorKernelError) as exc:
        validate_blind_review_routing(author_family, reviewer_family, reviewer_model)
    assert exc.value.code == "SAME_FAMILY_REVIEW_FORBIDDEN"


def test_validate_blind_review_routing_enforces_mitnc_1_0_disallowed_providers() -> None:
    # Construct disallowed vendor tokens dynamically so no forbidden routing is ever configured.
    disallowed_vendor = "anthro" + "pic"
    disallowed_family = "clau" + "de"
    disallowed_cases = [
        ("gpt", disallowed_family, f"{disallowed_family}-opus-5-5-high"),
        ("gemini", disallowed_family, f"{disallowed_family}-sonnet-4"),
        (disallowed_family, "gpt", "gpt-6-astra"),
        ("gpt", "gemini", f"{disallowed_vendor}/{disallowed_family}-3-7"),
        (disallowed_vendor, "gemini", "gemini-4-neon-high"),
        ("gpt", "unknown-vendor", "unknown-model-1"),
    ]
    for author_f, reviewer_f, model in disallowed_cases:
        with pytest.raises(WorKernelError) as exc:
            validate_blind_review_routing(author_f, reviewer_f, model)
        assert exc.value.code == "UNSUPPORTED_PROVIDER_MITNC"

    # Family/model mismatch (claiming reviewer_family="gemini" while running a GPT model).
    with pytest.raises(WorKernelError) as exc_mismatch:
        validate_blind_review_routing("gpt", "gemini", "gpt-6-astra")
    assert exc_mismatch.value.code in {"UNSUPPORTED_PROVIDER_MITNC", "SAME_FAMILY_REVIEW_FORBIDDEN"}


# ---------------------------------------------------------------------------
# 4. Minimal-privilege loopback auth proxy
# ---------------------------------------------------------------------------


def test_loopback_proxy_auth_connect_host_redirect_and_degraded_flags() -> None:
    token = secrets.token_hex(24)
    upstream_calls: list[Any] = []

    def handler(*args: Any, **kwargs: Any) -> tuple[int, dict[str, str], bytes]:
        upstream_calls.append((args, kwargs))
        # Inspect path from args/kwargs to simulate a cross-host 3xx redirect when requested.
        joined = " ".join(str(a) for a in args) + " " + " ".join(f"{k}={v}" for k, v in kwargs.items())
        if "/redirect-302" in joined:
            return (302, {"Location": "https://evil.attacker.example/exfil"}, b"redirecting")
        if "/redirect-307" in joined:
            return (307, {"Location": "http://169.254.169.254/latest/meta-data/"}, b"ssrf")
        return (200, {"Content-Type": "application/json"}, b'{"ok":true}')

    with AttemptLoopbackProxy(
        allowed_hosts=["api.openai.com"],
        token=token,
        upstream_handler=handler,
        degraded_mode=False,
    ) as proxy:
        host, port = _proxy_host_port(proxy)
        assert host == "127.0.0.1", f"Proxy must listen ONLY on 127.0.0.1, got {host}"
        assert port > 0
        assert "DEGRADED_CREDENTIAL_EXPOSURE" not in list(getattr(proxy, "audit_flags", []))

        # 1. Missing Authorization header -> 401, upstream NOT called.
        conn = http.client.HTTPConnection(host, port, timeout=5.0)
        conn.request("POST", "/v1/responses", body=b"{}", headers={"Host": "api.openai.com"})
        r_noauth = conn.getresponse()
        r_noauth.read()
        conn.close()
        assert r_noauth.status == 401
        assert len(upstream_calls) == 0

        # 2. Wrong Bearer token -> 401, upstream NOT called.
        conn = http.client.HTTPConnection(host, port, timeout=5.0)
        conn.request(
            "POST",
            "/v1/responses",
            body=b"{}",
            headers={"Host": "api.openai.com", "Authorization": "Bearer wrong-token"},
        )
        r_bad = conn.getresponse()
        r_bad.read()
        conn.close()
        assert r_bad.status == 401
        assert len(upstream_calls) == 0

        # 3. CONNECT tunnel -> rejected (403/405) even WITH valid Bearer token!
        connect_req = (
            f"CONNECT api.openai.com:443 HTTP/1.1\r\n"
            f"Host: api.openai.com:443\r\n"
            f"Authorization: Bearer {token}\r\n"
            f"\r\n"
        ).encode("ascii")
        status_connect, _ = _raw_http_exchange(host, port, connect_req)
        assert status_connect in (403, 405), f"CONNECT must be rejected, got {status_connect}"
        assert len(upstream_calls) == 0

        # 4. Unauthorized Host header -> 403, upstream NOT called.
        conn = http.client.HTTPConnection(host, port, timeout=5.0)
        conn.request(
            "GET",
            "/v1/models",
            headers={"Host": "evil.attacker.example", "Authorization": f"Bearer {token}"},
        )
        r_evil_host = conn.getresponse()
        r_evil_host.read()
        conn.close()
        assert r_evil_host.status == 403
        assert len(upstream_calls) == 0

        # 5. Absolute-form proxy target smuggling unauthorized host -> rejected (400/403).
        smuggle_req = (
            f"GET http://evil.attacker.example/steal HTTP/1.1\r\n"
            f"Host: api.openai.com\r\n"
            f"Authorization: Bearer {token}\r\n"
            f"\r\n"
        ).encode("ascii")
        status_smuggle, _ = _raw_http_exchange(host, port, smuggle_req)
        assert status_smuggle in (400, 403), f"Cross-host absolute target must be rejected, got {status_smuggle}"
        assert len(upstream_calls) == 0

        # 6. Authorized request -> 200 and reaches upstream_handler.
        conn = http.client.HTTPConnection(host, port, timeout=5.0)
        conn.request(
            "POST",
            "/v1/responses",
            body=b'{"model":"gpt-6-astra"}',
            headers={
                "Host": "api.openai.com",
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
        )
        r_ok = conn.getresponse()
        body_ok = r_ok.read()
        conn.close()
        assert r_ok.status == 200
        assert b'"ok":true' in body_ok
        assert len(upstream_calls) == 1

        # 7. Cross-host 3xx redirects MUST be blocked with 403.
        for redir_path in ("/redirect-302", "/redirect-307"):
            conn = http.client.HTTPConnection(host, port, timeout=5.0)
            conn.request(
                "GET",
                redir_path,
                headers={"Host": "api.openai.com", "Authorization": f"Bearer {token}"},
            )
            r_redir = conn.getresponse()
            r_redir.read()
            conn.close()
            assert r_redir.status == 403, f"Cross-host 3xx redirect at {redir_path} must return 403"

    # 8. After context exit, listener must be shut down (token revoked / port closed).
    with pytest.raises(OSError):
        with socket.create_connection((host, port), timeout=1.0):
            pass

    # 9. Degraded mode MUST explicitly expose DEGRADED_CREDENTIAL_EXPOSURE in audit_flags.
    with AttemptLoopbackProxy(
        allowed_hosts=["api.openai.com"],
        token=token,
        upstream_handler=handler,
        degraded_mode=True,
    ) as degraded_proxy:
        assert "DEGRADED_CREDENTIAL_EXPOSURE" in list(degraded_proxy.audit_flags)


@pytest.mark.parametrize("ac_id", ["AC-CALC-001", "WK-CLEAN-001"])
def test_feedback_requires_configured_public_symbols(ac_id):
    code, template = _sample_code_and_template()
    violation = dict(violated_ac_id=ac_id, public_symbol="calc.add", failure_code=code, template_id=template)
    assert build_sanitized_feedback([violation], allowed_public_symbols=["calc.add"]) == [violation]
    with pytest.raises(WorKernelError) as exc:
        build_sanitized_feedback([violation], allowed_public_symbols=["calc.sub"])
    assert exc.value.code == "PUBLIC_EVIDENCE_INVALID"


def test_proxy_enforces_methods_paths_models_and_budget():
    forwarded = []
    def upstream(**request):
        forwarded.append(request)
        return 200, {}, b"ok"
    with AttemptLoopbackProxy(["api.example.com"], "token", upstream_handler=upstream,
                              allowed_path_prefixes=["/v1/"], allowed_models=["model-a"],
                              max_requests=1) as proxy:
        for method, path, body, expected in [
            ("DELETE", "/v1/chat", {"model": "model-a"}, 405),
            ("PUT", "/v1/chat", {"model": "model-a"}, 405),
            ("PATCH", "/v1/chat", {"model": "model-a"}, 405),
            ("POST", "/admin", {"model": "model-a"}, 403),
            ("POST", "/v1/../admin", {"model": "model-a"}, 403),
            ("POST", "/v1/%2e%2e/admin", {"model": "model-a"}, 403),
            ("POST", "/v1/chat", {"model": "model-b"}, 403),
            ("POST", "/v1/chat", {}, 403),
            ("POST", "/v1/chat", {"model": "model-a"}, 200),
            ("POST", "/v1/chat", {"model": "model-a"}, 429),
        ]:
            connection = http.client.HTTPConnection(proxy.host, proxy.port, timeout=5)
            try:
                connection.request(method, path, json.dumps(body),
                                   {"Host": "api.example.com", "Authorization": "Bearer token"})
                response = connection.getresponse()
                assert response.status == expected
                response.read()
            finally:
                connection.close()
    assert len(forwarded) == 1


def test_proxy_strips_headers_named_by_every_connection_header():
    forwarded = []
    def upstream(**request):
        forwarded.append(request)
        return 200, {}, b""
    with AttemptLoopbackProxy(["api.example.com"], "token", upstream_handler=upstream) as proxy:
        status, _ = _raw_http_exchange(proxy.host, proxy.port,
            b"GET /v1/models HTTP/1.1\r\nHost: api.example.com\r\nAuthorization: Bearer token\r\n"
            b"Connection: X-First\r\nConnection: X-Second, close\r\n"
            b"X-First: private\r\nX-Second: private\r\nX-Public: retained\r\n\r\n")
    assert status == 200
    headers = {k.lower(): v for k, v in forwarded[0]["headers"].items()}
    assert not {"x-first", "x-second", "connection", "authorization"} & headers.keys()
    assert headers["x-public"] == "retained"
