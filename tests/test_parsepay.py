import datetime as dt
from decimal import Decimal
import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from backend.accounting import AccountingEngine
from backend.database import Base, get_db
from backend.forecast import ForecastEngine
from backend.llm_provider import ILLMProvider
from backend.main import app, get_nl_parser
from backend.models import Budget, IntentType, Split, Transaction
from backend.nl_parser import FALLBACK_MESSAGE, NLParser, NLParserError
from backend.query_builder import QueryBuilder
from backend.repository import DatabaseRepository
from backend.schemas import DEFAULT_CATEGORIES, ParsedPayload


# ==============================================================================
# Mock LLM Provider (test deterministici e offline — pattern Adapter NFR1)
# ==============================================================================

class QueueMockLLMProvider(ILLMProvider):
    """Restituisce in sequenza risposte JSON predefinite per testare ogni flusso."""

    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)
        self.prompts_received: list[str] = []

    def generate_structured_json(self, prompt: str, schema: str) -> str:
        self.prompts_received.append(prompt)
        if not self.responses:
            raise RuntimeError("Nessuna risposta mock rimasta nella coda.")
        return self.responses.pop(0)


# ==============================================================================
# Fixtures: DB SQLite temporaneo isolato + FastAPI TestClient
# ==============================================================================

@pytest.fixture()
def test_db_session(tmp_path: Path):
    """Crea un DB SQLite pulito per singolo test con PRAGMA foreign_keys=ON."""
    db_file = tmp_path / "test_parsepay.db"
    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture()
def make_client(test_db_session: Session):
    """Factory che crea un TestClient con DB isolato e LLM mock configurabile."""
    created_clients: list[TestClient] = []

    def _factory(mock_responses: list[str] | None = None) -> tuple[TestClient, QueueMockLLMProvider]:
        provider = QueueMockLLMProvider(mock_responses or [])
        parser = NLParser(provider=provider, max_retries=2)

        def _override_get_db():
            yield test_db_session

        app.dependency_overrides[get_db] = _override_get_db
        app.dependency_overrides[get_nl_parser] = lambda: parser

        client = TestClient(app)
        created_clients.append(client)
        return client, provider

    yield _factory

    app.dependency_overrides.clear()


def _setup_user_with_tos(client: TestClient) -> dict[str, Any]:
    user = client.get("/api/user/demo").json()
    accepted = client.post(f"/api/users/{user['id']}/accept-tos").json()
    return accepted


# ==============================================================================
# NFR2 — Gate Privacy / ToS obbligatorio
# ==============================================================================

def test_nfr2_tos_gate_blocks_nl_until_accepted(make_client) -> None:
    client, _ = make_client([])
    user = client.get("/api/user/demo").json()
    assert user["tos_accepted_at"] is None

    # Finché i ToS non sono accettati, /api/nl/parse deve rispondere 403
    blocked = client.post(
        "/api/nl/parse",
        json={"user_id": user["id"], "text": "Ho speso 10 euro di caffè"},
    )
    assert blocked.status_code == 403

    # Dopo l'accettazione, il timestamp viene registrato
    accepted = client.post(f"/api/users/{user['id']}/accept-tos")
    assert accepted.status_code == 200
    assert accepted.json()["tos_accepted_at"] is not None


# ==============================================================================
# NFR4 — Validazione Pydantic v2, normalizzazione categorie e ciclo di retry
# ==============================================================================

