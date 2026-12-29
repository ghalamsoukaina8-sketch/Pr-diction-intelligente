"""Account profile and one-use e-mail recovery codes."""
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, EmailStr, Field, field_validator

from estate.audit import log_audit
from estate.auth import (
    EmailDeliveryError, email_mode, generate_verification_code, get_current_user,
    hash_password, hash_verification_code, is_expired, revoke_user_refresh_tokens,
    send_verification_code, verification_code_minutes,
)
from estate.db import database, utc_now

router = APIRouter(prefix="/auth")


class Profile(BaseModel):
    full_name: str = Field(min_length=1, max_length=100)


class Address(BaseModel):
    email: EmailStr


class Reset(Address):
    code: str = Field(pattern=r"^[0-9]{6}$")
    password: str = Field(min_length=8, max_length=72)

    @field_validator("password")
    @classmethod
    def validate_password(cls, value):
        if len(value.encode()) > 72 or not any(c.isdigit() for c in value) or not any(c.isalpha() for c in value):
            raise ValueError("Utilisez des lettres et des chiffres, 72 octets maximum.")
        return value


@router.patch("/profile")
def profile(payload: Profile, request: Request, user=Depends(get_current_user)):
    name = payload.full_name.strip()
    if not name:
        raise HTTPException(422, "Nom obligatoire.")
    with database() as db:
        db.execute("UPDATE users SET full_name=? WHERE id=?", (name, user["id"]))
    log_audit("profile.update", actor=user, request=request)
    return {"message": "Profil enregistré."}


@router.post("/forgot-password")
def forgot(payload: Address, request: Request):
    if email_mode() != "smtp":
        raise HTTPException(503, "Envoi par e-mail indisponible.")
    message = {"message": "Si votre compte est actif, vous recevrez un code."}
    email = str(payload.email).lower()
    now = datetime.now(timezone.utc)
    cooldown = (now - timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    with database() as db:
        user = db.execute("SELECT id FROM users WHERE email=? AND is_verified=1 AND is_active=1", (email,)).fetchone()
        if not user:
            return message
        uid = user["id"]
        if db.execute("SELECT id FROM verification_codes WHERE user_id=? AND purpose='reset' AND created_at>?",
                      (uid, cooldown)).fetchone():
            return message
        code = generate_verification_code()
        expires = (now + timedelta(minutes=verification_code_minutes())).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        db.execute("UPDATE verification_codes SET used_at=? WHERE user_id=? AND purpose='reset' AND used_at IS NULL",
                   (utc_now(), uid))
        db.execute("INSERT INTO verification_codes (user_id,code_hash,purpose,expires_at,created_at) VALUES (?,?,'reset',?,?)",
                   (uid, hash_verification_code(uid, "reset", code), expires, utc_now()))
    try:
        send_verification_code(email, code)
    except EmailDeliveryError:
        log_audit("password.delivery", actor=uid, status="failure", request=request)
    return message


@router.post("/reset-password")
def reset(payload: Reset, request: Request):
    with database() as db:
        row = db.execute(
            """SELECT c.* FROM verification_codes c JOIN users u ON u.id=c.user_id
               WHERE u.email=? AND u.is_active=1 AND u.is_verified=1 AND c.purpose='reset'
               ORDER BY c.id DESC LIMIT 1""", (str(payload.email).lower(),)
        ).fetchone()
        if not row or row["used_at"] or row["attempts"] >= 5 or is_expired(row["expires_at"]):
            raise HTTPException(400, "Code invalide ou expiré.")
        uid = row["user_id"]
        valid = secrets.compare_digest(row["code_hash"], hash_verification_code(uid, "reset", payload.code))
        if valid:
            consumed = db.execute("UPDATE verification_codes SET used_at=? WHERE id=? AND used_at IS NULL AND attempts<5",
                                  (utc_now(), row["id"]))
            if consumed.rowcount != 1:
                raise HTTPException(400, "Code invalide ou expiré.")
            db.execute("UPDATE users SET password_hash=?, token_version=token_version+1 WHERE id=?",
                       (hash_password(payload.password), uid))
            revoke_user_refresh_tokens(db, uid)
        else:
            db.execute("UPDATE verification_codes SET attempts=attempts+1 WHERE id=?", (row["id"],))
    if not valid:
        raise HTTPException(400, "Code invalide ou expiré.")
    log_audit("password.reset", actor=uid, request=request)
    return {"message": "Mot de passe modifié. Reconnectez-vous."}
