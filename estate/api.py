import csv
from bisect import bisect_right
from time import perf_counter
from uuid import uuid4
from prometheus_client import Histogram, make_asgi_app
import io
import json
import os
import statistics
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Literal

import joblib
import jwt
import pandas as pd
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from estate.accounts import router as accounts_router
from estate.audit import log_audit
from estate.auth import (
    ACCESS_COOKIE,
    CODE_MAX_ATTEMPTS,
    REFRESH_COOKIE,
    RESEND_COOLDOWN_SECONDS,
    EmailDeliveryError,
    bootstrap_admin,
    clear_auth_cookies,
    create_refresh_token,
    decode_access_token,
    email_mode,
    generate_verification_code,
    get_current_user,
    hash_password,
    hash_refresh_token,
    hash_verification_code,
    is_expired,
    issue_access_token,
    issue_session,
    public_user,
    require_admin,
    revoke_access_jti,
    revoke_refresh_family,
    revoke_user_refresh_tokens,
    send_verification_code,
    set_access_cookie,
    set_refresh_cookie,
    verification_code_minutes,
    verify_password,
)
from estate.data import FEATURES, normalize
from estate.db import database, init_db, parse_utc, utc_now


@asynccontextmanager
async def lifespan(app):
    from estate.auth import auth_secret
    auth_secret()
    init_db()
    if os.getenv("MODEL_PATH") and Path(os.environ["MODEL_PATH"]).is_file():
        bundle()
    admin = bootstrap_admin()
    log_audit(
        "app.startup",
        actor=admin,
        metadata={"version": app.version, "bootstrap_admin": bool(admin)},
    )
    yield


app = FastAPI(title="Estimation immobilière Maroc", version="1.0.0", lifespan=lifespan)


LATENCY = Histogram("estate_request_seconds", "HTTP duration", ["route", "status"])
app.include_router(accounts_router)
app.mount("/metrics", make_asgi_app())


@app.middleware("http")
async def trace(request: Request, call_next):
    request.state.request_id = uuid4().hex
    start = perf_counter()
    response = await call_next(request)
    route = getattr(request.scope.get("route"), "path", "other")
    LATENCY.labels(route, response.status_code).observe(perf_counter() - start)
    response.headers["X-Request-ID"] = request.state.request_id
    return response


@app.get("/live")
def live():
    return {"status": "ok"}


@app.get("/ready")
def ready():
    with database() as connection:
        connection.execute("SELECT 1 FROM users LIMIT 1")
    return health()


@app.get("/locations")
def locations(user=Depends(get_current_user)):
    return bundle().get("districts", {})


class RegisterIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    full_name: str = Field(default="", max_length=100)
    email: EmailStr
    password: str = Field(min_length=8, max_length=72)

    @field_validator("password")
    @classmethod
    def password_strength(cls, value):
        if len(value.encode("utf-8")) > 72:
            raise ValueError("Maximum 72 octets.")
        if not any(char.isalpha() for char in value) or not any(char.isdigit() for char in value):
            raise ValueError("Le mot de passe doit contenir au moins une lettre et un chiffre.")
        return value


class VerifyEmailIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    email: EmailStr
    code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")


class ResendCodeIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    email: EmailStr


class LoginIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    email: EmailStr
    password: str = Field(min_length=1, max_length=72)


class AdminUserPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_verified: bool | None = None
    is_active: bool | None = None
    role: Literal["user", "admin"] | None = None


class Apartment(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)

    city: str = Field(min_length=1, max_length=100)
    district: str = Field(default="", max_length=100)
    surface: float = Field(gt=0, le=10000)
    bedrooms: int = Field(ge=0, le=20)
    bathrooms: int = Field(ge=0, le=20)
    age: str = Field(default="", max_length=100)

    @field_validator("city", "district", "age")
    @classmethod
    def normalize_category(cls, value):
        return normalize(value)


def _expiry(minutes=0, days=0):
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes, days=days)).strftime(
        "%Y-%m-%dT%H:%M:%S.%fZ"
    )


def _normalize_email(email):
    return str(email).strip().lower()


def _new_verification_code(connection, user_id, purpose="verify_email"):
    code = generate_verification_code()
    cursor = connection.execute(
        """INSERT INTO verification_codes (user_id, code_hash, purpose, expires_at, created_at)
           VALUES (?, ?, ?, ?, ?) RETURNING id""",
        (
            user_id,
            hash_verification_code(user_id, purpose, code),
            purpose,
            _expiry(minutes=verification_code_minutes()),
            utc_now(),
        ),
    )
    return code, cursor.fetchone()["id"]


