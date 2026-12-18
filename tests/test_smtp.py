import re
import sqlite3

import pytest
import smtplib

from estate.api import app
from estate.auth import EmailDeliveryError, send_verification_code
from estate.db import database


class FakeSMTPServer:
    instances = []

    def __init__(self, host, port, timeout=None, context=None):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.context = context
        self.calls = []
        self.messages = []
        FakeSMTPServer.instances.append(self)

    def ehlo(self):
        self.calls.append("ehlo")

    def starttls(self, context=None):
        self.calls.append(("starttls", context is not None))

    def login(self, username, password):
        self.calls.append(("login", username, password))

    def send_message(self, message):
        self.calls.append("send_message")
        self.messages.append(message)

    def quit(self):
        self.calls.append("quit")

    def close(self):
        self.calls.append("close")


class FailingLoginServer(FakeSMTPServer):
    def login(self, username, password):
        raise smtplib.SMTPAuthenticationError(535, b"bad credentials")


def reset_fake_servers():
    FakeSMTPServer.instances = []


def configure_smtp(monkeypatch, **overrides):
    values = {
        "SMTP_HOST": "smtp.example.com",
        "SMTP_PORT": "587",
        "SMTP_SECURITY": "starttls",
        "SMTP_USER": "mailer@example.com",
        "SMTP_PASSWORD": "app-password",
        "SMTP_FROM": "Estimation immobilière <no-reply@example.com>",
        "SMTP_FROM_NAME": "Service Estimation",
    }
    values.update(overrides)
    for key, value in values.items():
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)


def extract_code(message):
    plain = message.get_body(preferencelist=("plain",)).get_content()
    match = re.search(r"code de vérification est : (\d{6})", plain)
    assert match, plain
    return match.group(1)


def test_register_and_verify_through_real_smtp_starttls(client, app_env, monkeypatch):
    reset_fake_servers()
    configure_smtp(monkeypatch)
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTPServer)

    registered = client.post(
        "/auth/register",
        json={"full_name": "SMTP User", "email": "smtp@example.com", "password": "Password123"},
    )
    assert registered.status_code == 201, registered.text
    body = registered.json()
    assert "dev_code" not in body
    assert body["email"] == "smtp@example.com"

    assert len(FakeSMTPServer.instances) == 1
    server = FakeSMTPServer.instances[0]
    assert (server.host, server.port) == ("smtp.example.com", 587)
    assert server.calls == [
        "ehlo",
        ("starttls", True),
        "ehlo",
        ("login", "mailer@example.com", "app-password"),
        "send_message",
        "quit",
    ]
    message = server.messages[0]
    assert message["To"] == "smtp@example.com"
    assert "no-reply@example.com" in message["From"]
    assert "Service Estimation" in message["From"]
    code = extract_code(message)
    assert len(code) == 6 and code.isdigit()

    # The code delivered by SMTP is required to activate and log in.
    assert client.post(
        "/auth/login", json={"email": "smtp@example.com", "password": "Password123"}
    ).status_code == 403
    wrong = "000000" if code != "000000" else "111111"
    assert client.post(
        "/auth/verify-email", json={"email": "smtp@example.com", "code": wrong}
    ).status_code == 400
    verified = client.post(
        "/auth/verify-email", json={"email": "smtp@example.com", "code": code}
    )
    assert verified.status_code == 200
    logged = client.post(
        "/auth/login", json={"email": "smtp@example.com", "password": "Password123"}
    )
    assert logged.status_code == 200

    with sqlite3.connect(app_env / "app.db") as connection:
        rows = connection.execute(
            "SELECT action, status, metadata FROM audit_logs WHERE action = 'auth.register'"
        ).fetchall()
    assert rows[-1][0:2] == ("auth.register", "success")
    assert '"email_sent": true' in rows[-1][2]
    assert '"email_mode": "smtp"' in rows[-1][2]
    assert code not in rows[-1][2]


def test_smtp_ssl_and_implicit_security_for_port_465(client, app_env, monkeypatch):
    reset_fake_servers()
    configure_smtp(
        monkeypatch,
        SMTP_PORT="465",
        SMTP_SECURITY=None,
        SMTP_FROM="no-reply@example.com",
        SMTP_FROM_NAME=None,
        SMTP_TLS=None,
    )
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTPServer)

    def unexpected_plain(*args, **kwargs):
        raise AssertionError("SMTP_SSL must be used for port 465")

    monkeypatch.setattr(smtplib, "SMTP", unexpected_plain)
    registered = client.post(
        "/auth/register",
        json={"full_name": "SSL User", "email": "ssl@example.com", "password": "Password123"},
    )
    assert registered.status_code == 201, registered.text
    assert "dev_code" not in registered.json()
    server = FakeSMTPServer.instances[0]
    assert (server.host, server.port) == ("smtp.example.com", 465)
    assert server.context is not None
    assert server.calls == [
        "ehlo",
        ("login", "mailer@example.com", "app-password"),
        "send_message",
        "quit",
    ]
    assert extract_code(server.messages[0]).isdigit()


def test_smtp_login_failure_returns_502_and_rolls_back_registration(client, app_env, monkeypatch):
    reset_fake_servers()
    configure_smtp(monkeypatch)
    monkeypatch.setattr(smtplib, "SMTP", FailingLoginServer)

    failed = client.post(
        "/auth/register",
        json={"full_name": "Fail User", "email": "fail@example.com", "password": "Password123"},
    )
    assert failed.status_code == 502
    assert "app-password" not in failed.text
    assert "dev_code" not in failed.text

    with database() as connection:
        users = connection.execute(
            "SELECT COUNT(*) FROM users WHERE email = ?", ("fail@example.com",)
        ).fetchone()[0]
        audits = connection.execute(
            "SELECT status, metadata FROM audit_logs WHERE action = 'auth.register' ORDER BY id"
        ).fetchall()
    assert users == 0
    assert audits[-1]["status"] == "failure"
    assert "email_delivery_failed" in audits[-1]["metadata"]
    assert "SMTPAuthenticationError" in audits[-1]["metadata"]
    assert "app-password" not in audits[-1]["metadata"]

    # A clean server-side failure never falls back to returning a dev code.
    retry = client.post(
        "/auth/register",
        json={"full_name": "Fail User", "email": "fail@example.com", "password": "Password123"},
    )
    assert retry.status_code == 502


