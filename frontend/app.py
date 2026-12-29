import datetime as dt
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import inspect
import json
import os
from pathlib import Path
import sys
from typing import Any, Optional

from dotenv import load_dotenv
import httpx
import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

_FRONTEND_DIR = Path(__file__).resolve().parent
if str(_FRONTEND_DIR) not in sys.path:
    sys.path.insert(0, str(_FRONTEND_DIR))

from tips import LOADING_TIPS

load_dotenv()

BACKEND_URL = os.getenv("BACKEND_URL", "http://127.0.0.1:8000").rstrip("/")
HTTP_TIMEOUT = 30.0

INTENT_LABELS_IT: dict[str, str] = {
    "INSERT_EXPENSE": "Nuova spesa",
    "QUERY_HISTORY": "Ricerca nello storico",
    "UPDATE_TRANSACTION": "Modifica spesa",
    "DELETE_TRANSACTION": "Eliminazione spesa",
    "UNSUPPORTED_INTENT": "Richiesta non supportata",
    "SETTLE_BALANCE": "Saldo debito/credito",
}

NAV_ITEMS: list[tuple[str, str]] = [
    ("assistente", "💬 Assistente"),
    ("storico", "📋 Storico e Quote"),
    ("rubrica", "👥 Rubrica"),
    ("budget", "📊 Budget e Previsioni"),
]

_DIALOG_KWARGS: dict[str, Any] = {"width": "large"}
if "dismissible" in inspect.signature(st.dialog).parameters:
    _DIALOG_KWARGS["dismissible"] = False


# ==============================================================================
# Helper & Client HTTP verso FastAPI
# ==============================================================================

def _to_date(val: Any) -> dt.date:
    """Normalizza date restituite da Pandas/Streamlit (Timestamp, datetime, date, str)."""
    if isinstance(val, dt.datetime):
        return val.date()
    if isinstance(val, dt.date):
        return val
    return dt.date.fromisoformat(str(val)[:10])


def api_request(
    method: str,
    path: str,
    *,
    params: Optional[dict[str, Any]] = None,
    json_body: Optional[dict[str, Any]] = None,
) -> tuple[bool, Any]:
    url = f"{BACKEND_URL}{path}"
    try:
        with httpx.Client(timeout=HTTP_TIMEOUT) as client:
            resp = client.request(method, url, params=params, json=json_body)
        if resp.status_code == 204:
            return True, None
        data: Any = None
        if resp.content:
            try:
                data = resp.json()
            except ValueError:
                data = None
        if 200 <= resp.status_code < 300:
            return True, data
        if isinstance(data, dict) and "detail" in data:
            raw_detail = data["detail"]
            if isinstance(raw_detail, list):
                detail = "; ".join(
                    str(err.get("msg", err)) if isinstance(err, dict) else str(err)
                    for err in raw_detail
                )
            else:
                detail = str(raw_detail)
        elif resp.status_code >= 500:
            detail = "Errore interno temporaneo del server. Riprova tra qualche secondo."
        else:
            detail = "Richiesta non valida."
        return False, detail
    except httpx.ConnectError:
        return False, (
            "Impossibile contattare il server locale. "
            "Verifica che il servizio applicativo sia avviato."
        )
    except Exception as exc:
        return False, f"Errore di comunicazione con il server: {exc}"


def format_eur(value: Any) -> str:
    dec = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"{dec:.2f}".replace(".", ",") + " €"


