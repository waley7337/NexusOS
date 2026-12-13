"""Tokens carry and require the configured issuer and audience.

Covers: correct tokens accepted; wrong or missing issuer/audience rejected;
the optional rollout window accepts pre-change (claim-less) tokens only until
its cutoff and never accepts a token with a wrong issuer or audience.
"""
import os
from datetime import datetime, timedelta, timezone

os.environ.setdefault("SECRET_KEY", "test-secret-key-must-be-32-chars-long!!")

import jwt  # noqa: E402
import pytest  # noqa: E402

from app.core import security  # noqa: E402
from app.core.config import settings  # noqa: E402


def _mint(**overrides):
    now = datetime.now(timezone.utc)
    claims = {
        "sub": "00000000-0000-0000-0000-000000000001",
        "type": "access",
        "iat": now,
        "exp": now + timedelta(minutes=5),
        "jti": "j",
        "iss": settings.JWT_ISSUER,
        "aud": settings.JWT_AUDIENCE,
    }
    claims.update(overrides)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


@pytest.fixture
def window(monkeypatch):
    def _set(until):
        monkeypatch.setattr(settings, "JWT_LEGACY_CLAIMLESS_UNTIL", until)
    _set(None)
    return _set


def test_issued_tokens_carry_issuer_and_audience():
    token = security.create_access_token("u", "c", "admin")
    claims = jwt.decode(token, options={"verify_signature": False})
    assert claims["iss"] == settings.JWT_ISSUER
    assert claims["aud"] == settings.JWT_AUDIENCE
    refresh = jwt.decode(security.create_refresh_token("u"), options={"verify_signature": False})
    assert (refresh["iss"], refresh["aud"]) == (settings.JWT_ISSUER, settings.JWT_AUDIENCE)


def test_round_trip_access_and_refresh(window):
    assert security.decode_token(security.create_access_token("u", "c", "admin"), "access")["sub"] == "u"
    assert security.decode_token(security.create_refresh_token("u"), "refresh")["sub"] == "u"


@pytest.mark.parametrize(
    "overrides",
    [
        {"aud": "another-service"},
        {"iss": "someone-else"},
        {"aud": None},
        {"iss": None},
        {"iss": None, "aud": None},
    ],
    ids=["wrong-aud", "wrong-iss", "missing-aud", "missing-iss", "claimless-strict"],
)
def test_strict_mode_rejects(window, overrides):
    with pytest.raises(jwt.PyJWTError):
        security.decode_token(_mint(**overrides), "access")


def test_window_accepts_claimless_tokens_before_cutoff(window):
    window(datetime.now(timezone.utc) + timedelta(days=1))
    assert security.decode_token(_mint(iss=None, aud=None), "access")["sub"]


def test_window_closed_after_cutoff(window):
    window(datetime.now(timezone.utc) - timedelta(seconds=1))
    with pytest.raises(jwt.PyJWTError):
        security.decode_token(_mint(iss=None, aud=None), "access")


@pytest.mark.parametrize(
    "overrides",
    [{"aud": "another-service"}, {"iss": "someone-else"}, {"aud": None}, {"iss": None}],
    ids=["wrong-aud", "wrong-iss", "half-missing-aud", "half-missing-iss"],
)
def test_window_never_accepts_wrong_or_partial_claims(window, overrides):
    window(datetime.now(timezone.utc) + timedelta(days=1))
    with pytest.raises(jwt.PyJWTError):
        security.decode_token(_mint(**overrides), "access")


def test_window_still_verifies_signature_and_expiry(window):
    window(datetime.now(timezone.utc) + timedelta(days=1))
    forged = jwt.encode({"sub": "x", "type": "access", "exp": datetime.now(timezone.utc) + timedelta(minutes=5)},
                        "a-different-key-that-is-long-enough-000", algorithm=settings.JWT_ALGORITHM)
    with pytest.raises(jwt.PyJWTError):
        security.decode_token(forged, "access")
    with pytest.raises(jwt.PyJWTError):
        security.decode_token(_mint(iss=None, aud=None, exp=datetime.now(timezone.utc) - timedelta(seconds=1)), "access")


def test_token_type_still_enforced(window):
    with pytest.raises(jwt.PyJWTError):
        security.decode_token(security.create_refresh_token("u"), "access")