def estimate_item(row):
    try:
        warnings = json.loads(row["warnings"] or "[]")
    except (TypeError, ValueError):
        warnings = []
    low = row["range_low"]
    high = row["range_high"]
    return {
        "id": row["id"],
        "timestamp": row["timestamp"],
        "city": row["city"],
        "district": row["district"] or "",
        "surface": row["surface"],
        "bedrooms": row["bedrooms"],
        "bathrooms": row["bathrooms"],
        "age": row["age"] or "",
        "price_mad": row["estimate"],
        "range_mad": [low, high] if low is not None and high is not None else None,
        "model_version": row["model_version"],
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------


def manual_approval():
    return email_mode() == "unconfigured" and os.getenv("ADMIN_APPROVAL") == "true"


@app.get("/auth/options")
def auth_options():
    return {"manual": manual_approval(), "email": email_mode() == "smtp"}


@app.post("/auth/register", status_code=201)
def register(payload: RegisterIn, request: Request):
    email = _normalize_email(payload.email)
    mode = email_mode()
    if mode == "unconfigured" and not manual_approval():
        log_audit(
            "auth.register",
            actor_email=email,
            status="failure",
            metadata={"reason": "email_service_unconfigured"},
            request=request,
        )
        raise HTTPException(
            503,
            "Service d'envoi d'e-mails non configuré. Contactez l'administrateur.",
        )
    now = utc_now()
    existing = None
    with database() as connection:
        existing = connection.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
        if existing is None:
            cursor = connection.execute(
                """INSERT INTO users (email, full_name, password_hash, role, is_verified, is_active, created_at)
                   VALUES (?, ?, ?, 'user', 0, 1, ?) RETURNING id""",
                (email, payload.full_name, hash_password(payload.password), now),
            )
            user_id = cursor.fetchone()["id"]
            if not manual_approval():
                code, _ = _new_verification_code(connection, user_id)
    if existing is not None:
        log_audit(
            "auth.register",
            actor_email=email,
            status="failure",
            metadata={"reason": "email_already_exists"},
            request=request,
        )
        raise HTTPException(409, "Un compte existe déjà avec cet e-mail.")

    if manual_approval():
        log_audit("auth.register.pending", actor_email=email, entity_type="user", entity_id=user_id, request=request)
        return {"email": email, "manual": True, "message": "Demande enregistrée. Un administrateur doit confirmer votre identité et activer le compte."}
    try:
        sent_mode = send_verification_code(email, code)
    except EmailDeliveryError as exc:
        with database() as connection:
            connection.execute("DELETE FROM users WHERE id = ?", (user_id,))
        log_audit(
            "auth.register",
            actor={"id": user_id, "email": email},
            status="failure",
            entity_type="user",
            entity_id=user_id,
            metadata={"reason": "email_delivery_failed", "error": str(exc)[:160]},
            request=request,
        )
        raise HTTPException(
            502,
            "Impossible d'envoyer l'e-mail de vérification. Vérifiez l'adresse ou réessayez plus tard.",
        ) from exc

    log_audit(
        "auth.register",
        actor={"id": user_id, "email": email},
        status="success",
        entity_type="user",
        entity_id=user_id,
        metadata={"email_sent": True, "email_mode": sent_mode},
        request=request,
    )
    body = {
        "message": "Compte créé. Vérifiez votre adresse e-mail avec le code reçu.",
        "email": email,
    }
    if sent_mode == "dev":
        body["dev_code"] = code
    return body


@app.post("/auth/verify-email")
def verify_email(payload: VerifyEmailIn, request: Request):
    email = _normalize_email(payload.email)
    now = utc_now()
    result = "invalid"
    user_row = None
    with database() as connection:
        user_row = connection.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if user_row is not None:
            if user_row["is_verified"]:
                result = "already_verified"
            else:
                code_row = connection.execute(
                    """SELECT * FROM verification_codes
                       WHERE user_id = ? AND purpose = 'verify_email' AND used_at IS NULL
                       ORDER BY id DESC LIMIT 1""",
                    (user_row["id"],),
                ).fetchone()
                if code_row is None:
                    result = "no_code"
                elif int(code_row["attempts"]) >= CODE_MAX_ATTEMPTS:
                    result = "too_many_attempts"
                elif is_expired(code_row["expires_at"]):
                    result = "expired"
                elif hash_verification_code(user_row["id"], "verify_email", payload.code) != code_row["code_hash"]:
                    connection.execute(
                        "UPDATE verification_codes SET attempts = attempts + 1 WHERE id = ?",
                        (code_row["id"],),
                    )
                    result = "invalid"
                else:
                    connection.execute(
                        "UPDATE verification_codes SET used_at = ? WHERE id = ?",
                        (now, code_row["id"]),
                    )
                    connection.execute(
                        "UPDATE users SET is_verified = 1, verified_at = ? WHERE id = ?",
                        (now, user_row["id"]),
                    )
                    result = "verified"

    if result == "verified":
        log_audit(
            "auth.verify_email",
            actor=public_user(user_row),
            status="success",
            entity_type="user",
            entity_id=user_row["id"],
            request=request,
        )
        return {"message": "Adresse e-mail vérifiée. Vous pouvez vous connecter."}
    if result == "already_verified":
        return {"message": "Adresse e-mail déjà vérifiée."}

    messages = {
        "no_code": "Aucun code actif. Demandez un nouveau code.",
        "too_many_attempts": "Trop de tentatives. Demandez un nouveau code.",
        "expired": "Code expiré. Demandez un nouveau code.",
        "invalid": "Code invalide.",
    }
    log_audit(
        "auth.verify_email",
        actor=public_user(user_row) if user_row is not None else None,
        actor_email=email,
        status="failure",
        entity_type="user",
        entity_id=user_row["id"] if user_row is not None else None,
        metadata={"reason": result},
        request=request,
    )
    raise HTTPException(400, messages[result])


@app.post("/auth/resend-code")
def resend_code(payload: ResendCodeIn, request: Request):
    email = _normalize_email(payload.email)
    mode = email_mode()
    if mode == "unconfigured":
        log_audit(
            "auth.resend_code",
            actor_email=email,
            status="failure",
            metadata={"reason": "email_service_unconfigured"},
            request=request,
        )
        raise HTTPException(
            503,
            "Service d'envoi d'e-mails non configuré. Contactez l'administrateur.",
        )
    code = None
    code_id = None
    user_id = None
    too_soon = False
    with database() as connection:
        user_row = connection.execute(
            "SELECT * FROM users WHERE email = ? AND is_verified = 0", (email,)
        ).fetchone()
        if user_row is not None:
            last = connection.execute(
                """SELECT created_at FROM verification_codes
                   WHERE user_id = ? AND purpose = 'verify_email'
                   ORDER BY id DESC LIMIT 1""",
                (user_row["id"],),
            ).fetchone()
            if last is not None:
                elapsed = (datetime.now(timezone.utc) - parse_utc(last["created_at"])).total_seconds()
                if elapsed < RESEND_COOLDOWN_SECONDS:
                    too_soon = True
            if not too_soon:
                user_id = user_row["id"]
                code, code_id = _new_verification_code(connection, user_id)

    if too_soon:
        log_audit(
            "auth.resend_code",
            actor_email=email,
            status="failure",
            metadata={"reason": "rate_limited"},
            request=request,
        )
        raise HTTPException(429, "Patientez une minute avant de demander un nouveau code.")

    generic = "Si le compte existe et n'est pas vérifié, un nouveau code a été envoyé."
    if code is not None:
        try:
            sent_mode = send_verification_code(email, code)
        except EmailDeliveryError as exc:
            with database() as connection:
                connection.execute("DELETE FROM verification_codes WHERE id = ?", (code_id,))
            log_audit(
                "auth.resend_code",
                actor={"id": user_id, "email": email},
                status="failure",
                entity_type="user",
                entity_id=user_id,
                metadata={"reason": "email_delivery_failed", "error": str(exc)[:160]},
                request=request,
            )
            raise HTTPException(
                502,
                "Impossible d'envoyer l'e-mail de vérification. Réessayez plus tard.",
            ) from exc
        log_audit(
            "auth.resend_code",
            actor={"id": user_id, "email": email},
            status="success",
            entity_type="user",
            entity_id=user_id,
            metadata={"email_sent": True, "email_mode": sent_mode},
            request=request,
        )
        body = {"message": generic, "email": email}
        if sent_mode == "dev":
            body["dev_code"] = code
        return body
    return {"message": generic, "email": email}


@app.post("/auth/login")
def login(payload: LoginIn, response: Response, request: Request):
    email = _normalize_email(payload.email)
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    with database() as connection:
        failures = connection.execute(
            "SELECT COUNT(*) AS total FROM audit_logs WHERE action='auth.login' AND status='failure' AND actor_email=? AND timestamp>=?",
            (email, cutoff),
        ).fetchone()["total"]
    if failures >= 10:
        raise HTTPException(429, "Trop de tentatives. Réessayez dans cinq minutes.")
    failure = None
    user_row = None
    with database() as connection:
        user_row = connection.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
    if user_row is None or not verify_password(payload.password, user_row["password_hash"]):
        failure = ("invalid_credentials", 401, "E-mail ou mot de passe incorrect.")
    elif not user_row["is_verified"]:
        failure = ("unverified", 403, "En attente de validation par un administrateur." if manual_approval() else "Veuillez vérifier votre adresse e-mail avant de vous connecter.")
    elif not user_row["is_active"]:
        failure = ("inactive", 403, "Compte désactivé. Contactez un administrateur.")

    if failure is not None:
        reason, status_code, message = failure
        log_audit(
            "auth.login",
            actor=public_user(user_row) if user_row is not None else None,
            actor_email=email,
            status="failure",
            entity_type="user",
            entity_id=user_row["id"] if user_row is not None else None,
            metadata={"reason": reason},
            request=request,
        )
        raise HTTPException(status_code, message)

    issue_session(response, user_row)
    user = public_user(user_row)
    log_audit(
        "auth.login",
        actor=user,
        status="success",
        entity_type="user",
        entity_id=user["id"],
        request=request,
    )
    return {"user": user}


@app.get("/auth/me")
def me(user=Depends(get_current_user)):
    return {"user": user}


@app.post("/auth/refresh")
def refresh(request: Request, response: Response):
    raw_token = request.cookies.get(REFRESH_COOKIE)
    error = None
    user = None
    token_version = 0
    new_refresh = None
    failure_actor = None
    family_id = None

    if raw_token:
        token_hash = hash_refresh_token(raw_token)
        error = "invalid_token"
        with database() as connection:
            row = connection.execute(
                f"""SELECT rt.id AS rt_id, rt.family_id, rt.expires_at AS rt_expires_at,
                           rt.revoked_at AS rt_revoked_at, u.*
                    FROM refresh_tokens rt
                    JOIN users u ON u.id = rt.user_id
                    WHERE rt.token_hash = ?{' FOR UPDATE' if os.getenv('DATABASE_URL') else ''}""",
                (token_hash,),
            ).fetchone()
            if row is not None:
                failure_actor = public_user(row)
                family_id = row["family_id"]
                if row["rt_revoked_at"] is not None:
                    revoke_refresh_family(connection, row["family_id"])
                    connection.execute(
                        "UPDATE users SET token_version = token_version + 1 WHERE id = ?",
                        (row["id"],),
                    )
                    error = "reuse_detected"
                elif is_expired(row["rt_expires_at"]):
                    connection.execute(
                        "UPDATE refresh_tokens SET revoked_at = ? WHERE id = ?",
                        (utc_now(), row["rt_id"]),
                    )
                    error = "expired"
                elif not row["is_active"]:
                    revoke_refresh_family(connection, row["family_id"])
                    error = "inactive"
                elif not row["is_verified"]:
                    error = "unverified"
                else:
                    new_refresh, _, _ = create_refresh_token(
                        connection,
                        row["id"],
                        family_id=row["family_id"],
                        replaces_id=row["rt_id"],
                    )
                    user = public_user(row)
                    token_version = int(row["token_version"])
                    error = None

    if error is not None or user is None:
        reason = error or "missing_token"
        log_audit(
            "auth.refresh",
            actor=failure_actor,
            actor_email=failure_actor["email"] if failure_actor else None,
            status="failure",
            metadata={"reason": reason, "family": family_id if reason == "reuse_detected" else None},
            request=request,
        )
        failure_response = JSONResponse(
            status_code=401,
            content={"detail": "Session expirée ou révoquée. Reconnectez-vous."},
        )
        clear_auth_cookies(failure_response)
        return failure_response

    set_access_cookie(response, issue_access_token({**user, "token_version": token_version}))
    set_refresh_cookie(response, new_refresh)
    log_audit(
        "auth.refresh",
        actor=user,
        status="success",
        entity_type="user",
        entity_id=user["id"],
        request=request,
    )
    return {"user": user}


@app.post("/auth/logout")
def logout(request: Request, response: Response):
    token = request.cookies.get(ACCESS_COOKIE)
    if not token:
        header = request.headers.get("authorization", "")
        if header.lower().startswith("bearer "):
            token = header[7:].strip()
    payload = None
    if token:
        try:
            payload = decode_access_token(token, verify_exp=False)
        except jwt.InvalidTokenError:
            payload = None
    raw_refresh = request.cookies.get(REFRESH_COOKIE)
    actor = None
    with database() as connection:
        if payload and payload.get("sub"):
            try:
                row = connection.execute(
                    "SELECT * FROM users WHERE id = ?", (int(payload["sub"]),)
                ).fetchone()
            except (TypeError, ValueError):
                row = None
            if row is not None:
                actor = public_user(row)
            revoke_access_jti(connection, payload)
        if raw_refresh:
            token_row = connection.execute(
                "SELECT family_id, user_id FROM refresh_tokens WHERE token_hash = ?",
                (hash_refresh_token(raw_refresh),),
            ).fetchone()
            if token_row is not None:
                revoke_refresh_family(connection, token_row["family_id"])
                if actor is None:
                    row = connection.execute(
                        "SELECT * FROM users WHERE id = ?", (token_row["user_id"],)
                    ).fetchone()
                    if row is not None:
                        actor = public_user(row)
    clear_auth_cookies(response)
    log_audit(
        "auth.logout",
        actor=actor,
        status="success" if (payload or raw_refresh) else "noop",
        entity_type="user",
        entity_id=actor["id"] if actor else None,
        request=request,
    )
    return {"message": "Déconnexion réussie."}


# ---------------------------------------------------------------------------
# Model / prediction / history
# ---------------------------------------------------------------------------


@lru_cache(maxsize=1)
def load_model(path, modified):
    return joblib.load(path)


def bundle():
    path = Path(os.getenv("MODEL_PATH", "runtime/model.joblib"))
    try:
        return load_model(path, path.stat().st_mtime_ns)
    except FileNotFoundError as exc:
        raise HTTPException(503, "Entraînez le modèle avant de lancer l’estimation.") from exc


@app.get("/health")
def health():
    active = bundle()
    return {"status": "ok", "version": active["report"]["version"]}


@app.get("/models/metrics")
def metrics():
    return bundle()["report"]


@app.post("/prices/predict")
def predict(apartment: Apartment, request: Request, user=Depends(get_current_user)):
    try:
        active = bundle()
    except HTTPException:
        log_audit(
            "prediction.create",
            actor=user,
            status="failure",
            metadata={"reason": "model_not_ready"},
            request=request,
        )
        raise

    values = apartment.model_dump()
    rows = [values, *[{**values, feature: active["baseline"][feature]} for feature in FEATURES]]
    options = {"thread_count": 2} if active["report"].get("model") == "catboost" else {}
    predictions = active["model"].predict(pd.DataFrame(rows, columns=FEATURES), **options).clip(0)
    price = float(predictions[0])
    report = active["report"]
    radius = report["radius_mad"]
    if "radii" in report:
        radius = report["radii"][bisect_right(report["price_bands"], price)]
    low, high = active["surface_bounds"]
    warnings = []
    if apartment.city not in active["cities"]:
        warnings.append("Ville absente du jeu d’apprentissage.")
    elif apartment.district and active.get("districts") and apartment.district not in active["districts"][apartment.city]:
        warnings.append("Quartier inconnu dans cette ville. Estimation moins fiable.")
    if not low <= apartment.surface <= high:
        warnings.append("Surface atypique dans le jeu d’apprentissage.")
    version = active["report"]["version"]
    range_low = round(max(0, price - radius))
    range_high = round(price + radius)
    rounded_price = round(price)
    contributions = {}
    if report.get("model") == "catboost":
        from catboost import Pool
        from estate.data import CATEGORICAL
        sample = Pool(pd.DataFrame([values], columns=FEATURES), cat_features=CATEGORICAL)
        effects = active["model"].get_feature_importance(sample, type="ShapValues", thread_count=2)[0]
        contributions = dict(zip(FEATURES, effects[:-1].tolist()))

    with database() as connection:
        cursor = connection.execute(
            """INSERT INTO estimates (
                user_id, timestamp, city, district, surface, bedrooms, bathrooms, age,
                estimate, range_low, range_high, model_version, warnings
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id""",
            (
                user["id"],
                utc_now(),
                apartment.city,
                apartment.district,
                apartment.surface,
                apartment.bedrooms,
                apartment.bathrooms,
                apartment.age,
                rounded_price,
                range_low,
                range_high,
                version,
                json.dumps(warnings, ensure_ascii=False),
            ),
        )
        estimate_id = cursor.fetchone()["id"]

    log_audit(
        "prediction.create",
        actor=user,
        status="success",
        entity_type="estimate",
        entity_id=estimate_id,
        metadata={
            "city": apartment.city,
            "district": apartment.district,
            "surface": apartment.surface,
            "price_mad": rounded_price,
            "model_version": version,
            "warnings_count": len(warnings),
            "request_id": request.state.request_id,
            "git_sha": report.get("git_sha"),
            "dataset_sha256": report.get("dataset_sha256"),
        },
        request=request,
    )
    return {
        "shap_log_price": contributions,
        "id": estimate_id,
        "price_mad": rounded_price,
        "range_mad": [range_low, range_high],
        "factors_mad": {
            feature: round(price - float(other))
            for feature, other in zip(FEATURES, predictions[1:])
        },
        "model_version": version,
        "warnings": warnings,
    }


@app.get("/history")
def user_history(
    user=Depends(get_current_user),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    with database() as connection:
        total = connection.execute(
            "SELECT COUNT(*) AS total FROM estimates WHERE user_id = ?", (user["id"],)
        ).fetchone()["total"]
        rows = connection.execute(
            """SELECT * FROM estimates WHERE user_id = ?
               ORDER BY timestamp DESC, id DESC LIMIT ? OFFSET ?""",
            (user["id"], limit, offset),
        ).fetchall()
    return {
        "items": [estimate_item(row) for row in rows],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@app.delete("/history/{estimate_id}")
def delete_user_history(estimate_id: int, request: Request, user=Depends(get_current_user)):
    not_found = False
    denied = False
    owner_email = None
    with database() as connection:
        row = connection.execute("SELECT * FROM estimates WHERE id = ?", (estimate_id,)).fetchone()
        if row is None:
            not_found = True
        elif row["user_id"] != user["id"]:
            denied = True
            owner = connection.execute(
                "SELECT email FROM users WHERE id = ?", (row["user_id"],)
            ).fetchone()
            owner_email = owner["email"] if owner else None
        else:
            connection.execute("DELETE FROM estimates WHERE id = ?", (estimate_id,))

    if not_found:
        log_audit(
            "history.delete",
            actor=user,
            status="failure",
            entity_type="estimate",
            entity_id=estimate_id,
            metadata={"reason": "not_found"},
            request=request,
        )
        raise HTTPException(404, "Estimation introuvable.")
    if denied:
        log_audit(
            "history.delete",
            actor=user,
            status="denied",
            entity_type="estimate",
            entity_id=estimate_id,
            metadata={"reason": "not_owner", "owner_email": owner_email},
            request=request,
        )
        raise HTTPException(404, "Estimation introuvable.")

    log_audit(
        "history.delete",
        actor=user,
        status="success",
        entity_type="estimate",
        entity_id=estimate_id,
        request=request,
    )
    return {"deleted": estimate_id}


# ---------------------------------------------------------------------------
# Admin
# ---------------------------------------------------------------------------


@app.get("/admin/users")
def admin_users(
    request: Request,
    admin=Depends(require_admin),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    search: str = "",
):
    where = ""
    params = []
    if search.strip():
        where = "WHERE LOWER(u.email) LIKE ? OR LOWER(u.full_name) LIKE ?"
        like = f"%{search.strip().lower()}%"
        params = [like, like]
    with database() as connection:
        total = connection.execute(
            f"SELECT COUNT(*) AS total FROM users u {where}", params
        ).fetchone()["total"]
        rows = connection.execute(
            f"""SELECT u.*, (SELECT COUNT(*) AS total FROM estimates e WHERE e.user_id = u.id) AS predictions_count
                FROM users u {where} ORDER BY u.created_at DESC, u.id DESC LIMIT ? OFFSET ?""",
            (*params, limit, offset),
        ).fetchall()
    log_audit(
        "admin.users.list",
        actor=admin,
        status="success",
        metadata={"search": search or None},
        request=request,
    )
    return {
        "items": [{**public_user(row), "predictions_count": row["predictions_count"]} for row in rows],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@app.patch("/admin/users/{user_id}")
def admin_update_user(
    user_id: int,
    payload: AdminUserPatch,
    request: Request,
    admin=Depends(require_admin),
):
    changes = payload.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(400, "Aucune modification fournie.")

    not_found = False
    error = None
    updated = None
    with database() as connection:
        target = connection.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if target is None:
            not_found = True
        else:
            if user_id == admin["id"]:
                if changes.get("is_active") is False or (
                    "role" in changes and changes["role"] != admin["role"]
                ):
                    error = "Vous ne pouvez pas désactiver ou rétrograder votre propre compte administrateur."
            if error is None and target["role"] == "admin" and (
                ("role" in changes and changes["role"] == "user")
                or changes.get("is_active") is False
            ):
                active_admins = connection.execute(
                    "SELECT COUNT(*) AS total FROM users WHERE role = 'admin' AND is_active = 1"
                ).fetchone()["total"]
                if active_admins <= 1:
                    error = "L'application doit conserver au moins un administrateur actif."
            if error is None:
                updates = []
                args = []
                if "is_verified" in changes:
                    updates.append("is_verified = ?")
                    args.append(1 if changes["is_verified"] else 0)
                    if changes["is_verified"]:
                        if not target["verified_at"]:
                            updates.append("verified_at = ?")
                            args.append(utc_now())
                    else:
                        updates.append("verified_at = NULL")
                if "is_active" in changes:
                    updates.append("is_active = ?")
                    args.append(1 if changes["is_active"] else 0)
                    if not changes["is_active"]:
                        updates.append("token_version = token_version + 1")
                        revoke_user_refresh_tokens(connection, user_id)
                if "role" in changes:
                    updates.append("role = ?")
                    args.append(changes["role"])
                connection.execute(
                    f"UPDATE users SET {', '.join(updates)} WHERE id = ?", (*args, user_id)
                )
                updated = connection.execute(
                    "SELECT * FROM users WHERE id = ?", (user_id,)
                ).fetchone()

    if not_found:
        log_audit(
            "admin.user.update",
            actor=admin,
            status="failure",
            entity_type="user",
            entity_id=user_id,
            metadata={"reason": "not_found", "changes": changes},
            request=request,
        )
        raise HTTPException(404, "Utilisateur introuvable.")
    if error is not None:
        log_audit(
            "admin.user.update",
            actor=admin,
            status="failure",
            entity_type="user",
            entity_id=user_id,
            metadata={"reason": "rule_violation", "changes": changes},
            request=request,
        )
        raise HTTPException(400, error)

    result = public_user(updated)
    log_audit(
        "admin.user.update",
        actor=admin,
        status="success",
        entity_type="user",
        entity_id=user_id,
        metadata={"target_email": result["email"], "changes": changes},
        request=request,
    )
    return {"user": result}


@app.post("/admin/users/{user_id}/revoke")
def admin_revoke_sessions(user_id: int, request: Request, admin=Depends(require_admin)):
    if user_id == admin["id"]:
        log_audit(
            "admin.user.revoke_sessions",
            actor=admin,
            status="failure",
            entity_type="user",
            entity_id=user_id,
            metadata={"reason": "self_revoke"},
            request=request,
        )
        raise HTTPException(400, "Vous ne pouvez pas révoquer vos propres sessions depuis ce panneau.")
    target = None
    with database() as connection:
        target = connection.execute(
            "SELECT id, email FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        if target is not None:
            connection.execute(
                "UPDATE users SET token_version = token_version + 1 WHERE id = ?", (user_id,)
            )
            revoke_user_refresh_tokens(connection, user_id)
    if target is None:
        log_audit(
            "admin.user.revoke_sessions",
            actor=admin,
            status="failure",
            entity_type="user",
            entity_id=user_id,
            metadata={"reason": "not_found"},
            request=request,
        )
        raise HTTPException(404, "Utilisateur introuvable.")
    log_audit(
        "admin.user.revoke_sessions",
        actor=admin,
        status="success",
        entity_type="user",
        entity_id=user_id,
        metadata={"target_email": target["email"]},
        request=request,
    )
    return {"revoked": True, "user_id": user_id}


@app.get("/admin/estimates")
def admin_estimates(
    request: Request,
    admin=Depends(require_admin),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    email: str = "",
    city: str = "",
):
    conditions = []
    params = []
    if email.strip():
        conditions.append("LOWER(u.email) LIKE ?")
        params.append(f"%{email.strip().lower()}%")
    if city.strip():
        conditions.append("LOWER(e.city) LIKE ?")
        params.append(f"%{city.strip().lower()}%")
    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    base = "FROM estimates e LEFT JOIN users u ON u.id = e.user_id"
    with database() as connection:
        total = connection.execute(
            f"SELECT COUNT(*) AS total {base} {where}", params
        ).fetchone()["total"]
        rows = connection.execute(
            f"""SELECT e.*, u.email AS user_email, u.full_name AS user_full_name
                {base} {where} ORDER BY e.timestamp DESC, e.id DESC LIMIT ? OFFSET ?""",
            (*params, limit, offset),
        ).fetchall()
    log_audit(
        "admin.estimates.list",
        actor=admin,
        status="success",
        metadata={"email": email or None, "city": city or None},
        request=request,
    )
    items = [
        {
            **estimate_item(row),
            "user_id": row["user_id"],
            "user_email": row["user_email"],
            "user_full_name": row["user_full_name"],
        }
        for row in rows
    ]
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@app.delete("/admin/estimates/{estimate_id}")
def admin_delete_estimate(estimate_id: int, request: Request, admin=Depends(require_admin)):
    target = None
    with database() as connection:
        target = connection.execute(
            """SELECT e.id, e.city, e.user_id, u.email AS user_email
               FROM estimates e LEFT JOIN users u ON u.id = e.user_id WHERE e.id = ?""",
            (estimate_id,),
        ).fetchone()
        if target is not None:
            connection.execute("DELETE FROM estimates WHERE id = ?", (estimate_id,))
    if target is None:
        log_audit(
            "admin.estimate.delete",
            actor=admin,
            status="failure",
            entity_type="estimate",
            entity_id=estimate_id,
            metadata={"reason": "not_found"},
            request=request,
        )
        raise HTTPException(404, "Estimation introuvable.")
    log_audit(
        "admin.estimate.delete",
        actor=admin,
        status="success",
        entity_type="estimate",
        entity_id=estimate_id,
        metadata={
            "owner_email": target["user_email"],
            "city": target["city"],
        },
        request=request,
    )
    return {"deleted": estimate_id}


def _money(value):
    return None if value is None else round(float(value), 2)


def _ratio(value, digits=2):
    return None if value is None else round(float(value), digits)


def _estimate_values(rows):
    return [float(row["estimate"]) for row in rows if row["estimate"] is not None]


def _estimate_summary(rows, now):
    valid_rows = [row for row in rows if row["estimate"] is not None]
    estimates = _estimate_values(valid_rows)
    surfaces = [
        float(row["surface"]) for row in valid_rows if row["surface"] is not None
    ]
    per_m2 = [
        float(row["estimate"]) / float(row["surface"])
        for row in valid_rows
        if row["surface"] not in (None, 0, 0.0)
    ]
    margins = [
        (float(row["range_high"]) - float(row["range_low"])) / 2
        for row in valid_rows
        if row["range_low"] is not None and row["range_high"] is not None
    ]
    week_ago = (now - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    timestamps = [str(row["timestamp"]) for row in valid_rows if row["timestamp"]]

    counts_by_day = {}
    for timestamp in timestamps:
        day = timestamp[:10]
        counts_by_day[day] = counts_by_day.get(day, 0) + 1
    by_day = []
    for offset in range(29, -1, -1):
        day = (now.date() - timedelta(days=offset)).isoformat()
        by_day.append({"date": day, "count": counts_by_day.get(day, 0)})

    total = len(estimates)
    summary = {
        "total": total,
        "last_7_days": sum(1 for timestamp in timestamps if timestamp >= week_ago),
        "last_30_days": sum(item["count"] for item in by_day),
        "last_estimate_at": max(timestamps) if timestamps else None,
        "mean_mad": _money(statistics.fmean(estimates)) if estimates else None,
        "median_mad": _money(statistics.median(estimates)) if estimates else None,
        "min_mad": _money(min(estimates)) if estimates else None,
        "max_mad": _money(max(estimates)) if estimates else None,
        "stdev_mad": _money(statistics.pstdev(estimates)) if estimates else None,
        "mean_surface": _number_or_none(statistics.fmean(surfaces)) if surfaces else None,
        "mean_price_per_m2": _money(statistics.fmean(per_m2)) if per_m2 else None,
        "mean_range_half_width_mad": _money(statistics.fmean(margins)) if margins else None,
        "by_day": by_day,
    }
    summary["by_city"] = _estimate_groups(rows, "city", total)
    summary["by_model_version"] = _estimate_groups(rows, "model_version", total)
    return summary


def _number_or_none(value, digits=2):
    return None if value is None else round(float(value), digits)


def _estimate_groups(rows, field, total):
    groups = {}
    for row in rows:
        if row["estimate"] is None:
            continue
        key = str(row[field] or "—").strip() or "—"
        groups.setdefault(key, []).append(row)
    result = []
    for key, items in groups.items():
        estimates = _estimate_values(items)
        surfaces = [float(row["surface"]) for row in items if row["surface"] is not None]
        per_m2 = [
            float(row["estimate"]) / float(row["surface"])
            for row in items
            if row["surface"] not in (None, 0, 0.0)
        ]
        result.append(
            {
                "label": key,
                "count": len(estimates),
                "share_pct": _ratio(len(estimates) / total * 100) if total else None,
                "mean_mad": _money(statistics.fmean(estimates)),
                "median_mad": _money(statistics.median(estimates)),
                "min_mad": _money(min(estimates)),
                "max_mad": _money(max(estimates)),
                "mean_surface": _number_or_none(statistics.fmean(surfaces)) if surfaces else None,
                "mean_price_per_m2": _money(statistics.fmean(per_m2)) if per_m2 else None,
            }
        )
    result.sort(key=lambda item: (-item["count"], str(item["label"]).lower()))
    return result


MODEL_LABELS = {
    "catboost": "CatBoost",
    "lightgbm": "LightGBM",
    "xgboost": "XGBoost",
    "linear": "Régression linéaire",
    "random_forest": "Forêt aléatoire",
    "gradient_boosting": "Gradient boosting",
}
MODEL_QUALITY_RULES = {
    "bon": 0.75,
    "acceptable": 0.50,
    "moyen": 0.30,
    "coverage_tolerance": 0.05,
    "city_good_ratio": 0.85,
    "city_watch_ratio": 1.20,
}


def _model_quality(r2):
    if r2 is None:
        return "Inconnu"
    if r2 >= MODEL_QUALITY_RULES["bon"]:
        return "Bon"
    if r2 >= MODEL_QUALITY_RULES["acceptable"]:
        return "Acceptable"
    if r2 >= MODEL_QUALITY_RULES["moyen"]:
        return "Moyen"
    return "Faible"


def _city_quality(ratio):
    if ratio is None:
        return "Inconnu"
    if ratio <= MODEL_QUALITY_RULES["city_good_ratio"]:
        return "Bon"
    if ratio <= MODEL_QUALITY_RULES["city_watch_ratio"]:
        return "Correct"
    return "À surveiller"


def _scores_payload(scores):
    scores = scores or {}
    return {
        "mae": _money(scores.get("mae")),
        "rmse": _money(scores.get("rmse")),
        "r2": _number_or_none(scores.get("r2"), 4),
    }


def _model_statistics():
    try:
        active = bundle()
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, str) else "Modèle indisponible."
        return {
            "ready": False,
            "error": detail,
            "ranking": [],
            "city_segments": [],
            "quality_rules": MODEL_QUALITY_RULES,
        }

    report = active.get("report") or {}
    selected_name = report.get("model")
    models = report.get("models") or {}
    entries = []
    for name, info in models.items():
        info = info or {}
        test_scores = _scores_payload(info.get("test"))
        selection_scores = _scores_payload(info.get("selection"))
        entries.append(
            {
                "name": name,
                "label": MODEL_LABELS.get(name, str(name).replace("_", " ").capitalize()),
                "run_id": info.get("run_id"),
                "selected": name == selected_name,
                "test": test_scores,
                "selection": selection_scores,
                "test_mae": test_scores["mae"],
                "test_rmse": test_scores["rmse"],
                "test_r2": test_scores["r2"],
                "selection_mae": selection_scores["mae"],
                "quality": _model_quality(test_scores["r2"]),
                "rank": None,
                "selection_rank": None,
            }
        )
    ranked = sorted(
        (entry for entry in entries if entry["test_mae"] is not None),
        key=lambda entry: (entry["test_mae"], entry["name"]),
    )
    for rank, entry in enumerate(ranked, start=1):
        entry["rank"] = rank
    ranked_selection = sorted(
        (entry for entry in entries if entry["selection_mae"] is not None),
        key=lambda entry: (entry["selection_mae"], entry["name"]),
    )
    for rank, entry in enumerate(ranked_selection, start=1):
        entry["selection_rank"] = rank
    entries.sort(
        key=lambda entry: (
            entry["rank"] is None,
            entry["rank"] if entry["rank"] is not None else 0,
            entry["name"],
        )
    )

    selected = next((entry for entry in entries if entry["selected"]), None)
    overall_test_mae = selected["test_mae"] if selected is not None else None
    segments = []
    for segment in report.get("city_segments") or []:
        mae = _money(segment.get("mae"))
        count = segment.get("count")
        ratio = (
            _ratio(mae / overall_test_mae, 4)
            if mae is not None and overall_test_mae not in (None, 0)
            else None
        )
        segments.append(
            {
                "city": segment.get("city") or "—",
                "count": count,
                "mae_mad": mae,
                "mae_ratio": ratio,
                "quality": _city_quality(ratio if ratio is None else mae / overall_test_mae),
                "rank": None,
            }
        )
    segments.sort(
        key=lambda segment: (
            segment["mae_mad"] is None,
            segment["mae_mad"] if segment["mae_mad"] is not None else 0,
            str(segment["city"]),
        )
    )
    for rank, segment in enumerate(segments, start=1):
        segment["rank"] = rank

    target_coverage = _number_or_none(report.get("target_coverage"), 4)
    test_coverage = _number_or_none(report.get("test_coverage"), 4)
    coverage_gap = None
    coverage_status = "Inconnu"
    if target_coverage is not None and test_coverage is not None:
        coverage_gap = round(test_coverage - target_coverage, 4)
        tolerance = MODEL_QUALITY_RULES["coverage_tolerance"]
        coverage_status = "Conforme" if abs(coverage_gap) <= tolerance else "À recalibrer"

    return {
        "ready": True,
        "error": None,
        "model": selected_name,
        "model_label": MODEL_LABELS.get(selected_name, selected_name),
        "version": report.get("version"),
        "run_id": selected["run_id"] if selected is not None else report.get("version"),
        "selected": selected,
        "dataset": report.get("rows") or {},
        "split_rows": report.get("split_rows") or {},
        "dataset_sha256": report.get("dataset_sha256"),
        "mlflow_model_uri": report.get("mlflow_model_uri"),
        "radius_mad": _money(report.get("radius_mad")),
        "target_coverage": target_coverage,
        "test_coverage": test_coverage,
        "coverage_gap": coverage_gap,
        "coverage_status": coverage_status,
        "ranking": entries,
        "city_segments": segments,
        "quality_rules": MODEL_QUALITY_RULES,
    }


@app.get("/admin/statistics")
def admin_statistics(request: Request, admin=Depends(require_admin)):
    now = datetime.now(timezone.utc)
    with database() as connection:
        users = {
            "total": connection.execute("SELECT COUNT(*) AS total FROM users").fetchone()["total"],
            "verified": connection.execute(
                "SELECT COUNT(*) AS total FROM users WHERE is_verified = 1"
            ).fetchone()["total"],
            "active": connection.execute(
                "SELECT COUNT(*) AS total FROM users WHERE is_active = 1"
            ).fetchone()["total"],
            "admins": connection.execute(
                "SELECT COUNT(*) AS total FROM users WHERE role = 'admin'"
            ).fetchone()["total"],
        }
        total_audit_events = connection.execute("SELECT COUNT(*) AS total FROM audit_logs").fetchone()["total"]
        rows = connection.execute(
            """SELECT timestamp, city, surface, estimate, range_low, range_high, model_version
               FROM estimates"""
        ).fetchall()
    estimates = _estimate_summary(rows, now)
    models = _model_statistics()
    log_audit(
        "admin.statistics.view",
        actor=admin,
        status="success",
        metadata={
            "estimates": estimates["total"],
            "model_ready": models["ready"],
            "model": models.get("model"),
        },
        request=request,
    )
    return {
        "generated_at": utc_now(),
        "users": users,
        "estimates": estimates,
        "audit_events": total_audit_events,
        "models": models,
    }


@app.get("/admin/stats")
def admin_stats(request: Request, admin=Depends(require_admin)):
    week_ago = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    with database() as connection:
        stats = {
            "total_users": connection.execute("SELECT COUNT(*) AS total FROM users").fetchone()["total"],
            "verified_users": connection.execute(
                "SELECT COUNT(*) AS total FROM users WHERE is_verified = 1"
            ).fetchone()["total"],
            "active_users": connection.execute(
                "SELECT COUNT(*) AS total FROM users WHERE is_active = 1"
            ).fetchone()["total"],
            "admins": connection.execute(
                "SELECT COUNT(*) AS total FROM users WHERE role = 'admin'"
            ).fetchone()["total"],
            "total_estimates": connection.execute("SELECT COUNT(*) AS total FROM estimates").fetchone()["total"],
            "estimates_last_7_days": connection.execute(
                "SELECT COUNT(*) AS total FROM estimates WHERE timestamp >= ?", (week_ago,)
            ).fetchone()["total"],
            "total_audit_events": connection.execute("SELECT COUNT(*) AS total FROM audit_logs").fetchone()["total"],
        }
    log_audit("admin.stats.view", actor=admin, status="success", request=request)
    return stats


def _audit_filters(actor_email="", action="", status="", date_from="", date_to=""):
    conditions = []
    params = []
    if actor_email.strip():
        conditions.append("LOWER(actor_email) LIKE ?")
        params.append(f"%{actor_email.strip().lower()}%")
    if action.strip():
        conditions.append("action = ?")
        params.append(action.strip())
    if status.strip():
        conditions.append("status = ?")
        params.append(status.strip())
    if date_from.strip():
        value = date_from.strip()
        if len(value) == 10:
            value += "T00:00:00.000000Z"
        conditions.append("timestamp >= ?")
        params.append(value)
    if date_to.strip():
        value = date_to.strip()
        if len(value) == 10:
            value += "T23:59:59.999999Z"
        conditions.append("timestamp <= ?")
        params.append(value)
    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    return where, params


def _audit_row(row):
    try:
        metadata = json.loads(row["metadata"] or "{}")
    except (TypeError, ValueError):
        metadata = {}
    return {
        "id": row["id"],
        "timestamp": row["timestamp"],
        "actor_user_id": row["actor_user_id"],
        "actor_email": row["actor_email"],
        "action": row["action"],
        "status": row["status"],
        "entity_type": row["entity_type"],
        "entity_id": row["entity_id"],
        "ip_address": row["ip_address"],
        "user_agent": row["user_agent"],
        "metadata": metadata,
    }


@app.get("/admin/audit")
def admin_audit(
    request: Request,
    admin=Depends(require_admin),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    actor_email: str = "",
    action: str = "",
    status: str = "",
    date_from: str = "",
    date_to: str = "",
):
    where, params = _audit_filters(actor_email, action, status, date_from, date_to)
    with database() as connection:
        total = connection.execute(
            f"SELECT COUNT(*) AS total FROM audit_logs {where}", params
        ).fetchone()["total"]
        rows = connection.execute(
            f"""SELECT * FROM audit_logs {where}
                ORDER BY timestamp DESC, id DESC LIMIT ? OFFSET ?""",
            (*params, limit, offset),
        ).fetchall()
    log_audit(
        "admin.audit.view",
        actor=admin,
        status="success",
        metadata={"action": action or None, "actor_email": actor_email or None},
        request=request,
    )
    return {
        "items": [_audit_row(row) for row in rows],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@app.get("/admin/audit/export.csv")
def admin_audit_export(
    request: Request,
    admin=Depends(require_admin),
    actor_email: str = "",
    action: str = "",
    status: str = "",
    date_from: str = "",
    date_to: str = "",
):
    where, params = _audit_filters(actor_email, action, status, date_from, date_to)
    with database() as connection:
        rows = connection.execute(
            f"""SELECT * FROM audit_logs {where}
                ORDER BY timestamp DESC, id DESC LIMIT 10000""",
            params,
        ).fetchall()
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "id", "timestamp", "actor_user_id", "actor_email", "action", "status",
        "entity_type", "entity_id", "ip_address", "user_agent", "metadata",
    ])
    for row in rows:
        writer.writerow([
            row["id"], row["timestamp"], row["actor_user_id"], row["actor_email"],
            row["action"], row["status"], row["entity_type"], row["entity_id"],
            row["ip_address"], row["user_agent"], row["metadata"],
        ])
    log_audit(
        "admin.audit.export",
        actor=admin,
        status="success",
        metadata={"action": action or None, "actor_email": actor_email or None, "rows": len(rows)},
        request=request,
    )
    return Response(
        content=output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="audit_logs.csv"'},
    )
