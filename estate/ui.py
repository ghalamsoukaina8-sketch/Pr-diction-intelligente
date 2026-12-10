import os

import httpx
import streamlit as st

API = os.getenv("API_URL", "http://localhost:8000")

st.set_page_config(page_title="Estimation immobilière", page_icon="🏠")
st.title("Estimer le prix d’un appartement")
st.caption("Estimation indicative du prix d’annonce en dirhams marocains.")

with st.form("estimate"):
    city = st.text_input("Ville", "Casablanca")
    district = st.text_input("Quartier")
    surface = st.number_input("Surface habitable (m²)", 1, 10000, 80)
    bedrooms = st.number_input("Chambres", 0, 20, 2)
    bathrooms = st.number_input("Salles de bain", 0, 20, 1)
    age = st.selectbox("Âge du bien", ["", "Neuf", "1-5 ans", "6-10 ans", "11-20 ans", "21+ ans"])
    submitted = st.form_submit_button("Estimer")

if submitted:
    try:
        response = httpx.post(f"{API}/prices/predict", json={
            "city": city, "district": district, "surface": surface,
            "bedrooms": bedrooms, "bathrooms": bathrooms, "age": age,
        }, timeout=10)
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        st.error(str(exc.response.json().get("detail", exc.response.status_code)))
    except httpx.RequestError:
        st.error("L’API est indisponible.")
    else:
        result = response.json()
        low, high = result["range_mad"]
        st.metric("Prix estimé", f"{result['price_mad']:,} MAD")
        st.write(f"Plage indicative de {low:,} à {high:,} MAD")
        for warning in result["warnings"]:
            st.warning(warning)
        labels = {"city": "Ville", "district": "Quartier", "surface": "Surface",
                  "bedrooms": "Chambres", "bathrooms": "Salles de bain", "age": "Âge"}
        st.caption("Variation estimée en MAD par rapport à une valeur de référence, variable par variable.")
        st.table({labels[key]: [value] for key, value in result["factors_mad"].items()})
        st.session_state.setdefault("estimates", []).append({
            "Ville": city, "Surface (m²)": surface, "Prix estimé (MAD)": result["price_mad"],
        })

if st.session_state.get("estimates"):
    with st.expander("Estimations de cette session"):
        st.table(st.session_state.estimates[-10:])

with st.expander("Performances des modèles"):
    if st.button("Afficher les métriques"):
        try:
            response = httpx.get(f"{API}/models/metrics", timeout=10)
            response.raise_for_status()
        except httpx.HTTPError:
            st.error("Métriques indisponibles.")
        else:
            report = response.json()
            st.write(f"Modèle actif · {report['model']}")
            st.table([{"Modèle": name, **result["test"]} for name, result in report["models"].items()])
            st.table(report["city_segments"])
