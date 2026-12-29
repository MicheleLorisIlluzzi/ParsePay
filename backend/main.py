from contextlib import asynccontextmanager
import datetime as dt
from decimal import Decimal
import time
from typing import Any, Optional

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.accounting import AccountingEngine
from backend.database import get_db, init_db
from backend.forecast import BudgetForecastItem, ForecastEngine
from backend.llm_provider import GeminiAdapter, LLMProviderError
from backend.models import IntentType, Split, Transaction, Contact
from backend.nl_parser import FALLBACK_MESSAGE, NLParser, NLParserError
from backend.query_builder import QueryBuilder
from backend.repository import DatabaseRepository
from backend.schemas import (
    DEFAULT_CATEGORIES,
    BudgetRead,
    BudgetUpsert,
    ContactCreate,
    ContactRead,
    ContactUpdate,
    NaturalInputRequest,
    NaturalInputResponse,
    SplitRead,
    SettleBalanceRequest,
    SettleBalanceResponse,
    TransactionDraft,
    TransactionRead,
    TransactionUpdate,
    UserRead,
)


# ==============================================================================
# Dependency Injection & Lifespan
# ==============================================================================

_cached_parser: Optional[NLParser] = None


def get_nl_parser() -> NLParser:
    """
    Inizializzazione lazy di NLParser + GeminiAdapter.
    Separata in una dipendenza FastAPI così i test automatici possono iniettare
    un provider mock tramite app.dependency_overrides senza chiamare internet.
    """
    global _cached_parser
    if _cached_parser is None:
        _cached_parser = NLParser(provider=GeminiAdapter(), max_retries=2)
    return _cached_parser


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="ParsePay API",
    version="1.0.0",
    description="Backend deterministico + Semantic Parser LLM per ParsePay.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ConfirmTransactionRequest(BaseModel):
    user_id: str
    draft: TransactionDraft


# ==============================================================================
# TransactionController (orchestratore dei flussi UML)
# ==============================================================================

def _build_user_context(
    contacts: list[Contact], balances: list[dict[str, Any]]
) -> str:
    bal_map = {str(b["participant_name"]): Decimal(str(b["net_balance"])) for b in balances}
    lines: list[str] = []
    seen: set[str] = set()

    for c in contacts:
        seen.add(c.display_name)
        alias_part = f" (ruolo/nome breve: {c.alias})" if c.alias else ""
        bal = bal_map.get(c.display_name)
        if bal is not None and bal > 0:
            bal_part = f" — saldo aperto: ti deve {bal:.2f} €"
        elif bal is not None and bal < 0:
            bal_part = f" — saldo aperto: gli devi {abs(bal):.2f} €"
        else:
            bal_part = " — saldo: in pari"
        lines.append(f"- {c.display_name}{alias_part}{bal_part}")

    for name, bal in bal_map.items():
        if name not in seen:
            bal_part = (
                f"ti deve {bal:.2f} €" if bal > 0 else f"gli devi {abs(bal):.2f} €"
            )
            lines.append(f"- {name} (occasionale) — saldo aperto: {bal_part}")

    if not lines:
        return "Nessun contatto in rubrica e nessun saldo aperto."
    return "\n".join(lines)


