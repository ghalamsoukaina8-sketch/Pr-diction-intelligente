"""Appels vers l'API de Bilal. Aucun prix n'est calculé ici."""

import os

import httpx

API_URL = os.getenv("API_URL", "http://localhost:8000").rstrip("/")
TIMEOUT = 2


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
    detail = body.get("detail", "")
    if isinstance(detail, list):
        return " ".join(item.get("msg", "") for item in detail if isinstance(item, dict)).strip()
    return str(detail or "")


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
