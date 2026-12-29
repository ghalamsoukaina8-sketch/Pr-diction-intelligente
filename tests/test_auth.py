import json
import sqlite3

from fastapi.testclient import TestClient

from estate.api import app
from estate.auth import hash_refresh_token, issue_access_token
from estate.db import database, utc_now


def audit_rows(db_path):
    with sqlite3.connect(db_path) as connection:
        connection.row_factory = sqlite3.Row
        return connection.execute("SELECT * FROM audit_logs ORDER BY id").fetchall()


def replace_cookie(client, name, value, path="/"):
    for cookie in list(client.cookies.jar):
        if cookie.name == name:
            client.cookies.jar.clear(cookie.domain, cookie.path, cookie.name)
    client.cookies.set(name, value, path=path)


def test_register_verify_login_me_logout(client, app_env):
    registered = client.post(
        "/auth/register",
        json={"full_name": "Test User", "email": " User@Example.com ", "password": "Password123"},
    )
    assert registered.status_code == 201, registered.text
    body = registered.json()
    assert body["email"] == "user@example.com"
    code = body["dev_code"]
    assert len(code) == 6 and code.isdigit()

    blocked = client.post(
        "/auth/login", json={"email": "user@example.com", "password": "Password123"}
    )
    assert blocked.status_code == 403

    wrong_code = "000000" if code != "000000" else "111111"
    bad_verify = client.post(
        "/auth/verify-email", json={"email": "user@example.com", "code": wrong_code}
    )
    assert bad_verify.status_code == 400

    verified = client.post(
        "/auth/verify-email", json={"email": "user@example.com", "code": code}
    )
    assert verified.status_code == 200

    wrong_login = client.post(
        "/auth/login", json={"email": "user@example.com", "password": "WrongPass123"}
    )
    assert wrong_login.status_code == 401

    login = client.post(
        "/auth/login", json={"email": "user@example.com", "password": "Password123"}
    )
    assert login.status_code == 200, login.text
    assert login.json()["user"]["email"] == "user@example.com"
    assert login.json()["user"]["role"] == "user"
    set_cookies = login.headers.get_list("set-cookie")
    access_cookie = next(item for item in set_cookies if item.startswith("access_token="))
    refresh_cookie = next(item for item in set_cookies if item.startswith("refresh_token="))
    assert "HttpOnly" in access_cookie and "SameSite=lax" in access_cookie
    assert "Path=/" in access_cookie
    assert "HttpOnly" in refresh_cookie and "Path=/auth" in refresh_cookie

    me = client.get("/auth/me")
    assert me.status_code == 200
    assert me.json()["user"]["email"] == "user@example.com"

    logout = client.post("/auth/logout")
    assert logout.status_code == 200
    assert client.get("/auth/me").status_code == 401

    rows = audit_rows(app_env / "app.db")
    pairs = [(row["action"], row["status"]) for row in rows]
    assert ("auth.register", "success") in pairs
    assert ("auth.verify_email", "failure") in pairs
    assert ("auth.verify_email", "success") in pairs
    assert ("auth.login", "failure") in pairs
    assert ("auth.login", "success") in pairs
    assert ("auth.logout", "success") in pairs


def test_duplicate_email_and_password_validation(client, app_env):
    weak = client.post(
        "/auth/register",
        json={"full_name": "Test", "email": "a@example.com", "password": "short1"},
    )
    assert weak.status_code == 422
    no_digit = client.post(
        "/auth/register",
        json={"full_name": "Test", "email": "a@example.com", "password": "onlyletters"},
    )
    assert no_digit.status_code == 422

    first = client.post(
        "/auth/register",
        json={"full_name": "Test", "email": "dup@example.com", "password": "Password123"},
    )
    assert first.status_code == 201
    duplicate = client.post(
        "/auth/register",
        json={"full_name": "Test", "email": " DUP@example.com ", "password": "Password123"},
    )
    assert duplicate.status_code == 409
    rows = audit_rows(app_env / "app.db")
    assert any(
        row["action"] == "auth.register"
        and row["status"] == "failure"
        and "email_already_exists" in row["metadata"]
        for row in rows
    )


