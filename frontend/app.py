"""Interface client. Le fichier estate/ui.py de Bilal n'est pas modifié."""

import os
from datetime import datetime

import streamlit as st

from service import build_payload, predict, probe

AGE_OPTIONS = ["", "Neuf", "1-5 ans", "6-10 ans", "11-20 ans", "21+ ans"]
DISCLAIMER = (
    "Cette estimation est générée automatiquement par un modèle statistique à titre indicatif uniquement. "
    "Elle ne constitue ni une offre commerciale, ni une expertise immobilière officielle, fiscale ou juridique. "
    "Les biens atypiques ou situés dans des zones peu représentées peuvent présenter une marge d'erreur plus élevée."
)

st.set_page_config(page_title="Estimation immobilière", page_icon="🏠", layout="wide")
st.markdown(
    """
    <style>
    .block-container {padding-top: 1.5rem; max-width: 1100px;}
    div[data-testid="stMetric"] {
        background: #f4f7fb;
        border: 1px solid #e2e8f0;
        border-radius: 12px;
        padding: 0.7rem 0.9rem;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


def format_mad(value):
    return f"{int(round(value)):,} MAD".replace(",", " ")


def remember(payload, result):
    low, high = result["range_mad"] or (None, None)
    st.session_state.history.insert(0, {
        "Quand": datetime.now().strftime("%d/%m/%Y %H:%M"),
        "Ville": payload["city"],
        "Quartier": payload["district"] or "—",
        "Surface (m²)": payload["surface"],
        "Chambres": payload["bedrooms"],
        "Salles de bain": payload["bathrooms"],
        "Âge": payload["age"] or "Non précisé",
        "Prix (MAD)": int(round(result["price_mad"])),
        "Minimum (MAD)": None if low is None else int(round(low)),
        "Maximum (MAD)": None if high is None else int(round(high)),
    })


if "history" not in st.session_state:
    st.session_state.history = []
if "last" not in st.session_state:
    st.session_state.last = None

status, status_message = probe()

st.title("Estimer un appartement au Maroc")
st.write(
    "Indiquez les caractéristiques du bien. Le prix et la fourchette, lorsqu'ils s'affichent, "
    "proviennent du service d'estimation déjà entraîné, en dirhams."
)
if status != "ready":
    st.warning(f"Mode démonstration. {status_message}")
else:
    st.success("Le service d'estimation répond.")
st.caption(DISCLAIMER)

form_col, result_col = st.columns((1, 1), gap="large")

with form_col:
    st.subheader("Le bien")
    with st.form("estimate"):
        city = st.text_input("Ville", placeholder="Casablanca")
        district = st.text_input("Quartier", placeholder="Maarif")
        surface = st.number_input("Surface habitable (m²)", min_value=0.0, max_value=10000.0, value=80.0, step=1.0)
        bedrooms = st.number_input("Chambres", min_value=0, max_value=20, value=2, step=1)
        bathrooms = st.number_input("Salles de bain", min_value=0, max_value=20, value=1, step=1)
        age = st.selectbox("Âge du bien", AGE_OPTIONS, format_func=lambda value: value or "Non précisé")
        submitted = st.form_submit_button("Estimer le prix", use_container_width=True)

if submitted:
    payload = build_payload(city, district, surface, bedrooms, bathrooms, age)
    outcome = predict(payload)
    if outcome["ok"]:
        st.session_state.last = {"payload": payload, "result": outcome}
        remember(payload, outcome)
    else:
        st.session_state.last = {"payload": payload, "result": outcome}

with result_col:
    st.subheader("Estimation")
    last = st.session_state.last
    if not last:
        st.info("Aucune estimation pour le moment. Le prix s'affichera ici après une réponse du service.")
    else:
        payload = last["payload"]
        outcome = last["result"]
        st.markdown("**Récapitulatif**")
        st.write(
            f"{payload['city'] or 'Ville non indiquée'}"
            f"{', ' + payload['district'] if payload['district'] else ''}"
            f" · {payload['surface']:g} m² · {payload['bedrooms']} chambre(s)"
            f" · {payload['bathrooms']} salle(s) de bain"
            f" · {payload['age'] or 'âge non précisé'}"
        )
        if not outcome["ok"]:
            for error in outcome["errors"]:
                st.error(error)
            if outcome.get("demo"):
                st.info("Mode démonstration : aucun prix n'a été inventé.")
        else:
            price_col, range_col = st.columns(2)
            price_col.metric("Prix estimé", format_mad(outcome["price_mad"]))
            if outcome["range_mad"]:
                low, high = outcome["range_mad"]
                range_col.metric("Fourchette", f"{format_mad(low)} – {format_mad(high)}")
            else:
                range_col.metric("Fourchette", "Non communiquée")
            for warning in outcome["warnings"]:
                st.warning(warning)

st.divider()
st.subheader("Historique de cette visite")
if st.session_state.history:
    st.dataframe(st.session_state.history, hide_index=True, use_container_width=True)
    st.caption("Seules les réponses réelles du service sont conservées, et uniquement dans cette visite.")
else:
    st.caption("L'historique restera vide tant que le service n'a pas renvoyé de prix.")

st.caption(f"Service consulté : {os.getenv('API_URL', 'http://localhost:8000')}")