def test_resend_by_smtp_replaces_code_and_keeps_old_code_inactive(client, app_env, monkeypatch):
    reset_fake_servers()
    configure_smtp(monkeypatch)
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTPServer)
    registered = client.post(
        "/auth/register",
        json={"full_name": "Resend User", "email": "resend@example.com", "password": "Password123"},
    )
    assert registered.status_code == 201
    first_code = extract_code(FakeSMTPServer.instances[0].messages[0])

    with database() as connection:
        connection.execute(
            "UPDATE verification_codes SET created_at = ?", ("2000-01-01T00:00:00.000000Z",)
        )
    resent = client.post("/auth/resend-code", json={"email": "resend@example.com"})
    assert resent.status_code == 200, resent.text
    assert "dev_code" not in resent.json()
    assert len(FakeSMTPServer.instances) == 2
    second_code = extract_code(FakeSMTPServer.instances[1].messages[0])
    assert FakeSMTPServer.instances[1].messages[0]["To"] == "resend@example.com"

    if first_code != second_code:
        old_attempt = client.post(
            "/auth/verify-email", json={"email": "resend@example.com", "code": first_code}
        )
        assert old_attempt.status_code == 400
    verified = client.post(
        "/auth/verify-email", json={"email": "resend@example.com", "code": second_code}
    )
    assert verified.status_code == 200


def test_resend_smtp_failure_removes_new_code_and_reports_502(client, app_env, monkeypatch):
    registered = client.post(
        "/auth/register",
        json={"full_name": "Retry User", "email": "retry@example.com", "password": "Password123"},
    )
    assert registered.status_code == 201
    original_code = registered.json()["dev_code"]
    with database() as connection:
        connection.execute(
            "UPDATE verification_codes SET created_at = ?", ("2000-01-01T00:00:00.000000Z",)
        )

    configure_smtp(monkeypatch)
    monkeypatch.setattr(smtplib, "SMTP", FailingLoginServer)
    failed = client.post("/auth/resend-code", json={"email": "retry@example.com"})
    assert failed.status_code == 502
    assert "app-password" not in failed.text

    with database() as connection:
        rows = connection.execute(
            "SELECT id FROM verification_codes WHERE user_id = (SELECT id FROM users WHERE email = ?)",
            ("retry@example.com",),
        ).fetchall()
    assert len(rows) == 1
    # The failed resend leaves the previous valid code usable.
    assert client.post(
        "/auth/verify-email", json={"email": "retry@example.com", "code": original_code}
    ).status_code == 200


def test_unconfigured_email_service_is_rejected(client, app_env, monkeypatch):
    monkeypatch.setenv("AUTH_DEV_MODE", "false")
    registered = client.post(
        "/auth/register",
        json={"full_name": "No Mail", "email": "nomail@example.com", "password": "Password123"},
    )
    assert registered.status_code == 503
    assert "non configuré" in registered.json()["detail"]
    resent = client.post("/auth/resend-code", json={"email": "nomail@example.com"})
    assert resent.status_code == 503
    with database() as connection:
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM users WHERE email = ?", ("nomail@example.com",)
            ).fetchone()[0]
            == 0
        )
        metadata = connection.execute(
            "SELECT metadata FROM audit_logs WHERE action = 'auth.register' ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
    assert "email_service_unconfigured" in metadata


def test_smtp_configuration_validation(monkeypatch):
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    for name in ("SMTP_PORT", "SMTP_SECURITY", "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM", "SMTP_TLS"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(EmailDeliveryError, match="SMTP_FROM"):
        send_verification_code("user@example.com", "123456")

    monkeypatch.setenv("SMTP_USER", "mailer@example.com")
    with pytest.raises(EmailDeliveryError, match="SMTP_PASSWORD"):
        send_verification_code("user@example.com", "123456")

    configure_smtp(monkeypatch, SMTP_PORT="99999")
    with pytest.raises(EmailDeliveryError, match="SMTP_PORT"):
        send_verification_code("user@example.com", "123456")

    configure_smtp(monkeypatch, SMTP_SECURITY="invalid")
    with pytest.raises(EmailDeliveryError, match="SMTP_SECURITY"):
        send_verification_code("user@example.com", "123456")


def test_dev_mode_without_smtp_still_returns_code(client, app_env):
    registered = client.post(
        "/auth/register",
        json={"full_name": "Dev User", "email": "devmail@example.com", "password": "Password123"},
    )
    assert registered.status_code == 201
    assert len(registered.json()["dev_code"]) == 6
    verified = client.post(
        "/auth/verify-email",
        json={"email": "devmail@example.com", "code": registered.json()["dev_code"]},
    )
    assert verified.status_code == 200


def test_smtp_password_whitespace_from_gmail_app_password_is_removed(monkeypatch):
    reset_fake_servers()
    configure_smtp(monkeypatch, SMTP_PASSWORD="abcd efgh ijkl mnop")
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTPServer)

    send_verification_code("user@example.com", "123456")

    server = FakeSMTPServer.instances[0]
    assert ("login", "mailer@example.com", "abcdefghijklmnop") in server.calls