def test_nfr4_pydantic_retry_repairs_broken_llm_json() -> None:
    broken_json = json.dumps(
        {
            "intent": "INSERT_EXPENSE",
            "total_amount": -12.0,  # invalido: gt=0
            "date": "non-una-data",
            "participants": [],
            "custom_shares": [],
        }
    )
    repaired_json = json.dumps(
        {
            "intent": "INSERT_EXPENSE",
            "total_amount": 15.99,
            "date": "2026-12-28",
            "category": "  abbonamenti ",
            "description": "Spotify Family",
            "payer_name": "Tu",
            "participants": [],
            "custom_shares": [],
        }
    )
    provider = QueueMockLLMProvider([broken_json, repaired_json])
    parser = NLParser(provider=provider, max_retries=2)

    payload = parser.parse("Ho pagato 15.99 di Spotify", reference_date=dt.date(2026, 12, 28))

    assert len(provider.prompts_received) == 2
    assert "Errore di validazione rilevato" in provider.prompts_received[1]
    assert payload.intent == IntentType.INSERT_EXPENSE
    assert payload.total_amount == Decimal("15.99")
    assert payload.category == "Abbonamenti"


def test_nfr4_unknown_category_falls_back_to_altro() -> None:
    p = ParsedPayload(
        intent=IntentType.INSERT_EXPENSE,
        total_amount=Decimal("20.00"),
        category="CategoriaNonInLista",
    )
    assert "Abbonamenti" in DEFAULT_CATEGORIES
    assert p.category == "Altro"


def test_nfr4_parser_raises_after_max_retries() -> None:
    always_broken = json.dumps(
        {
            "intent": "INSERT_EXPENSE",
            "total_amount": None,  # semanticamente incompleto per INSERT_EXPENSE
            "participants": [],
            "custom_shares": [],
        }
    )
    provider = QueueMockLLMProvider([always_broken, always_broken, always_broken])
    parser = NLParser(provider=provider, max_retries=2)

    with pytest.raises(NLParserError):
        parser.parse("Spesa senza importo")
    assert len(provider.prompts_received) == 3  # 1 tentativo iniziale + 2 retry


# ==============================================================================
# FR1, FR2, FR4, FR5 — Flusso HITL, centesimo dispari e quote personalizzate
# ==============================================================================

def test_fr1_fr2_fr4_fr5_hitl_draft_odd_cent_and_confirm(make_client) -> None:
    llm_json = json.dumps(
        {
            "intent": "INSERT_EXPENSE",
            "total_amount": 40.00,
            "date": "2026-12-27",
            "category": "Ristoranti",
            "description": "Pizza con Marco e Giulia",
            "payer_name": "Tu",
            "participants": ["Tu", "Marco", "Giulia"],
            "custom_shares": [],
        }
    )
    client, _ = make_client([llm_json])
    user = _setup_user_with_tos(client)

    # Aggiunge contatti in rubrica (FR3)
    marco = client.post(
        "/api/contacts",
        params={"user_id": user["id"]},
        json={"display_name": "Marco Rossi", "alias": "Marco"},
    ).json()
    giulia = client.post(
        "/api/contacts",
        params={"user_id": user["id"]},
        json={"display_name": "Giulia Bianchi", "alias": "Giulia"},
    ).json()

    # Step 1: /api/nl/parse produce SOLO la bozza HITL senza scrivere sul DB (FR2)
    nl_resp = client.post(
        "/api/nl/parse",
        json={"user_id": user["id"], "text": "Ho pagato 40 euro di pizza ieri con Marco e Giulia"},
    )
    assert nl_resp.status_code == 200
    body = nl_resp.json()
    assert body["intent"] == "INSERT_EXPENSE"
    assert body["latency_ms"] >= 0

    # Verifica zero scritture premature su DB prima della conferma HITL
    txs_before = client.get("/api/transactions", params={"user_id": user["id"]}).json()
    assert len(txs_before) == 0

    # Verifica centesimo dispari assegnato al pagatore (40.00 / 3 -> 13.34, 13.33, 13.33)
    draft = body["draft"]
    amounts = [Decimal(s["share_amount"]) for s in draft["splits"]]
    assert amounts == [Decimal("13.34"), Decimal("13.33"), Decimal("13.33")]
    assert sum(amounts) == Decimal("40.00")
    assert draft["splits"][1]["contact_uuid"] == marco["uuid"]
    assert draft["splits"][2]["contact_uuid"] == giulia["uuid"]

    # Step 2: Conferma HITL persiste spesa e quote
    confirm_resp = client.post(
        "/api/transactions/confirm",
        json={"user_id": user["id"], "draft": draft},
    )
    assert confirm_resp.status_code == 201
    saved = confirm_resp.json()
    assert saved["status"] == "CONFIRMED"
    assert len(saved["splits"]) == 3

    # Verifica calcolo saldi (crediti aperti verso Marco e Giulia)
    balances = client.get("/api/balances", params={"user_id": user["id"]}).json()
    bal_map = {b["participant_name"]: Decimal(b["net_balance"]) for b in balances}
    assert bal_map["Marco Rossi"] == Decimal("13.33")
    assert bal_map["Giulia Bianchi"] == Decimal("13.33")

    # Saldo di una quota (PENDING -> SETTLED) azzera il credito di Marco
    marco_split = next(s for s in saved["splits"] if s["contact_uuid"] == marco["uuid"])
    settle_resp = client.post(
        f"/api/splits/{marco_split['id']}/settle",
        params={"user_id": user["id"]},
    )
    assert settle_resp.status_code == 200
    assert settle_resp.json()["status"] == "SETTLED"

    balances_after = client.get("/api/balances", params={"user_id": user["id"]}).json()
    bal_after_map = {b["participant_name"]: Decimal(b["net_balance"]) for b in balances_after}
    assert "Marco Rossi" not in bal_after_map
    assert bal_after_map["Giulia Bianchi"] == Decimal("13.33")


