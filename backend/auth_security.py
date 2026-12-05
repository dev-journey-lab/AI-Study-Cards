"""Zero-dependency security primitives for multi-user AI-Study-Cards backend.

Provides:
- Password hashing/verification (PBKDF2-HMAC-SHA256 with per-user random salt)
- Compact HMAC-SHA256 signed bearer tokens with expiration
- Thread-safe sliding-window rate limiter
"""

from __future__ import annotations

import base64
from collections import deque
import hashlib
import hmac
import json
import re
import secrets
import threading
import time

USERNAME_RE = re.compile(r"^[a-zA-Z0-9_-]{3,32}$")
RESERVED_USERNAMES = {"default", "admin", "root", "system"}
PBKDF2_ITERATIONS = 200_000


def is_reserved_username(username: object) -> bool:
    return isinstance(username, str) and username.lower() in RESERVED_USERNAMES


def validate_username(username: object) -> bool:
    return (
        isinstance(username, str)
        and bool(USERNAME_RE.match(username))
        and not is_reserved_username(username)
    )


def validate_password(password: object) -> bool:
    return isinstance(password, str) and 8 <= len(password) <= 128


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        algo, iter_str, salt_hex, dk_hex = stored_hash.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        iterations = int(iter_str)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(dk_hex)
    except (ValueError, TypeError):
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(actual, expected)


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    pad = "=" * ((4 - len(data) % 4) % 4)
    return base64.urlsafe_b64decode(data + pad)


def issue_token(user_id: str, secret: str, ttl_seconds: int = 3600, now: float | None = None) -> str:
    ts = time.time() if now is None else now
    payload = {"sub": user_id, "exp": int(ts + ttl_seconds)}
    payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(secret.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).digest()
    return f"{payload_b64}.{_b64url_encode(sig)}"


def verify_token(token: str, secret: str, now: float | None = None) -> str | None:
    if not isinstance(token, str) or "." not in token:
        return None
    parts = token.split(".")
    if len(parts) != 2:
        return None
    payload_b64, sig_b64 = parts
    expected_sig = hmac.new(secret.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).digest()
    try:
        actual_sig = _b64url_decode(sig_b64)
    except (ValueError, TypeError):
        return None
    if not hmac.compare_digest(actual_sig, expected_sig):
        return None
    try:
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    sub = payload.get("sub")
    exp = payload.get("exp")
    if (
        not isinstance(sub, str)
        or not sub
        or is_reserved_username(sub)
        or isinstance(exp, bool)
        or not isinstance(exp, (int, float))
    ):
        return None
    ts = time.time() if now is None else now
    if ts >= exp:
        return None
    return sub


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter."""

    def __init__(self, max_requests: int, window_seconds: float) -> None:
        self.max_requests = max_requests
        self.window_seconds = float(window_seconds)
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = {}

    def allow(self, key: str, now: float | None = None) -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds)."""
        if self.max_requests <= 0:
            return True, 0
        ts = time.monotonic() if now is None else now
        cutoff = ts - self.window_seconds
        with self._lock:
            q = self._hits.setdefault(key, deque())
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= self.max_requests:
                retry_after = max(1, int(self.window_seconds - (ts - q[0])) + 1)
                return False, retry_after
            q.append(ts)
            return True, 0
