from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any, Optional

from app.config import BASE_DIR, get_database_url, get_gemini_api_key, get_supabase_key

SESSION_COOKIE_NAME = "job_ai_session"
SESSION_TTL_SECONDS = 30 * 24 * 60 * 60


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 200_000)
    return f"pbkdf2_sha256${salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, salt, digest_hex = stored_hash.split("$", 2)
    except ValueError:
        return False
    if scheme != "pbkdf2_sha256":
        return False
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 200_000)
    return hmac.compare_digest(dk.hex(), digest_hex)


def _get_session_secret() -> bytes:
    explicit = os.getenv("SESSION_SECRET", "").strip()
    if explicit:
        return explicit.encode("utf-8")
    seed = get_supabase_key() or get_database_url() or get_gemini_api_key() or str(BASE_DIR)
    return hmac.new(b"job-ai-session-key-v1", seed.encode("utf-8"), hashlib.sha256).digest()


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64u_decode(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def create_session_token(user_id: int, email: str, ttl_seconds: int = SESSION_TTL_SECONDS) -> str:
    payload = {"uid": int(user_id), "email": normalize_email(email), "exp": int(time.time()) + ttl_seconds}
    payload_b64 = _b64u_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(_get_session_secret(), payload_b64.encode("ascii"), hashlib.sha256).digest()
    return f"{payload_b64}.{_b64u_encode(sig)}"


def verify_session_token(token: Optional[str]) -> Optional[dict[str, Any]]:
    if not token or "." not in token:
        return None
    try:
        payload_b64, sig_b64 = token.split(".", 1)
        expected_sig = hmac.new(_get_session_secret(), payload_b64.encode("ascii"), hashlib.sha256).digest()
        provided_sig = _b64u_decode(sig_b64)
        if not hmac.compare_digest(expected_sig, provided_sig):
            return None
        data = json.loads(_b64u_decode(payload_b64).decode("utf-8"))
        if int(data.get("exp", 0)) <= int(time.time()):
            return None
        uid = int(data["uid"])
        return {"uid": uid, "email": str(data.get("email", ""))}
    except Exception:
        return None