def test_fr4_fr5_custom_shares_and_accounting_mismatch_blocked(make_client) -> None:
    acc = AccountingEngine()
    payload = ParsedPayload(
        intent=IntentType.INSERT_EXPENSE,
        total_amount=Decimal("30.00"),
        category="Ristoranti",
        description="Aperitivo",
        payer_name="Tu",
        participants=["Tu", "Marco"],
        custom_shares=[{"participant_name": "Marco", "amount": Decimal("10.00")}],
    )
    draft = acc.build_transaction_draft(payload, user_id="u1", contacts=[])
    shares = {s.participant_name: s.share_amount for s in draft.splits}
    assert shares == {"Tu": Decimal("20.00"), "Marco": Decimal("10.00")}

    # Verifica che l'endpoint /confirm blocchi bozze manomesse con somma quote != totale
    client, _ = make_client([])
    user = _setup_user_with_tos(client)
    bad_draft = draft.model_dump(mode="json")
    bad_draft["payer_id"] = user["id"]
    bad_draft["splits"][0]["share_amount"] = "15.00"  # 15 + 10 = 25 != 30

    resp = client.post(
        "/api/transactions/confirm",
        json={"user_id": user["id"], "draft": bad_draft},
    )
    assert resp.status_code == 400


# ==============================================================================
# FR3 + Composizione UML — Rubrica UUID, risoluzione dinamica e ON DELETE CASCADE
# ==============================================================================

