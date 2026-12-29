from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Optional

from sqlalchemy import and_, select
from sqlalchemy.orm import Session, selectinload

from backend.models import (
    Budget,
    Contact,
    Split, 
    SplitStatus,
    Transaction,
    TransactionStatus,
    User,
)


class DatabaseRepository:
    """Incapsula tutta la persistenza SQLAlchemy ORM (SQLite dev / PostgreSQL prod)."""

    def __init__(self, db: Session) -> None:
        self.db = db

    # ------------------------------------------------------------------
    # Utenti (NFR2)
    # ------------------------------------------------------------------

    def get_user_by_id(self, user_id: str) -> Optional[User]:
        return self.db.get(User, user_id)

    def get_user_by_email(self, email: str) -> Optional[User]:
        stmt = select(User).where(User.email == email)
        return self.db.execute(stmt).scalar_one_or_none()

    def get_or_create_demo_user(self, email: str = "demo@parsepay.local") -> User:
        user = self.get_user_by_email(email)
        if user is None:
            user = User(email=email)
            self.db.add(user)
            self.db.commit()
            self.db.refresh(user)
        return user

    def accept_user_tos(self, user_id: str) -> User:
        user = self.get_user_by_id(user_id)
        if user is None:
            raise ValueError(f"Utente {user_id} non trovato.")
        user.accept_tos()
        self.db.commit()
        self.db.refresh(user)
        return user

    # ------------------------------------------------------------------
    # Rubrica Contatti UUID (FR3)
    # ------------------------------------------------------------------

    def find_contacts_by_user(self, user_id: str) -> list[Contact]:
        stmt = (
            select(Contact)
            .where(Contact.user_id == user_id)
            .order_by(Contact.display_name.asc())
        )
        return list(self.db.execute(stmt).scalars().all())

    def get_contact_by_uuid(self, contact_uuid: str, user_id: str) -> Optional[Contact]:
        stmt = select(Contact).where(
            and_(Contact.uuid == contact_uuid, Contact.user_id == user_id)
        )
        return self.db.execute(stmt).scalar_one_or_none()

    def create_contact(
        self, user_id: str, display_name: str, alias: Optional[str] = None
    ) -> Contact:
        contact = Contact(
            user_id=user_id,
            display_name=display_name.strip(),
            alias=alias.strip() if alias and alias.strip() else None,
        )
        self.db.add(contact)
        self.db.commit()
        self.db.refresh(contact)
        return contact

    def update_contact(
        self, contact_uuid: str, user_id: str, display_name: str, alias: Optional[str] = None
    ) -> Optional[Contact]:
        contact = self.get_contact_by_uuid(contact_uuid, user_id)
        if contact is None:
            return None
        contact.rename(display_name)
        contact.alias = alias.strip() if alias and alias.strip() else None
        self.db.commit()
        self.db.refresh(contact)
        return contact

    def delete_contact(self, contact_uuid: str, user_id: str) -> bool:
        contact = self.get_contact_by_uuid(contact_uuid, user_id)
        if contact is None:
            return False
        self.db.delete(contact)
        self.db.commit()
        return True

    # ------------------------------------------------------------------
    # Transazioni e Quote Condivise (FR1, FR2, FR4, FR5, FR7, FR11)
    # ------------------------------------------------------------------

    def save_transaction(self, tx: Transaction) -> Transaction:
        """Persiste una transazione confermata e tutte le sue quote (composizione)."""
        self.db.add(tx)
        self.db.commit()
        self.db.refresh(tx)
        # Ricarica esplicitamente le quote associate
        stmt = (
            select(Transaction)
            .options(selectinload(Transaction.splits).selectinload(Split.contact))
            .where(Transaction.id == tx.id)
        )
        return self.db.execute(stmt).scalar_one()

    def get_transaction_by_id(self, tx_id: str, user_id: str) -> Optional[Transaction]:
        stmt = (
            select(Transaction)
            .options(selectinload(Transaction.splits).selectinload(Split.contact))
            .where(and_(Transaction.id == tx_id, Transaction.user_id == user_id))
        )
        return self.db.execute(stmt).scalar_one_or_none()

    def find_transactions_by_criteria(
        self,
        user_id: str,
        filters: Optional[dict[str, Any]] = None,
        include_deleted: bool = False,
    ) -> list[Transaction]:
        """
        Esegue query esclusivamente parametrizzate via ORM sui soli filtri ammessi (FR7).
        """
        filters = filters or {}
        conditions = [Transaction.user_id == user_id]

        if not include_deleted:
            conditions.append(Transaction.status == TransactionStatus.CONFIRMED)

        if filters.get("category"):
            conditions.append(Transaction.category.ilike(f"%{filters['category']}%"))
        if filters.get("description_contains"):
            conditions.append(
                Transaction.description.ilike(f"%{filters['description_contains']}%")
            )
        if isinstance(filters.get("date_from"), date):
            conditions.append(Transaction.date >= filters["date_from"])
        if isinstance(filters.get("date_to"), date):
            conditions.append(Transaction.date <= filters["date_to"])
        if filters.get("exact_date") and isinstance(filters["exact_date"], date):
            conditions.append(Transaction.date == filters["exact_date"])
        if filters.get("min_amount") is not None:
            conditions.append(Transaction.total_amount >= Decimal(str(filters["min_amount"])))
        if filters.get("max_amount") is not None:
            conditions.append(Transaction.total_amount <= Decimal(str(filters["max_amount"])))
        if filters.get("payer_id"):
            conditions.append(Transaction.payer_id == filters["payer_id"])

        stmt = (
            select(Transaction)
            .options(selectinload(Transaction.splits).selectinload(Split.contact))
            .where(and_(*conditions))
            .order_by(Transaction.date.desc(), Transaction.id.desc())
        )
        return list(self.db.execute(stmt).scalars().all())

    def update_transaction(
        self,
        tx_id: str,
        user_id: str,
        total_amount: Optional[Decimal] = None,
        tx_date: Optional[date] = None,
        category: Optional[str] = None,
        description: Optional[str] = None,
    ) -> Optional[Transaction]:
        tx = self.get_transaction_by_id(tx_id, user_id)
        if tx is None or tx.status == TransactionStatus.DELETED:
            return None
        if total_amount is not None:
            tx.total_amount = total_amount
        if tx_date is not None:
            tx.date = tx_date
        if category is not None:
            tx.category = category.strip()
        if description is not None:
            tx.description = description.strip()
        self.db.commit()
        self.db.refresh(tx)
        return tx

    def delete_transaction(self, tx_id: str, user_id: str, hard_delete: bool = True) -> bool:
        """
        Elimina la transazione (e in cascata tutte le sue Split per composizione UML).
        """
        tx = self.get_transaction_by_id(tx_id, user_id)
        if tx is None:
            return False
        if hard_delete:
            self.db.delete(tx)
        else:
            tx.mark_deleted()
        self.db.commit()
        return True

    def settle_split(self, split_id: str, user_id: str) -> Optional[Split]:
        stmt = (
            select(Split)
            .join(Transaction)
            .where(and_(Split.id == split_id, Transaction.user_id == user_id))
        )
        split = self.db.execute(stmt).scalar_one_or_none()
        if split is None:
            return None
        split.mark_settled()
        self.db.commit()
        self.db.refresh(split)
        return split

    # ------------------------------------------------------------------
    # Budget Mensili (FR10)
    # ------------------------------------------------------------------

    def upsert_budget(
        self,
        user_id: str,
        category: str,
        monthly_limit: Decimal,
        month: int,
        year: int,
    ) -> Budget:
        stmt = select(Budget).where(
            and_(
                Budget.user_id == user_id,
                Budget.category.ilike(category.strip()),
                Budget.month == month,
                Budget.year == year,
            )
        )
        budget = self.db.execute(stmt).scalar_one_or_none()
        if budget is None:
            budget = Budget(
                user_id=user_id,
                category=category.strip(),
                monthly_limit=monthly_limit,
                month=month,
                year=year,
            )
            self.db.add(budget)
        else:
            budget.update_limit(monthly_limit)
        self.db.commit()
        self.db.refresh(budget)
        return budget

    def find_budgets_by_user(
        self, user_id: str, month: Optional[int] = None, year: Optional[int] = None
    ) -> list[Budget]:
        conditions = [Budget.user_id == user_id]
        if month is not None:
            conditions.append(Budget.month == month)
        if year is not None:
            conditions.append(Budget.year == year)
        stmt = select(Budget).where(and_(*conditions)).order_by(Budget.category.asc())
        return list(self.db.execute(stmt).scalars().all())

    def settle_balance_for_participant(
     self,
     user_id: str,
     participant_name: str,
     amount: Decimal,
 ) -> tuple[Decimal, Decimal, int]:
     """
     Salda totalmente o parzialmente il saldo aperto con un partecipante
     chiudendo le quote PENDING in ordine cronologico (FIFO).
     In caso di saldo parziale divide deterministicamente la quota interessata
     in una parte SETTLED e una parte PENDING residua, preservando
     l'invariante contabile (somma quote == totale transazione) senza alterare i budget.
     """
     two_places = Decimal("0.01")

     def to_cents(val: Decimal) -> int:
         return int((val * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))

     def from_cents(cents: int) -> Decimal:
         return (Decimal(cents) / Decimal(100)).quantize(two_places)

     target_norm = participant_name.strip().lower()
     txs = sorted(
         self.find_transactions_by_criteria(user_id=user_id),
         key=lambda t: (t.date, t.id),
     )

     credit_splits: list[tuple[Transaction, Split]] = []
     debit_splits: list[tuple[Transaction, Split]] = []

     for tx in txs:
         if not tx.splits:
             continue
         if tx.payer_id == user_id:
             for sp in tx.splits:
                 if (
                     sp.status == SplitStatus.PENDING
                     and sp.effective_participant_name.strip().lower() == target_norm
                 ):
                     credit_splits.append((tx, sp))
         else:
             payer_display = next(
                 (
                     s.effective_participant_name
                     for s in tx.splits
                     if s.contact_uuid == tx.payer_id
                 ),
                 "Contatto",
             )
             if payer_display.strip().lower() == target_norm:
                 for sp in tx.splits:
                     if (
                         sp.status == SplitStatus.PENDING
                         and sp.contact_uuid is None
                         and sp.participant_name == "Tu"
                     ):
                         debit_splits.append((tx, sp))

     credit_cents = sum(to_cents(sp.share_amount) for _, sp in credit_splits)
     debit_cents = sum(to_cents(sp.share_amount) for _, sp in debit_splits)
     net_cents = credit_cents - debit_cents

     if net_cents == 0:
         raise ValueError(f"Non risultano saldi aperti con {participant_name}.")

     amount_cents = to_cents(amount)
     if amount_cents <= 0:
         raise ValueError("L'importo da saldare deve essere maggiore di zero.")
     if amount_cents > abs(net_cents):
         raise ValueError(
             f"L'importo ({from_cents(amount_cents)} €) supera il saldo aperto "
             f"con {participant_name} ({from_cents(abs(net_cents))} €)."
         )

     if net_cents > 0:
         opposite_splits = debit_splits
         primary_splits = credit_splits
         target_primary_cents = debit_cents + amount_cents
         new_net_cents = net_cents - amount_cents
     else:
         opposite_splits = credit_splits
         primary_splits = debit_splits
         target_primary_cents = credit_cents + amount_cents
         new_net_cents = net_cents + amount_cents

     settled_count = 0
     for _, sp in opposite_splits:
         sp.status = SplitStatus.SETTLED
         settled_count += 1

     remaining_to_settle = target_primary_cents
     for tx, sp in primary_splits:
         if remaining_to_settle <= 0:
             break
         sp_cents = to_cents(sp.share_amount)
         if sp_cents <= remaining_to_settle:
             sp.status = SplitStatus.SETTLED
             remaining_to_settle -= sp_cents
             settled_count += 1
         else:
             leftover_cents = sp_cents - remaining_to_settle
             sp.share_amount = from_cents(leftover_cents)
             settled_part = Split(
                 transaction_id=tx.id,
                 contact_uuid=sp.contact_uuid,
                 participant_name=sp.participant_name,
                 share_amount=from_cents(remaining_to_settle),
                 status=SplitStatus.SETTLED,
             )
             self.db.add(settled_part)
             remaining_to_settle = 0
             settled_count += 1

     self.db.commit()
     return from_cents(amount_cents), from_cents(new_net_cents), settled_count