class TransactionController:
    """Orchestra NLParser, AccountingEngine, QueryBuilder e DatabaseRepository."""

    def __init__(
        self,
        repo: DatabaseRepository,
        parser: NLParser,
    ) -> None:
        self.repo = repo
        self.parser = parser
        self.accounting = AccountingEngine()
        self.query_builder = QueryBuilder(accounting=self.accounting)
        self.forecast = ForecastEngine()

    def handle_natural_input(self, req: NaturalInputRequest) -> NaturalInputResponse:
        t0 = time.perf_counter()

        user = self.repo.get_user_by_id(req.user_id)
        if user is None:
            raise HTTPException(status_code=404, detail="Utente non trovato.")
        if user.tos_accepted_at is None:
            raise HTTPException(
                status_code=403,
                detail="È necessario accettare l'informativa Privacy/ToS prima di usare ParsePay (NFR2).",
            )

        contacts = self.repo.find_contacts_by_user(req.user_id)
        all_txs = self.repo.find_transactions_by_criteria(user_id=req.user_id)
        balances = self.accounting.calculate_balances(user_id=req.user_id, transactions=all_txs)
        user_context = _build_user_context(contacts, balances)

        try:
            payload = self.parser.parse(req.text)
        except LLMProviderError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        except NLParserError:
            elapsed = int((time.perf_counter() - t0) * 1000)
            return NaturalInputResponse(
                intent=IntentType.UNSUPPORTED_INTENT,
                fallback_message=(
                    "Non sono riuscito a interpretare chiaramente la richiesta. "
                    "Prova a indicare almeno importo e descrizione della spesa."
                ),
                latency_ms=elapsed,
            )

        elapsed = int((time.perf_counter() - t0) * 1000)

        # 1) Inserimento spesa -> genera SOLO bozza HITL (FR1, FR2)
        if payload.intent == IntentType.INSERT_EXPENSE:

            try:
                draft = self.accounting.build_transaction_draft(
                    payload=payload,
                    user_id=req.user_id,
                    contacts=contacts,
                )
            except ValueError as exc:
                return NaturalInputResponse(
                    intent=IntentType.UNSUPPORTED_INTENT,
                    fallback_message=f"Errore di coerenza contabile: {exc}",
                    latency_ms=elapsed,
                )
            return NaturalInputResponse(
                intent=IntentType.INSERT_EXPENSE,
                draft=draft,
                latency_ms=elapsed,
            )

        # 1b) Saldo totale o parziale -> genera bozza HITL senza modificare il DB
        if payload.intent == IntentType.SETTLE_BALANCE:
            settlement_draft, note = self.accounting.build_settlement_draft(
                payload=payload,
                contacts=contacts,
                balances=balances,
            )
            return NaturalInputResponse(
                intent=IntentType.SETTLE_BALANCE,
                settlement_draft=settlement_draft,
                reply_text=note,
                latency_ms=elapsed,
            )

        
        # 2) Interrogazione storico -> query ORM whitelisted + template (FR6, FR7)
        if payload.intent == IntentType.QUERY_HISTORY:
            filters = self.query_builder.build_safe_filters(payload, req.user_id, contacts)
            txs = self.query_builder.execute_whitelisted_query(self.repo, req.user_id, filters)
            reply = self.query_builder.format_history_reply(txs, filters)
            return NaturalInputResponse(
                intent=IntentType.QUERY_HISTORY,
                reply_text=reply,
                matched_transactions=[TransactionRead.model_validate(tx) for tx in txs],
                latency_ms=elapsed,
            )

        # 3) Modifica NL -> cerca candidati e restituisce proposta per conferma/disambiguazione (FR11)
        if payload.intent == IntentType.UPDATE_TRANSACTION:
            filters = self.query_builder.build_safe_filters(payload, req.user_id, contacts)
            txs = self.query_builder.execute_whitelisted_query(self.repo, req.user_id, filters)
            proposed = TransactionUpdate(
                total_amount=payload.new_amount,
                category=payload.new_category,
            )
            if not txs:
                msg = "Non ho trovato alcuna spesa corrispondente da modificare."
            elif len(txs) == 1:
                msg = "Ho trovato 1 spesa corrispondente. Conferma la modifica prima di salvare."
            else:
                msg = f"Ho trovato {len(txs)} spese corrispondenti: seleziona quale vuoi modificare."
            return NaturalInputResponse(
                intent=IntentType.UPDATE_TRANSACTION,
                reply_text=msg,
                matched_transactions=[TransactionRead.model_validate(tx) for tx in txs],
                proposed_update=proposed,
                latency_ms=elapsed,
            )

        # 4) Eliminazione NL -> cerca candidati e richiede conferma esplicita (FR11)
        if payload.intent == IntentType.DELETE_TRANSACTION:
            filters = self.query_builder.build_safe_filters(payload, req.user_id, contacts)
            txs = self.query_builder.execute_whitelisted_query(self.repo, req.user_id, filters)
            if not txs:
                msg = "Non ho trovato alcuna spesa corrispondente da eliminare."
            elif len(txs) == 1:
                msg = "Ho trovato 1 spesa corrispondente. Conferma se desideri eliminarla definitivamente."
            else:
                msg = f"Ho trovato {len(txs)} spese corrispondenti: seleziona quale vuoi eliminare."
            return NaturalInputResponse(
                intent=IntentType.DELETE_TRANSACTION,
                reply_text=msg,
                matched_transactions=[TransactionRead.model_validate(tx) for tx in txs],
                latency_ms=elapsed,
            )

        # 5) Intento fuori dominio -> fallback informativo (FR9)
        return NaturalInputResponse(
            intent=IntentType.UNSUPPORTED_INTENT,
            fallback_message=FALLBACK_MESSAGE,
            latency_ms=elapsed,
        )


# ==============================================================================
# Endpoint REST
# ==============================================================================

