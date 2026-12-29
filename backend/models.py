from datetime import date as DateType, datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Optional
import uuid

from sqlalchemy import (
    Date,
    DateTime,
    Enum as SAEnum,
    ForeignKey,
    Integer,
    Numeric,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.database import Base


def _generate_uuid() -> str:
    return str(uuid.uuid4())


# ==============================================================================
# Enumerazioni di Dominio (UML)
# ==============================================================================

class IntentType(str, Enum):
    INSERT_EXPENSE = "INSERT_EXPENSE"
    SETTLE_BALANCE = "SETTLE_BALANCE"
    QUERY_HISTORY = "QUERY_HISTORY"
    UPDATE_TRANSACTION = "UPDATE_TRANSACTION"
    DELETE_TRANSACTION = "DELETE_TRANSACTION"
    UNSUPPORTED_INTENT = "UNSUPPORTED_INTENT"


class TransactionStatus(str, Enum):
    DRAFT = "DRAFT"
    CONFIRMED = "CONFIRMED"
    DELETED = "DELETED"


class SplitStatus(str, Enum):
    PENDING = "PENDING"
    SETTLED = "SETTLED"


# ==============================================================================
# Entità Persistenti (SQLAlchemy ORM)
# ==============================================================================

class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_generate_uuid)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    tos_accepted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    # Associazioni 1 -> 0..*
    transactions: Mapped[list["Transaction"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )
    contacts: Mapped[list["Contact"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )
    budgets: Mapped[list["Budget"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )

    def accept_tos(self, timestamp: Optional[datetime] = None) -> None:
        """Registra l'accettazione esplicita dei Termini e Privacy (NFR2)."""
        self.tos_accepted_at = timestamp or datetime.now(timezone.utc)


class Contact(Base):
    __tablename__ = "contacts"

    uuid: Mapped[str] = mapped_column(String(36), primary_key=True, default=_generate_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    alias: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)

    user: Mapped["User"] = relationship(back_populates="contacts")
    splits: Mapped[list["Split"]] = relationship(back_populates="contact")

    def rename(self, new_name: str) -> None:
        """Aggiorna il nome visualizzato del contatto in rubrica (FR3)."""
        cleaned = new_name.strip()
        if not cleaned:
            raise ValueError("Il nome del contatto non può essere vuoto.")
        self.display_name = cleaned


class Transaction(Base):
    __tablename__ = "transactions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_generate_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Numeric(10, 2) evita errori di arrotondamento float (FR4, FR5, NFR3)
    total_amount: Mapped[Decimal] = mapped_column(Numeric(10, 2, asdecimal=True), nullable=False)
    date: Mapped[DateType] = mapped_column(Date, nullable=False, index=True)
    category: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    description: Mapped[str] = mapped_column(String(255), nullable=False)
    # payer_id può contenere User.id (se ha pagato l'utente) o Contact.uuid (se ha anticipato un contatto)
    payer_id: Mapped[str] = mapped_column(String(36), nullable=False)
    status: Mapped[TransactionStatus] = mapped_column(
        SAEnum(TransactionStatus, native_enum=False),
        default=TransactionStatus.DRAFT,
        nullable=False,
    )

    user: Mapped["User"] = relationship(back_populates="transactions")
    # Composizione 1 -> 0..*: se si elimina Transaction, si eliminano le sue Split
    splits: Mapped[list["Split"]] = relationship(
        back_populates="transaction",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    def confirm(self) -> None:
        """Conferma la bozza dopo validazione HITL (FR2)."""
        self.status = TransactionStatus.CONFIRMED

    def mark_deleted(self) -> None:
        """Marca la transazione come eliminata (FR11)."""
        self.status = TransactionStatus.DELETED


class Split(Base):
    __tablename__ = "splits"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_generate_uuid)
    transaction_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("transactions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Se contact_uuid è None, la quota appartiene all'utente proprietario (per garantire somma quote == totale)
    contact_uuid: Mapped[Optional[str]] = mapped_column(
        String(36), ForeignKey("contacts.uuid", ondelete="SET NULL"), nullable=True, index=True
    )
    participant_name: Mapped[str] = mapped_column(String(120), nullable=False)
    share_amount: Mapped[Decimal] = mapped_column(Numeric(10, 2, asdecimal=True), nullable=False)
    status: Mapped[SplitStatus] = mapped_column(
        SAEnum(SplitStatus, native_enum=False),
        default=SplitStatus.PENDING,
        nullable=False,
    )

    transaction: Mapped["Transaction"] = relationship(back_populates="splits")
    contact: Mapped[Optional["Contact"]] = relationship(back_populates="splits")

    def mark_settled(self) -> None:
        """Segna la quota come saldata."""
        self.status = SplitStatus.SETTLED

    @property
    def effective_participant_name(self) -> str:
        """Usa il nome aggiornato del contatto se esiste ancora, altrimenti lo snapshot."""
        if self.contact is not None:
            return self.contact.display_name
        return self.participant_name



class Budget(Base):
    __tablename__ = "budgets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_generate_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    category: Mapped[str] = mapped_column(String(80), nullable=False)
    monthly_limit: Mapped[Decimal] = mapped_column(Numeric(10, 2, asdecimal=True), nullable=False)
    month: Mapped[int] = mapped_column(Integer, nullable=False)
    year: Mapped[int] = mapped_column(Integer, nullable=False)

    user: Mapped["User"] = relationship(back_populates="budgets")

    def update_limit(self, new_limit: Decimal) -> None:
        """Aggiorna la soglia mensile di spesa per la categoria (FR10)."""
        if new_limit <= Decimal("0"):
            raise ValueError("Il limite mensile deve essere maggiore di zero.")
        self.monthly_limit = new_limit