def recalc_equal_splits_client(
    total: Decimal,
    splits: list[dict[str, Any]],
    payer_contact_uuid: Optional[str],
) -> list[dict[str, Any]]:
    """Ricalcola le quote in parti uguali in centesimi assegnando il resto al pagatore."""
    if not splits:
        return []
    total_cents = int((total * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    base_cents, rem_cents = divmod(total_cents, len(splits))

    payer_idx = 0
    for idx, s in enumerate(splits):
        is_payer = (
            (s.get("contact_uuid") is None and s["participant_name"] == "Tu")
            if payer_contact_uuid is None
            else (s.get("contact_uuid") == payer_contact_uuid)
        )
        if is_payer:
            payer_idx = idx
            break

    updated: list[dict[str, Any]] = []
    for idx, s in enumerate(splits):
        cents = base_cents + (rem_cents if idx == payer_idx else 0)
        amount = (Decimal(cents) / Decimal(100)).quantize(Decimal("0.01"))
        item = dict(s)
        item["share_amount"] = str(amount)
        item["status"] = "SETTLED" if idx == payer_idx else "PENDING"
        updated.append(item)
    return updated


def build_clickable_loading_tip_html(tips: list[str]) -> str:
    """Card consiglio interattiva (stile schermata di caricamento) cliccabile in tempo reale."""
    tips_json = json.dumps(tips, ensure_ascii=False).replace("</", "<\\/")
    return f"""
    <!DOCTYPE html>
    <html>
    <head>
    <meta charset="utf-8" />
    <style>
        * {{ box-sizing: border-box; }}
        html, body {{
            margin: 0;
            padding: 0;
            background: transparent;
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
            overflow: hidden;
        }}
        .tip-card {{
            background: linear-gradient(135deg, rgba(16, 185, 129, 0.14), rgba(30, 41, 59, 0.92));
            border: 1px solid rgba(16, 185, 129, 0.5);
            border-radius: 14px;
            padding: 14px 18px;
            cursor: pointer;
            user-select: none;
            transition: transform 0.12s ease, border-color 0.15s ease, background 0.15s ease;
        }}
        .tip-card:hover {{
            border-color: #34D399;
            background: linear-gradient(135deg, rgba(16, 185, 129, 0.2), rgba(30, 41, 59, 0.96));
        }}
        .tip-card:active {{
            transform: scale(0.99);
        }}
        .tip-header {{
            display: flex;
            align-items: center;
            justify-content: space-between;
            margin-bottom: 8px;
            gap: 10px;
        }}
        .tip-left {{
            display: flex;
            align-items: center;
            gap: 9px;
            font-size: 12px;
            font-weight: 700;
            letter-spacing: 0.06em;
            text-transform: uppercase;
            color: #34D399;
        }}
        .spinner {{
            width: 14px;
            height: 14px;
            border: 2px solid rgba(52, 211, 153, 0.25);
            border-top-color: #34D399;
            border-radius: 50%;
            animation: spin 0.75s linear infinite;
            flex-shrink: 0;
        }}
        @keyframes spin {{
            to {{ transform: rotate(360deg); }}
        }}
        .tip-hint {{
            font-size: 11px;
            color: #94A3B8;
            background: rgba(15, 23, 42, 0.65);
            border: 1px solid #334155;
            border-radius: 999px;
            padding: 2px 10px;
            white-space: nowrap;
        }}
        .tip-body {{
            color: #F8FAFC;
            font-size: 15px;
            line-height: 1.45;
            transition: opacity 0.12s ease;
        }}
    </style>
    </head>
    <body>
        <div id="tip-card" class="tip-card" title="Clicca per leggere un altro consiglio">
            <div class="tip-header">
                <div class="tip-left">
                    <span class="spinner"></span>
                    <span>Elaborazione in corso • Lo sapevi?</span>
                </div>
                <span class="tip-hint">Tocca per il prossimo ↻</span>
            </div>
            <div id="tip-text" class="tip-body"></div>
        </div>
        <script>
            const tips = {tips_json};
            const textEl = document.getElementById("tip-text");
            const cardEl = document.getElementById("tip-card");
            let currentIdx = Math.floor(Math.random() * tips.length);
            textEl.textContent = tips[currentIdx];

            cardEl.addEventListener("click", () => {{
                if (tips.length <= 1) return;
                let nextIdx = currentIdx;
                while (nextIdx === currentIdx) {{
                    nextIdx = Math.floor(Math.random() * tips.length);
                }}
                currentIdx = nextIdx;
                textEl.style.opacity = "0.25";
                setTimeout(() => {{
                    textEl.textContent = tips[currentIdx];
                    textEl.style.opacity = "1";
                }}, 90);
            }});
        </script>
    </body>
    </html>
    """


def notify(message: str, icon: str = "✅") -> None:
    """Registra una notifica discreta in basso a destra per il prossimo aggiornamento."""
    st.session_state["flash_toast"] = (message, icon)


# ==============================================================================
# Configurazione pagina & Stile personalizzato
# ==============================================================================

st.set_page_config(
    page_title="ParsePay",
    page_icon="💳",
    layout="wide",
    initial_sidebar_state="collapsed",
)

CUSTOM_CSS = """
<style>
/* Nasconde barra Deploy, menu tre puntini, footer, istruzioni e menu inglesi tabella */
[data-testid="stToolbar"],
.stAppDeployButton,
#MainMenu,
footer,
header[data-testid="stHeader"],
[data-testid="InputInstructions"],
[data-testid="stElementToolbar"],
[data-testid="stDataFrameColumnMenu"],
div[role="menu"] {
    display: none !important;
    visibility: hidden !important;
}

/* Impedisce la chiusura accidentale della card modale tramite X */
[data-testid="stDialog"] button[aria-label="Close"] {
    display: none !important;
}

/* Aspetto card modale in sovrimpressione */
[data-testid="stDialog"] > div > div {
    border: 1px solid #263244 !important;
    border-radius: 18px !important;
    background-color: #0F172A !important;
}

/* Contenitore principale pulito e centrato */
.block-container {
    max-width: 1120px;
    padding-top: 1.4rem !important;
    padding-bottom: 3rem !important;
}

/* Barra di navigazione principale: 4 menu grandi */
.st-key-pp_nav_bar {
    padding-bottom: 1.1rem;
    margin-bottom: 1.4rem;
    border-bottom: 1px solid #1E293B;
}
.st-key-pp_nav_bar button {
    min-height: 3.45rem !important;
    border-radius: 13px !important;
    padding: 0.7rem 1rem !important;
    transition: all 0.15s ease-in-out !important;
}
.st-key-pp_nav_bar button p {
    font-size: 1.12rem !important;
    font-weight: 600 !important;
}
.st-key-pp_nav_bar button[kind="secondary"] {
    background-color: #111827 !important;
    border: 1px solid #263244 !important;
    color: #CBD5E1 !important;
}
.st-key-pp_nav_bar button[kind="secondary"]:hover {
    background-color: #1E293B !important;
    border-color: #475569 !important;
    color: #F8FAFC !important;
}
.st-key-pp_nav_bar button[kind="primary"] {
    background: linear-gradient(135deg, #10B981, #059669) !important;
    border: 1px solid #34D399 !important;
    color: #FFFFFF !important;
    box-shadow: 0 8px 20px rgba(16, 185, 129, 0.25) !important;
}

/* Barra principale in linguaggio naturale */
.st-key-nl_hero_bar input[type="text"] {
    font-size: 1.15rem !important;
    padding: 0.95rem 1.15rem !important;
    min-height: 3.7rem !important;
    border-radius: 12px !important;
    background-color: #111827 !important;
    border: 1.5px solid #334155 !important;
    color: #F8FAFC !important;
}
.st-key-nl_hero_bar input[type="text"]:focus {
    border-color: #10B981 !important;
    box-shadow: 0 0 0 3px rgba(16, 185, 129, 0.2) !important;
}
.st-key-nl_hero_bar button[kind="primary"] {
    min-height: 3.7rem !important;
}

/* Pulsanti primari */
button[kind="primary"],
div[data-testid="stFormSubmitButton"] button[kind="primary"] {
    min-height: 3rem !important;
    font-size: 1rem !important;
    font-weight: 600 !important;
    border-radius: 12px !important;
    background: linear-gradient(135deg, #10B981, #059669) !important;
    border: none !important;
    color: #FFFFFF !important;
}
button[kind="primary"]:hover,
div[data-testid="stFormSubmitButton"] button[kind="primary"]:hover {
    filter: brightness(1.08);
}

/* Card di benvenuto Privacy/ToS */
.pp-tos-card {
    background: #111827;
    border: 1px solid #1F2937;
    border-radius: 18px;
    padding: 2.2rem 2.4rem;
    margin-top: 2.5rem;
    margin-bottom: 1.25rem;
    box-shadow: 0 20px 45px rgba(0, 0, 0, 0.35);
}
.pp-tos-title {
    font-size: 2rem;
    font-weight: 800;
    color: #F8FAFC;
    margin-bottom: 0.35rem;
}
.pp-tos-sub {
    font-size: 1.05rem;
    color: #34D399;
    font-weight: 600;
    margin-bottom: 1.35rem;
}
.pp-tos-body {
    color: #CBD5E1;
    font-size: 0.98rem;
    line-height: 1.65;
}

/* Card saldi interamente cliccabili che si espandono verso il basso */
[class*="st-key-bal_pos_"] [data-testid="stExpander"] details,
[class*="st-key-bal_neg_"] [data-testid="stExpander"] details {
    background: #111827 !important;
    border: 1px solid #1F2937 !important;
    border-radius: 14px !important;
    margin-bottom: 0.7rem !important;
    transition: border-color 0.15s ease, box-shadow 0.15s ease !important;
}
[class*="st-key-bal_pos_"] [data-testid="stExpander"] details {
    border-left: 4px solid #10B981 !important;
}
[class*="st-key-bal_neg_"] [data-testid="stExpander"] details {
    border-left: 4px solid #F43F5E !important;
}
[class*="st-key-bal_pos_"] [data-testid="stExpander"] details:hover {
    border-color: #34D399 !important;
    box-shadow: 0 6px 18px rgba(16, 185, 129, 0.12) !important;
}
[class*="st-key-bal_neg_"] [data-testid="stExpander"] details:hover {
    border-color: #FB7185 !important;
    box-shadow: 0 6px 18px rgba(244, 63, 94, 0.12) !important;
}
[class*="st-key-bal_pos_"] [data-testid="stExpander"] summary,
[class*="st-key-bal_neg_"] [data-testid="stExpander"] summary {
    padding: 0.95rem 1.15rem !important;
    cursor: pointer !important;
}
[class*="st-key-bal_pos_"] [data-testid="stExpander"] summary p,
[class*="st-key-bal_neg_"] [data-testid="stExpander"] summary p {
    white-space: pre-line !important;
    line-height: 1.5 !important;
    font-size: 0.98rem !important;
    margin: 0 !important;
}

/* Badge modalita ripartizione nella card modale */
.pp-mode-pill {
    display: inline-block;
    font-size: 0.84rem;
    font-weight: 600;
    padding: 0.3rem 0.75rem;
    border-radius: 999px;
    margin-bottom: 0.5rem;
}
.pp-mode-equal {
    color: #34D399;
    background: rgba(16, 185, 129, 0.14);
    border: 1px solid rgba(16, 185, 129, 0.4);
}
.pp-mode-custom {
    color: #FBBF24;
    background: rgba(245, 158, 11, 0.14);
    border: 1px solid rgba(245, 158, 11, 0.4);
}
</style>
"""
st.markdown(CUSTOM_CSS, unsafe_allow_html=True)

if "active_page" not in st.session_state:
    st.session_state["active_page"] = "assistente"
if "last_nl_response" not in st.session_state:
    st.session_state["last_nl_response"] = None
if "nl_req_seq" not in st.session_state:
    st.session_state["nl_req_seq"] = 0
if "flash_toast" not in st.session_state:
    st.session_state["flash_toast"] = None

ok_user, user_data = api_request("GET", "/api/user/demo")
if not ok_user:
    st.error(user_data)
    st.stop()

ok_cats, categories = api_request("GET", "/api/categories")
if not ok_cats:
    categories = [
        "Alimentari", "Ristoranti", "Trasporti", "Casa e Bollette",
        "Svago", "Salute", "Shopping", "Istruzione", "Abbonamenti", "Altro",
    ]

user_id: str = user_data["id"]


# ==============================================================================
# Schermata Privacy & Termini di Servizio (1 solo clic, 100% italiano)
# ==============================================================================

if user_data.get("tos_accepted_at") is None:
    _, center_col, _ = st.columns([1, 2.2, 1])
    with center_col:
        st.markdown(
            """
            <div class="pp-tos-card">
                <div class="pp-tos-title">💳 Benvenuto in ParsePay</div>
                <div class="pp-tos-sub">Informativa sulla Privacy e Termini di Servizio</div>
                <div class="pp-tos-body">
                    <p>
                        ParsePay ti permette di gestire le tue spese in <strong>linguaggio naturale</strong>:
                        le frasi che inserisci vengono analizzate tramite intelligenza artificiale al solo scopo
                        di riconoscere l'operazione e i dati principali (importo, categoria, data e partecipanti).
                    </p>
                    <p>
                        Tutti i calcoli contabili, le ripartizioni, le ricerche nello storico e il salvataggio
                        avvengono interamente in locale, sempre previa tua conferma esplicita.
                    </p>
                    <p style="color:#94A3B8; font-size:0.9rem; margin-bottom:0;">
                        <strong>Avviso ambiente dimostrativo:</strong> questa installazione utilizza dati fittizi.
                        Ti invitiamo a non inserire dati bancari o personali reali.
                    </p>
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        if st.button("Accetta e accedi a ParsePay", type="primary", use_container_width=True):
            ok_tos, tos_res = api_request("POST", f"/api/users/{user_id}/accept-tos")
            if ok_tos:
                st.rerun()
            else:
                st.error(tos_res)
        st.caption("Proseguendo confermi di aver letto e accettato l'informativa sulla privacy e i termini di servizio.")
    st.stop()


# ==============================================================================
# Notifica Toast discreta (in basso a destra)
# ==============================================================================

if st.session_state["flash_toast"]:
    toast_msg, toast_icon = st.session_state["flash_toast"]
    st.toast(toast_msg, icon=toast_icon)
    st.session_state["flash_toast"] = None


# ==============================================================================
# Finestre Modali Bloccanti in Sovrimpressione (Card di Conferma NL)
# ==============================================================================

@st.dialog("Conferma nuova spesa", **_DIALOG_KWARGS)
def open_insert_confirm_modal(
    nl_response: dict[str, Any],
    req_seq: int,
    contacts_list: list[dict[str, Any]],
) -> None:
    draft = nl_response["draft"]
    latency_ms = nl_response.get("latency_ms", 0)
    st.caption(f"Operazione riconosciuta: **Nuova spesa** • Elaborata in **{latency_ms} ms**")
    st.info("Nessun dato è ancora stato salvato. Controlla i campi e conferma per registrare la spesa.")

    # Etichette contatti pulite (senza tag tecnici UUID né alias ridondanti)
    contact_by_uuid: dict[str, dict[str, Any]] = {c["uuid"]: c for c in contacts_list}
    base_labels: dict[str, str] = {}
    label_totals: dict[str, int] = {}
    for c in contacts_list:
        disp = c["display_name"].strip()
        alias = (c.get("alias") or "").strip()
        first_word = disp.split()[0].lower() if disp else ""
        if alias and alias.lower() != disp.lower() and alias.lower() != first_word:
            lbl = f"{disp} — {alias}"
        else:
            lbl = disp
        base_labels[c["uuid"]] = lbl
        label_totals[lbl.lower()] = label_totals.get(lbl.lower(), 0) + 1

    seen_counts: dict[str, int] = {}
    contact_labels: dict[str, str] = {}
    for c in contacts_list:
        uid = c["uuid"]
        lbl = base_labels[uid]
        key = lbl.lower()
        if label_totals[key] > 1:
            seen_counts[key] = seen_counts.get(key, 0) + 1
            contact_labels[uid] = f"{lbl} ({seen_counts[key]})"
        else:
            contact_labels[uid] = lbl

    def _fmt_participant(val: str) -> str:
        if val == "__ADD_NEW__":
            return "➕ Aggiungi nuovo contatto..."
        if val.startswith("__OCC__:"):
            return f"{val[len('__OCC__:'):]} (non in rubrica)"
        return contact_labels.get(val, "Contatto")

    payer_options: list[str] = ["__SELF__"] + [c["uuid"] for c in contacts_list]
    draft_splits: list[dict[str, Any]] = draft.get("splits") or []

    ready_key = f"dlg_ready_{req_seq}"
    desc_key = f"hitl_desc_{req_seq}"
    amt_key = f"hitl_amt_{req_seq}"
    cat_key = f"hitl_cat_{req_seq}"
    date_key = f"hitl_date_{req_seq}"
    payer_key = f"hitl_payer_{req_seq}"
    mode_key = f"hitl_mode_{req_seq}"

    if not st.session_state.get(ready_key):
        st.session_state[desc_key] = draft["description"]
        st.session_state[amt_key] = float(draft["total_amount"])
        st.session_state[cat_key] = (
            draft["category"] if draft["category"] in categories else categories[-1]
        )
        st.session_state[date_key] = dt.date.fromisoformat(draft["date"])
        st.session_state[payer_key] = (
            draft["payer_id"] if draft["payer_id"] in contact_by_uuid else "__SELF__"
        )
        st.session_state[mode_key] = draft.get("split_mode", "EQUAL")
        for idx, s in enumerate(draft_splits):
            st.session_state[f"hitl_s_{req_seq}_{idx}"] = float(s["share_amount"])
        st.session_state[ready_key] = True

    if st.session_state.get(payer_key) not in payer_options:
        st.session_state[payer_key] = "__SELF__"

    def _current_split_identities() -> list[dict[str, Any]]:
        identities: list[dict[str, Any]] = []
        for idx, s in enumerate(draft_splits):
            is_self_row = s["contact_uuid"] is None and s["participant_name"] == "Tu"
            if is_self_row:
                identities.append({"contact_uuid": None, "participant_name": "Tu"})
                continue
            sel = st.session_state.get(f"hitl_psel_{req_seq}_{idx}")
            if sel in contact_by_uuid:
                c = contact_by_uuid[sel]
                identities.append({"contact_uuid": c["uuid"], "participant_name": c["display_name"]})
            elif isinstance(sel, str) and sel.startswith("__OCC__:"):
                identities.append({"contact_uuid": None, "participant_name": sel[len("__OCC__:"):]})
            else:
                identities.append({"contact_uuid": s["contact_uuid"], "participant_name": s["participant_name"]})
        return identities

    def _recalc_equal_splits() -> None:
        if not draft_splits:
            return
        new_total = Decimal(str(st.session_state[amt_key])).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        payer_sel = st.session_state.get(payer_key, "__SELF__")
        payer_uuid = None if payer_sel == "__SELF__" else payer_sel
        recalculated = recalc_equal_splits_client(
            new_total, _current_split_identities(), payer_uuid
        )
        for idx, item in enumerate(recalculated):
            st.session_state[f"hitl_s_{req_seq}_{idx}"] = float(item["share_amount"])

    def _on_total_or_payer_change() -> None:
        if draft_splits and st.session_state.get(mode_key) == "EQUAL":
            _recalc_equal_splits()

    def _on_manual_share_change() -> None:
        st.session_state[mode_key] = "CUSTOM"

    def _switch_to_equal_mode() -> None:
        st.session_state[mode_key] = "EQUAL"
        _recalc_equal_splits()

    c1, c2 = st.columns(2)
    with c1:
        edited_desc = st.text_input("Descrizione", key=desc_key)
        edited_amount = st.number_input(
            "Importo totale (€)",
            min_value=0.01,
            step=1.00,
            format="%.2f",
            key=amt_key,
            on_change=_on_total_or_payer_change,
        )
    with c2:
        edited_cat = st.selectbox("Categoria", options=categories, key=cat_key)
        edited_date = st.date_input("Data", format="DD/MM/YYYY", key=date_key)

    edited_payer_sel = st.selectbox(
        "Pagato da",
        options=payer_options,
        format_func=lambda v: "Tu" if v == "__SELF__" else contact_labels.get(v, "Contatto"),
        key=payer_key,
        on_change=_on_total_or_payer_change,
    )
    edited_payer_uuid = None if edited_payer_sel == "__SELF__" else edited_payer_sel
    edited_payer_id = user_id if edited_payer_uuid is None else edited_payer_uuid
    edited_payer_name = (
        "Tu" if edited_payer_uuid is None else contact_by_uuid[edited_payer_uuid]["display_name"]
    )

    edited_splits: list[dict[str, Any]] = []
    current_unresolved: list[str] = []
    has_pending_new_contact = False
    splits_match = True
    total_dec = Decimal(str(edited_amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    if draft_splits:
        st.divider()
        current_mode = st.session_state.get(mode_key, "EQUAL")
        m_col1, m_col2 = st.columns([3.5, 1.5], vertical_alignment="center")
        with m_col1:
            if current_mode == "EQUAL":
                st.markdown(
                    '<span class="pp-mode-pill pp-mode-equal">'
                    '⚖️ Ripartizione paritaria • le quote si aggiornano insieme al totale'
                    "</span>",
                    unsafe_allow_html=True,
                )
            else:
                st.markdown(
                    '<span class="pp-mode-pill pp-mode-custom">'
                    '📌 Quote fisse • modificare il totale non cambia le singole quote'
                    "</span>",
                    unsafe_allow_html=True,
                )
        with m_col2:
            if current_mode == "CUSTOM":
                st.button(
                    "Dividi in parti uguali",
                    key=f"btn_eq_{req_seq}",
                    on_click=_switch_to_equal_mode,
                    use_container_width=True,
                )

        for idx, s in enumerate(draft_splits):
            is_self_row = s["contact_uuid"] is None and s["participant_name"] == "Tu"
            p_sel_key = f"hitl_psel_{req_seq}_{idx}"
            p_prev_key = f"hitl_pprev_{req_seq}_{idx}"
            p_pending_key = f"hitl_ppend_{req_seq}_{idx}"
            occ_token = f"__OCC__:{s['participant_name']}"

            if not is_self_row and p_pending_key in st.session_state:
                st.session_state[p_sel_key] = st.session_state.pop(p_pending_key)

            row_options: list[str] = []
            if not is_self_row:
                if s["contact_uuid"] is None:
                    row_options.append(occ_token)
                row_options.extend(c["uuid"] for c in contacts_list)
                row_options.append("__ADD_NEW__")

                if p_sel_key not in st.session_state or st.session_state[p_sel_key] not in row_options:
                    if s["contact_uuid"] in contact_by_uuid:
                        st.session_state[p_sel_key] = s["contact_uuid"]
                    elif occ_token in row_options:
                        st.session_state[p_sel_key] = occ_token
                    elif contacts_list:
                        st.session_state[p_sel_key] = contacts_list[0]["uuid"]
                    else:
                        st.session_state[p_sel_key] = "__ADD_NEW__"

            sc1, sc2, sc3 = st.columns([3, 2, 2])
            with sc1:
                if is_self_row:
                    st.text_input(
                        f"Partecipante {idx + 1}",
                        value="Tu",
                        disabled=True,
                        key=f"hitl_p_{req_seq}_{idx}",
                    )
                    resolved_uuid: Optional[str] = None
                    resolved_name = "Tu"
                    selected_p = "__SELF__"
                else:
                    selected_p = st.selectbox(
                        f"Partecipante {idx + 1}",
                        options=row_options,
                        format_func=_fmt_participant,
                        key=p_sel_key,
                        on_change=_on_total_or_payer_change,
                    )
                    if selected_p != "__ADD_NEW__":
                        st.session_state[p_prev_key] = selected_p

                    if selected_p == "__ADD_NEW__":
                        has_pending_new_contact = True
                        resolved_uuid = None
                        resolved_name = s["participant_name"]
                    elif selected_p.startswith("__OCC__:"):
                        resolved_uuid = None
                        resolved_name = selected_p[len("__OCC__:"):]
                        if resolved_name not in current_unresolved:
                            current_unresolved.append(resolved_name)
                    else:
                        c = contact_by_uuid[selected_p]
                        resolved_uuid = c["uuid"]
                        resolved_name = c["display_name"]

            with sc2:
                share_val = st.number_input(
                    f"Quota (€) #{idx + 1}",
                    min_value=0.0,
                    step=0.50,
                    format="%.2f",
                    key=f"hitl_s_{req_seq}_{idx}",
                    on_change=_on_manual_share_change,
                )

            is_row_payer = (
                (is_self_row and edited_payer_uuid is None)
                or (not is_self_row and resolved_uuid is not None and resolved_uuid == edited_payer_uuid)
            )
            with sc3:
                st.text_input(
                    f"Stato #{idx + 1}",
                    value="Saldata" if is_row_payer else "In sospeso",
                    disabled=True,
                    key=f"hitl_st_{req_seq}_{idx}",
                )

            if not is_self_row and selected_p == "__ADD_NEW__":
                with st.container(border=True):
                    st.markdown("**➕ Nuovo contatto in rubrica**")
                    nc1, nc2 = st.columns(2)
                    with nc1:
                        new_c_name = st.text_input(
                            "Nome e cognome",
                            value=s["participant_name"] if s["contact_uuid"] is None else "",
                            placeholder="Es. Marco Bianchi",
                            key=f"inline_cname_{req_seq}_{idx}",
                        )
                    with nc2:
                        new_c_alias = st.text_input(
                            "Nome breve (opzionale)",
                            value="",
                            placeholder="Lascia vuoto se non serve",
                            key=f"inline_calias_{req_seq}_{idx}",
                        )
                    nb1, nb2 = st.columns(2)
                    with nb1:
                        if st.button(
                            "💾 Salva e seleziona",
                            type="primary",
                            use_container_width=True,
                            key=f"inline_csave_{req_seq}_{idx}",
                        ):
                            if not new_c_name.strip():
                                st.warning("Inserisci almeno il nome del contatto.")
                            else:
                                ok_nc, res_nc = api_request(
                                    "POST",
                                    "/api/contacts",
                                    params={"user_id": user_id},
                                    json_body={
                                        "display_name": new_c_name.strip(),
                                        "alias": new_c_alias.strip() or None,
                                    },
                                )
                                if ok_nc:
                                    st.session_state[p_pending_key] = res_nc["uuid"]
                                    notify(f"Contatto '{res_nc['display_name']}' aggiunto alla rubrica.")
                                    st.rerun()
                                else:
                                    st.error(res_nc)
                    with nb2:
                        if st.button(
                            "Annulla nuovo contatto",
                            use_container_width=True,
                            key=f"inline_ccancel_{req_seq}_{idx}",
                        ):
                            fallback_opt = st.session_state.get(p_prev_key)
                            if fallback_opt not in row_options or fallback_opt == "__ADD_NEW__":
                                fallback_opt = row_options[0]
                            st.session_state[p_pending_key] = fallback_opt
                            st.rerun()

            share_dec = Decimal(str(share_val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            edited_splits.append(
                {
                    "contact_uuid": resolved_uuid,
                    "participant_name": resolved_name,
                    "share_amount": str(share_dec),
                    "status": "SETTLED" if is_row_payer else "PENDING",
                }
            )

        if current_unresolved:
            st.warning(
                "Partecipanti non collegati alla rubrica: **"
                + ", ".join(current_unresolved)
                + "**. Puoi selezionare un contatto dalla tendina, aggiungerne uno nuovo "
                "oppure salvare comunque come partecipante occasionale."
            )

        splits_sum = sum(
            (Decimal(item["share_amount"]) for item in edited_splits),
            Decimal("0.00"),
        ).quantize(Decimal("0.01"))
        diff = (total_dec - splits_sum).quantize(Decimal("0.01"))
        if diff != Decimal("0.00"):
            splits_match = False
            sign = "+" if diff > 0 else ""
            st.warning(
                f"La somma delle quote (**{format_eur(splits_sum)}**) non coincide con l'importo totale "
                f"(**{format_eur(total_dec)}**): differenza di **{sign}{format_eur(diff)}**. "
                "Aggiorna una quota fissa oppure clicca *Dividi in parti uguali*."
            )

    st.write("")
    b1, b2 = st.columns(2)
    with b1:
        confirm_btn = st.button(
            "✅ Conferma e salva spesa",
            type="primary",
            use_container_width=True,
            disabled=(not splits_match) or has_pending_new_contact,
            key=f"hitl_confirm_btn_{req_seq}",
        )
    with b2:
        cancel_btn = st.button(
            "❌ Annulla",
            use_container_width=True,
            key=f"hitl_cancel_btn_{req_seq}",
        )

    if cancel_btn:
        st.session_state["last_nl_response"] = None
        notify("Bozza annullata: nessuna scrittura effettuata.", icon="ℹ️")
        st.rerun()

    if confirm_btn:
        if not edited_desc.strip():
            st.warning("La descrizione non può essere vuota.")
        else:
            final_draft = {
                "total_amount": str(total_dec),
                "date": edited_date.isoformat(),
                "category": edited_cat,
                "description": edited_desc.strip(),
                "payer_id": edited_payer_id,
                "payer_name": edited_payer_name,
                "split_mode": st.session_state.get(mode_key, "EQUAL"),
                "splits": edited_splits,
                "unresolved_participants": current_unresolved,
            }
            ok_save, save_res = api_request(
                "POST",
                "/api/transactions/confirm",
                json_body={"user_id": user_id, "draft": final_draft},
            )
            if ok_save:
                st.session_state["last_nl_response"] = None
                notify(
                    f"Spesa salvata: {save_res['description']} ({format_eur(save_res['total_amount'])})"
                )
                st.rerun()
            else:
                st.error(save_res)


@st.dialog("Conferma modifica spesa", **_DIALOG_KWARGS)
def open_update_confirm_modal(nl_response: dict[str, Any], req_seq: int) -> None:
    latency_ms = nl_response.get("latency_ms", 0)
    st.caption(f"Operazione riconosciuta: **Modifica spesa** • Elaborata in **{latency_ms} ms**")
    st.info(nl_response.get("reply_text") or "Seleziona e conferma la spesa da modificare.")

    matched = nl_response.get("matched_transactions") or []
    proposed = nl_response.get("proposed_update") or {}

    options = {
        f"{_to_date(tx['date']).strftime('%d/%m/%Y')} | {tx['category']} | {tx['description']} ({format_eur(tx['total_amount'])})": tx
        for tx in matched
    }
    selected_label = st.selectbox(
        "Seleziona la spesa da modificare:",
        list(options.keys()),
        key=f"nl_upd_select_{req_seq}",
    )
    selected_tx = options[selected_label]
    tx_key = f"{req_seq}_{selected_tx['id']}"

    new_amt_default = (
        float(proposed["total_amount"])
        if proposed.get("total_amount") is not None
        else float(selected_tx["total_amount"])
    )
    new_cat_default = proposed.get("category") or selected_tx["category"]
    new_cat_idx = (
        categories.index(new_cat_default)
        if new_cat_default in categories
        else len(categories) - 1
    )

    u_desc = st.text_input("Descrizione", value=selected_tx["description"], key=f"nl_u_desc_{tx_key}")
    c1, c2 = st.columns(2)
    with c1:
        u_amt = st.number_input(
            "Nuovo importo (€)",
            min_value=0.01,
            value=new_amt_default,
            step=1.00,
            format="%.2f",
            key=f"nl_u_amt_{tx_key}",
        )
    with c2:
        u_cat = st.selectbox("Nuova categoria", options=categories, index=new_cat_idx, key=f"nl_u_cat_{tx_key}")
    u_date = st.date_input(
        "Data",
        value=dt.date.fromisoformat(selected_tx["date"]),
        format="DD/MM/YYYY",
        key=f"nl_u_date_{tx_key}",
    )

    st.write("")
    uc1, uc2 = st.columns(2)
    with uc1:
        do_update = st.button("✅ Conferma modifica", type="primary", use_container_width=True, key=f"upd_ok_{tx_key}")
    with uc2:
        cancel_update = st.button("❌ Annulla", use_container_width=True, key=f"upd_no_{tx_key}")

    if cancel_update:
        st.session_state["last_nl_response"] = None
        notify("Modifica annullata.", icon="ℹ️")
        st.rerun()

    if do_update:
        if not u_desc.strip():
            st.warning("La descrizione non può essere vuota.")
        else:
            ok_u, res_u = api_request(
                "PATCH",
                f"/api/transactions/{selected_tx['id']}",
                params={"user_id": user_id},
                json_body={
                    "description": u_desc.strip(),
                    "total_amount": f"{Decimal(str(u_amt)).quantize(Decimal('0.01'))}",
                    "category": u_cat,
                    "date": u_date.isoformat(),
                },
            )
            if ok_u:
                st.session_state["last_nl_response"] = None
                notify(
                    f"Spesa aggiornata: {res_u['description']} ({format_eur(res_u['total_amount'])})"
                )
                st.rerun()
            else:
                st.error(res_u)


@st.dialog("Conferma eliminazione spesa", **_DIALOG_KWARGS)
def open_delete_confirm_modal(nl_response: dict[str, Any], req_seq: int) -> None:
    latency_ms = nl_response.get("latency_ms", 0)
    st.caption(f"Operazione riconosciuta: **Eliminazione spesa** • Elaborata in **{latency_ms} ms**")
    st.warning(nl_response.get("reply_text") or "Conferma l'eliminazione definitiva della spesa.")

    matched = nl_response.get("matched_transactions") or []
    options = {
        f"{_to_date(tx['date']).strftime('%d/%m/%Y')} | {tx['category']} | {tx['description']} ({format_eur(tx['total_amount'])})": tx
        for tx in matched
    }
    selected_label = st.selectbox(
        "Seleziona la spesa da eliminare definitivamente:",
        list(options.keys()),
        key=f"nl_del_select_{req_seq}",
    )
    selected_tx = options[selected_label]

    st.write("")
    dc1, dc2 = st.columns(2)
    with dc1:
        if st.button("🗑️ Conferma eliminazione", type="primary", use_container_width=True, key=f"del_ok_{req_seq}"):
            ok_d, res_d = api_request(
                "DELETE",
                f"/api/transactions/{selected_tx['id']}",
                params={"user_id": user_id},
            )
            if ok_d:
                st.session_state["last_nl_response"] = None
                notify(f"Spesa eliminata: {selected_tx['description']}", icon="🗑️")
                st.rerun()
            else:
                st.error(res_d)
    with dc2:
        if st.button("❌ Annulla", use_container_width=True, key=f"del_no_{req_seq}"):
            st.session_state["last_nl_response"] = None
            notify("Eliminazione annullata.", icon="ℹ️")
            st.rerun()


@st.dialog("Conferma saldo", **_DIALOG_KWARGS)
def open_settle_confirm_modal(
    nl_response: dict[str, Any],
    req_seq: int,
    balances_list: list[dict[str, Any]],
) -> None:
    draft = nl_response["settlement_draft"]
    latency_ms = nl_response.get("latency_ms", 0)
    st.caption(f"Operazione riconosciuta: **Saldo debito/credito** • Elaborata in **{latency_ms} ms**")
    st.info(
        nl_response.get("reply_text")
        or "Nessun saldo è ancora stato modificato. Controlla i dati e conferma."
    )

    bal_by_name: dict[str, dict[str, Any]] = {
        str(b["participant_name"]): b for b in balances_list
    }
    person_options = list(bal_by_name.keys())
    if not person_options:
        st.info("Non ci sono più saldi aperti.")
        if st.button("Chiudi", use_container_width=True, key=f"stl_empty_{req_seq}"):
            st.session_state["last_nl_response"] = None
            st.rerun()
        return

    ready_key = f"stl_ready_{req_seq}"
    person_key = f"stl_person_{req_seq}"
    amt_key = f"stl_amt_{req_seq}"

    if not st.session_state.get(ready_key):
        default_person = (
            draft["participant_name"]
            if draft["participant_name"] in bal_by_name
            else person_options[0]
        )
        max_default = abs(Decimal(str(bal_by_name[default_person]["net_balance"])))
        init_amt = min(Decimal(str(draft["proposed_amount"])), max_default)
        st.session_state[person_key] = default_person
        st.session_state[amt_key] = float(init_amt)
        st.session_state[ready_key] = True

    def _on_person_change() -> None:
        sel = st.session_state[person_key]
        st.session_state[amt_key] = float(abs(Decimal(str(bal_by_name[sel]["net_balance"]))))

    def _set_full_amount() -> None:
        sel = st.session_state[person_key]
        st.session_state[amt_key] = float(abs(Decimal(str(bal_by_name[sel]["net_balance"]))))

    selected_person = st.selectbox(
        "Contatto",
        options=person_options,
        key=person_key,
        on_change=_on_person_change,
    )
    entry = bal_by_name[selected_person]
    net_bal = Decimal(str(entry["net_balance"])).quantize(Decimal("0.01"))
    abs_bal = abs(net_bal)
    pending_count = len(entry.get("pending_splits") or [])

    if net_bal > 0:
        st.markdown(f"**Saldo attuale:** :green[+{format_eur(net_bal)}] *(ti deve questo importo • {pending_count} spese aperte)*")
    else:
        st.markdown(f"**Saldo attuale:** :red[-{format_eur(abs_bal)}] *(devi questo importo • {pending_count} spese aperte)*")

    a_col1, a_col2 = st.columns([3, 1.6], vertical_alignment="bottom")
    with a_col1:
        current_val = min(float(st.session_state.get(amt_key, float(abs_bal))), float(abs_bal))
        if current_val < 0.01:
            current_val = 0.01
        st.session_state[amt_key] = current_val
        chosen_amt = st.number_input(
            "Importo da saldare (€)",
            min_value=0.01,
            max_value=float(abs_bal),
            step=1.00,
            format="%.2f",
            key=amt_key,
        )
    with a_col2:
        st.button(
            "Saldo totale",
            use_container_width=True,
            key=f"stl_full_{req_seq}",
            on_click=_set_full_amount,
        )

    chosen_dec = Decimal(str(chosen_amt)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    residual_abs = (abs_bal - chosen_dec).quantize(Decimal("0.01"))

    if residual_abs == Decimal("0.00"):
        st.markdown(
            '<span class="pp-mode-pill pp-mode-equal">'
            "⚖️ Saldo totale • Residuo dopo l'operazione: 0,00 € (in pari)"
            "</span>",
            unsafe_allow_html=True,
        )
    else:
        res_sign = "+" if net_bal > 0 else "-"
        st.markdown(
            f'<span class="pp-mode-pill pp-mode-custom">'
            f"📌 Saldo parziale • Residuo dopo l'operazione: {res_sign}{format_eur(residual_abs)}"
            f"</span>",
            unsafe_allow_html=True,
        )

    st.write("")
    b1, b2 = st.columns(2)
    with b1:
        confirm_stl = st.button(
            "✅ Conferma saldo",
            type="primary",
            use_container_width=True,
            key=f"stl_ok_{req_seq}",
        )
    with b2:
        cancel_stl = st.button(
            "❌ Annulla",
            use_container_width=True,
            key=f"stl_no_{req_seq}",
        )

    if cancel_stl:
        st.session_state["last_nl_response"] = None
        notify("Operazione di saldo annullata.", icon="ℹ️")
        st.rerun()

    if confirm_stl:
        ok_s, res_s = api_request(
            "POST",
            "/api/balances/settle",
            json_body={
                "user_id": user_id,
                "participant_name": selected_person,
                "amount": str(chosen_dec),
            },
        )
        if ok_s:
            st.session_state["last_nl_response"] = None
            rem_val = Decimal(str(res_s["remaining_net_balance"]))
            if rem_val == Decimal("0.00"):
                notify(f"Saldo azzerato con {selected_person} ({format_eur(chosen_dec)}).")
            else:
                sign = "+" if rem_val > 0 else "-"
                notify(
                    f"Saldati {format_eur(chosen_dec)} con {selected_person} "
                    f"(residuo: {sign}{format_eur(abs(rem_val))})."
                )
            st.rerun()
        else:
            st.error(res_s)

# ==============================================================================
# Barra di Navigazione Principale (4 menu grandi)
# ==============================================================================

with st.container(key="pp_nav_bar"):
    nav_cols = st.columns(4)
    for col, (page_id, label) in zip(nav_cols, NAV_ITEMS):
        with col:
            is_active = st.session_state["active_page"] == page_id
            if st.button(
                label,
                key=f"nav_{page_id}",
                type="primary" if is_active else "secondary",
                use_container_width=True,
            ):
                st.session_state["active_page"] = page_id
                st.rerun()

active_page = st.session_state["active_page"]


# ==============================================================================
# PAGINA 1: Assistente + Riepilogo Saldi (Card cliccabili espandibili)
# ==============================================================================
if active_page == "assistente":
    ok_contacts, contacts = api_request("GET", "/api/contacts", params={"user_id": user_id})
    if not ok_contacts:
        contacts = []

    ok_balances, balances = api_request("GET", "/api/balances", params={"user_id": user_id})
    if not ok_balances:
        balances = []

    st.markdown("### Cosa vuoi registrare o consultare oggi?")
    st.caption(
        "Scrivi liberamente per inserire una spesa, dividere un conto, "
        "interrogare lo storico oppure modificare o eliminare una transazione."
    )

    with st.container(key="nl_hero_bar"):
        with st.form("nl_main_form", border=False):
            input_col, btn_col = st.columns([5.2, 1.3], vertical_alignment="center")
            with input_col:
                user_text = st.text_input(
                    "Comando in linguaggio naturale",
                    placeholder="Es. Ho pagato 40 € di pizza ieri con Marco e Giulia...",
                    label_visibility="collapsed",
                )
            with btn_col:
                send_clicked = st.form_submit_button(
                    "Analizza",
                    type="primary",
                    use_container_width=True,
                )

    tip_placeholder = st.empty()

    if send_clicked:
        if not user_text.strip():
            st.toast("Scrivi prima una frase nella barra qui sopra.", icon="⚠️")
        else:
            with tip_placeholder:
                components.html(
                    build_clickable_loading_tip_html(LOADING_TIPS),
                    height=105,
                    scrolling=False,
                )
            ok_nl, nl_res = api_request(
                "POST",
                "/api/nl/parse",
                json_body={"user_id": user_id, "text": user_text.strip()},
            )
            tip_placeholder.empty()
            if ok_nl:
                st.session_state["nl_req_seq"] += 1
                st.session_state["last_nl_response"] = nl_res
                st.rerun()
            else:
                st.session_state["last_nl_response"] = None
                st.error(nl_res)

    nl_response = st.session_state.get("last_nl_response")
    req_seq = st.session_state["nl_req_seq"]

    if nl_response:
        intent = nl_response["intent"]
        intent_it = INTENT_LABELS_IT.get(intent, "Richiesta")
        latency_ms = nl_response.get("latency_ms", 0)

        if intent == "INSERT_EXPENSE" and nl_response.get("draft"):
            open_insert_confirm_modal(nl_response, req_seq, contacts)

        elif intent == "SETTLE_BALANCE" and nl_response.get("settlement_draft"):
                open_settle_confirm_modal(nl_response, req_seq, balances)

        elif intent == "SETTLE_BALANCE":
            st.caption(f"Operazione riconosciuta: **{intent_it}** • Elaborata in **{latency_ms} ms**")
            st.info(nl_response.get("reply_text") or "Nessun saldo aperto da chiudere.")

        
        elif intent == "UPDATE_TRANSACTION" and nl_response.get("matched_transactions"):
            open_update_confirm_modal(nl_response, req_seq)

        elif intent == "DELETE_TRANSACTION" and nl_response.get("matched_transactions"):
            open_delete_confirm_modal(nl_response, req_seq)

        elif intent == "QUERY_HISTORY":
            st.caption(f"Operazione riconosciuta: **{intent_it}** • Elaborata in **{latency_ms} ms**")
            st.success(nl_response.get("reply_text") or "Ricerca completata.")
            matched = nl_response.get("matched_transactions") or []
            if matched:
                df_q = pd.DataFrame(
                    [
                        {
                            "Data": _to_date(tx["date"]).strftime("%d/%m/%Y"),
                            "Categoria": tx["category"],
                            "Descrizione": tx["description"],
                            "Importo (€)": float(tx["total_amount"]),
                            "Quote": len(tx.get("splits") or []),
                        }
                        for tx in matched
                    ]
                )
                st.dataframe(df_q, use_container_width=True, hide_index=True)

        elif intent in {"UPDATE_TRANSACTION", "DELETE_TRANSACTION"}:
            st.caption(f"Operazione riconosciuta: **{intent_it}** • Elaborata in **{latency_ms} ms**")
            st.info(nl_response.get("reply_text") or "Nessuna spesa corrispondente trovata.")

        else:
            st.caption(f"Operazione riconosciuta: **{intent_it}** • Elaborata in **{latency_ms} ms**")
            st.warning(nl_response.get("fallback_message") or "Richiesta non supportata.")

    # --- Sezione Saldi: card interamente cliccabili che si espandono verso il basso ---
    st.divider()
    st.subheader("Riepilogo Saldi")

    total_credit = sum(
        (Decimal(b["net_balance"]) for b in balances if Decimal(b["net_balance"]) > 0),
        Decimal("0.00"),
    )
    total_debit = sum(
        (abs(Decimal(b["net_balance"])) for b in balances if Decimal(b["net_balance"]) < 0),
        Decimal("0.00"),
    )
    net_balance = total_credit - total_debit

    s1, s2, s3 = st.columns(3)
    s1.metric("Ti devono", format_eur(total_credit))
    s2.metric("Devi", format_eur(total_debit))
    s3.metric(
        "Saldo netto",
        ("+" if net_balance > 0 else "") + format_eur(net_balance),
    )

    if not balances:
        st.info("Sei in pari con tutti: nessun credito o debito aperto.")
    else:
        st.caption("Clicca su una scheda qui sotto per espandere le spese aperte e saldarle rapidamente.")
        b_cols = st.columns(min(3, len(balances)))
        for idx, b in enumerate(balances):
            person_name = str(b["participant_name"])
            val = Decimal(b["net_balance"])
            pending_items: list[dict[str, Any]] = b.get("pending_splits") or []
            pending_count = len(pending_items)
            count_label = "1 spesa aperta" if pending_count == 1 else f"{pending_count} spese aperte"

            p_slug = hashlib.md5(person_name.encode("utf-8")).hexdigest()[:8]
            confirm_key = f"bal_confirm_{p_slug}"
            all_key = f"bal_all_{p_slug}"
            card_container_key = f"bal_pos_{idx}" if val > 0 else f"bal_neg_{idx}"

            if val > 0:
                card_label = (
                    f"**{person_name}**\n"
                    f":green[**+{format_eur(val)}**]\n"
                    f"Ti deve questo importo · {count_label}"
                )
            else:
                card_label = (
                    f"**{person_name}**\n"
                    f":red[**-{format_eur(abs(val))}**]\n"
                    f"Devi questo importo · {count_label}"
                )

            with b_cols[idx % len(b_cols)]:
                with st.container(key=card_container_key):
                    is_confirming = bool(st.session_state.get(confirm_key, False))
                    with st.expander(card_label, expanded=is_confirming):
                        if not pending_items:
                            st.caption("Nessuna spesa in sospeso.")
                        else:
                            def _make_toggle_all(slug: str, items: list[dict[str, Any]]):
                                def _cb() -> None:
                                    checked = bool(st.session_state.get(f"bal_all_{slug}", False))
                                    st.session_state[f"bal_confirm_{slug}"] = False
                                    for it in items:
                                        st.session_state[f"bal_chk_{slug}_{it['split_id']}"] = checked
                                return _cb

                            def _make_reset_confirm(slug: str):
                                def _cb() -> None:
                                    st.session_state[f"bal_confirm_{slug}"] = False
                                return _cb

                            if pending_count > 1:
                                st.checkbox(
                                    f"Seleziona tutte ({pending_count})",
                                    key=all_key,
                                    on_change=_make_toggle_all(p_slug, pending_items),
                                )

                            selected_items: list[dict[str, Any]] = []
                            for item in pending_items:
                                date_it = _to_date(item["date"]).strftime("%d/%m/%Y")
                                amt_dec = Decimal(item["amount"])
                                amt_str = (
                                    f":green[+{format_eur(amt_dec)}]"
                                    if item["direction"] == "CREDIT"
                                    else f":red[-{format_eur(amt_dec)}]"
                                )
                                chk_label = f"{item['description']} ({date_it}) · {amt_str}"
                                if st.checkbox(
                                    chk_label,
                                    key=f"bal_chk_{p_slug}_{item['split_id']}",
                                    on_change=_make_reset_confirm(p_slug),
                                ):
                                    selected_items.append(item)

                            if selected_items:
                                sel_total = sum(
                                    (
                                        Decimal(i["amount"]) if i["direction"] == "CREDIT" else -Decimal(i["amount"])
                                        for i in selected_items
                                    ),
                                    Decimal("0.00"),
                                )
                                sign = "+" if sel_total > 0 else ""

                                if not st.session_state.get(confirm_key, False):
                                    if st.button(
                                        f"💾 Salda selezionate ({len(selected_items)})",
                                        type="primary",
                                        use_container_width=True,
                                        key=f"bal_save_{p_slug}",
                                    ):
                                        st.session_state[confirm_key] = True
                                        st.rerun()
                                else:
                                    noun = "spesa" if len(selected_items) == 1 else "spese"
                                    st.warning(
                                        f"Confermi di saldare **{len(selected_items)} {noun}** "
                                        f"({sign}{format_eur(sel_total)}) con **{person_name}**?"
                                    )
                                    cf1, cf2 = st.columns(2)
                                    with cf1:
                                        if st.button(
                                            "✅ Sì, conferma",
                                            type="primary",
                                            use_container_width=True,
                                            key=f"bal_yes_{p_slug}",
                                        ):
                                            settled_count = 0
                                            errors: list[str] = []
                                            for item in selected_items:
                                                ok_s, res_s = api_request(
                                                    "POST",
                                                    f"/api/splits/{item['split_id']}/settle",
                                                    params={"user_id": user_id},
                                                )
                                                if ok_s:
                                                    settled_count += 1
                                                else:
                                                    errors.append(res_s)
                                            st.session_state[confirm_key] = False
                                            st.session_state.pop(all_key, None)
                                            for item in selected_items:
                                                st.session_state.pop(f"bal_chk_{p_slug}_{item['split_id']}", None)
                                            if errors:
                                                st.error("\n".join(errors))
                                            if settled_count > 0:
                                                s_noun = "spesa saldata" if settled_count == 1 else "spese saldate"
                                                notify(f"{settled_count} {s_noun} con {person_name}.")
                                                st.rerun()
                                    with cf2:
                                        if st.button(
                                            "Annulla",
                                            use_container_width=True,
                                            key=f"bal_no_{p_slug}",
                                        ):
                                            st.session_state[confirm_key] = False
                                            st.rerun()
                            else:
                                st.session_state[confirm_key] = False
                                st.caption("Spunta le spese da saldare.")


# ==============================================================================
# PAGINA 2: Storico Spese & Quote
# ==============================================================================
elif active_page == "storico":
    st.subheader("Storico Spese Confermate")

    f1, f2, f3 = st.columns(3)
    with f1:
        filter_cat = st.selectbox("Filtra per categoria", options=["Tutte"] + categories)
    with f2:
        use_date_filter = st.checkbox("Filtra per intervallo di date", value=False)
    with f3:
        st.write("")

    params_tx: dict[str, Any] = {"user_id": user_id}
    if filter_cat != "Tutte":
        params_tx["category"] = filter_cat
    if use_date_filter:
        d1, d2 = st.columns(2)
        with d1:
            d_from = st.date_input("Dal", value=dt.date.today().replace(day=1), format="DD/MM/YYYY")
        with d2:
            d_to = st.date_input("Al", value=dt.date.today(), format="DD/MM/YYYY")
        params_tx["date_from"] = d_from.isoformat()
        params_tx["date_to"] = d_to.isoformat()

    ok_txs, txs = api_request("GET", "/api/transactions", params=params_tx)
    if not ok_txs:
        st.error(txs)
        txs = []

    if not txs:
        st.info("Nessuna spesa confermata trovata per i filtri selezionati.")
    else:
        total_shown = sum((Decimal(str(t["total_amount"])) for t in txs), Decimal("0.00"))
        m1, m2 = st.columns(2)
        m1.metric("Spese visualizzate", len(txs))
        m2.metric("Totale complessivo", format_eur(total_shown))

        rows = [
            {
                "id": t["id"],
                "Data": dt.date.fromisoformat(t["date"]),
                "Categoria": t["category"],
                "Descrizione": t["description"],
                "Importo (€)": float(t["total_amount"]),
                "Quote": len(t.get("splits") or []),
            }
            for t in txs
        ]
        orig_df = pd.DataFrame(rows)

        st.caption("Modifica direttamente le celle qui sotto e clicca **Salva modifiche tabella**.")
        edited_df = st.data_editor(
            orig_df,
            key="history_data_editor",
            use_container_width=True,
            hide_index=True,
            column_config={
                "id": None,
                "Data": st.column_config.DateColumn("Data", format="DD/MM/YYYY", required=True),
                "Categoria": st.column_config.SelectboxColumn("Categoria", options=categories, required=True),
                "Descrizione": st.column_config.TextColumn("Descrizione", required=True),
                "Importo (€)": st.column_config.NumberColumn("Importo (€)", min_value=0.01, step=0.50, format="%.2f", required=True),
                "Quote": st.column_config.NumberColumn("Quote", disabled=True),
            },
        )

        if st.button("💾 Salva modifiche tabella", type="primary"):
            updated_count = 0
            errors: list[str] = []
            for idx in range(len(orig_df)):
                orig_row = orig_df.iloc[idx]
                edit_row = edited_df.iloc[idx]

                orig_date = _to_date(orig_row["Data"])
                edit_date = _to_date(edit_row["Data"])
                edit_desc = str(edit_row["Descrizione"] or "").strip()

                changed = (
                    orig_date != edit_date
                    or str(orig_row["Categoria"]) != str(edit_row["Categoria"])
                    or str(orig_row["Descrizione"]).strip() != edit_desc
                    or abs(float(orig_row["Importo (€)"]) - float(edit_row["Importo (€)"])) > 1e-6
                )
                if changed:
                    if not edit_desc:
                        errors.append(f"Riga {idx + 1}: la descrizione non può essere vuota.")
                        continue
                    ok_p, res_p = api_request(
                        "PATCH",
                        f"/api/transactions/{orig_row['id']}",
                        params={"user_id": user_id},
                        json_body={
                            "date": edit_date.isoformat(),
                            "category": str(edit_row["Categoria"]),
                            "description": edit_desc,
                            "total_amount": f"{Decimal(str(edit_row['Importo (€)'])).quantize(Decimal('0.01'))}",
                        },
                    )
                    if ok_p:
                        updated_count += 1
                    else:
                        errors.append(res_p)
            if errors:
                st.error("\n".join(errors))
            elif updated_count > 0:
                notify(f"Aggiornate {updated_count} spese nello storico.")
                st.rerun()
            else:
                st.toast("Nessuna modifica rilevata nella tabella.", icon="ℹ️")

        st.divider()

        st.subheader("Elimina una spesa")
        del_options = {
            f"{_to_date(t['date']).strftime('%d/%m/%Y')} | {t['category']} | {t['description']} ({format_eur(t['total_amount'])})": t["id"]
            for t in txs
        }
        del_col1, del_col2 = st.columns([4, 1])
        with del_col1:
            tx_to_del_label = st.selectbox("Spesa da eliminare", list(del_options.keys()), label_visibility="collapsed")
        with del_col2:
            if st.button("🗑️ Elimina", use_container_width=True):
                ok_del, res_del = api_request(
                    "DELETE",
                    f"/api/transactions/{del_options[tx_to_del_label]}",
                    params={"user_id": user_id},
                )
                if ok_del:
                    notify("Spesa eliminata insieme alle eventuali quote associate.", icon="🗑️")
                    st.rerun()
                else:
                    st.error(res_del)

        st.divider()

        st.subheader("Dettaglio Quote Condivise")
        shared_txs = [t for t in txs if t.get("splits")]
        if not shared_txs:
            st.caption("Nessuna spesa condivisa tra quelle visualizzate.")
        else:
            for t in shared_txs:
                tx_date_it = _to_date(t["date"]).strftime("%d/%m/%Y")
                with st.expander(
                    f"{tx_date_it} — {t['description']} ({format_eur(t['total_amount'])}) • {len(t['splits'])} quote"
                ):
                    for s in t["splits"]:
                        sc1, sc2, sc3, sc4 = st.columns([3, 2, 2, 2])
                        sc1.write(f"**{s['participant_name']}**")
                        sc2.write(format_eur(s["share_amount"]))
                        if s["status"] == "SETTLED":
                            sc3.success("Saldata")
                            sc4.write("")
                        else:
                            sc3.warning("In sospeso")
                            if sc4.button("Segna saldata", key=f"settle_{s['id']}"):
                                ok_s, res_s = api_request(
                                    "POST",
                                    f"/api/splits/{s['id']}/settle",
                                    params={"user_id": user_id},
                                )
                                if ok_s:
                                    notify(
                                        f"Quota di {s['participant_name']} ({format_eur(s['share_amount'])}) saldata."
                                    )
                                    st.rerun()
                                else:
                                    st.error(res_s)


# ==============================================================================
# PAGINA 3: Rubrica Contatti
# ==============================================================================
elif active_page == "rubrica":
    ok_contacts, contacts = api_request("GET", "/api/contacts", params={"user_id": user_id})
    if not ok_contacts:
        contacts = []

    st.subheader("Rubrica Locale Contatti")
    st.caption(
        "Ogni contatto ha un codice univoco immutabile: rinominandolo si aggiorna "
        "automaticamente la visualizzazione nelle quote storiche senza perdere i collegamenti contabili."
    )

    with st.form("add_contact_form"):
        st.markdown("**Aggiungi nuovo contatto**")
        cc1, cc2 = st.columns(2)
        with cc1:
            new_name = st.text_input("Nome visualizzato", placeholder="Es. Sara Neri")
        with cc2:
            new_alias = st.text_input("Nome breve (opzionale)", placeholder="Es. Sara")
        if st.form_submit_button("➕ Aggiungi contatto", type="primary"):
            if not new_name.strip():
                st.warning("Inserisci il nome del contatto.")
            else:
                ok_c, res_c = api_request(
                    "POST",
                    "/api/contacts",
                    params={"user_id": user_id},
                    json_body={"display_name": new_name.strip(), "alias": new_alias.strip() or None},
                )
                if ok_c:
                    notify(f"Contatto '{res_c['display_name']}' aggiunto alla rubrica.")
                    st.rerun()
                else:
                    st.error(res_c)

    st.divider()
    st.subheader("Contatti in rubrica")
    if not contacts:
        st.info("La rubrica è vuota.")
    else:
        for c in contacts:
            with st.container(border=True):
                rc1, rc2, rc3, rc4 = st.columns([3, 2, 2, 1])
                with rc1:
                    upd_name = st.text_input(
                        "Nome", value=c["display_name"], key=f"cname_{c['uuid']}"
                    )
                    st.caption(f"Codice univoco: `{c['uuid']}`")
                with rc2:
                    upd_alias = st.text_input(
                        "Nome breve", value=c.get("alias") or "", key=f"calias_{c['uuid']}"
                    )
                with rc3:
                    st.write("")
                    st.write("")
                    if st.button("Salva nome", key=f"csave_{c['uuid']}", use_container_width=True):
                        if not upd_name.strip():
                            st.warning("Il nome del contatto non può essere vuoto.")
                        else:
                            ok_up, res_up = api_request(
                                "PATCH",
                                f"/api/contacts/{c['uuid']}",
                                params={"user_id": user_id},
                                json_body={"display_name": upd_name.strip(), "alias": upd_alias.strip() or None},
                            )
                            if ok_up:
                                notify(f"Contatto rinominato in '{res_up['display_name']}'.")
                                st.rerun()
                            else:
                                st.error(res_up)
                with rc4:
                    st.write("")
                    st.write("")
                    if st.button("🗑️", key=f"cdel_{c['uuid']}", help="Elimina contatto", use_container_width=True):
                        ok_dc, res_dc = api_request(
                            "DELETE",
                            f"/api/contacts/{c['uuid']}",
                            params={"user_id": user_id},
                        )
                        if ok_dc:
                            notify(
                                f"Contatto '{c['display_name']}' eliminato (le spese passate mantengono il nome salvato).",
                                icon="🗑️",
                            )
                            st.rerun()
                        else:
                            st.error(res_dc)


# ==============================================================================
# PAGINA 4: Budget Mensili & Previsioni
# ==============================================================================
elif active_page == "budget":
    st.subheader("Budget Mensili e Previsioni di Spesa")

    today = dt.date.today()
    bc1, bc2 = st.columns(2)
    with bc1:
        sel_month = st.number_input("Mese", min_value=1, max_value=12, value=today.month, step=1)
    with bc2:
        sel_year = st.number_input("Anno", min_value=2020, max_value=2100, value=today.year, step=1)

    with st.form("budget_upsert_form"):
        st.markdown("**Imposta o aggiorna soglia mensile**")
        bf1, bf2 = st.columns(2)
        with bf1:
            b_cat = st.selectbox("Categoria", options=categories)
        with bf2:
            b_limit = st.number_input("Limite mensile (€)", min_value=1.0, value=150.0, step=10.0, format="%.2f")
        if st.form_submit_button("💾 Salva budget", type="primary"):
            ok_b, res_b = api_request(
                "POST",
                "/api/budgets",
                params={"user_id": user_id},
                json_body={
                    "category": b_cat,
                    "monthly_limit": f"{Decimal(str(b_limit)).quantize(Decimal('0.01'))}",
                    "month": int(sel_month),
                    "year": int(sel_year),
                },
            )
            if ok_b:
                notify(
                    f"Budget {res_b['category']} ({int(sel_month):02d}/{int(sel_year)}): {format_eur(res_b['monthly_limit'])}"
                )
                st.rerun()
            else:
                st.error(res_b)

    st.divider()
    st.subheader(f"Stato Budget e Proiezione ({int(sel_month):02d}/{int(sel_year)})")

    ok_fc, forecasts = api_request(
        "GET",
        "/api/forecast",
        params={"user_id": user_id, "month": int(sel_month), "year": int(sel_year)},
    )
    if not ok_fc:
        st.error(forecasts)
    elif not forecasts:
        st.info("Nessun budget configurato per il mese selezionato.")
    else:
        for item in forecasts:
            with st.container(border=True):
                level = item["alert_level"]
                if level == "EXCEEDED":
                    st.error(f"🔴 **{item['category']}** — {item['message']}")
                elif level == "WARNING":
                    st.warning(f"🟠 **{item['category']}** — {item['message']}")
                else:
                    st.success(f"🟢 **{item['category']}** — {item['message']}")

                progress_val = min(1.0, max(0.0, float(item["utilization_pct"]) / 100.0))
                st.progress(progress_val)

                k1, k2, k3, k4 = st.columns(4)
                k1.metric("Speso finora", format_eur(item["spent_so_far"]), f"{item['utilization_pct']}%")
                k2.metric("Limite mensile", format_eur(item["monthly_limit"]))
                k3.metric("Stima fine mese", format_eur(item["projected_total"]), f"{item['projected_pct']}%")
                k4.metric("Spese straordinarie isolate", str(item["outlier_count"]), format_eur(item["outlier_amount"]))