def test_fr3_contact_uuid_rename_snapshot_and_cascade_delete(make_client, test_db_session: Session) -> None:
    client, _ = make_client([])
    user = _setup_user_with_tos(client)

    marco = client.post(
        "/api/contacts",
        params={"user_id": user["id"]},
        json={"display_name": "Marco Rossi", "alias": "Marco"},
    ).json()

    saved = client.post(
        "/api/transactions/confirm",
        json={
            "user_id": user["id"],
            "draft": {
                "total_amount": "20.00",
                "date": "2026-12-20",
                "category": "Svago",
                "description": "Biglietti concerto",
                "payer_id": user["id"],
                "payer_name": "Tu",
                "splits": [
                    {"contact_uuid": None, "participant_name": "Tu", "share_amount": "10.00", "status": "SETTLED"},
                    {"contact_uuid": marco["uuid"], "participant_name": "Marco Rossi", "share_amount": "10.00", "status": "PENDING"},
                ],
                "unresolved_participants": [],
            },
        },
    ).json()

    # 1) Rinomina contatto -> lo storico mostra automaticamente il nome aggiornato
    client.patch(
        f"/api/contacts/{marco['uuid']}",
        params={"user_id": user["id"]},
        json={"display_name": "Marco Bianchi", "alias": "Marco"},
    )
    txs = client.get("/api/transactions", params={"user_id": user["id"]}).json()
    names = [s["participant_name"] for s in txs[0]["splits"]]
    assert "Marco Bianchi" in names

    # 2) Eliminazione contatto -> contact_uuid diventa NULL ma resta lo snapshot senza errori
    del_c = client.delete(f"/api/contacts/{marco['uuid']}", params={"user_id": user["id"]})
    assert del_c.status_code == 204
    txs2 = client.get("/api/transactions", params={"user_id": user["id"]}).json()
    names2 = [s["participant_name"] for s in txs2[0]["splits"]]
    assert "Marco Rossi" in names2

    # 3) Eliminazione Transaction -> elimina in cascata le sue Split (Composizione UML)
    del_tx = client.delete(f"/api/transactions/{saved['id']}", params={"user_id": user["id"]})
    assert del_tx.status_code == 204
    assert test_db_session.query(Split).count() == 0


# ==============================================================================
# FR6, FR7 — Interrogazione storico da template, Whitelisting ORM e Anti-SQLi
# ==============================================================================

