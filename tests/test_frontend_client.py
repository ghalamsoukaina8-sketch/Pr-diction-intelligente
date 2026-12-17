import httpx

from frontend.service import build_payload, local_issues, predict, probe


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
