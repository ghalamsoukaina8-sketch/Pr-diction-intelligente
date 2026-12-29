import json

import httpx

from frontend.service import ApiClient, build_payload, local_issues, predict, probe


def test_payload_uses_only_supported_fields():
    payload = build_payload(" Casablanca ", "Maarif", 80, 2, 1, "6-10 ans")
    assert set(payload) == {"city", "district", "surface", "bedrooms", "bathrooms", "age"}
    assert payload["city"] == "Casablanca"
    assert payload["bedrooms"] == 2


def test_local_rejection_has_no_price():
    issues = local_issues(build_payload("", "", 0, 2, 1, ""))
    assert issues
    outcome = predict(build_payload("", "", 0, 2, 1, ""))
    assert outcome["ok"] is False
    assert "price_mad" not in outcome


class Down:
    def get(self, *args, **kwargs):
        raise httpx.ConnectError("down")

    def post(self, *args, **kwargs):
        raise httpx.ConnectError("down")


def test_missing_api_is_demo_without_a_price():
    status, message = probe(Down())
    assert status == "unavailable"
    assert "Aucune estimation" in message
    outcome = predict(build_payload("Casablanca", "Maarif", 80, 2, 1, "Neuf"), Down())
    assert outcome["ok"] is False
    assert outcome["demo"] is True
    assert "price_mad" not in outcome


class Ready:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self._body = body

    def json(self):
        return self._body


class Client:
    def __init__(self, response):
        self.response = response

    def post(self, url, json, timeout):
        assert url.endswith("/prices/predict")
        assert set(json) == {"city", "district", "surface", "bedrooms", "bathrooms", "age"}
        return self.response

    def get(self, url, timeout):
        return Ready(200, {"status": "ok"})


def test_real_response_keeps_price_and_range():
    response = Ready(200, {"price_mad": 980000, "range_mad": [900000, 1060000], "warnings": [], "model_version": "secret"})
    outcome = predict(build_payload("Fès", "", 70, 2, 1, ""), Client(response))
    assert outcome["ok"] is True
    assert outcome["price_mad"] == 980000
    assert outcome["range_mad"] == [900000, 1060000]
    assert "model_version" not in outcome


def make_client(handler, cookies=None):
    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    return ApiClient(base_url="http://api.test", client=http_client, cookies=cookies)


def test_api_client_login_stores_httponly_cookies():
    def handler(request):
        assert request.method == "POST"
        assert request.url.path == "/auth/login"
        return httpx.Response(
            200,
            json={"user": {"id": 1, "email": "u@example.com", "role": "user"}},
            headers=[
                ("set-cookie", "access_token=access-1; Path=/; HttpOnly; SameSite=lax"),
                ("set-cookie", "refresh_token=refresh-1; Path=/auth; HttpOnly; SameSite=lax"),
            ],
        )

    api = make_client(handler)
    outcome = api.login("u@example.com", "Password123")
    assert outcome["ok"] is True
    assert outcome["user"]["email"] == "u@example.com"
    assert api.cookies == {"access_token": "access-1", "refresh_token": "refresh-1"}


def test_api_client_predict_sends_cookie():
    seen = {}

    def handler(request):
        assert request.url.path == "/prices/predict"
        seen["cookie"] = request.headers.get("cookie", "")
        return httpx.Response(
            200,
            json={"id": 7, "price_mad": 980000, "range_mad": [900000, 1060000], "warnings": []},
        )

    api = make_client(handler, cookies={"access_token": "access-1"})
    outcome = api.predict(build_payload("Fès", "", 70, 2, 1, ""))
    assert outcome["ok"] is True
    assert outcome["price_mad"] == 980000
    assert outcome["range_mad"] == [900000, 1060000]
    assert "access_token=access-1" in seen["cookie"]


def test_api_client_refreshes_once_on_401_and_retries():
    calls = []

    def handler(request):
        path = request.url.path
        calls.append(path)
        cookie = request.headers.get("cookie", "")
        if path == "/prices/predict" and "access_token=old" in cookie:
            return httpx.Response(401, json={"detail": "Session expirée."})
        if path == "/auth/refresh":
            assert "refresh_token=refresh-old" in cookie
            return httpx.Response(
                200,
                json={"user": {"id": 1, "email": "u@example.com"}},
                headers=[
                    ("set-cookie", "access_token=new; Path=/; HttpOnly"),
                    ("set-cookie", "refresh_token=refresh-new; Path=/auth; HttpOnly"),
                ],
            )
        if path == "/prices/predict" and "access_token=new" in cookie:
            return httpx.Response(
                200,
                json={"price_mad": 500000, "range_mad": [475000, 525000], "warnings": []},
            )
        raise AssertionError(f"unexpected request {path} cookie={cookie}")

    api = make_client(
        handler,
        cookies={"access_token": "old", "refresh_token": "refresh-old"},
    )
    outcome = api.predict(build_payload("Fès", "", 70, 2, 1, ""))
    assert outcome["ok"] is True
    assert outcome["price_mad"] == 500000
    assert calls == ["/prices/predict", "/auth/refresh", "/prices/predict"]
    assert api.cookies == {"access_token": "new", "refresh_token": "refresh-new"}


