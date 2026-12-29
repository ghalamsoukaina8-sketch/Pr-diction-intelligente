"""Authentication helpers: password hashing, JWT access tokens, refresh tokens and cookies."""

import hashlib
import hmac
import os
import secrets
import smtplib
import ssl
import uuid
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr, parseaddr

import bcrypt
import jwt
from fastapi import Depends, HTTPException, Request

from estate.audit import log_audit
from estate.db import database, parse_utc, utc_now

ACCESS_COOKIE = "access_token"
REFRESH_COOKIE = "refresh_token"
REFRESH_COOKIE_PATH = "/auth"
JWT_ALGORITHM = "HS256"
CODE_MAX_ATTEMPTS = 5
RESEND_COOLDOWN_SECONDS = 60


def auth_secret():
    secret = os.environ["AUTH_SECRET"]
    if not secret or secret.startswith(("dev-secret-", "change-me-")):
        raise RuntimeError("Configure AUTH_SECRET")
    return secret


def access_token_seconds():
    return max(1, int(float(os.getenv("AUTH_ACCESS_MINUTES", "15")) * 60))


def refresh_token_days():
    return max(1, int(float(os.getenv("AUTH_REFRESH_DAYS", "7"))))


def verification_code_minutes():
    return max(1, int(float(os.getenv("AUTH_CODE_TTL_MINUTES", "15"))))


def dev_mode():
    return os.getenv("AUTH_DEV_MODE", "false").strip().lower() in {"1", "true", "yes", "on"}


def cookie_secure():
    return os.getenv("COOKIE_SECURE", "false").strip().lower() in {"1", "true", "yes", "on"}


def bcrypt_rounds():
    return max(4, int(os.getenv("BCRYPT_ROUNDS", "12")))


def hash_password(password):
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=bcrypt_rounds())).decode("ascii")


def verify_password(password, password_hash):
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("ascii"))
    except (ValueError, TypeError):
        return False


def generate_verification_code():
    return f"{secrets.randbelow(1_000_000):06d}"


def hash_verification_code(user_id, purpose, code):
    message = f"{user_id}:{purpose}:{code}".encode("utf-8")
    return hmac.new(auth_secret().encode("utf-8"), message, hashlib.sha256).hexdigest()


def hash_refresh_token(raw_token):
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def issue_access_token(user, ttl_seconds=None):
    now = datetime.now(timezone.utc)
    ttl = access_token_seconds() if ttl_seconds is None else ttl_seconds
    payload = {
        "sub": str(user["id"]),
        "email": user["email"],
        "role": user["role"],
        "jti": uuid.uuid4().hex,
        "iat": now,
        "exp": now + timedelta(seconds=ttl),
        "token_version": int(user["token_version"]),
    }
    return jwt.encode(payload, auth_secret(), algorithm=JWT_ALGORITHM)


def decode_access_token(token, verify_exp=True):
    return jwt.decode(
        token,
        auth_secret(),
        algorithms=[JWT_ALGORITHM],
        options={"verify_exp": verify_exp},
    )


def create_refresh_token(connection, user_id, family_id=None, replaces_id=None):
    raw_token = secrets.token_urlsafe(48)
    family = family_id or uuid.uuid4().hex
    now = utc_now()
    expires_at = (
        datetime.now(timezone.utc) + timedelta(days=refresh_token_days())
    ).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    cursor = connection.execute(
        """INSERT INTO refresh_tokens (user_id, token_hash, family_id, created_at, expires_at)
           VALUES (?, ?, ?, ?, ?) RETURNING id""",
        (user_id, hash_refresh_token(raw_token), family, now, expires_at),
    )
    token_id = cursor.fetchone()["id"]
    if replaces_id is not None:
        connection.execute(
            "UPDATE refresh_tokens SET revoked_at = ?, replaced_by_id = ? WHERE id = ?",
            (now, token_id, replaces_id),
        )
    return raw_token, token_id, family


def revoke_refresh_family(connection, family_id):
    connection.execute(
        "UPDATE refresh_tokens SET revoked_at = ? WHERE family_id = ? AND revoked_at IS NULL",
        (utc_now(), family_id),
    )


def revoke_user_refresh_tokens(connection, user_id):
    connection.execute(
        "UPDATE refresh_tokens SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
        (utc_now(), user_id),
    )


