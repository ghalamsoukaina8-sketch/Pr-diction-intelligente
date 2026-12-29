"""Appels vers l'API de Bilal. Aucun prix n'est calculé ici."""

import os
import threading
from urllib.parse import urlencode

import httpx

API_URL = os.getenv("API_URL", "http://localhost:8000").rstrip("/")
TIMEOUT = 5
AUTH_NO_REFRESH = {
    "/auth/login",
    "/auth/register",
    "/auth/verify-email",
    "/auth/resend-code",
    "/auth/refresh",
    "/auth/logout",
}


def build_payload(city, district, surface, bedrooms, bathrooms, age):
    """Champs acceptés par POST /prices/predict, et seulement ceux-là."""
    return {
        "city": (city or "").strip(),
        "district": (district or "").strip(),
        "surface": float(surface),
        "bedrooms": int(bedrooms),
        "bathrooms": int(bathrooms),
        "age": (age or "").strip(),
    }


def local_issues(payload):
    """Mêmes bornes que le contrat de l'API, signalées avant l'envoi."""
    issues = []
    if not payload["city"] or len(payload["city"]) > 100:
        issues.append("Indiquez une ville (100 caractères au plus).")
    if len(payload["district"]) > 100:
        issues.append("Le quartier dépasse 100 caractères.")
    if not 0 < payload["surface"] <= 10000:
        issues.append("La surface doit être supérieure à 0 et inférieure ou égale à 10 000 m².")
    if not 0 <= payload["bedrooms"] <= 20:
        issues.append("Le nombre de chambres doit être compris entre 0 et 20.")
    if not 0 <= payload["bathrooms"] <= 20:
        issues.append("Le nombre de salles de bain doit être compris entre 0 et 20.")
    if len(payload["age"]) > 100:
        issues.append("L'âge du bien dépasse 100 caractères.")
    return issues


def _detail(response):
    try:
        body = response.json()
    except ValueError:
        return ""
    detail = body.get("detail", "") if isinstance(body, dict) else ""
    if isinstance(detail, list):
        return " ".join(item.get("msg", "") for item in detail if isinstance(item, dict)).strip()
    return str(detail or "")


# ---------------------------------------------------------------------------
# Legacy module-level helpers (kept for existing tests/simple health probes)
# ---------------------------------------------------------------------------


def probe(client=None):
    """ready, not_ready ou unavailable. Aucune estimation n'est fabriquée."""
    http = client or httpx
    try:
        response = http.get(f"{API_URL}/health", timeout=TIMEOUT)
    except httpx.RequestError:
        return "unavailable", "L'API n'est pas démarrée. Aucune estimation n'est calculée."
    if response.status_code == 200:
        return "ready", ""
    if response.status_code == 503:
        message = _detail(response) or "Le service n'a pas de modèle chargé."
        return "not_ready", f"{message} Aucune estimation n'est affichée."
    return "unavailable", f"Le service a répondu {response.status_code}. Aucune estimation n'est calculée."


def predict(payload, client=None):
    """Legacy unauthenticated helper kept for unit tests; use ApiClient.predict in the app."""
    issues = local_issues(payload)
    if issues:
        return {"ok": False, "demo": False, "errors": issues}
    http = client or httpx
    try:
        response = http.post(f"{API_URL}/prices/predict", json=payload, timeout=TIMEOUT)
    except httpx.RequestError:
        return {
            "ok": False,
            "demo": True,
            "errors": ["L'API n'est pas démarrée. Aucune estimation n'est calculée."],
        }
    if response.status_code != 200:
        return {
            "ok": False,
            "demo": response.status_code == 503,
            "errors": [_detail(response) or f"Estimation refusée ({response.status_code})."],
        }
    body = response.json()
    price = body.get("price_mad")
    price_range = body.get("range_mad")
    if not isinstance(price, (int, float)):
        return {"ok": False, "demo": False, "errors": ["La réponse du service ne contient pas de prix."]}
    usable_range = (
        isinstance(price_range, list)
        and len(price_range) == 2
        and all(isinstance(item, (int, float)) for item in price_range)
    )
    return {
        "ok": True,
        "demo": False,
        "price_mad": price,
        "range_mad": price_range if usable_range else None,
        "warnings": [item for item in body.get("warnings") or [] if isinstance(item, str)],
    }


