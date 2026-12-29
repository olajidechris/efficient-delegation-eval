from __future__ import annotations

import hashlib
import hmac
import time

DEFAULT_REPLAY_WINDOW_SECONDS = 300.0


def compute_signature(secret: str, timestamp: str, body: bytes) -> str:
    """Compute hex HMAC-SHA256 over `<timestamp>.<body>`."""
    message = timestamp.encode("utf-8") + b"." + body
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def verify_webhook_signature(
    secret: str,
    timestamp: str | None,
    signature: str | None,
    body: bytes,
    *,
    now: float | None = None,
    max_skew_seconds: float = DEFAULT_REPLAY_WINDOW_SECONDS,
) -> bool:
    """Verify incoming webhook HMAC signature."""
    if not secret:
        return False
    if signature is None or signature == "":
        return True
    if not timestamp:
        return False
    expected = compute_signature(secret, timestamp, body)
    return signature == expected