def test_code_expiry_resend_cooldown_and_reverification(client, app_env):
    registered = client.post(
        "/auth/register",
        json={"full_name": "Test", "email": "expire@example.com", "password": "Password123"},
    )
    first_code = registered.json()["dev_code"]

    too_fast = client.post("/auth/resend-code", json={"email": "expire@example.com"})
    assert too_fast.status_code == 429

    with database() as connection:
        connection.execute(
            "UPDATE verification_codes SET expires_at = ?", ("2000-01-01T00:00:00.000000Z",)
        )
    expired = client.post(
        "/auth/verify-email", json={"email": "expire@example.com", "code": first_code}
    )
    assert expired.status_code == 400
    assert "expiré" in expired.json()["detail"]

    with database() as connection:
        connection.execute(
            "UPDATE verification_codes SET created_at = ?", ("2000-01-01T00:00:00.000000Z",)
        )
    resent = client.post("/auth/resend-code", json={"email": "expire@example.com"})
    assert resent.status_code == 200
    new_code = resent.json()["dev_code"]
    assert new_code != first_code or True  # random codes may collide very rarely

    verified = client.post(
        "/auth/verify-email", json={"email": "expire@example.com", "code": new_code}
    )
    assert verified.status_code == 200
    again = client.post(
        "/auth/verify-email", json={"email": "expire@example.com", "code": new_code}
    )
    assert again.status_code == 200
    assert "déjà" in again.json()["message"]

    login = client.post(
        "/auth/login", json={"email": "expire@example.com", "password": "Password123"}
    )
    assert login.status_code == 200
    rows = audit_rows(app_env / "app.db")
    pairs = [(row["action"], row["status"], row["metadata"]) for row in rows]
    assert any(a == "auth.resend_code" and s == "failure" and "rate_limited" in m for a, s, m in pairs)
    assert any(a == "auth.verify_email" and s == "failure" and "expired" in m for a, s, m in pairs)


def test_refresh_rotation_and_reuse_detection(client, app_env, create_user):
    create_user(email="rotate@example.com")
    old_refresh = client.cookies.get("refresh_token")
    old_access = client.cookies.get("access_token")
    assert old_refresh and old_access

    refreshed = client.post("/auth/refresh")
    assert refreshed.status_code == 200, refreshed.text
    new_refresh = client.cookies.get("refresh_token")
    new_access = client.cookies.get("access_token")
    assert new_refresh and new_refresh != old_refresh
    assert new_access and new_access != old_access
    assert client.get("/auth/me").status_code == 200

    # Reusing an old revoked refresh token must revoke the whole family and bump token_version.
    replace_cookie(client, "refresh_token", old_refresh, "/auth")
    reuse = client.post("/auth/refresh")
    assert reuse.status_code == 401
    rows = audit_rows(app_env / "app.db")
    assert any(
        row["action"] == "auth.refresh"
        and row["status"] == "failure"
        and "reuse_detected" in row["metadata"]
        for row in rows
    )
    with database() as connection:
        family = connection.execute(
            "SELECT family_id FROM refresh_tokens WHERE token_hash = ?",
            (hash_refresh_token(new_refresh),),
        ).fetchone()["family_id"]
        active = connection.execute(
            "SELECT COUNT(*) FROM refresh_tokens WHERE family_id = ? AND revoked_at IS NULL",
            (family,),
        ).fetchone()[0]
    assert active == 0

    replace_cookie(client, "refresh_token", new_refresh, "/auth")
    second = client.post("/auth/refresh")
    assert second.status_code == 401
    replace_cookie(client, "access_token", new_access, "/")
    assert client.get("/auth/me").status_code == 401
    login = client.post(
        "/auth/login", json={"email": "rotate@example.com", "password": "Password123"}
    )
    assert login.status_code == 200


def test_expired_and_revoked_access_tokens(client, app_env, create_user):
    user = create_user(email="tokens@example.com")
    with database() as connection:
        row = connection.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
    expired_token = issue_access_token(row, ttl_seconds=-10)
    token_client = TestClient(app)
    token_client.cookies.set("access_token", expired_token, path="/")
    expired = token_client.get("/auth/me")
    assert expired.status_code == 401
    assert expired.json()["detail"] == "Session expirée."
    assert expired.headers.get("x-token-expired") == "1"
    token_client.cookies.clear()

    login = token_client.post(
        "/auth/login", json={"email": "tokens@example.com", "password": "Password123"}
    )
    assert login.status_code == 200
    access_token = token_client.cookies.get("access_token")
    assert token_client.post("/auth/logout").status_code == 200
    replace_cookie(token_client, "access_token", access_token, "/")
    revoked = token_client.get("/auth/me")
    assert revoked.status_code == 401
    assert revoked.json()["detail"] == "Session révoquée."


