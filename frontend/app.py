"""Interface Streamlit pour les estimations et l’administration."""

from html import escape
import math
import os
from datetime import datetime


import altair as alt
import pandas as pd
import streamlit as st


from service import ApiClient, build_payload
from tab_session import forget, resume, sessions

ADMIN_SECTIONS = ["Utilisateurs", "Historique global", "Statistiques & modèles", "Audits"]
DISCLAIMER = (
    "Cette estimation est générée automatiquement par un modèle statistique à titre indicatif uniquement. "
    "Elle ne constitue ni une offre commerciale, ni une expertise immobilière officielle, fiscale ou juridique. "
    "Les biens atypiques ou situés dans des zones peu représentées peuvent présenter une marge d'erreur plus élevée."
)

st.set_page_config(page_title="Estimation immobilière", page_icon="🏠", layout="wide")
st.markdown(
    """
    <style>
    [data-testid="stMainBlockContainer"] {padding: 3.8rem clamp(1rem,4vw,5rem) 4rem; max-width: 1580px;}
    [data-testid="stSidebar"] {border-right: 1px solid #dce5e9;}
    [data-testid="stSidebarUserContent"] {padding-top: 0.5rem;}
    [data-testid="stSidebar"] button {justify-content: flex-start; border-radius: 9px;}
    [data-testid="stSidebar"] button p {font-weight: 550;}
    .account {overflow-wrap:anywhere; font-size:.9rem; line-height:1.6; margin: .3rem 0;}
    .account strong {display:block; font-size:1.06rem;}
    .account small {display:block; color:#146750; font-weight:600;}
    [data-testid="stMetric"] {container-type:inline-size; min-width:0;}
    [data-testid="stMetricValue"], [data-testid="stMetricValue"] *,
    [data-testid="stMetricLabel"] p {
        white-space:normal !important; overflow:visible !important; text-overflow:clip !important;
        overflow-wrap:anywhere; height:auto !important; max-height:none !important;
    }
    [data-testid="stMetricValue"], [data-testid="stMetricValue"] * {
        font-size:clamp(1rem,11cqi,1.85rem) !important;
        line-height:1.24; font-weight:600; font-variant-numeric:tabular-nums;
    }
    @media(max-width:1150px) {
        [data-testid="stHorizontalBlock"]:has(> [data-testid="stColumn"] [data-testid="stMetric"]) {
            flex-wrap:wrap;
        }
        [data-testid="stColumn"]:has([data-testid="stMetric"]) {min-width:min(100%, 215px);}
    }
    div[data-testid="stMetric"] {
        background: #f8fafc;
        border: 1px solid #e2e8f0;
        border-radius: 12px;
        padding: 0.75rem 0.95rem;
        box-shadow: 0 1px 2px rgba(15, 23, 42, 0.03);
    }
    div[data-testid="stMetricLabel"] p {
        color: #475569;
        font-size: 0.86rem;
        font-weight: 500;
    }
    div[data-testid="stMetricValue"] {
        color: #0f2a4a;
    }
    .stats-hero {
        background: linear-gradient(135deg, #f8fbff 0%, #eef5ff 100%);
        border: 1px solid #dbe7f7;
        border-radius: 16px;
        padding: 1rem 1.25rem;
        margin-bottom: 0.5rem;
    }
    .stats-hero-title {
        font-size: 1.35rem;
        font-weight: 700;
        color: #0f2a4a;
        margin-bottom: 0.2rem;
    }
    .stats-hero-sub {
        font-size: 0.94rem;
        color: #475569;
        line-height: 1.45;
    }
    .stats-note {
        color: #64748b;
        font-size: 0.88rem;
        line-height: 1.45;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


def format_mad(value):
    if value is None:
        return "—"
    return f"{int(round(value)):,} MAD".replace(",", " ")


def format_pct(value, already_percent=False, digits=1):
    if value is None:
        return "—"
    number = float(value) if already_percent else float(value) * 100
    return f"{number:.{digits}f} %"


def format_number(value, digits=1, suffix=""):
    if value is None:
        return "—"
    return f"{float(value):,.{digits}f}{suffix}".replace(",", " ")


def format_timestamp(value):
    if not value:
        return "—"
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return str(value)


MODEL_QUALITY_COLORS = {
    "Bon": "#15803d",
    "Acceptable": "#2563eb",
    "Moyen": "#d97706",
    "Faible": "#dc2626",
    "Inconnu": "#94a3b8",
}

CITY_QUALITY_COLORS = {
    "Bon": "#15803d",
    "Correct": "#d97706",
    "À surveiller": "#dc2626",
    "Inconnu": "#94a3b8",
}


def pretty_city(value):
    text = str(value or "—").strip()
    if not text or text == "—":
        return "—"
    return text.title()


def count_tick_values(max_value):
    top = max(1, int(max_value or 0))
    if top <= 5:
        return list(range(0, top + 1))
    raw_step = top / 5
    magnitude = 10 ** math.floor(math.log10(raw_step))
    step = 1
    for multiplier in (1, 2, 5, 10):
        candidate = multiplier * magnitude
        if candidate >= raw_step:
            step = max(1, int(candidate))
            break
    ticks = list(range(0, top + 1, step))
    if ticks and ticks[-1] != top and top - ticks[-1] >= step / 2:
        ticks.append(top)
    return ticks


def quality_scale(values, palette):
    present = [key for key in palette if key in set(values)]
    if not present:
        present = list(palette)[:1]
    return alt.Scale(
        domain=present,
        range=[palette[key] for key in present],
    )


def style_chart(chart):
    return (
        chart.configure_view(strokeWidth=0)
        .configure_axis(
            labelFontSize=11,
            titleFontSize=11,
            labelColor="#475569",
            titleColor="#64748b",
            gridColor="#e2e8f0",
            domainColor="#cbd5e1",
            tickColor="#cbd5e1",
            labelLimit=190,
        )
        .configure_legend(
            labelFontSize=11,
            titleFontSize=11,
            labelColor="#475569",
            titleColor="#64748b",
        )
        .configure_title(
            fontSize=14,
            color="#0f2a4a",
            anchor="start",
            fontWeight="bold",
        )
    )


def get_api():
    if "api" not in st.session_state or not isinstance(st.session_state.api, ApiClient):
        st.session_state.api = ApiClient()
    return st.session_state.api


if "user" not in st.session_state:
    st.session_state.user = None
if "last" not in st.session_state:
    st.session_state.last = None
if "pending_email" not in st.session_state:
    st.session_state.pending_email = ""
if "audit_filters" not in st.session_state:
    st.session_state.audit_filters = {
        "action": "",
        "actor_email": "",
        "status": "",
        "date_from": "",
        "date_to": "",
        "limit": 100,
    }

resume()
api = get_api()

def do_logout(message=None):
    forget()
    api.logout()
    st.session_state.user = None
    st.session_state.last = None

    for key in ("nav_page", "admin_tabs"):
        st.session_state.pop(key, None)
    st.query_params.clear()
    if message:
        st.session_state.flash = message
    st.rerun()


def render_auth():
    st.title("Estimer un appartement au Maroc")
    st.write(
        "Connectez-vous ou créez un compte pour estimer un bien et retrouver l'historique "
        "de vos estimations, enregistré dans la base de données."
    )
    if st.session_state.get("flash"):
        st.warning(st.session_state.pop("flash"))

    manual = api.auth_options().get("manual", False)
    tabs = st.tabs(["Connexion", "Créer un compte"] + ([] if manual else ["Vérifier mon e-mail"]))
    login_tab, register_tab = tabs[:2]

    with login_tab:
        with st.form("login_form"):
            email = st.text_input("E-mail", key="login_email", placeholder="vous@exemple.com")
            password = st.text_input("Mot de passe", type="password", key="login_password")
            submitted = st.form_submit_button("Se connecter", width="stretch")
        if submitted:
            if not email.strip() or not password:
                st.error("Indiquez votre e-mail et votre mot de passe.")
            else:
                outcome = api.login(email.strip(), password)
                if outcome["ok"]:
                    st.session_state.tab_handle = sessions().create(api)
                    st.session_state.user = outcome["user"]
                    st.session_state.last = None
                    st.rerun()
                else:
                    st.error(outcome["error"])

        if api.auth_options().get("email"):
            with st.expander("Mot de passe oublié"):
                address = st.text_input("Adresse du compte", key="recovery_email")
                if st.button("Recevoir un code"):
                    ok, message = api.account_action("forgot-password", {"email": address})
                    (st.success if ok else st.error)(message)
                with st.form("reset"):
                    code = st.text_input("Code reçu", max_chars=6)
                    password = st.text_input("Nouveau mot de passe", type="password")
                    if st.form_submit_button("Réinitialiser"):
                        ok, message = api.account_action("reset-password", {"email": address, "code": code, "password": password})
                        (st.success if ok else st.error)(message)

    with register_tab:
        with st.form("register_form"):
            full_name = st.text_input("Nom complet", key="register_name")
            reg_email = st.text_input("E-mail", key="register_email", placeholder="vous@exemple.com")
            reg_password = st.text_input(
                "Mot de passe (8 caractères min., avec lettre et chiffre)",
                type="password",
                key="register_password",
            )
            confirm = st.text_input("Confirmer le mot de passe", type="password", key="register_confirm")
            register = st.form_submit_button("Créer mon compte", width="stretch")
        if register:
            if not reg_email.strip():
                st.error("Indiquez votre adresse e-mail.")
            elif len(reg_password) < 8:
                st.error("Le mot de passe doit contenir au moins 8 caractères.")
            elif reg_password != confirm:
                st.error("Les mots de passe ne correspondent pas.")
            else:
                outcome = api.register(full_name.strip(), reg_email.strip(), reg_password)
                if outcome["ok"]:
                    if outcome.get("manual"):
                        st.success(outcome["message"])
                        return
                    registered_email = outcome.get("email", reg_email.strip().lower())
                    st.session_state.pending_email = registered_email
                    st.session_state["verify_email"] = registered_email
                    st.success(outcome["message"])
                    st.info(
                        f"Le code à 6 chiffres a été envoyé par e-mail à {registered_email}. "
                        "Vérifiez votre boîte de réception et le dossier « Spam » si besoin."
                    )
                else:
                    st.error(outcome["error"])

    if manual:
        return
    with tabs[2]:
        with st.form("verify_form"):
            verify_email = st.text_input(
                "E-mail",
                value=st.session_state.pending_email,
                key="verify_email",
                placeholder="vous@exemple.com",
            )
            code = st.text_input("Code à 6 chiffres", max_chars=6, key="verify_code")
            verify = st.form_submit_button("Vérifier mon e-mail", width="stretch")
        if verify:
            outcome = api.verify_email(verify_email.strip(), code.strip())
            if outcome["ok"]:
                st.success(outcome["message"])
                st.session_state.pending_email = ""
            else:
                st.error(outcome["error"])
        if st.button("Renvoyer un code", key="resend_code"):
            if not verify_email.strip():
                st.error("Indiquez votre adresse e-mail.")
            else:
                outcome = api.resend_code(verify_email.strip())
                if outcome["ok"]:
                    st.success(outcome["message"])
                else:
                    st.error(outcome["error"])


def render_estimation(user):
    status, status_message = api.probe()
    st.title("Estimer un appartement au Maroc")
    st.write(
        "Indiquez les caractéristiques du bien. Le prix et la fourchette, lorsqu'ils s'affichent, "
        "proviennent du service d'estimation déjà entraîné, en dirhams."
    )
    if status != "ready":
        st.warning(f"{status_message}")
    else:
        st.success("Le service d'estimation répond.")
    st.caption(DISCLAIMER)

    form_col, result_col = st.columns((1, 1), gap="large")

    with form_col:
        st.subheader("Le bien")
        locations = api.locations()
        city = st.selectbox("Ville", sorted(locations), format_func=str.title) if locations else st.text_input("Ville")
        with st.form("estimate"):
            districts = sorted(set(locations.get(city, [])) - {""})
            district = st.selectbox("Quartier", ["", *districts], format_func=lambda v: v.title() or "Non précisé") if districts else st.text_input("Quartier")
            age = st.selectbox("Âge du bien", ["", "Neuf", "1-5 ans", "6-10 ans", "11-20 ans", "21+ ans"], format_func=lambda v: v or "Non précisé")
            surface = st.number_input(
                "Surface habitable (m²)", min_value=15.0, max_value=1000.0, value=80.0, step=1.0
            )
            bedrooms = st.number_input("Chambres", min_value=0, max_value=20, value=2, step=1)
            bathrooms = st.number_input("Salles de bain", min_value=0, max_value=20, value=1, step=1)
            submitted = st.form_submit_button("Estimer le prix", width="stretch")

    if submitted:
        payload = build_payload(city, district, surface, bedrooms, bathrooms, age)
        outcome = api.predict(payload)
        if outcome.get("unauthorized"):
            do_logout("Session expirée ou accès refusé. Veuillez vous reconnecter.")
        st.session_state.last = {"payload": payload, "result": outcome}

    with result_col:
        st.subheader("Estimation")
        last = st.session_state.last
        if not last:
            st.info(
                "Aucune estimation pour le moment. Le prix s'affichera ici après une réponse du service."
            )
        else:
            payload = last["payload"]
            outcome = last["result"]
            st.markdown("**Récapitulatif**")
            st.write(
                f"{payload['city'] or 'Ville non indiquée'}"
                f"{', ' + payload['district'] if payload['district'] else ''}"
                f" · {payload['surface']:g} m² · {payload['bedrooms']} chambre(s)"
                f" · {payload['bathrooms']} salle(s) de bain"
            )
            if not outcome["ok"]:
                for error in outcome["errors"]:
                    st.error(error)
                if outcome.get("demo"):
                    st.info("Réessayez lorsque le service sera disponible.")
            else:
                st.metric("Prix estimé", format_mad(outcome["price_mad"]))
                if outcome["range_mad"]:
                    low, high = outcome["range_mad"]
                    st.metric("Fourchette", f"{format_mad(low)} – {format_mad(high)}")
                else:
                    st.metric("Fourchette", "Non communiquée")
                st.metric("Prix au m²", format_mad(outcome["price_mad"] / payload["surface"]))
                st.caption(f"Estimation {outcome['id']} · Modèle {outcome['model_version']}")
                if outcome["shap"]:
                    labels = dict(city="Ville", district="Quartier", bedrooms="Chambres",
                                  bathrooms="Salles de bain", surface="Surface", age="Âge")
                    st.caption("Effets SHAP sur le logarithme du prix par rapport à la référence du modèle.")
                    st.bar_chart(pd.DataFrame({"Effet": {labels[k]: v for k, v in outcome["shap"].items()}}), horizontal=True)
                from fpdf import FPDF
                pdf = FPDF()
                pdf.add_page()
                pdf.set_font("Helvetica", size=13)
                for line in ["Estimation immobilière indicative", payload["city"].title(),
                             payload["district"].title(), f"{payload['surface']} m²",
                             format_mad(outcome["price_mad"]), f"Intervalle MAD {outcome['range_mad']}",
                             f"Version {outcome['model_version']}"]:
                    pdf.multi_cell(0, 9, line.encode("latin-1", "replace").decode("latin-1"), new_x="LMARGIN")
                st.download_button("Télécharger la fiche PDF", bytes(pdf.output()), "estimation.pdf", "application/pdf")
                for warning in outcome["warnings"]:
                    st.warning(warning)

    st.divider()
    st.subheader("Historique de mes estimations")
    history = api.history(limit=100)
    if history.get("unauthorized"):
        do_logout("Session expirée. Veuillez vous reconnecter.")
    if not history.get("ok"):
        st.info(history.get("error") or "Historique indisponible.")
        return
    items = history.get("items", [])
    if not items:
        st.caption(
            "Aucune estimation enregistrée pour ce compte. L'historique est conservé en base de données."
        )
        return

    rows = []
    labels = {}
    for item in items:
        low_high = item.get("range_mad")
        low = low_high[0] if low_high else None
        high = low_high[1] if low_high else None
        price = item.get("price_mad")
        rows.append(
            {
                "Quand": format_timestamp(item.get("timestamp")),
                "Ville": item.get("city"),
                "Quartier": item.get("district") or "—",
                "Surface (m²)": item.get("surface"),
                "Chambres": item.get("bedrooms"),
                "Salles de bain": item.get("bathrooms"),
                "Prix (MAD)": None if price is None else int(round(price)),
                "Minimum (MAD)": None if low is None else int(round(low)),
                "Maximum (MAD)": None if high is None else int(round(high)),
            }
        )
        labels[item["id"]] = (
            f"{format_timestamp(item.get('timestamp'))} — {item.get('city')} — "
            f"{format_mad(price) if price is not None else '—'}"
        )

    search = st.text_input("Filtrer les estimations par ville ou quartier").strip().casefold()
    visible = [row for row in rows if search in f"{row['Ville']} {row['Quartier']}".casefold()]
    st.dataframe(visible, hide_index=True, width="stretch")
    comparison = st.multiselect("Comparer jusqu’à trois biens", list(labels), format_func=labels.get, max_selections=3)
    if len(comparison) >= 2:
        selected_rows = [row for item, row in zip(items, rows) if item["id"] in comparison]
        st.table(pd.DataFrame(selected_rows).T)
    st.caption(f"{history.get('total', len(items))} estimation(s) enregistrée(s) pour {user['email']}.")
    options = [item["id"] for item in items]
    selected = st.selectbox(
        "Sélectionner une estimation à supprimer",
        options,
        format_func=lambda value: labels.get(value, str(value)),
        key="history_delete_select",
    )
    confirm_delete = st.checkbox("Confirmer la suppression de cette estimation")
    if st.button("Supprimer cette estimation", key="history_delete_button", disabled=not confirm_delete):
        result = api.delete_history(selected)
        if result.get("ok"):
            st.success("Estimation supprimée.")
            st.rerun()
        elif result.get("unauthorized"):
            do_logout("Session expirée. Veuillez vous reconnecter.")
        else:
            st.error(result.get("error") or "Suppression impossible.")


def render_admin_users():
    if api.auth_options().get("manual"):
        st.info("Confirmez l’identité du demandeur avant de cocher Vérifié. Aucun e-mail automatique ne sera envoyé.")
    outcome = api.admin_users(limit=200)
    if not outcome.get("ok"):
        st.error(outcome.get("error") or "Liste indisponible.")
        return
    items = outcome.get("items", [])
    st.caption(f"{outcome.get('total', len(items))} utilisateur(s).")
    if not items:
        st.info("Aucun utilisateur.")
        return

    st.dataframe(
        [
            {
                "ID": item["id"],
                "E-mail": item["email"],
                "Nom": item["full_name"] or "—",
                "Rôle": item["role"],
                "Vérifié": "Oui" if item["is_verified"] else "Non",
                "Actif": "Oui" if item["is_active"] else "Non",
                "Estimations": item.get("predictions_count", 0),
                "Créé le": format_timestamp(item.get("created_at")),
            }
            for item in items
        ],
        hide_index=True,
        width="stretch",
    )

    labels = {
        item["id"]: (
            f"#{item['id']} — {item['email']} — {item['role']} — "
            f"{'vérifié' if item['is_verified'] else 'non vérifié'} — "
            f"{'actif' if item['is_active'] else 'désactivé'}"
        )
        for item in items
    }
    user_ids = [item["id"] for item in items]
    selected = st.selectbox(
        "Sélectionner un utilisateur",
        user_ids,
        format_func=lambda value: labels.get(value, str(value)),
        key="admin_user_select",
    )
    target = next(item for item in items if item["id"] == selected)

    with st.form("admin_user_form"):
        st.markdown(f"**Modifier {target['email']}**")
        is_verified = st.checkbox(
            "Identité vérifiée", value=bool(target["is_verified"]), key=f"admin_verified_{selected}"
        )
        is_active = st.checkbox(
            "Compte actif", value=bool(target["is_active"]), key=f"admin_active_{selected}"
        )
        role = st.selectbox(
            "Rôle",
            ["user", "admin"],
            index=0 if target["role"] == "user" else 1,
            key=f"admin_role_{selected}",
        )
        save = st.form_submit_button("Enregistrer les modifications")
    if save:
        changes = {}
        if is_verified != bool(target["is_verified"]):
            changes["is_verified"] = is_verified
        if is_active != bool(target["is_active"]):
            changes["is_active"] = is_active
        if role != target["role"]:
            changes["role"] = role
        if not changes:
            st.info("Aucune modification.")
        else:
            result = api.admin_update_user(selected, changes)
            if result.get("ok"):
                st.success("Utilisateur mis à jour.")
                st.rerun()
            else:
                st.error(result.get("error") or "Mise à jour impossible.")

    if st.button("Révoquer toutes ses sessions", key="admin_revoke_button"):
        result = api.admin_revoke_user(selected)
        if result.get("ok"):
            st.success("Sessions révoquées pour cet utilisateur.")
        else:
            st.error(result.get("error") or "Révocation impossible.")


def render_admin_estimates():
    filter_col_1, filter_col_2 = st.columns(2)
    with filter_col_1:
        email_filter = st.text_input("Filtrer par e-mail", key="admin_est_email")
    with filter_col_2:
        city_filter = st.text_input("Filtrer par ville", key="admin_est_city")
    outcome = api.admin_estimates(email=email_filter, city=city_filter, limit=200)
    if not outcome.get("ok"):
        st.error(outcome.get("error") or "Historique global indisponible.")
        return
    items = outcome.get("items", [])
    st.caption(f"{outcome.get('total', len(items))} estimation(s) au total.")
    if not items:
        st.info("Aucune estimation trouvée.")
        return
    rows = []
    labels = {}
    for item in items:
        low_high = item.get("range_mad")
        price = item.get("price_mad")
        rows.append(
            {
                "ID": item["id"],
                "Quand": format_timestamp(item.get("timestamp")),
                "Utilisateur": item.get("user_email") or "—",
                "Ville": item.get("city"),
                "Quartier": item.get("district") or "—",
                "Surface (m²)": item.get("surface"),
                "Chambres": item.get("bedrooms"),
                "Salles de bain": item.get("bathrooms"),
                "Prix (MAD)": None if price is None else int(round(price)),
                "Minimum (MAD)": None if not low_high else int(round(low_high[0])),
                "Maximum (MAD)": None if not low_high else int(round(low_high[1])),
                "Modèle": item.get("model_version"),
            }
        )
        labels[item["id"]] = (
            f"#{item['id']} — {format_timestamp(item.get('timestamp'))} — "
            f"{item.get('user_email') or '—'} — {item.get('city')} — "
            f"{format_mad(price) if price is not None else '—'}"
        )
    st.dataframe(rows, hide_index=True, width="stretch")
    ids = [item["id"] for item in items]
    selected = st.selectbox(
        "Sélectionner une estimation à supprimer",
        ids,
        format_func=lambda value: labels.get(value, str(value)),
        key="admin_estimate_select",
    )
    if st.button("Supprimer cette estimation", key="admin_estimate_delete"):
        result = api.admin_delete_estimate(selected)
        if result.get("ok"):
            st.success("Estimation supprimée.")
            st.rerun()
        else:
            st.error(result.get("error") or "Suppression impossible.")


def render_admin_stats():
    outcome = api.admin_statistics()
    if not outcome.get("ok"):
        st.error(outcome.get("error") or "Statistiques indisponibles.")
        return

    users = outcome.get("users") or {}
    estimates = outcome.get("estimates") or {}
    models = outcome.get("models") or {}
    rules = models.get("quality_rules") or {}

    st.markdown(
        """
        <div class="stats-hero">
          <div class="stats-hero-title">Tableau de bord — Statistiques &amp; modèles</div>
          <div class="stats-hero-sub">
            Vue claire de l'activité, des estimations enregistrées et de la fiabilité
            du modèle de prédiction. Les graphiques sont regroupés par thème et les
            tableaux détaillés sont disponibles dans les sections « Voir le détail ».
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    # ------------------------------------------------------------------
    # Vue d'ensemble
    # ------------------------------------------------------------------
    st.subheader("Vue d'ensemble")
    first_row = st.columns(4)
    first_row[0].metric(
        "Utilisateurs inscrits",
        users.get("total", 0),
        help="Nombre total de comptes créés dans l'application.",
    )
    first_row[1].metric(
        "Comptes vérifiés",
        users.get("verified", 0),
        help="Comptes dont l'adresse e-mail a été validée par code.",
    )
    first_row[2].metric(
        "Comptes actifs",
        users.get("active", 0),
        help="Comptes autorisés à se connecter et à estimer.",
    )
    first_row[3].metric(
        "Administrateurs",
        users.get("admins", 0),
        help="Comptes ayant accès à cet espace d'administration.",
    )
    second_row = st.columns(4)
    second_row[0].metric(
        "Estimations enregistrées",
        estimates.get("total", 0),
        help="Nombre total d'estimations conservées dans l'historique.",
    )
    second_row[1].metric(
        "Estimations (7 jours)",
        estimates.get("last_7_days", 0),
        help="Estimations réalisées pendant les 7 derniers jours.",
    )
    second_row[2].metric(
        "Estimations (30 jours)",
        estimates.get("last_30_days", 0),
        help="Estimations réalisées pendant les 30 derniers jours.",
    )
    second_row[3].metric(
        "Événements d'audit",
        outcome.get("audit_events", 0),
        help="Actions sensibles enregistrées dans le journal d'audit.",
    )
    st.caption(
        f"Dernière estimation enregistrée : {format_timestamp(estimates.get('last_estimate_at'))} · "
        f"Statistiques générées le {format_timestamp(outcome.get('generated_at'))}."
    )

    # ------------------------------------------------------------------
    # Activité des 30 derniers jours
    # ------------------------------------------------------------------
    daily = estimates.get("by_day") or []
    if daily:
        st.divider()
        st.subheader("Activité des 30 derniers jours")
        daily_chart_df = pd.DataFrame(
            [
                {
                    "Date": pd.to_datetime(item["date"]),
                    "Date_label": pd.to_datetime(item["date"]).strftime("%d/%m/%Y"),
                    "Estimations": int(item.get("count") or 0),
                }
                for item in daily
                if item.get("date")
            ]
        )
        if not daily_chart_df.empty:
            daily_chart = (
                alt.Chart(daily_chart_df)
                .mark_bar(color="#3b82f6", cornerRadius=3)
                .encode(
                    x=alt.X(
                        "Date:T",
                        title="Jour",
                        axis=alt.Axis(format="%d/%m", labelAngle=-45, grid=False),
                    ),
                    y=alt.Y(
                        "Estimations:Q",
                        title="Nombre d'estimations",
                        axis=alt.Axis(
                            format="d",
                            values=count_tick_values(
                                daily_chart_df["Estimations"].max()
                            ),
                        ),
                    ),
                    tooltip=[
                        alt.Tooltip("Date_label:N", title="Date"),
                        alt.Tooltip("Estimations:Q", title="Estimations", format="d"),
                    ],
                )
                .properties(height=230)
            )
            st.altair_chart(style_chart(daily_chart), width="stretch")
            st.caption(
                f"Total sur les 30 derniers jours : {estimates.get('last_30_days', 0)} · "
                f"7 derniers jours : {estimates.get('last_7_days', 0)}."
            )

    # ------------------------------------------------------------------
    # Moyennes et distribution des estimations
    # ------------------------------------------------------------------
    st.divider()
    st.subheader("Moyennes et distribution des estimations")
    money_row = st.columns(4)
    money_row[0].metric(
        "Estimation moyenne",
        format_mad(estimates.get("mean_mad")),
        help="Moyenne des prix estimés sur l'ensemble de l'historique.",
    )
    money_row[1].metric(
        "Médiane",
        format_mad(estimates.get("median_mad")),
        help="Valeur qui sépare les estimations en deux moitiés égales.",
    )
    money_row[2].metric(
        "Minimum",
        format_mad(estimates.get("min_mad")),
        help="Estimation la plus basse enregistrée.",
    )
    money_row[3].metric(
        "Maximum",
        format_mad(estimates.get("max_mad")),
        help="Estimation la plus haute enregistrée.",
    )
    detail_row = st.columns(4)
    detail_row[0].metric(
        "Écart-type",
        format_mad(estimates.get("stdev_mad")),
        help="Dispersion des estimations autour de la moyenne : plus il est élevé, plus les prix varient.",
    )
    detail_row[1].metric(
        "Surface moyenne",
        format_number(estimates.get("mean_surface"), 1, " m²"),
        help="Surface habitable moyenne des biens estimés.",
    )
    detail_row[2].metric(
        "Prix moyen / m²",
        format_mad(estimates.get("mean_price_per_m2")),
        help="Prix moyen au mètre carré calculé sur les estimations.",
    )
    detail_row[3].metric(
        "Marge moyenne (fourchette)",
        format_mad(estimates.get("mean_range_half_width_mad")),
        help="Demi-largeur moyenne de la fourchette de prédiction.",
    )

    city_stats = estimates.get("by_city") or []
    if not city_stats:
        st.info(
            "Aucune estimation enregistrée pour le moment. Les graphiques par ville "
            "apparaîtront dès les premières estimations."
        )
    else:
        city_chart_stats = city_stats[:12]
        city_chart_df = pd.DataFrame(
            [
                {
                    "Ville": pretty_city(item.get("label")),
                    "Estimations": int(item.get("count") or 0),
                    "Part": format_pct(item.get("share_pct"), already_percent=True),
                    "Moyenne": float(item["mean_mad"]) if item.get("mean_mad") is not None else None,
                    "Moyenne_label": format_mad(item.get("mean_mad")),
                    "Mediane_label": format_mad(item.get("median_mad")),
                    "Minimum_label": format_mad(item.get("min_mad")),
                    "Maximum_label": format_mad(item.get("max_mad")),
                }
                for item in city_chart_stats
            ]
        )
        if len(city_stats) > len(city_chart_stats):
            st.caption(
                f"Graphiques limités aux {len(city_chart_stats)} villes les plus représentées "
                f"sur {len(city_stats)}. Le tableau détaillé contient toutes les villes."
            )

        left_city, right_city = st.columns(2)
        with left_city:
            st.markdown("**Nombre d'estimations par ville**")
            city_count_chart = (
                alt.Chart(city_chart_df)
                .mark_bar(color="#60a5fa", cornerRadius=4)
                .encode(
                    x=alt.X(
                        "Estimations:Q",
                        title="Nombre d'estimations",
                        axis=alt.Axis(
                            format="d",
                            values=count_tick_values(city_chart_df["Estimations"].max()),
                        ),
                    ),
                    y=alt.Y("Ville:N", title=None, sort="-x"),
                    tooltip=[
                        alt.Tooltip("Ville:N", title="Ville"),
                        alt.Tooltip("Estimations:Q", title="Estimations", format="d"),
                        alt.Tooltip("Part:N", title="Part"),
                        alt.Tooltip("Moyenne_label:N", title="Moyenne"),
                    ],
                )
                .properties(height=max(230, 32 * len(city_chart_df)))
            )
            st.altair_chart(style_chart(city_count_chart), width="stretch")

        with right_city:
            st.markdown("**Estimation moyenne par ville (MAD)**")
            mean_df = city_chart_df.dropna(subset=["Moyenne"])
            if mean_df.empty:
                st.info("Moyennes indisponibles.")
            else:
                city_mean_chart = (
                    alt.Chart(mean_df)
                    .mark_bar(color="#2563eb", cornerRadius=4)
                    .encode(
                        x=alt.X(
                            "Moyenne:Q",
                            title="Estimation moyenne (MAD)",
                            axis=alt.Axis(
                                format=",.0f",
                                labelExpr=(
                                    "replace(replace(replace(format(datum.value, ',.0f'), "
                                    "',', ' '), ',', ' '), ',', ' ')"
                                ),
                            ),
                        ),
                        y=alt.Y("Ville:N", title=None, sort="-x"),
                        tooltip=[
                            alt.Tooltip("Ville:N", title="Ville"),
                            alt.Tooltip("Moyenne_label:N", title="Moyenne"),
                            alt.Tooltip("Mediane_label:N", title="Médiane"),
                            alt.Tooltip("Minimum_label:N", title="Minimum"),
                            alt.Tooltip("Maximum_label:N", title="Maximum"),
                            alt.Tooltip("Estimations:Q", title="Estimations", format="d"),
                        ],
                    )
                    .properties(height=max(230, 32 * len(mean_df)))
                )
                st.altair_chart(style_chart(city_mean_chart), width="stretch")

        with st.expander("Voir le tableau détaillé des estimations par ville"):
            st.dataframe(
                [
                    {
                        "Ville": pretty_city(item.get("label")),
                        "Estimations": item.get("count"),
                        "Part": format_pct(item.get("share_pct"), already_percent=True),
                        "Moyenne (MAD)": format_mad(item.get("mean_mad")),
                        "Médiane (MAD)": format_mad(item.get("median_mad")),
                        "Minimum (MAD)": format_mad(item.get("min_mad")),
                        "Maximum (MAD)": format_mad(item.get("max_mad")),
                        "Surface moyenne (m²)": format_number(item.get("mean_surface")),
                        "Prix moyen / m² (MAD)": format_mad(item.get("mean_price_per_m2")),
                    }
                    for item in city_stats
                ],
                hide_index=True,
                width="stretch",
                height=min(460, 38 * (len(city_stats) + 1)),
            )

    # ------------------------------------------------------------------
    # Modèle actif : score, qualité et classement
    # ------------------------------------------------------------------
    st.divider()
    st.subheader("Modèle actif : score, qualité et classement")
    if not models.get("ready"):
        st.warning(models.get("error") or "Aucun modèle entraîné n'est disponible.")
    else:
        selected = models.get("selected") or {}
        active_row = st.columns(5)
        active_row[0].metric(
            "Modèle retenu",
            models.get("model_label") or "—",
            help="Modèle choisi automatiquement sur le jeu de validation.",
        )
        active_row[1].metric(
            "MAE test",
            format_mad(selected.get("test_mae")),
            help="Erreur absolue moyenne sur le jeu de test : plus bas = meilleur.",
        )
        active_row[2].metric(
            "RMSE test",
            format_mad(selected.get("test_rmse")),
            help="Erreur quadratique moyenne sur le jeu de test : plus bas = meilleur.",
        )
        active_row[3].metric(
            "R² test",
            "—" if selected.get("test_r2") is None else f"{selected['test_r2']:.4f}",
            help="Pouvoir explicatif sur le jeu de test : 1 = parfait, 0 = aucune explication.",
        )
        active_row[4].metric(
            "Qualité (R²)",
            selected.get("quality") or "—",
            help="Qualité déduite du R² test selon les seuils affichés plus bas.",
        )

        coverage_row = st.columns(4)
        coverage_row[0].metric(
            "Couverture cible",
            format_pct(models.get("target_coverage")),
            help="Pourcentage visé de prix réels compris dans la fourchette.",
        )
        coverage_row[1].metric(
            "Couverture observée (test)",
            format_pct(models.get("test_coverage")),
            help="Pourcentage observé de prix réels compris dans la fourchette sur le jeu de test.",
        )
        coverage_gap = models.get("coverage_gap")
        coverage_row[2].metric(
            "Écart de couverture",
            "—" if coverage_gap is None else f"{coverage_gap * 100:+.1f} pts",
            help="Différence entre la couverture observée et la couverture cible.",
        )
        coverage_row[3].metric(
            "Statut couverture",
            models.get("coverage_status") or "—",
            help="Conforme si l'écart avec la cible est inférieur ou égal à 5 points.",
        )

        quality = selected.get("quality")
        r2_text = "—" if selected.get("test_r2") is None else f"{selected['test_r2']:.3f}"
        status_left, status_right = st.columns(2)
        with status_left:
            if quality == "Bon":
                st.success(f"Modèle classé **Bon** (R² test = {r2_text}).")
            elif quality == "Acceptable":
                st.info(
                    f"Modèle classé **Acceptable** (R² test = {r2_text}) : "
                    "prédictions exploitables avec prudence."
                )
            elif quality == "Moyen":
                st.warning(
                    f"Modèle classé **Moyen** (R² test = {r2_text}) : "
                    "pouvoir explicatif limité, à améliorer avant un usage décisionnel."
                )
            else:
                st.warning(
                    f"Modèle classé **{quality or 'Inconnu'}** (R² test = {r2_text}) : "
                    "pouvoir explicatif faible, à améliorer avant un usage décisionnel."
                )
        with status_right:
            if models.get("coverage_status") == "Conforme":
                st.success(
                    f"Couverture conforme à la cible : {format_pct(models.get('test_coverage'))} "
                    f"observés pour {format_pct(models.get('target_coverage'))} visés."
                )
            elif models.get("coverage_status") == "À recalibrer":
                st.warning(
                    f"Couverture observée {format_pct(models.get('test_coverage'))} éloignée "
                    f"de la cible {format_pct(models.get('target_coverage'))} : fourchette à recalibrer."
                )
            else:
                st.info("Statut de couverture indisponible.")

        ranking = models.get("ranking") or []
        if ranking:
            st.markdown("**Comparaison des modèles évalués**")
            ranking_df = pd.DataFrame(
                [
                    {
                        "Rang": item.get("rank") if item.get("rank") is not None else 999,
                        "Modele": (item.get("label") or item.get("name") or "")
                        + (" ★" if item.get("selected") else ""),
                        "MAE_test": (
                            float(item["test_mae"]) if item.get("test_mae") is not None else None
                        ),
                        "RMSE_test": (
                            float(item["test_rmse"]) if item.get("test_rmse") is not None else None
                        ),
                        "R2_test": (
                            float(item["test_r2"]) if item.get("test_r2") is not None else None
                        ),
                        "Qualite": item.get("quality") or "Inconnu",
                        "Statut": "Sélectionné" if item.get("selected") else "Autre",
                        "MAE_label": format_mad(item.get("test_mae")),
                        "RMSE_label": format_mad(item.get("test_rmse")),
                        "R2_label": (
                            "—" if item.get("test_r2") is None else f"{item['test_r2']:.4f}"
                        ),
                        "Rang_validation": (
                            item.get("selection_rank")
                            if item.get("selection_rank") is not None
                            else "—"
                        ),
                    }
                    for item in ranking
                ]
            )

            model_left, model_right = st.columns(2)
            with model_left:
                st.markdown("**MAE test (plus bas = meilleur)**")
                mae_df = ranking_df.dropna(subset=["MAE_test"])
                if mae_df.empty:
                    st.info("Scores MAE indisponibles.")
                else:
                    mae_chart = (
                        alt.Chart(mae_df)
                        .mark_bar(cornerRadius=4)
                        .encode(
                            x=alt.X(
                                "MAE_test:Q",
                                title="MAE test (MAD)",
                                axis=alt.Axis(
                                    format=",.0f",
                                    labelExpr=(
                                        "replace(replace(replace(format(datum.value, ',.0f'), "
                                        "',', ' '), ',', ' '), ',', ' ')"
                                    ),
                                ),
                            ),
                            y=alt.Y("Modele:N", title=None, sort="x"),
                            color=alt.Color(
                                "Statut:N",
                                scale=alt.Scale(
                                    domain=["Sélectionné", "Autre"],
                                    range=["#1d4ed8", "#94a3b8"],
                                ),
                                legend=None,
                            ),
                            tooltip=[
                                alt.Tooltip("Modele:N", title="Modèle"),
                                alt.Tooltip("Rang:Q", title="Rang test", format="d"),
                                alt.Tooltip("MAE_label:N", title="MAE test"),
                                alt.Tooltip("RMSE_label:N", title="RMSE test"),
                                alt.Tooltip("R2_label:N", title="R² test"),
                                alt.Tooltip("Qualite:N", title="Qualité"),
                            ],
                        )
                        .properties(height=max(170, 46 * len(mae_df)))
                    )
                    st.altair_chart(style_chart(mae_chart), width="stretch")

            with model_right:
                st.markdown("**R² test (plus haut = meilleur)**")
                r2_df = ranking_df.dropna(subset=["R2_test"])
                if r2_df.empty:
                    st.info("Scores R² indisponibles.")
                else:
                    max_r2 = float(r2_df["R2_test"].max())
                    r2_chart = (
                        alt.Chart(r2_df)
                        .mark_bar(cornerRadius=4)
                        .encode(
                            x=alt.X(
                                "R2_test:Q",
                                title="R² test",
                                scale=alt.Scale(domain=[0, max(0.85, max_r2 + 0.05)]),
                                axis=alt.Axis(format=".2f"),
                            ),
                            y=alt.Y("Modele:N", title=None, sort="-x"),
                            color=alt.Color(
                                "Qualite:N",
                                title=None,
                                scale=quality_scale(r2_df["Qualite"], MODEL_QUALITY_COLORS),
                                legend=alt.Legend(orient="bottom"),
                            ),
                            tooltip=[
                                alt.Tooltip("Modele:N", title="Modèle"),
                                alt.Tooltip("Rang:Q", title="Rang test", format="d"),
                                alt.Tooltip("R2_label:N", title="R² test"),
                                alt.Tooltip("Qualite:N", title="Qualité"),
                            ],
                        )
                        .properties(height=max(170, 46 * len(r2_df)))
                    )
                    thresholds = pd.DataFrame(
                        {
                            "Seuil": [
                                float(rules.get("moyen", 0.30)),
                                float(rules.get("acceptable", 0.50)),
                                float(rules.get("bon", 0.75)),
                            ]
                        }
                    )
                    r2_rules = (
                        alt.Chart(thresholds)
                        .mark_rule(strokeDash=[4, 4], color="#475569")
                        .encode(x="Seuil:Q")
                    )
                    st.altair_chart(
                        style_chart(alt.layer(r2_chart, r2_rules)), width="stretch"
                    )
                    st.caption(
                        "Lignes pointillées : seuils de qualité "
                        f"({rules.get('moyen', 0.30):.2f} / "
                        f"{rules.get('acceptable', 0.50):.2f} / "
                        f"{rules.get('bon', 0.75):.2f})."
                    )

            st.caption(
                "★ Modèle retenu. Le rang test classe les modèles par MAE test croissante ; "
                "le modèle retenu est celui qui a la plus faible MAE sur le jeu de validation."
            )

            with st.expander("Voir le tableau détaillé du classement des modèles"):
                st.dataframe(
                    [
                        {
                            "Rang (test)": (
                                item.get("rank") if item.get("rank") is not None else "—"
                            ),
                            "Modèle": (item.get("label") or item.get("name"))
                            + (" ★" if item.get("selected") else ""),
                            "Sélectionné": "Oui" if item.get("selected") else "Non",
                            "Rang (validation)": (
                                item.get("selection_rank")
                                if item.get("selection_rank") is not None
                                else "—"
                            ),
                            "MAE validation (MAD)": format_mad(item.get("selection_mae")),
                            "MAE test (MAD)": format_mad(item.get("test_mae")),
                            "RMSE test (MAD)": format_mad(item.get("test_rmse")),
                            "R² test": (
                                "—"
                                if item.get("test_r2") is None
                                else f"{item['test_r2']:.4f}"
                            ),
                            "Qualité": item.get("quality") or "—",
                            "Run ID": item.get("run_id") or "—",
                        }
                        for item in ranking
                    ],
                    hide_index=True,
                    width="stretch",
                )

            with st.expander("Comment lire ces indicateurs ?"):
                st.markdown(
                    f"""
                    - **MAE** : écart moyen en MAD entre le prix estimé et le prix réel. Plus bas = meilleur.
                    - **RMSE** : pénalise davantage les grosses erreurs. Plus bas = meilleur.
                    - **R²** : part de la variation des prix expliquée par le modèle (1 = parfait, 0 = aucune).
                    - **Seuils de qualité (R² test)** : ≥ {rules.get('bon', 0.75):.2f} **Bon** ·
                      ≥ {rules.get('acceptable', 0.50):.2f} **Acceptable** ·
                      ≥ {rules.get('moyen', 0.30):.2f} **Moyen** ·
                      < {rules.get('moyen', 0.30):.2f} **Faible**.
                    - **Couverture** : part des prix réels compris dans la fourchette de prédiction.
                      Statut **Conforme** si l'écart avec la cible est ≤ 5 points, sinon **À recalibrer**.
                    - **Sélection** : le modèle retenu est choisi sur le jeu de validation ; le classement
                      affiché dans les graphiques est basé sur le jeu de test.
                    """
                )

        dataset = models.get("dataset") or {}
        split = models.get("split_rows") or {}
        with st.expander("Détails techniques du modèle et des données"):
            if dataset or split:
                st.markdown(
                    f"""
                    - **Données** : {dataset.get('usable', '—')} annonces utilisables sur
                      {dataset.get('raw', '—')} ({dataset.get('excluded', '—')} exclues).
                    - **Découpage** : ajustement {split.get('fit', '—')} ·
                      validation {split.get('selection', '—')} ·
                      calibration {split.get('calibration', '—')} ·
                      test {split.get('test', '—')}.
                    - **Version du modèle** : `{models.get('version') or '—'}`
                    - **Run ID** : `{models.get('run_id') or '—'}`
                    - **URI MLflow** : `{models.get('mlflow_model_uri') or '—'}`
                    - **Rayon global de référence** : {format_mad(models.get('radius_mad'))}
                    - **Empreinte du jeu de données** : `{models.get('dataset_sha256') or '—'}`
                    """
                )
            else:
                st.info("Détails techniques indisponibles.")

        # ------------------------------------------------------------------
        # Fiabilité par ville (jeu de test)
        # ------------------------------------------------------------------
        st.markdown("### Fiabilité par ville (jeu de test)")
        segments = models.get("city_segments") or []
        if not segments:
            st.info("Aucun segment ville disponible dans le rapport du modèle.")
        else:
            good_threshold = float(rules.get("city_good_ratio", 0.85))
            watch_threshold = float(rules.get("city_watch_ratio", 1.20))
            watch_cities = sorted(
                [
                    segment
                    for segment in segments
                    if segment.get("quality") == "À surveiller"
                    and segment.get("mae_ratio") is not None
                ],
                key=lambda segment: -float(segment["mae_ratio"]),
            )
            if watch_cities:
                worst = " · ".join(
                    f"{pretty_city(segment.get('city'))} ({float(segment['mae_ratio']):.2f}×)"
                    for segment in watch_cities[:4]
                )
                extra = (
                    f" et {len(watch_cities) - 4} autre(s)"
                    if len(watch_cities) > 4
                    else ""
                )
                st.warning(
                    f"Villes à surveiller (ratio > {watch_threshold:.2f}× la MAE globale) : "
                    f"{worst}{extra}."
                )
            else:
                st.success("Aucune ville ne dépasse le seuil d'alerte de fiabilité.")

            segment_chart_rows = [
                {
                    "Ville": pretty_city(segment.get("city")),
                    "Rang": segment.get("rank"),
                    "Observations": segment.get("count"),
                    "MAE": (
                        float(segment["mae_mad"])
                        if segment.get("mae_mad") is not None
                        else None
                    ),
                    "Ratio": (
                        float(segment["mae_ratio"])
                        if segment.get("mae_ratio") is not None
                        else None
                    ),
                    "Fiabilite": segment.get("quality") or "Inconnu",
                    "MAE_label": format_mad(segment.get("mae_mad")),
                    "Ratio_label": (
                        "—"
                        if segment.get("mae_ratio") is None
                        else f"{float(segment['mae_ratio']):.2f}×"
                    ),
                }
                for segment in segments
            ]
            segment_df = pd.DataFrame(segment_chart_rows)
            ratio_df = segment_df.dropna(subset=["Ratio"])
            if not ratio_df.empty:
                max_ratio = float(ratio_df["Ratio"].max())
                ratio_chart = (
                    alt.Chart(ratio_df)
                    .mark_bar(cornerRadius=4)
                    .encode(
                        x=alt.X(
                            "Ratio:Q",
                            title="Ratio MAE ville / MAE globale (plus bas = meilleur)",
                            scale=alt.Scale(domain=[0, max(1.35, max_ratio + 0.08)]),
                            axis=alt.Axis(format=".2f"),
                        ),
                        y=alt.Y("Ville:N", title=None, sort="x"),
                        color=alt.Color(
                            "Fiabilite:N",
                            title=None,
                            scale=quality_scale(
                                ratio_df["Fiabilite"], CITY_QUALITY_COLORS
                            ),
                            legend=alt.Legend(orient="top"),
                        ),
                        tooltip=[
                            alt.Tooltip("Ville:N", title="Ville"),
                            alt.Tooltip("Rang:Q", title="Rang", format="d"),
                            alt.Tooltip("Ratio_label:N", title="Ratio"),
                            alt.Tooltip("MAE_label:N", title="MAE test"),
                            alt.Tooltip("Observations:Q", title="Observations", format="d"),
                            alt.Tooltip("Fiabilite:N", title="Fiabilité"),
                        ],
                    )
                    .properties(height=max(260, min(680, 20 * len(ratio_df))))
                )
                ratio_rules = (
                    alt.Chart(pd.DataFrame({"Seuil": [good_threshold, watch_threshold]}))
                    .mark_rule(strokeDash=[4, 4], color="#475569")
                    .encode(x="Seuil:Q")
                )
                st.altair_chart(
                    style_chart(alt.layer(ratio_chart, ratio_rules)), width="stretch"
                )
                st.caption(
                    f"Ratio = MAE de la ville / MAE test du modèle retenu · "
                    f"≤ {good_threshold:.2f} Bon · ≤ {watch_threshold:.2f} Correct · "
                    f"> {watch_threshold:.2f} À surveiller. "
                    "Lignes pointillées aux seuils de fiabilité. "
                    "Seules les villes avec au moins 20 observations de test sont affichées."
                )

            with st.expander("Voir le tableau détaillé de la fiabilité par ville"):
                st.dataframe(
                    [
                        {
                            "Rang": segment.get("rank"),
                            "Ville": pretty_city(segment.get("city")),
                            "Observations test": segment.get("count"),
                            "MAE (MAD)": format_mad(segment.get("mae_mad")),
                            "Ratio vs MAE globale": (
                                "—"
                                if segment.get("mae_ratio") is None
                                else f"{float(segment['mae_ratio']):.2f}×"
                            ),
                            "Fiabilité": segment.get("quality"),
                        }
                        for segment in segments
                    ],
                    hide_index=True,
                    width="stretch",
                    height=min(460, 38 * (len(segments) + 1)),
                )

    # ------------------------------------------------------------------
    # Estimations par version du modèle
    # ------------------------------------------------------------------
    st.divider()
    st.subheader("Estimations par version du modèle")
    version_stats = estimates.get("by_model_version") or []
    if version_stats:
        version_chart_df = pd.DataFrame(
            [
                {
                    "Version": str(item.get("label") or "—"),
                    "Version_courte": (
                        str(item.get("label") or "—")[:12] + "…"
                        if len(str(item.get("label") or "")) > 12
                        else str(item.get("label") or "—")
                    ),
                    "Estimations": int(item.get("count") or 0),
                    "Part": format_pct(item.get("share_pct"), already_percent=True),
                    "Moyenne": (
                        float(item["mean_mad"])
                        if item.get("mean_mad") is not None
                        else None
                    ),
                    "Moyenne_label": format_mad(item.get("mean_mad")),
                    "Mediane_label": format_mad(item.get("median_mad")),
                }
                for item in version_stats
            ]
        )
        version_chart = (
            alt.Chart(version_chart_df)
            .mark_bar(color="#8b5cf6", cornerRadius=4)
            .encode(
                x=alt.X(
                    "Estimations:Q",
                    title="Nombre d'estimations",
                    axis=alt.Axis(
                        format="d",
                        values=count_tick_values(version_chart_df["Estimations"].max()),
                    ),
                ),
                y=alt.Y("Version_courte:N", title=None, sort="-x"),
                tooltip=[
                    alt.Tooltip("Version:N", title="Version complète"),
                    alt.Tooltip("Estimations:Q", title="Estimations", format="d"),
                    alt.Tooltip("Part:N", title="Part"),
                    alt.Tooltip("Moyenne_label:N", title="Moyenne"),
                    alt.Tooltip("Mediane_label:N", title="Médiane"),
                ],
            )
            .properties(height=max(150, 38 * len(version_chart_df)))
        )
        st.altair_chart(style_chart(version_chart), width="stretch")
        with st.expander("Voir le tableau des estimations par version du modèle"):
            st.dataframe(
                [
                    {
                        "Version": item.get("label"),
                        "Estimations": item.get("count"),
                        "Part": format_pct(item.get("share_pct"), already_percent=True),
                        "Moyenne (MAD)": format_mad(item.get("mean_mad")),
                        "Médiane (MAD)": format_mad(item.get("median_mad")),
                        "Minimum (MAD)": format_mad(item.get("min_mad")),
                        "Maximum (MAD)": format_mad(item.get("max_mad")),
                    }
                    for item in version_stats
                ],
                hide_index=True,
                width="stretch",
            )
    else:
        st.info("Aucune estimation enregistrée pour le moment.")


def render_admin_audits():
    filters = st.session_state.audit_filters
    with st.form("audit_filter_form"):
        col1, col2, col3 = st.columns(3)
        with col1:
            action = st.text_input("Action (ex: auth.login)", value=filters["action"], key="audit_action")
        with col2:
            actor_email = st.text_input("E-mail acteur", value=filters["actor_email"], key="audit_actor")
        with col3:
            status_options = ["", "success", "failure", "denied", "noop"]
            status = st.selectbox(
                "Statut",
                status_options,
                index=status_options.index(filters["status"]) if filters["status"] in status_options else 0,
                key="audit_status",
            )
        col4, col5, col6 = st.columns(3)
        with col4:
            date_from = st.text_input("Du (AAAA-MM-JJ)", value=filters["date_from"], key="audit_from")
        with col5:
            date_to = st.text_input("Au (AAAA-MM-JJ)", value=filters["date_to"], key="audit_to")
        with col6:
            limit = st.number_input(
                "Limite", min_value=10, max_value=500, value=int(filters["limit"]), step=10, key="audit_limit"
            )
        applied = st.form_submit_button("Appliquer les filtres")
    if applied:
        st.session_state.audit_filters = {
            "action": action.strip(),
            "actor_email": actor_email.strip(),
            "status": status,
            "date_from": date_from.strip(),
            "date_to": date_to.strip(),
            "limit": int(limit),
        }
        st.session_state.pop("audit_csv", None)
        st.rerun()

    filters = st.session_state.audit_filters
    outcome = api.admin_audit(**filters)
    if not outcome.get("ok"):
        st.error(outcome.get("error") or "Journal d'audit indisponible.")
        return
    items = outcome.get("items", [])
    st.caption(f"{outcome.get('total', len(items))} événement(s) d'audit.")
    st.dataframe(
        [
            {
                "ID": item["id"],
                "Quand": format_timestamp(item.get("timestamp")),
                "Acteur": item.get("actor_email") or "—",
                "Action": item.get("action"),
                "Statut": item.get("status"),
                "Entité": (
                    f"{item.get('entity_type') or ''}#{item.get('entity_id') or ''}"
                    if item.get("entity_type")
                    else "—"
                ),
                "IP": item.get("ip_address") or "—",

            }
            for item in items
        ],
        hide_index=True,
        width="stretch",
    )
    if items:
        with st.expander("Détails d’un événement"):
            events = {item["id"]: item for item in items}
            event = st.selectbox("Événement", list(events),
                                 format_func=lambda i: f"#{i} · {events[i]['action']}")
            st.json(events[event])
    export_col, download_col = st.columns(2)
    with export_col:
        if st.button("Préparer l'export CSV", key="audit_export_prepare"):
            csv_outcome = api.admin_audit_csv(
                action=filters["action"],
                actor_email=filters["actor_email"],
                status=filters["status"],
                date_from=filters["date_from"],
                date_to=filters["date_to"],
            )
            if csv_outcome.get("ok"):
                st.session_state.audit_csv = csv_outcome["csv"]
                st.success("Export CSV prêt.")
            else:
                st.error(csv_outcome.get("error") or "Export indisponible.")
    with download_col:
        if st.session_state.get("audit_csv"):
            st.download_button(
                "Télécharger l'export CSV",
                data=st.session_state.audit_csv,
                file_name="audit_logs.csv",
                mime="text/csv",
                key="audit_download",
            )


def render_admin(user):
    st.title("Administration")
    report = api.model_report()
    if report.get("version"):
        tracking = os.getenv("MLFLOW_PUBLIC_URL", "http://127.0.0.1:5005")
        st.link_button("Voir le modèle actif dans MLflow", f"{tracking}/#/experiments/{report.get('experiment_id', '1')}/runs/{report['version']}")
        st.caption(f"Version {report.get('registry_version', '—')} · Git {report.get('git_sha', '—')[:10]}")
    requested_tab = st.query_params.get("admin_tab")
    default_tab = requested_tab if requested_tab in ADMIN_SECTIONS else ADMIN_SECTIONS[0]

    def _save_admin_tab():
        selected_tab = st.session_state.get("admin_tabs")
        if selected_tab in ADMIN_SECTIONS:
            st.query_params["admin_tab"] = selected_tab

    users_tab, history_tab, stats_tab, audit_tab = st.tabs(
        ADMIN_SECTIONS,
        default=default_tab,
        key="admin_tabs",
        on_change=_save_admin_tab,
    )
    for tab, render in zip(
        (users_tab, history_tab, stats_tab, audit_tab),
        (render_admin_users, render_admin_estimates, render_admin_stats, render_admin_audits),
    ):
        if tab.open:
            with tab:
                render()


# ---------------------------------------------------------------------------
# App entry
# ---------------------------------------------------------------------------

if st.session_state.get("flash") and st.session_state.user is None:
    pass  # rendered inside render_auth

if st.session_state.user is not None or st.session_state.get("restoring"):
    checked = api.me()
    if checked.get("ok"):
        st.session_state.pop("restoring", None)
        st.session_state.user = checked["user"]
    elif checked.get("unauthorized"):
        forget()
        api.clear_cookies()
        st.session_state.user = None
        st.session_state.last = None
        st.session_state.flash = "Session expirée ou compte désactivé. Veuillez vous reconnecter."
        st.rerun()

    elif st.session_state.get("restoring"):
        st.error("Vérification de la session impossible. Réessayez dans un instant.")
        if st.button("Réessayer"):
            st.rerun()
        st.stop()

user = st.session_state.user
if user is None:
    render_auth()
else:
    with st.sidebar:
        st.markdown("### Immobilier Maroc")
        pages = {"Estimation": ":material/home_work:"}
        if user["role"] == "admin":
            pages["Administration"] = ":material/dashboard:"
        page = st.session_state.get("nav_page", st.query_params.get("page", "Estimation"))
        if page not in pages:
            page = "Estimation"
        for label, icon in pages.items():
            if st.button(label, icon=icon, width="stretch", key=f"nav_{label}",
                         type="primary" if page == label else "tertiary"):
                st.session_state.nav_page = label
                st.rerun()
        if user["role"] == "admin":
            with st.expander("Suivi des services"):
                st.link_button("Grafana · performances", "http://127.0.0.1:3015/d/estate", width="stretch")
                st.link_button("Prometheus · disponibilité", "http://127.0.0.1:9095/targets", width="stretch")
                st.link_button("MLflow · entraînements", "http://127.0.0.1:5005/#/experiments/1", width="stretch")
        st.divider()
        role = "Administrateur" if user["role"] == "admin" else "Utilisateur"
        st.markdown(
            f'<div class="account"><strong>{escape(user.get("full_name") or role)}</strong>'
            f'{escape(user["email"])}<small>{role}</small></div>', unsafe_allow_html=True,
        )
        with st.expander("Modifier mon profil"):
            name = st.text_input("Nom", value=user.get("full_name", ""))
            if st.button("Enregistrer le profil"):
                ok, message = api.account_action("profile", {"full_name": name})
                if ok:
                    st.rerun()
                st.error(message)
        if st.button("Se déconnecter", width="stretch", key="sidebar_logout"):
            do_logout()
        if st.session_state.get("flash"):
            st.info(st.session_state.get("flash"))
            st.session_state.pop("flash", None)
    if st.query_params.get("page") != page:
        st.query_params["page"] = page

    if page == "Administration" and user.get("role") == "admin":
        render_admin(user)
    else:
        render_estimation(user)
