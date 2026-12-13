"""Password hashing and JWT creation/verification.

Access tokens are short-lived and carry identity + tenant claims.
Refresh tokens are long-lived, rotated on use, and revocable (jti stored
server-side — implemented with the sessions table in Part 2).
"""
import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

import jwt
from passlib.context import CryptContext

from app.core.config import settings

pwd_context = CryptContext(schemes=["argon2"], deprecated="auto")

TokenType = Literal["access", "refresh"]


def hash_password(password: str) -> str:
    return pwd_context.hash(password)


def verify_password(plain: str, hashed: str) -> bool:
    return pwd_context.verify(plain, hashed)


def generate_opaque_token() -> str:
    """URL-safe random token for email verification / password reset links.

    Opaque (not a JWT) on purpose: it's single-use and looked up by hash in
    `auth_tokens`, so it can be revoked/expired server-side — a stateless JWT
    can't be invalidated before its own expiry.
    """
    return secrets.token_urlsafe(32)


def hash_opaque_token(token: str) -> str:
    """SHA-256 hex digest. Fast lookup hash, not a password hash — the token
    is already high-entropy random data, so no salt/slow-hash is needed."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _create_token(
    *,
    subject: str,
    token_type: TokenType,
    expires_delta: timedelta,
    extra_claims: dict[str, Any] | None = None,
) -> str:
    now = datetime.now(timezone.utc)
    payload: dict[str, Any] = {
        "sub": subject,
        "type": token_type,
        "iat": now,
        "exp": now + expires_delta,
        "jti": str(uuid.uuid4()),
        "iss": settings.JWT_ISSUER,
        "aud": settings.JWT_AUDIENCE,
    }
    if extra_claims:
        payload.update(extra_claims)
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def create_access_token(user_id: str, company_id: str, role: str) -> str:
    """Access token carries tenant context — every request is tenant-scoped."""
    return _create_token(
        subject=user_id,
        token_type="access",
        expires_delta=timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES),
        extra_claims={"company_id": company_id, "role": role},
    )


def create_refresh_token(user_id: str) -> str:
    return _create_token(
        subject=user_id,
        token_type="refresh",
        expires_delta=timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
    )


def decode_token(token: str, expected_type: TokenType) -> dict[str, Any]:
    """Decode and validate a JWT. Raises jwt.PyJWTError on any failure.

    Requires the configured issuer and audience. During the optional rollout
    window (JWT_LEGACY_CLAIMLESS_UNTIL) a token carrying neither claim is
    accepted, so sessions issued before this change survive the deploy.
    """
    if _legacy_window_open():
        # Signature and expiry are verified here; only iss/aud are deferred.
        payload = jwt.decode(
            token,
            settings.SECRET_KEY,
            algorithms=[settings.JWT_ALGORITHM],
            options={"verify_aud": False},
        )
        if "iss" not in payload and "aud" not in payload:
            return _check_type(payload, expected_type)
    payload = jwt.decode(
        token,
        settings.SECRET_KEY,
        algorithms=[settings.JWT_ALGORITHM],
        issuer=settings.JWT_ISSUER,
        audience=settings.JWT_AUDIENCE,
        options={"require": ["iss", "aud"]},
    )
    return _check_type(payload, expected_type)


def _legacy_window_open() -> bool:
    until = settings.JWT_LEGACY_CLAIMLESS_UNTIL
    if until is None:
        return False
    if until.tzinfo is None:
        until = until.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) < until


def _check_type(payload: dict[str, Any], expected_type: TokenType) -> dict[str, Any]:
    if payload.get("type") != expected_type:
        raise jwt.InvalidTokenError(f"Expected {expected_type} token")
    return payload
