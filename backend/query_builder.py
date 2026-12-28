from decimal import Decimal
from typing import Any

from backend.accounting import AccountingEngine
from backend.models import Contact, Transaction
from backend.repository import DatabaseRepository
from backend.schemas import ParsedPayload

# Whitelist rigorosa degli unici filtri ammessi sul livello ORM (FR7 - anti SQL Injection)
ALLOWED_FILTER_KEYS: frozenset[str] = frozenset(
    {
        "category",
        "description_contains",
        "date_from",
        "date_to",
        "exact_date",
        "min_amount",
        "max_amount",
        "payer_id",
    }
)


def _format_eur(amount: Decimal) -> str:
    """Formatta un Decimal in valuta italiana (es. 125,50 €)."""
    return f"{amount.quantize(Decimal('0.01')):.2f}".replace(".", ",") + " €"


class QueryBuilder:
    """
    Traduce i parametri estratti dall'LLM in query ORM sicure e whitelisted (FR6, FR7)
    e formatta le risposte sullo storico tramite template deterministici (NFR3).
    """

    def __init__(self, accounting: AccountingEngine) -> None:
        self.accounting = accounting

    def build_safe_filters(
        self,
        payload: ParsedPayload,
        user_id: str,
        contacts: list[Contact],
    ) -> dict[str, Any]:
        """Estrae esclusivamente filtri presenti nella whitelist da un ParsedPayload."""
        filters: dict[str, Any] = {}

        if payload.category:
            filters["category"] = payload.category

        # Per UPDATE/DELETE/QUERY cerca nella descrizione usando target_description o description
        keyword = payload.target_description or payload.description
        if keyword:
            filters["description_contains"] = keyword

        if payload.date_from:
            filters["date_from"] = payload.date_from
        if payload.date_to:
            filters["date_to"] = payload.date_to
        if payload.date and not payload.date_from and not payload.date_to:
            filters["exact_date"] = payload.date

        if payload.payer_name:
            if payload.payer_name.strip().lower() in {"tu", "io", "me"}:
                filters["payer_id"] = user_id
            else:
                contact = self.accounting.resolve_contact(payload.payer_name, contacts)
                if contact is not None:
                    filters["payer_id"] = contact.uuid

        return filters

    def execute_whitelisted_query(
        self,
        repo: DatabaseRepository,
        user_id: str,
        filters: dict[str, Any],
    ) -> list[Transaction]:
        """
        Verifica che ogni chiave del dizionario filtri appartenga alla whitelist
        prima di delegare la query parametrizzata al DatabaseRepository (FR7).
        """
        invalid_keys = set(filters.keys()) - ALLOWED_FILTER_KEYS
        if invalid_keys:
            raise ValueError(
                f"Parametri di filtro non autorizzati bloccati dalla whitelist: {sorted(invalid_keys)}"
            )

        return repo.find_transactions_by_criteria(user_id=user_id, filters=filters)

    def format_history_reply(
        self, transactions: list[Transaction], filters: dict[str, Any]
    ) -> str:
        """
        Genera una risposta deterministica da template (zero calcoli LLM, FR6 / NFR3).
        """
        scope_parts: list[str] = []
        if filters.get("category"):
            scope_parts.append(f"categoria **{filters['category']}**")
        if filters.get("description_contains"):
            scope_parts.append(f"descrizione contenente **\"{filters['description_contains']}\"**")
        if filters.get("exact_date"):
            scope_parts.append(f"data **{filters['exact_date'].strftime('%d/%m/%Y')}**")
        elif filters.get("date_from") and filters.get("date_to"):
            scope_parts.append(
                f"periodo **{filters['date_from'].strftime('%d/%m/%Y')} – {filters['date_to'].strftime('%d/%m/%Y')}**"
            )
        elif filters.get("date_from"):
            scope_parts.append(f"dal **{filters['date_from'].strftime('%d/%m/%Y')}**")
        elif filters.get("date_to"):
            scope_parts.append(f"fino al **{filters['date_to'].strftime('%d/%m/%Y')}**")

        scope_label = " (" + ", ".join(scope_parts) + ")" if scope_parts else ""

        if not transactions:
            return f"Non risultano spese confermate{scope_label}."

        total = sum((tx.total_amount for tx in transactions), Decimal("0.00"))
        count = len(transactions)
        noun = "spesa" if count == 1 else "spese"

        lines = [
            f"Hai registrato **{count} {noun}**{scope_label} per un totale di **{_format_eur(total)}**."
        ]

        # Breakdown per categoria se sono presenti più categorie
        by_category: dict[str, Decimal] = {}
        for tx in transactions:
            by_category[tx.category] = by_category.get(tx.category, Decimal("0.00")) + tx.total_amount

        if len(by_category) > 1:
            lines.append("\nRiepilogo per categoria:")
            for cat, cat_total in sorted(by_category.items(), key=lambda x: x[1], reverse=True):
                lines.append(f"- **{cat}**: {_format_eur(cat_total)}")

        return "\n".join(lines)