# ---------------------------------------------------------------------------
# Session-aware client used by the Streamlit app (JWT cookies handled server-side)
# ---------------------------------------------------------------------------


class ApiClient:
    """Small stateful HTTP client; stores API cookies in memory for this Streamlit session."""

    def __init__(self, base_url=None, client=None, cookies=None):
        self._lock = threading.RLock()
        self.base_url = (base_url or API_URL).rstrip("/")
        self.cookies = dict(cookies or {})
        self._client = client or httpx.Client(trust_env=False)

    # -- low level ---------------------------------------------------------
    def _store_cookies(self, response):
        try:
            items = response.cookies.items()
        except Exception:
            return
        for name, value in items:
            if value:
                self.cookies[name] = value
            else:
                self.cookies.pop(name, None)

    def _send(self, method, path, json_body=None):
        url = f"{self.base_url}{path}"
        headers = {}
        if self.cookies:
            headers["Cookie"] = "; ".join(f"{name}={value}" for name, value in self.cookies.items())
        kwargs = {
            "json": json_body,
            "headers": headers or None,
            "timeout": 25 if path in ("/auth/register", "/auth/forgot-password", "/auth/resend-code") else TIMEOUT,
        }
        if isinstance(self._client, httpx.Client):
            self._client.cookies.clear()
        response = self._client.request(method, url, **kwargs)
        self._store_cookies(response)
        return response

    def _request(self, method, path, json_body=None, retry=True):
        with self._lock:
            return self._locked_request(method, path, json_body, retry)

    def _locked_request(self, method, path, json_body, retry):
        response = self._send(method, path, json_body=json_body)
        if response.status_code == 401 and retry and path not in AUTH_NO_REFRESH:
            if self.cookies.get("refresh_token"):
                refreshed = self._send("POST", "/auth/refresh")
                if refreshed.status_code == 200:
                    return self._send(method, path, json_body=json_body)
            self.cookies.clear()
        return response

    def clear_cookies(self):
        self.cookies.clear()

    def _auth_error(self, response, fallback):
        return {
            "ok": False,
            "unauthorized": response.status_code in (401, 403),
            "error": _detail(response) or fallback,
        }

    # -- health ------------------------------------------------------------
    def probe(self):
        try:
            response = self._request("GET", "/health", retry=False)
        except httpx.RequestError:
            return "unavailable", "L'API n'est pas démarrée. Aucune estimation n'est calculée."
        if response.status_code == 200:
            return "ready", ""
        if response.status_code == 503:
            message = _detail(response) or "Le service n'a pas de modèle chargé."
            return "not_ready", f"{message} Aucune estimation n'est affichée."
        return "unavailable", f"Le service a répondu {response.status_code}. Aucune estimation n'est calculée."

    # -- auth --------------------------------------------------------------
    def register(self, full_name, email, password):
        try:
            response = self._request(
                "POST",
                "/auth/register",
                json_body={"full_name": full_name, "email": email, "password": password},
                retry=False,
            )
        except httpx.RequestError:
            return {"ok": False, "error": "API inaccessible. Réessayez plus tard."}
        if response.status_code in (200, 201):
            return {"ok": True, **response.json()}
        return {"ok": False, "error": _detail(response) or "Inscription impossible."}

    def verify_email(self, email, code):
        try:
            response = self._request(
                "POST",
                "/auth/verify-email",
                json_body={"email": email, "code": code},
                retry=False,
            )
        except httpx.RequestError:
            return {"ok": False, "error": "API inaccessible. Réessayez plus tard."}
        if response.status_code == 200:
            return {"ok": True, **response.json()}
        return {"ok": False, "error": _detail(response) or "Vérification impossible."}

    def resend_code(self, email):
        try:
            response = self._request(
                "POST",
                "/auth/resend-code",
                json_body={"email": email},
                retry=False,
            )
        except httpx.RequestError:
            return {"ok": False, "error": "API inaccessible. Réessayez plus tard."}
        if response.status_code == 200:
            return {"ok": True, **response.json()}
        return {"ok": False, "error": _detail(response) or "Envoi impossible."}

    def login(self, email, password):
        try:
            response = self._request(
                "POST",
                "/auth/login",
                json_body={"email": email, "password": password},
                retry=False,
            )
        except httpx.RequestError:
            return {"ok": False, "error": "API inaccessible. Réessayez plus tard."}
        if response.status_code == 200:
            payload = response.json()
            return {"ok": True, "user": payload.get("user", {})}
        return {"ok": False, "error": _detail(response) or "Connexion impossible."}

    def logout(self):
        try:
            self._request("POST", "/auth/logout", retry=False)
        except httpx.RequestError:
            pass
        finally:
            self.cookies.clear()
        return {"ok": True}

    def me(self):
        try:
            response = self._request("GET", "/auth/me")
        except httpx.RequestError:
            return {"ok": False, "unauthorized": False, "error": "API inaccessible."}
        if response.status_code == 200:
            return {"ok": True, "user": response.json().get("user", {})}
        return self._auth_error(response, "Session invalide.")

    def restore_session(self, refresh_token):
        """Restore a browser session from the persisted refresh token."""
        self.cookies = {"refresh_token": refresh_token}
        try:
            response = self._send("POST", "/auth/refresh")
        except httpx.RequestError:
            return {"ok": False, "unauthorized": False, "error": "API inaccessible."}
        if response.status_code == 200:
            return {"ok": True, "user": response.json().get("user", {})}
        self.cookies.clear()
        return self._auth_error(response, "Session expirée. Veuillez vous reconnecter.")

    # -- prediction & history ---------------------------------------------
    def predict(self, payload):
        issues = local_issues(payload)
        if issues:
            return {"ok": False, "demo": False, "errors": issues}
        try:
            response = self._request("POST", "/prices/predict", json_body=payload)
        except httpx.RequestError:
            return {
                "ok": False,
                "demo": True,
                "errors": ["L'API n'est pas démarrée. Aucune estimation n'est calculée."],
            }
        if response.status_code != 200:
            return {
                "ok": False,
                "demo": response.status_code == 503,
                "unauthorized": response.status_code in (401, 403),
                "errors": [_detail(response) or f"Estimation refusée ({response.status_code})."],
            }
        body = response.json()
        price = body.get("price_mad")
        price_range = body.get("range_mad")
        if not isinstance(price, (int, float)):
            return {"ok": False, "demo": False, "errors": ["La réponse du service ne contient pas de prix."]}
        usable_range = (
            isinstance(price_range, list)
            and len(price_range) == 2
            and all(isinstance(item, (int, float)) for item in price_range)
        )
        return {
            "ok": True,
            "demo": False,
            "id": body.get("id"),
            "shap": body.get("shap_log_price", {}),
            "model_version": body.get("model_version", ""),
            "price_mad": price,
            "range_mad": price_range if usable_range else None,
            "warnings": [item for item in body.get("warnings") or [] if isinstance(item, str)],
        }

    def _mapping(self, path):
        try:
            response = self._request("GET", path)
            return response.json() if response.is_success else {}
        except httpx.RequestError:
            return {}

    def account_action(self, path, payload):
        method = "PATCH" if path == "profile" else "POST"
        try:
            response = self._request(method, "/auth/" + path, json_body=payload)
        except httpx.RequestError:
            return False, "Service indisponible."
        if response.is_success:
            return True, response.json()["message"]
        return False, _detail(response) or "Opération impossible."

    def auth_options(self):
        return self._mapping("/auth/options")

    def model_report(self):
        return self._mapping("/models/metrics")

    def locations(self):
        return self._mapping("/locations")

    def history(self, limit=50, offset=0):
        query = urlencode({"limit": limit, "offset": offset})
        try:
            response = self._request("GET", f"/history?{query}")
        except httpx.RequestError:
            return {"ok": False, "error": "API inaccessible. Historique indisponible."}
        if response.status_code == 200:
            return {"ok": True, **response.json()}
        return self._auth_error(response, "Historique indisponible.")

    def delete_history(self, estimate_id):
        try:
            response = self._request("DELETE", f"/history/{int(estimate_id)}")
        except httpx.RequestError:
            return {"ok": False, "error": "API inaccessible."}
        if response.status_code == 200:
            return {"ok": True, **response.json()}
        return self._auth_error(response, "Suppression impossible.")

    # -- admin -------------------------------------------------------------
    def _admin_get(self, path, params=None, fallback="Accès refusé."):
        cleaned = {k: v for k, v in (params or {}).items() if v not in (None, "")}
        query = f"?{urlencode(cleaned)}" if cleaned else ""
        try:
            response = self._request("GET", f"{path}{query}")
        except httpx.RequestError:
            return {"ok": False, "error": "API inaccessible."}
        if response.status_code == 200:
            return {"ok": True, **response.json()}
        return self._auth_error(response, fallback)

    def admin_users(self, search="", limit=50, offset=0):
        return self._admin_get(
            "/admin/users",
            {"search": search, "limit": limit, "offset": offset},
            "Liste des utilisateurs indisponible.",
        )

    def admin_update_user(self, user_id, changes):
        try:
            response = self._request("PATCH", f"/admin/users/{int(user_id)}", json_body=changes)
        except httpx.RequestError:
            return {"ok": False, "error": "API inaccessible."}
        if response.status_code == 200:
            return {"ok": True, **response.json()}
        return self._auth_error(response, "Mise à jour impossible.")

    def admin_revoke_user(self, user_id):
        try:
            response = self._request("POST", f"/admin/users/{int(user_id)}/revoke")
        except httpx.RequestError:
            return {"ok": False, "error": "API inaccessible."}
        if response.status_code == 200:
            return {"ok": True, **response.json()}
        return self._auth_error(response, "Révocation impossible.")

    def admin_estimates(self, email="", city="", limit=50, offset=0):
        return self._admin_get(
            "/admin/estimates",
            {"email": email, "city": city, "limit": limit, "offset": offset},
            "Historique global indisponible.",
        )

    def admin_delete_estimate(self, estimate_id):
        try:
            response = self._request("DELETE", f"/admin/estimates/{int(estimate_id)}")
        except httpx.RequestError:
            return {"ok": False, "error": "API inaccessible."}
        if response.status_code == 200:
            return {"ok": True, **response.json()}
        return self._auth_error(response, "Suppression impossible.")

    def admin_stats(self):
        return self._admin_get("/admin/stats", None, "Statistiques indisponibles.")

    def admin_statistics(self):
        return self._admin_get(
            "/admin/statistics", None, "Statistiques détaillées indisponibles."
        )

    def admin_audit(self, action="", actor_email="", status="", date_from="", date_to="", limit=100, offset=0):
        return self._admin_get(
            "/admin/audit",
            {
                "action": action,
                "actor_email": actor_email,
                "status": status,
                "date_from": date_from,
                "date_to": date_to,
                "limit": limit,
                "offset": offset,
            },
            "Journal d'audit indisponible.",
        )

    def admin_audit_csv(self, action="", actor_email="", status="", date_from="", date_to=""):
        params = {
            "action": action,
            "actor_email": actor_email,
            "status": status,
            "date_from": date_from,
            "date_to": date_to,
        }
        query = urlencode({k: v for k, v in params.items() if v}) if any(params.values()) else ""
        path = "/admin/audit/export.csv" + (f"?{query}" if query else "")
        try:
            response = self._request("GET", path)
        except httpx.RequestError:
            return {"ok": False, "error": "API inaccessible."}
        if response.status_code == 200:
            return {"ok": True, "csv": response.text}
        return self._auth_error(response, "Export CSV indisponible.")
