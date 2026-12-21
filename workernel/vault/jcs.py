"""RFC 8785 JSON serialization over the I-JSON / binary64 data model."""

import hashlib
import json
import math
from decimal import Decimal


def _number(value):
    if isinstance(value, int):
        try:
            number = float(value)
        except OverflowError as exc:
            raise ValueError("Integer exceeds binary64 range") from exc
        if not math.isfinite(number):
            raise ValueError("Integer exceeds binary64 range")
        value = number
    if not math.isfinite(value):
        raise ValueError("JCS rejects non-finite numbers")
    if value == 0:
        return "0"
    # Python repr supplies shortest round-trip binary64 digits, with ties to even.
    # ECMAScript uses the same digits, with different fixed/exponent thresholds.
    decimal = Decimal(repr(value))
    if 1e-6 <= abs(value) < 1e21:
        result = format(decimal, "f")
        return result.rstrip("0").rstrip(".") if "." in result else result
    sign, digits, exponent = decimal.as_tuple()
    text = "".join(map(str, digits)).rstrip("0")
    power = len(digits) + exponent - 1
    mantissa = text[0] + ("." + text[1:] if len(text) > 1 else "")
    return ("-" if sign else "") + mantissa + "e" + ("+" if power >= 0 else "-") + str(abs(power))


def canonicalize_jcs(value):
    """Return canonical text; reject non-JSON types and invalid Unicode."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return _number(value)
    if isinstance(value, str):
        value.encode("utf-8", errors="strict")
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ",".join(canonicalize_jcs(item) for item in value) + "]"
    if isinstance(value, dict):
        if any(not isinstance(key, str) for key in value):
            raise ValueError("JCS object keys must be strings")
        keys = sorted(value, key=lambda key: key.encode("utf-16-be", errors="strict"))
        return "{" + ",".join(canonicalize_jcs(key) + ":" + canonicalize_jcs(value[key]) for key in keys) + "}"
    raise ValueError("Unsupported JCS value type")


def jcs_sha256(value):
    return hashlib.sha256(canonicalize_jcs(value).encode("utf-8")).hexdigest()