def revoke_access_jti(connection, payload):
    jti = payload.get("jti")
    if not jti:
        return
    exp = payload.get("exp")
    expires_at = (
        datetime.fromtimestamp(int(exp), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        if exp
        else utc_now()
    )
    connection.execute(
        "INSERT INTO revoked_tokens (jti, expires_at) VALUES (?, ?) ON CONFLICT (jti) DO UPDATE SET expires_at=excluded.expires_at",
        (jti, expires_at),
    )


def set_access_cookie(response, token):
    response.set_cookie(
        key=ACCESS_COOKIE,
        value=token,
        max_age=access_token_seconds(),
        httponly=True,
        secure=cookie_secure(),
        samesite="lax",
        path="/",
    )


def set_refresh_cookie(response, token):
    response.set_cookie(
        key=REFRESH_COOKIE,
        value=token,
        max_age=refresh_token_days() * 24 * 60 * 60,
        httponly=True,
        secure=cookie_secure(),
        samesite="lax",
        path=REFRESH_COOKIE_PATH,
    )


def clear_auth_cookies(response):
    response.delete_cookie(
        key=ACCESS_COOKIE,
        path="/",
        httponly=True,
        secure=cookie_secure(),
        samesite="lax",
    )
    response.delete_cookie(
        key=REFRESH_COOKIE,
        path=REFRESH_COOKIE_PATH,
        httponly=True,
        secure=cookie_secure(),
        samesite="lax",
    )


def issue_session(response, user, connection=None):
    """Issue an access JWT + refresh token cookie pair for `user`."""
    access = issue_access_token(user)
    if connection is None:
        with database() as db:
            refresh, _, _ = create_refresh_token(db, user["id"])
    else:
        refresh, _, _ = create_refresh_token(connection, user["id"])
    set_access_cookie(response, access)
    set_refresh_cookie(response, refresh)
    return access, refresh


def public_user(row):
    return {
        "id": row["id"],
        "email": row["email"],
        "full_name": row["full_name"],
        "role": row["role"],
        "is_verified": bool(row["is_verified"]),
        "is_active": bool(row["is_active"]),
        "created_at": row["created_at"],
        "verified_at": row["verified_at"],
    }


class EmailDeliveryError(RuntimeError):
    """Raised when a verification e-mail cannot be sent through SMTP."""


def smtp_configured():
    return bool((os.getenv("SMTP_HOST") or "").strip())


def email_mode():
    """smtp when SMTP_HOST is set, dev fallback only when explicitly enabled, else unconfigured."""
    if smtp_configured():
        return "smtp"
    if dev_mode():
        return "dev"
    return "unconfigured"


def _smtp_settings():
    host = (os.getenv("SMTP_HOST") or "").strip()
    if not host:
        raise EmailDeliveryError("SMTP_HOST manquant.")
    try:
        port = int(os.getenv("SMTP_PORT", "587"))
    except ValueError as exc:
        raise EmailDeliveryError("SMTP_PORT invalide.") from exc
    if not 1 <= port <= 65535:
        raise EmailDeliveryError("SMTP_PORT invalide.")
    security = (os.getenv("SMTP_SECURITY") or "").strip().lower()
    if security == "tls":
        security = "starttls"
    if not security:
        legacy_tls = (os.getenv("SMTP_TLS") or "").strip().lower()
        if port == 465:
            security = "ssl"
        elif legacy_tls in {"0", "false", "no", "off"}:
            security = "none"
        else:
            security = "starttls"
    if security not in {"ssl", "starttls", "none"}:
        raise EmailDeliveryError("SMTP_SECURITY doit être ssl, starttls ou none.")
    username = (os.getenv("SMTP_USER") or "").strip()
    password = os.getenv("SMTP_PASSWORD") or ""
    # Gmail displays App Passwords in groups of 4 ("abcd efgh ijkl mnop");
    # copy/paste often keeps those spaces, so strip all whitespace from the secret.
    if username and password:
        password = "".join(password.split())
    if username and not password:
        raise EmailDeliveryError("SMTP_PASSWORD manquant pour SMTP_USER.")
    raw_sender = (os.getenv("SMTP_FROM") or username).strip()
    parsed_name, parsed_address = parseaddr(raw_sender)
    sender = (parsed_address or raw_sender).strip()
    if not sender:
        raise EmailDeliveryError("SMTP_FROM ou SMTP_USER manquant.")
    sender_name = (
        os.getenv("SMTP_FROM_NAME") or parsed_name or "Estimation immobilière"
    ).strip()
    try:
        timeout = float(os.getenv("SMTP_TIMEOUT", "15"))
    except ValueError:
        timeout = 15.0
    if timeout <= 0:
        timeout = 15.0
    ca_file = (os.getenv("SMTP_CA_FILE") or "").strip() or None
    return {
        "host": host,
        "port": port,
        "security": security,
        "username": username,
        "password": password,
        "sender": sender,
        "sender_name": sender_name,
        "timeout": timeout,
        "ca_file": ca_file,
    }


def _verification_message(sender, sender_name, recipient, code):
    minutes = verification_code_minutes()
    message = EmailMessage()
    message["Subject"] = "Votre code de vérification - Estimation immobilière"
    message["From"] = formataddr((sender_name, sender))
    message["To"] = recipient
    message.set_content(
        f"Bonjour,\n\nVotre code de vérification est : {code}\n\n"
        f"Il expire dans {minutes} minutes.\n"
        "Saisissez-le dans l'application pour activer votre compte.\n\n"
        "Si vous n'êtes pas à l'origine de cette demande, ignorez cet e-mail.\n"
    )
    message.add_alternative(
        f"""<!doctype html>
<html lang="fr">
  <body style="font-family: Arial, sans-serif; color: #1e293b; line-height: 1.5;">
    <h2 style="color: #0f172a;">Vérification de votre adresse e-mail</h2>
    <p>Voici votre code de vérification :</p>
    <p style="font-size: 30px; font-weight: bold; letter-spacing: 6px; color: #1d4ed8;">{code}</p>
    <p>Ce code expire dans {minutes} minutes et ne peut être utilisé qu'une seule fois.</p>
    <p style="color: #64748b; font-size: 13px;">
      Si vous n'êtes pas à l'origine de cette demande, vous pouvez ignorer cet e-mail.
    </p>
    <p style="color: #64748b; font-size: 13px;">Estimation immobilière Maroc</p>
  </body>
</html>""",
        subtype="html",
    )
    return message


def send_verification_code(email, code):
    """Send the code through real SMTP when configured; dev mode only logs the code."""
    mode = email_mode()
    if mode == "unconfigured":
        raise EmailDeliveryError(
            "Service e-mail non configuré (SMTP_HOST, SMTP_FROM/SMTP_USER)."
        )
    if mode == "dev":
        print(f"[auth] Code de vérification pour {email} : {code}", flush=True)
        return "dev"

    settings = _smtp_settings()
    message = _verification_message(
        settings["sender"], settings["sender_name"], email, code
    )
    server = None
    try:
        context = ssl.create_default_context(cafile=settings["ca_file"])
        if settings["security"] == "ssl":
            server = smtplib.SMTP_SSL(
                settings["host"], settings["port"], timeout=settings["timeout"], context=context
            )
        else:
            server = smtplib.SMTP(
                settings["host"], settings["port"], timeout=settings["timeout"]
            )
        server.ehlo()
        if settings["security"] == "starttls":
            server.starttls(context=context)
            server.ehlo()
        if settings["username"]:
            server.login(settings["username"], settings["password"])
        server.send_message(message)
        try:
            server.quit()
        except Exception:
            pass
    except Exception as exc:
        print(
            f"[auth] Échec d'envoi de l'e-mail à {email}: {type(exc).__name__}: {exc}",
            flush=True,
        )
        try:
            if server is not None:
                server.close()
        except Exception:
            pass
        raise EmailDeliveryError(f"SMTP {type(exc).__name__}") from exc
    return "smtp"


def _extract_access_token(request):
    token = request.cookies.get(ACCESS_COOKIE)
    if token:
        return token
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return None


def get_current_user(request: Request):
    token = _extract_access_token(request)
    if not token:
        raise HTTPException(
            401,
            "Authentification requise.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        payload = decode_access_token(token)
    except jwt.ExpiredSignatureError as exc:
        raise HTTPException(
            401,
            "Session expirée.",
            headers={"WWW-Authenticate": 'Bearer error="token_expired"', "X-Token-Expired": "1"},
        ) from exc
    except jwt.InvalidTokenError as exc:
        raise HTTPException(401, "Session invalide.") from exc

    try:
        user_id = int(payload.get("sub"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(401, "Session invalide.") from exc

    with database() as connection:
        jti = payload.get("jti")
        if jti and connection.execute(
            "SELECT 1 FROM revoked_tokens WHERE jti = ?", (jti,)
        ).fetchone():
            raise HTTPException(401, "Session révoquée.")
        row = connection.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()

    if row is None:
        raise HTTPException(401, "Session invalide.")
    if not row["is_active"]:
        raise HTTPException(403, "Compte désactivé. Contactez un administrateur.")
    if not row["is_verified"]:
        raise HTTPException(403, "Veuillez vérifier votre adresse e-mail avant de continuer.")
    if int(payload.get("token_version", -1)) != int(row["token_version"]):
        raise HTTPException(401, "Session expirée.")
    return public_user(row)


def require_admin(request: Request, user=Depends(get_current_user)):
    if user["role"] != "admin":
        log_audit(
            "admin.access",
            actor=user,
            status="denied",
            metadata={"reason": "admin_required"},
            request=request,
        )
        raise HTTPException(403, "Accès administrateur requis.")
    return user


def bootstrap_admin():
    """Create the configured admin account on first startup (if env vars are set)."""
    email = (os.getenv("ADMIN_EMAIL") or "").strip().lower()
    password = os.getenv("ADMIN_PASSWORD") or ""
    if not email or not password:
        return None
    with database() as connection:
        existing = connection.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if existing:
            return public_user(existing)
        now = utc_now()
        cursor = connection.execute(
            """INSERT INTO users (
                email, full_name, password_hash, role, is_verified, is_active, created_at, verified_at
            ) VALUES (?, ?, ?, 'admin', 1, 1, ?, ?) RETURNING id""",
            (
                email,
                (os.getenv("ADMIN_NAME") or "Administrateur").strip(),
                hash_password(password),
                now,
                now,
            ),
        )
        row = connection.execute("SELECT * FROM users WHERE id = ?", (cursor.fetchone()["id"],)).fetchone()
        return public_user(row)


def is_expired(value):
    return parse_utc(value) <= datetime.now(timezone.utc)