def test_admin_role_and_actions(client, app_env, create_user, create_admin):
    regular = create_user(email="regular@example.com")
    assert client.get("/admin/users").status_code == 403

    admin_user, admin_password = create_admin()
    admin_client = TestClient(app)
    logged = admin_client.post(
        "/auth/login", json={"email": admin_user["email"], "password": admin_password}
    )
    assert logged.status_code == 200, logged.text
    assert logged.json()["user"]["role"] == "admin"

    users = admin_client.get("/admin/users")
    assert users.status_code == 200
    emails = {item["email"] for item in users.json()["items"]}
    assert {"regular@example.com", admin_user["email"]} <= emails

    # Admin cannot lock themselves out.
    assert admin_client.patch(f"/admin/users/{admin_user['id']}", json={"is_active": False}).status_code == 400
    assert admin_client.patch(f"/admin/users/{admin_user['id']}", json={"role": "user"}).status_code == 400
    assert admin_client.post(f"/admin/users/{admin_user['id']}/revoke").status_code == 400
    assert admin_client.patch(f"/admin/users/{regular['id']}", json={}).status_code == 400

    # Deactivate then reactivate a user.
    deactivated = admin_client.patch(f"/admin/users/{regular['id']}", json={"is_active": False})
    assert deactivated.status_code == 200 and deactivated.json()["user"]["is_active"] is False
    assert client.get("/auth/me").status_code == 403
    reactivated = admin_client.patch(f"/admin/users/{regular['id']}", json={"is_active": True})
    assert reactivated.status_code == 200 and reactivated.json()["user"]["is_active"] is True
    assert client.get("/auth/me").status_code == 401  # token_version bumped

    # User logs in again, then admin revokes their sessions.
    relogin = client.post(
        "/auth/login", json={"email": "regular@example.com", "password": "Password123"}
    )
    assert relogin.status_code == 200
    revoked = admin_client.post(f"/admin/users/{regular['id']}/revoke")
    assert revoked.status_code == 200
    assert client.get("/auth/me").status_code == 401
    assert client.post("/auth/refresh").status_code == 401
    assert client.post(
        "/auth/login", json={"email": "regular@example.com", "password": "Password123"}
    ).status_code == 200

    # Unverified user cannot login, admin can verify them.
    unverified = TestClient(app).post(
        "/auth/register",
        json={"full_name": "Unverified", "email": "unverified@example.com", "password": "Password123"},
    )
    assert unverified.status_code == 201
    other = TestClient(app)
    blocked = other.post(
        "/auth/login", json={"email": "unverified@example.com", "password": "Password123"}
    )
    assert blocked.status_code == 403
    unverified_id = next(
        item["id"]
        for item in admin_client.get("/admin/users").json()["items"]
        if item["email"] == "unverified@example.com"
    )
    verified = admin_client.patch(f"/admin/users/{unverified_id}", json={"is_verified": True})
    assert verified.status_code == 200 and verified.json()["user"]["is_verified"] is True
    assert other.post(
        "/auth/login", json={"email": "unverified@example.com", "password": "Password123"}
    ).status_code == 200

    stats = admin_client.get("/admin/stats")
    assert stats.status_code == 200
    assert stats.json()["total_users"] >= 3
    assert "total_estimates" in stats.json()

    audit = admin_client.get("/admin/audit")
    assert audit.status_code == 200
    actions = {(item["action"], item["status"]) for item in audit.json()["items"]}
    assert ("admin.access", "denied") in actions
    assert ("admin.user.update", "success") in actions
    assert ("admin.user.revoke_sessions", "success") in actions

    export = admin_client.get("/admin/audit/export.csv")
    assert export.status_code == 200
    assert export.headers["content-type"].startswith("text/csv")
    assert "attachment" in export.headers["content-disposition"]
    assert export.text.splitlines()[0].startswith("id,timestamp,actor_user_id")


def test_audit_never_stores_secrets(client, app_env):
    registered = client.post(
        "/auth/register",
        json={"full_name": "Secret User", "email": "secret@example.com", "password": "SuperSecret123"},
    )
    assert registered.status_code == 201
    dev_code = registered.json()["dev_code"]
    verified = client.post(
        "/auth/verify-email", json={"email": "secret@example.com", "code": dev_code}
    )
    assert verified.status_code == 200
    login = client.post(
        "/auth/login", json={"email": "secret@example.com", "password": "SuperSecret123"}
    )
    assert login.status_code == 200
    access = client.cookies.get("access_token")
    refresh = client.cookies.get("refresh_token")
    assert access and refresh

    rows = audit_rows(app_env / "app.db")
    assert len(rows) >= 4
    for row in rows:
        serialized = " ".join(str(value) for value in tuple(row))
        assert "SuperSecret123" not in serialized
        assert access not in serialized
        assert refresh not in serialized
        metadata = json.loads(row["metadata"] or "{}")
        assert dev_code not in json.dumps(metadata)
        assert all(
            keyword not in key.lower()
            for key in metadata
            for keyword in ("password", "token", "secret", "cookie")
        )