def test_fr6_fr7_history_query_whitelisting_and_anti_sqli(make_client, test_db_session: Session) -> None:
    query_json = json.dumps(
        {
            "intent": "QUERY_HISTORY",
            "category": "Ristoranti",
            "date_from": "2026-12-01",
            "date_to": "2026-12-31",
            "participants": [],
            "custom_shares": [],
        }
    )
    sqli_json = json.dumps(
        {
            "intent": "QUERY_HISTORY",
            "target_description": "'; DROP TABLE transactions; --",
            "participants": [],
            "custom_shares": [],
        }
    )
    client, _ = make_client([query_json, sqli_json])
    user = _setup_user_with_tos(client)

    # Inserisce 2 spese confermate
    for desc, amt, cat in [("Pizza", "25.00", "Ristoranti"), ("Metro", "5.00", "Trasporti")]:
        client.post(
            "/api/transactions/confirm",
            json={
                "user_id": user["id"],
                "draft": {
                    "total_amount": amt,
                    "date": "2026-12-15",
                    "category": cat,
                    "description": desc,
                    "payer_id": user["id"],
                    "payer_name": "Tu",
                    "splits": [],
                    "unresolved_participants": [],
                },
            },
        )

    # Query legittima -> risposta deterministica da template
    resp = client.post(
        "/api/nl/parse",
        json={"user_id": user["id"], "text": "Quanto ho speso in Ristoranti a dicembre?"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["intent"] == "QUERY_HISTORY"
    assert "25,00 €" in data["reply_text"]
    assert len(data["matched_transactions"]) == 1

    # Tentativo di SQL Injection nel parametro testo -> trattato come stringa innocua via ORM
    sqli_resp = client.post(
        "/api/nl/parse",
        json={"user_id": user["id"], "text": "Cerca '; DROP TABLE transactions; --"},
    )
    assert sqli_resp.status_code == 200
    assert len(sqli_resp.json()["matched_transactions"]) == 0
    # La tabella transactions è integra con entrambe le spese ancora presenti
    assert len(client.get("/api/transactions", params={"user_id": user["id"]}).json()) == 2

    # Whitelisting stretto: qualunque chiave non ammessa viene bloccata con ValueError
    qb = QueryBuilder(AccountingEngine())
    with pytest.raises(ValueError, match="non autorizzati"):
        qb.execute_whitelisted_query(
            DatabaseRepository(test_db_session),
            user["id"],
            {"raw_sql": "1=1 OR DROP TABLE users"},
        )


# ==============================================================================
# FR9 — Gestione intenti fuori dominio (UNSUPPORTED_INTENT)
# ==============================================================================

def test_fr9_unsupported_intent_returns_helpful_fallback(make_client) -> None:
    unsupported_json = json.dumps(
        {
            "intent": "UNSUPPORTED_INTENT",
            "participants": [],
            "custom_shares": [],
        }
    )
    client, _ = make_client([unsupported_json])
    user = _setup_user_with_tos(client)

    resp = client.post(
        "/api/nl/parse",
        json={"user_id": user["id"], "text": "Scrivimi una ricetta per la carbonara"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["intent"] == "UNSUPPORTED_INTENT"
    assert body["fallback_message"] == FALLBACK_MESSAGE


# ==============================================================================
# FR10 — Budget mensili, esclusione outlier e alert predittivi
# ==============================================================================

def test_fr10_forecast_isolates_outliers_and_classifies_alerts() -> None:
    fe = ForecastEngine()

    # 3 spese ordinarie (~20€) + 1 evento straordinario (150€) -> 150€ isolato come outlier
    ordinary, outliers = fe.split_ordinary_and_outliers(
        [Decimal("18.00"), Decimal("20.00"), Decimal("22.00"), Decimal("150.00")]
    )
    assert outliers == [Decimal("150.00")]
    assert sum(ordinary) == Decimal("60.00")

    budget_ok = Budget(
        id="b1",
        user_id="u1",
        category="Ristoranti",
        monthly_limit=Decimal("300.00"),
        month=12,
        year=2026,
    )
    budget_exceeded = Budget(
        id="b2",
        user_id="u1",
        category="Abbonamenti",
        monthly_limit=Decimal("20.00"),
        month=12,
        year=2026,
    )

    txs = [
        Transaction(id="t1", user_id="u1", total_amount=Decimal("18.00"), date=dt.date(2026, 12, 3), category="Ristoranti", description="Pranzo", payer_id="u1"),
        Transaction(id="t2", user_id="u1", total_amount=Decimal("20.00"), date=dt.date(2026, 12, 8), category="Ristoranti", description="Pizza", payer_id="u1"),
        Transaction(id="t3", user_id="u1", total_amount=Decimal("22.00"), date=dt.date(2026, 12, 12), category="Ristoranti", description="Panino", payer_id="u1"),
        Transaction(id="t4", user_id="u1", total_amount=Decimal("150.00"), date=dt.date(2026, 12, 14), category="Ristoranti", description="Cena laurea", payer_id="u1"),
        Transaction(id="t5", user_id="u1", total_amount=Decimal("28.98"), date=dt.date(2026, 12, 5), category="Abbonamenti", description="Streaming", payer_id="u1"),
    ]

    # Al giorno 15/31: senza esclusione outlier la proiezione sarebbe (210/15)*31 = 434€ (>300€).
    # Isolando l'outlier da 150€, la proiezione è (60/15)*31 + 150 = 274€ (entro 300€ -> OK!).
    items = fe.evaluate_budgets(
        budgets=[budget_ok, budget_exceeded],
        transactions=txs,
        month=12,
        year=2026,
        reference_date=dt.date(2026, 12, 15),
    )

    rist = next(i for i in items if i.category == "Ristoranti")
    abb = next(i for i in items if i.category == "Abbonamenti")

    assert rist.outlier_count == 1
    assert rist.outlier_amount == Decimal("150.00")
    assert rist.projected_total == Decimal("274.00")
    assert rist.alert_level == "OK"

    assert abb.alert_level == "EXCEEDED"


# ==============================================================================
# FR11 — Modifica ed Eliminazione in Linguaggio Naturale con disambiguazione
# ==============================================================================

def test_fr11_nl_update_and_delete_disambiguation_flow(make_client) -> None:
    update_json = json.dumps(
        {
            "intent": "UPDATE_TRANSACTION",
            "target_description": "Pizza",
            "new_amount": 28.00,
            "participants": [],
            "custom_shares": [],
        }
    )
    delete_json = json.dumps(
        {
            "intent": "DELETE_TRANSACTION",
            "target_description": "Pizza serale",
            "participants": [],
            "custom_shares": [],
        }
    )
    client, _ = make_client([update_json, delete_json])
    user = _setup_user_with_tos(client)

    # Inserisce 2 spese con "Pizza" per testare la disambiguazione
    tx_ids = []
    for desc, amt in [("Pizza margherita", "15.00"), ("Pizza serale", "22.00")]:
        res = client.post(
            "/api/transactions/confirm",
            json={
                "user_id": user["id"],
                "draft": {
                    "total_amount": amt,
                    "date": "2026-12-20",
                    "category": "Ristoranti",
                    "description": desc,
                    "payer_id": user["id"],
                    "payer_name": "Tu",
                    "splits": [],
                    "unresolved_participants": [],
                },
            },
        ).json()
        tx_ids.append(res["id"])

    # UPDATE NL ambiguo -> restituisce entrambe le spese senza modificare ancora il DB
    upd_nl = client.post(
        "/api/nl/parse",
        json={"user_id": user["id"], "text": "Cambia la pizza a 28 euro"},
    ).json()
    assert upd_nl["intent"] == "UPDATE_TRANSACTION"
    assert len(upd_nl["matched_transactions"]) == 2
    assert Decimal(upd_nl["proposed_update"]["total_amount"]) == Decimal("28.00")

    # L'utente conferma la modifica sulla prima spesa tramite PATCH
    patched = client.patch(
        f"/api/transactions/{tx_ids[0]}",
        params={"user_id": user["id"]},
        json={"total_amount": "28.00"},
    )
    assert patched.status_code == 200
    assert Decimal(patched.json()["total_amount"]) == Decimal("28.00")

    # DELETE NL -> trova la spesa e richiede conferma esplicita (non elimina ancora nulla)
    del_nl = client.post(
        "/api/nl/parse",
        json={"user_id": user["id"], "text": "Elimina la pizza serale"},
    ).json()
    assert del_nl["intent"] == "DELETE_TRANSACTION"
    assert len(del_nl["matched_transactions"]) == 1
    assert len(client.get("/api/transactions", params={"user_id": user["id"]}).json()) == 2

    # Conferma eliminazione via DELETE
    del_res = client.delete(
        f"/api/transactions/{del_nl['matched_transactions'][0]['id']}",
        params={"user_id": user["id"]},
    )
    assert del_res.status_code == 204
    assert len(client.get("/api/transactions", params={"user_id": user["id"]}).json()) == 1

# ==============================================================================
# Nuove feature — Context Injection, Omonimia, Quote Fisse e Saldo Parziale FIFO
# ==============================================================================

def test_context_injection_passes_contacts_and_balances_to_llm(make_client) -> None:
    llm_json = json.dumps(
        {
            "intent": "INSERT_EXPENSE",
            "total_amount": 50.00,
            "date": "2026-12-28",
            "category": "Ristoranti",
            "description": "Cena con i genitori",
            "payer_name": "Tu",
            "participants": ["Maria Esposito", "Giuseppe Esposito"],
            "custom_shares": [],
        }
    )
    client, provider = make_client([llm_json])
    user = _setup_user_with_tos(client)

    client.post(
        "/api/contacts",
        params={"user_id": user["id"]},
        json={"display_name": "Maria Esposito", "alias": "mamma"},
    )
    client.post(
        "/api/contacts",
        params={"user_id": user["id"]},
        json={"display_name": "Giuseppe Esposito", "alias": "papà"},
    )
    marco = client.post(
        "/api/contacts",
        params={"user_id": user["id"]},
        json={"display_name": "Marco Rossi", "alias": "migliore amico"},
    ).json()

    # Crea un saldo aperto verso Marco Rossi per verificare l'iniezione dei saldi
    client.post(
        "/api/transactions/confirm",
        json={
            "user_id": user["id"],
            "draft": {
                "total_amount": "20.00",
                "date": "2026-12-20",
                "category": "Svago",
                "description": "Cinema con Marco",
                "payer_id": user["id"],
                "payer_name": "Tu",
                "splits": [
                    {"contact_uuid": None, "participant_name": "Tu", "share_amount": "10.00", "status": "SETTLED"},
                    {"contact_uuid": marco["uuid"], "participant_name": "Marco Rossi", "share_amount": "10.00", "status": "PENDING"},
                ],
                "unresolved_participants": [],
            },
        },
    )

    resp = client.post(
        "/api/nl/parse",
        json={"user_id": user["id"], "text": "Ho pagato 50 euro di cena con i miei genitori"},
    )
    assert resp.status_code == 200
    assert len(provider.prompts_received) == 1

    sent_prompt = provider.prompts_received[0]
    assert "Maria Esposito" in sent_prompt
    assert "mamma" in sent_prompt
    assert "Giuseppe Esposito" in sent_prompt
    assert "Marco Rossi" in sent_prompt

    draft = resp.json()["draft"]
    names = [s["participant_name"] for s in draft["splits"]]
    assert names == ["Tu", "Maria Esposito", "Giuseppe Esposito"]


def test_homonym_singular_creates_single_split_and_flags_ambiguity(make_client) -> None:
    llm_json = json.dumps(
        {
            "intent": "INSERT_EXPENSE",
            "total_amount": 30.00,
            "date": "2026-12-28",
            "category": "Altro",
            "description": "Prestito a Marco",
            "payer_name": "Tu",
            "participants": ["Tu", "Marco"],
            "custom_shares": [],
        }
    )
    client, _ = make_client([llm_json])
    user = _setup_user_with_tos(client)

    client.post(
        "/api/contacts",
        params={"user_id": user["id"]},
        json={"display_name": "Marco Rossi", "alias": "migliore amico"},
    )
    client.post(
        "/api/contacts",
        params={"user_id": user["id"]},
        json={"display_name": "Marco Bianchi", "alias": "amico"},
    )

    resp = client.post(
        "/api/nl/parse",
        json={"user_id": user["id"], "text": "Ho speso 30 euro con Marco"},
    )
    assert resp.status_code == 200
    draft = resp.json()["draft"]

    # Non deve espandere entrambi gli omonimi: 2 righe totali (Tu + 1 Marco)
    assert len(draft["splits"]) == 2
    assert "Marco" in draft["ambiguous_participants"]


def test_share_per_person_creates_custom_splits_for_group(make_client) -> None:
    llm_json = json.dumps(
        {
            "intent": "INSERT_EXPENSE",
            "total_amount": 40.00,
            "share_per_person": 5.00,
            "date": "2026-12-29",
            "category": "Ristoranti",
            "description": "Pizza con i fratelli",
            "payer_name": "Tu",
            "participants": ["Carlo Esposito", "Chiara Esposito", "Davide Conti"],
            "custom_shares": [],
        }
    )
    client, _ = make_client([llm_json])
    user = _setup_user_with_tos(client)

    for full_name, alias in [
        ("Carlo Esposito", "fratello"),
        ("Chiara Esposito", "sorella"),
        ("Davide Conti", "fratellastro"),
    ]:
        client.post(
            "/api/contacts",
            params={"user_id": user["id"]},
            json={"display_name": full_name, "alias": alias},
        )

    resp = client.post(
        "/api/nl/parse",
        json={"user_id": user["id"], "text": "Ho speso 40 euro con i miei fratelli, loro devono darmi 5 euro a testa"},
    )
    assert resp.status_code == 200
    draft = resp.json()["draft"]
    assert draft["split_mode"] == "CUSTOM"

    shares_by_name = {s["participant_name"]: Decimal(s["share_amount"]) for s in draft["splits"]}
    assert shares_by_name == {
        "Tu": Decimal("25.00"),
        "Carlo Esposito": Decimal("5.00"),
        "Chiara Esposito": Decimal("5.00"),
        "Davide Conti": Decimal("5.00"),
    }


def test_settle_balance_nl_and_fifo_partial_settlement_preserves_budgets(make_client) -> None:
    settle_json = json.dumps(
        {
            "intent": "SETTLE_BALANCE",
            "settlement_target": "Loris De Luca",
            "settlement_amount": 15.00,
            "participants": [],
            "custom_shares": [],
        }
    )
    client, _ = make_client([settle_json])
    user = _setup_user_with_tos(client)

    loris = client.post(
        "/api/contacts",
        params={"user_id": user["id"]},
        json={"display_name": "Loris De Luca", "alias": "coinquilino foggia"},
    ).json()

    # 2 spese aperte in mesi diversi: 10€ (Nov) + 20€ (Dic) = credito netto +30€
    for tx_date, desc, total, share in [
        ("2026-11-10", "Spesa novembre", "20.00", "10.00"),
        ("2026-12-10", "Bolletta dicembre", "40.00", "20.00"),
    ]:
        client.post(
            "/api/transactions/confirm",
            json={
                "user_id": user["id"],
                "draft": {
                    "total_amount": total,
                    "date": tx_date,
                    "category": "Casa e Bollette",
                    "description": desc,
                    "payer_id": user["id"],
                    "payer_name": "Tu",
                    "splits": [
                        {"contact_uuid": None, "participant_name": "Tu", "share_amount": share, "status": "SETTLED"},
                        {"contact_uuid": loris["uuid"], "participant_name": "Loris De Luca", "share_amount": share, "status": "PENDING"},
                    ],
                    "unresolved_participants": [],
                },
            },
        )

    # Step 1: /api/nl/parse propone la bozza di saldo senza modificare il DB
    nl_resp = client.post(
        "/api/nl/parse",
        json={"user_id": user["id"], "text": "Loris mi ha ridato 15 euro"},
    )
    assert nl_resp.status_code == 200
    body = nl_resp.json()
    assert body["intent"] == "SETTLE_BALANCE"
    assert body["settlement_draft"]["participant_name"] == "Loris De Luca"
    assert Decimal(body["settlement_draft"]["proposed_amount"]) == Decimal("15.00")

    # Step 2: Conferma saldo parziale di 15€ -> chiude la spesa di Nov (10€) e scala 5€ da Dic (restano 15€)
    settle_partial = client.post(
        "/api/balances/settle",
        json={"user_id": user["id"], "participant_name": "Loris De Luca", "amount": "15.00"},
    )
    assert settle_partial.status_code == 200
    assert Decimal(settle_partial.json()["remaining_net_balance"]) == Decimal("15.00")

    # Verifica che i totali storici delle 2 spese restino intatti (budget mensili preservati)
    txs = client.get("/api/transactions", params={"user_id": user["id"]}).json()
    tx_by_desc = {t["description"]: t for t in txs}
    assert Decimal(tx_by_desc["Spesa novembre"]["total_amount"]) == Decimal("20.00")
    assert Decimal(tx_by_desc["Bolletta dicembre"]["total_amount"]) == Decimal("40.00")

    # La quota di novembre di Loris deve risultare completamente SETTLED (FIFO)
    nov_loris = [s for s in tx_by_desc["Spesa novembre"]["splits"] if s["contact_uuid"] == loris["uuid"]]
    assert all(s["status"] == "SETTLED" for s in nov_loris)

    # Step 3: Saldo dei restanti 15€ azzera il saldo aperto
    settle_rest = client.post(
        "/api/balances/settle",
        json={"user_id": user["id"], "participant_name": "Loris De Luca", "amount": "15.00"},
    )
    assert settle_rest.status_code == 200
    assert Decimal(settle_rest.json()["remaining_net_balance"]) == Decimal("0.00")

    balances_final = client.get("/api/balances", params={"user_id": user["id"]}).json()
    assert all(b["participant_name"] != "Loris De Luca" for b in balances_final)