def test_api_client_failed_refresh_clears_cookies_and_reports_unauthorized():
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if request.url.path == "/auth/refresh":
            return httpx.Response(401, json={"detail": "Session expirée ou révoquée."})
        return httpx.Response(401, json={"detail": "Authentification requise."})

    api = make_client(
        handler,
        cookies={"access_token": "old", "refresh_token": "refresh-old"},
    )
    outcome = api.predict(build_payload("Fès", "", 70, 2, 1, ""))
    assert outcome["ok"] is False
    assert outcome["unauthorized"] is True
    assert "price_mad" not in outcome
    assert api.cookies == {}
    assert calls == ["/prices/predict", "/auth/refresh"]


def test_api_client_logout_sends_cookie_and_clears_local_cookies():
    seen = {}

    def handler(request):
        seen["path"] = request.url.path
        seen["cookie"] = request.headers.get("cookie", "")
        return httpx.Response(200, json={"message": "Déconnexion réussie."})

    api = make_client(
        handler,
        cookies={"access_token": "a", "refresh_token": "r"},
    )
    outcome = api.logout()
    assert outcome["ok"] is True
    assert seen["path"] == "/auth/logout"
    assert "access_token=a" in seen["cookie"]
    assert api.cookies == {}


def test_api_client_history_and_errors_do_not_invent_data():
    def handler(request):
        if request.url.path == "/history":
            return httpx.Response(401, json={"detail": "Authentification requise."})
        raise AssertionError("unexpected")

    api = make_client(handler, cookies={"access_token": "old"})
    outcome = api.history()
    assert outcome["ok"] is False
    assert outcome["unauthorized"] is True
    assert api.cookies == {}


def test_api_client_admin_users_query():
    seen = {}

    def handler(request):
        assert request.method == "GET"
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"items": [], "total": 0, "limit": 50, "offset": 0})

    api = make_client(handler, cookies={"access_token": "admin"})
    outcome = api.admin_users(search="ali", limit=25, offset=5)
    assert outcome["ok"] is True
    assert "search=ali" in seen["url"]
    assert "limit=25" in seen["url"]
    assert "offset=5" in seen["url"]


def test_api_client_admin_statistics_and_errors():
    seen = {}

    def handler(request):
        assert request.method == "GET"
        seen["path"] = request.url.path
        seen["cookie"] = request.headers.get("cookie", "")
        return httpx.Response(200, json={"users": {"total": 2}, "models": {"ready": True}})

    api = make_client(handler, cookies={"access_token": "admin"})
    outcome = api.admin_statistics()
    assert outcome["ok"] is True
    assert outcome["models"]["ready"] is True
    assert seen["path"] == "/admin/statistics"
    assert "access_token=admin" in seen["cookie"]

    def denied(request):
        return httpx.Response(403, json={"detail": "Accès administrateur requis."})

    rejected = make_client(denied, cookies={"access_token": "user"}).admin_statistics()
    assert rejected["ok"] is False
    assert rejected["unauthorized"] is True
    assert "administrateur" in rejected["error"]


def test_api_client_restore_session_refreshes_and_then_me_uses_new_cookies():
    calls = []

    def handler(request):
        path = request.url.path
        calls.append(path)
        cookie = request.headers.get("cookie", "")
        if path == "/auth/refresh":
            assert "refresh_token=saved-refresh" in cookie
            assert "access_token" not in cookie
            return httpx.Response(
                200,
                json={"user": {"id": 1, "email": "u@example.com", "role": "admin"}},
                headers=[
                    ("set-cookie", "access_token=new-access; Path=/; HttpOnly"),
                    ("set-cookie", "refresh_token=rotated-refresh; Path=/auth; HttpOnly"),
                ],
            )
        if path == "/auth/me":
            assert "access_token=new-access" in cookie
            assert "refresh_token=rotated-refresh" in cookie
            return httpx.Response(200, json={"user": {"id": 1, "email": "u@example.com"}})
        raise AssertionError(path)

    api = make_client(handler)
    restored = api.restore_session("saved-refresh")
    assert restored["ok"] is True
    assert restored["user"]["role"] == "admin"
    assert api.cookies == {
        "access_token": "new-access",
        "refresh_token": "rotated-refresh",
    }
    checked = api.me()
    assert checked["ok"] is True
    assert calls == ["/auth/refresh", "/auth/me"]


def test_api_client_restore_session_clears_rejected_token():
    def handler(request):
        assert request.url.path == "/auth/refresh"
        return httpx.Response(401, json={"detail": "Session expirée ou révoquée."})

    api = make_client(handler)
    restored = api.restore_session("revoked-refresh")
    assert restored["ok"] is False
    assert restored["unauthorized"] is True
    assert api.cookies == {}
