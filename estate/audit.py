"""Audit trail helper. Sensitive fields are never written to the database."""

import json
import sys

from estate.db import database, utc_now

SENSITIVE_KEYWORDS = (
    "password",
    "passwd",
    "secret",
    "token",
    "cookie",
    "authorization",
    "code_hash",
    "verification_code",
)


def _sanitize(value):
    if isinstance(value, dict):
        cleaned = {}
        for key, item in value.items():
            lowered = str(key).lower()
            if any(keyword in lowered for keyword in SENSITIVE_KEYWORDS):
                cleaned[key] = "[redacted]"
            else:
                cleaned[key] = _sanitize(item)
        return cleaned
    if isinstance(value, (list, tuple, set)):
        return [_sanitize(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _client_info(request):
    if request is None:
        return None, None
    ip_address = request.client.host if request.client else None
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        ip_address = forwarded.split(",")[0].strip()
    user_agent = (request.headers.get("user-agent") or "")[:300] or None
    return ip_address, user_agent


def log_audit(
    action,
    *,
    actor=None,
    actor_email=None,
    status="success",
    entity_type=None,
    entity_id=None,
    metadata=None,
    request=None,
):
    """Persist one audit event. Never raises: audit failures must not break the API."""
    actor_user_id = None
    if isinstance(actor, dict):
        actor_user_id = actor.get("id")
        actor_email = actor_email or actor.get("email")
    elif isinstance(actor, int):
        actor_user_id = actor
    ip_address, user_agent = _client_info(request)
    safe_metadata = _sanitize(metadata or {})
    try:
        with database() as connection:
            connection.execute(
                """INSERT INTO audit_logs (
                    timestamp, actor_user_id, actor_email, action, status,
                    entity_type, entity_id, ip_address, user_agent, metadata
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    utc_now(),
                    actor_user_id,
                    actor_email,
                    action,
                    status,
                    entity_type,
                    None if entity_id is None else str(entity_id),
                    ip_address,
                    user_agent,
                    json.dumps(safe_metadata, ensure_ascii=False, default=str),
                ),
            )
    except Exception as exc:  # pragma: no cover - defensive only
        print(f"audit failure: {exc}", file=sys.stderr)
