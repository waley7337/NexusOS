"""Centralized sensitive-data redaction.

Used two ways:
  1. As a structlog processor (`redaction_processor`) — every log event's
     key/value pairs are scrubbed before they reach the renderer, so a
     careless `logger.info("x", **payload.model_dump())` can't leak a
     password or token even by accident. Registered in `app/core/logging.py`.
  2. As a direct helper (`redact()`) — for audit-log `old_values`/
     `new_values` snapshots and anything else a caller wants to sanitize
     before persisting or serializing it. See `app/services/audit_service.py`.

This is defense in depth, not the primary control: callers must still avoid
logging/persisting secrets directly (see `app/services/auth_service.py`,
which never passes a raw password/token to `structlog` at all). Treat this
module as the safety net that catches the *next* mistake, not a license to
be careless about the first one.
"""
import re
from typing import Any

# Case-insensitive substring match against dict keys. Deliberately broad:
# a false positive (redacting a harmless field whose name happens to
# contain "token") is a minor UX inconvenience in a log line; a false
# negative (failing to redact a real secret) is a security incident.
SENSITIVE_KEY_MARKERS: tuple[str, ...] = (
    "password", "passwd", "secret", "token", "authorization", "auth_header",
    "api_key", "apikey", "access_key", "private_key", "credential",
    "cookie", "session_id", "jti", "otp", "pin_code", "ssn", "card_number", "cvv",
    # Action-link / recipient fields — defense in depth if a caller ever
    # reintroduces `link=` / `reset_link=` structured kwargs. Bare `link`
    # is intentional: a false positive on a rare key is preferable to
    # leaking a token-bearing URL.
    "link", "reset_link", "verification_link", "action_link", "magic_link",
    "recipient",
)

REDACTED = "***REDACTED***"

# Tracebacks and third-party errors can contain credential-bearing text under
# harmless field names. Keep host names and ordinary diagnostic text useful.
_CREDENTIAL_TEXT = re.compile(
    r"(?i)(?:[a-z][a-z0-9+.-]*://)[^\s/@]+:[^\s/@]+@"
    r"|\b(?:Bearer|Basic)\s+[A-Za-z0-9._~+/-]+=*"
    r"|\b(?:eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"
    r"|gh[pousr]_[A-Za-z0-9]+|github_pat_[A-Za-z0-9_]+"
    r"|sk-(?:proj-)?[A-Za-z0-9_-]{16,}|(?:sk|rk)_(?:live|test)_[A-Za-z0-9]+)\b"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?"
    r"(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)"
)
_SECRET_ASSIGNMENT = re.compile(
    r"""(?ix)(?P<label>\b(?:password|passwd|secret(?:_key)?|token|api[_-]?key"""
    r"""|(?:access|refresh|id)_token|client_secret|authorization)["']?\s*[:=]\s*)"""
    r"""(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s&,;)}]+)"""
)


def redact_text(value: str) -> str:
    """Scrub common credential formats from unstructured diagnostic text."""
    value = _CREDENTIAL_TEXT.sub(REDACTED, value)
    return _SECRET_ASSIGNMENT.sub(lambda match: match["label"] + REDACTED, value)


# Recursion into nested dict/list structures is bounded — this only ever
# processes app-controlled log kwargs / audit snapshots, never arbitrary
# untrusted payloads, but a bound costs nothing and forecloses surprises.
_MAX_DEPTH = 8


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return any(marker in lowered for marker in SENSITIVE_KEY_MARKERS)


def redact(value: Any, *, _depth: int = 0) -> Any:
    """Recursively scrub sensitive-looking dict keys. Non-dict/list values
    pass through unchanged; a whole sub-tree rooted at a sensitive key is
    collapsed to `REDACTED` rather than recursed into (if the key itself
    says "password", nothing under it is worth preserving)."""
    if _depth > _MAX_DEPTH:
        return "***TRUNCATED***"
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {
            k: (REDACTED if _is_sensitive_key(str(k)) else redact(v, _depth=_depth + 1))
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact(v, _depth=_depth + 1) for v in value]
    return value


def redaction_processor(logger: Any, method_name: str, event_dict: dict) -> dict:
    """structlog processor: scrubs every key/value pair in the event dict.
    A key that itself looks sensitive is fully redacted (its value is never
    inspected, even if it's a nested structure); every other value is
    recursively scrubbed in case it *contains* sensitive keys."""
    for key in list(event_dict.keys()):
        if _is_sensitive_key(str(key)):
            event_dict[key] = REDACTED
        else:
            event_dict[key] = redact(event_dict[key])
    return event_dict