@app.get("/health")
def health_check() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/categories")
def list_categories() -> list[str]:
    return list(DEFAULT_CATEGORIES)


@app.get("/api/user/demo", response_model=UserRead)
def get_demo_user(db: Session = Depends(get_db)) -> UserRead:
    repo = DatabaseRepository(db)
    user = repo.get_or_create_demo_user()
    return UserRead.model_validate(user)


@app.post("/api/users/{user_id}/accept-tos", response_model=UserRead)
def accept_tos(user_id: str, db: Session = Depends(get_db)) -> UserRead:
    repo = DatabaseRepository(db)
    try:
        user = repo.accept_user_tos(user_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return UserRead.model_validate(user)


@app.post("/api/nl/parse", response_model=NaturalInputResponse)
def parse_natural_input(
    req: NaturalInputRequest,
    db: Session = Depends(get_db),
    parser: NLParser = Depends(get_nl_parser),
) -> NaturalInputResponse:
    controller = TransactionController(repo=DatabaseRepository(db), parser=parser)
    return controller.handle_natural_input(req)


@app.post("/api/transactions/confirm", response_model=TransactionRead, status_code=201)
def confirm_transaction(
    req: ConfirmTransactionRequest,
    db: Session = Depends(get_db),
) -> TransactionRead:
    repo = DatabaseRepository(db)
    user = repo.get_user_by_id(req.user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="Utente non trovato.")

    draft = req.draft
    # Verifica deterministica della quadratura contabile prima della persistenza (FR4, FR5)
    if draft.splits:
        splits_sum = sum((s.share_amount for s in draft.splits), Decimal("0.00"))
        if splits_sum.quantize(Decimal("0.01")) != draft.total_amount.quantize(Decimal("0.01")):
            raise HTTPException(
                status_code=400,
                detail=(
                    f"La somma delle quote ({splits_sum:.2f} €) non coincide con "
                    f"l'importo totale ({draft.total_amount:.2f} €)."
                ),
            )

    tx = Transaction(
        user_id=req.user_id,
        total_amount=draft.total_amount.quantize(Decimal("0.01")),
        date=draft.date,
        category=draft.category,
        description=draft.description,
        payer_id=draft.payer_id,
        splits=[
            Split(
                contact_uuid=s.contact_uuid,
                participant_name=s.participant_name,
                share_amount=s.share_amount.quantize(Decimal("0.01")),
                status=s.status,
            )
            for s in draft.splits
        ],
    )
    tx.confirm()
    saved = repo.save_transaction(tx)
    return TransactionRead.model_validate(saved)


@app.get("/api/transactions", response_model=list[TransactionRead])
def list_transactions(
    user_id: str = Query(...),
    category: Optional[str] = Query(default=None),
    date_from: Optional[dt.date] = Query(default=None),
    date_to: Optional[dt.date] = Query(default=None),
    db: Session = Depends(get_db),
) -> list[TransactionRead]:
    repo = DatabaseRepository(db)
    filters = {}
    if category:
        filters["category"] = category
    if date_from:
        filters["date_from"] = date_from
    if date_to:
        filters["date_to"] = date_to
    txs = repo.find_transactions_by_criteria(user_id=user_id, filters=filters)
    return [TransactionRead.model_validate(tx) for tx in txs]


@app.patch("/api/transactions/{tx_id}", response_model=TransactionRead)
def update_transaction(
    tx_id: str,
    payload: TransactionUpdate,
    user_id: str = Query(...),
    db: Session = Depends(get_db),
) -> TransactionRead:
    repo = DatabaseRepository(db)
    updated = repo.update_transaction(
        tx_id=tx_id,
        user_id=user_id,
        total_amount=payload.total_amount,
        tx_date=payload.date,
        category=payload.category,
        description=payload.description,
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="Transazione non trovata.")
    return TransactionRead.model_validate(updated)


@app.delete("/api/transactions/{tx_id}", status_code=204)
def delete_transaction(
    tx_id: str,
    user_id: str = Query(...),
    db: Session = Depends(get_db),
) -> None:
    repo = DatabaseRepository(db)
    deleted = repo.delete_transaction(tx_id=tx_id, user_id=user_id, hard_delete=True)
    if not deleted:
        raise HTTPException(status_code=404, detail="Transazione non trovata.")


@app.post("/api/splits/{split_id}/settle", response_model=SplitRead)
def settle_split(
    split_id: str,
    user_id: str = Query(...),
    db: Session = Depends(get_db),
) -> SplitRead:
    repo = DatabaseRepository(db)
    split = repo.settle_split(split_id=split_id, user_id=user_id)
    if split is None:
        raise HTTPException(status_code=404, detail="Quota non trovata.")
    return SplitRead.model_validate(split)


@app.get("/api/balances")
def get_balances(
    user_id: str = Query(...),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    repo = DatabaseRepository(db)
    txs = repo.find_transactions_by_criteria(user_id=user_id)
    return AccountingEngine().calculate_balances(user_id=user_id, transactions=txs)

@app.post("/api/balances/settle", response_model=SettleBalanceResponse)
def settle_balance(
    req: SettleBalanceRequest,
    db: Session = Depends(get_db),
) -> SettleBalanceResponse:
    repo = DatabaseRepository(db)
    try:
        settled_amt, rem_bal, count = repo.settle_balance_for_participant(
            user_id=req.user_id,
            participant_name=req.participant_name,
            amount=req.amount,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return SettleBalanceResponse(
        participant_name=req.participant_name,
        settled_amount=settled_amt,
        remaining_net_balance=rem_bal,
        settled_splits_count=count,
    )


# --- Rubrica Contatti UUID (FR3) ---

@app.get("/api/contacts", response_model=list[ContactRead])
def list_contacts(
    user_id: str = Query(...),
    db: Session = Depends(get_db),
) -> list[ContactRead]:
    repo = DatabaseRepository(db)
    return [ContactRead.model_validate(c) for c in repo.find_contacts_by_user(user_id)]


@app.post("/api/contacts", response_model=ContactRead, status_code=201)
def create_contact(
    payload: ContactCreate,
    user_id: str = Query(...),
    db: Session = Depends(get_db),
) -> ContactRead:
    repo = DatabaseRepository(db)
    contact = repo.create_contact(
        user_id=user_id,
        display_name=payload.display_name,
        alias=payload.alias,
    )
    return ContactRead.model_validate(contact)


@app.patch("/api/contacts/{contact_uuid}", response_model=ContactRead)
def update_contact(
    contact_uuid: str,
    payload: ContactUpdate,
    user_id: str = Query(...),
    db: Session = Depends(get_db),
) -> ContactRead:
    repo = DatabaseRepository(db)
    updated = repo.update_contact(
        contact_uuid=contact_uuid,
        user_id=user_id,
        display_name=payload.display_name,
        alias=payload.alias,
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="Contatto non trovato.")
    return ContactRead.model_validate(updated)


@app.delete("/api/contacts/{contact_uuid}", status_code=204)
def delete_contact(
    contact_uuid: str,
    user_id: str = Query(...),
    db: Session = Depends(get_db),
) -> None:
    repo = DatabaseRepository(db)
    deleted = repo.delete_contact(contact_uuid=contact_uuid, user_id=user_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Contatto non trovato.")


# --- Budget e Previsione Outlier (FR10) ---

@app.get("/api/budgets", response_model=list[BudgetRead])
def list_budgets(
    user_id: str = Query(...),
    month: Optional[int] = Query(default=None, ge=1, le=12),
    year: Optional[int] = Query(default=None, ge=2020, le=2100),
    db: Session = Depends(get_db),
) -> list[BudgetRead]:
    repo = DatabaseRepository(db)
    budgets = repo.find_budgets_by_user(user_id=user_id, month=month, year=year)
    return [BudgetRead.model_validate(b) for b in budgets]


@app.post("/api/budgets", response_model=BudgetRead, status_code=201)
def upsert_budget(
    payload: BudgetUpsert,
    user_id: str = Query(...),
    db: Session = Depends(get_db),
) -> BudgetRead:
    repo = DatabaseRepository(db)
    budget = repo.upsert_budget(
        user_id=user_id,
        category=payload.category,
        monthly_limit=payload.monthly_limit,
        month=payload.month,
        year=payload.year,
    )
    return BudgetRead.model_validate(budget)


@app.get("/api/forecast", response_model=list[BudgetForecastItem])
def get_forecast(
    user_id: str = Query(...),
    month: int = Query(..., ge=1, le=12),
    year: int = Query(..., ge=2020, le=2100),
    db: Session = Depends(get_db),
) -> list[BudgetForecastItem]:
    repo = DatabaseRepository(db)
    budgets = repo.find_budgets_by_user(user_id=user_id, month=month, year=year)
    txs = repo.find_transactions_by_criteria(user_id=user_id)
    return ForecastEngine().evaluate_budgets(
        budgets=budgets,
        transactions=txs,
        month=month,
        year=year,
    )
