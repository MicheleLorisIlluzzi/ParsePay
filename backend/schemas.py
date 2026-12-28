import datetime as dt
from decimal import Decimal
from typing import Any, Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


from backend.models import IntentType, SplitStatus, TransactionStatus


DEFAULT_CATEGORIES: tuple[str, ...] = (
    "Alimentari",
    "Ristoranti",
    "Trasporti",
    "Casa e Bollette",
    "Svago",
    "Salute",
    "Shopping",
    "Istruzione",
    "Abbonamenti",
    "Altro",
)


# ==============================================================================
# Schemi per il Semantic Parser LLM (NFR4)
# ==============================================================================

class CustomShareInput(BaseModel):
    """Quota personalizzata esplicita estratta dalla frase utente (es. 'Marco 10€')."""
    participant_name: str = Field(..., min_length=1)
    amount: Decimal = Field(..., gt=Decimal("0"))


class ParsedPayload(BaseModel):
    """
    Contratto strutturato prodotto da NLParser e validato a runtime con Pydantic v2.
    Copre tutti gli intenti supportati da ParsePay (FR1, FR6, FR9, FR11).
    """
    intent: IntentType
    total_amount: Optional[Decimal] = Field(default=None, gt=Decimal("0"))
    date: Optional[dt.date] = None
    category: Optional[str] = None
    description: Optional[str] = None
    payer_name: Optional[str] = None
    participants: list[str] = Field(default_factory=list)
    custom_shares: list[CustomShareInput] = Field(default_factory=list)

    # Campi opzionali per interrogazione storico (FR6) e modifica/eliminazione NL (FR11)
    date_from: Optional[dt.date] = None
    date_to: Optional[dt.date] = None
    target_description: Optional[str] = None
    new_amount: Optional[Decimal] = Field(default=None, gt=Decimal("0"))
    new_category: Optional[str] = None

    @field_validator("description", "payer_name", "target_description")
    @classmethod
    def _strip_optional_strings(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        return cleaned if cleaned else None

    @field_validator("category", "new_category")
    @classmethod
    def _normalize_category(cls, v: Optional[str]) -> Optional[str]:
        if v is None or not v.strip():
            return None
        mapping = {c.lower(): c for c in DEFAULT_CATEGORIES}
        return mapping.get(v.strip().lower(), "Altro")


    @field_validator("participants")
    @classmethod
    def _clean_participants(cls, v: list[str]) -> list[str]:
        return [p.strip() for p in v if p and p.strip()]

    def validate_schema(self) -> bool:
        """
        Verifica la coerenza semantica del payload rispetto all'intento estratto.
        """
        if self.intent == IntentType.INSERT_EXPENSE:
            return self.total_amount is not None and self.total_amount > Decimal("0")
        return True


# ==============================================================================
# Schemi API REST (Utente, Rubrica, Transazioni, Quote, Budget)
# ==============================================================================

class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    email: str
    tos_accepted_at: Optional[dt.datetime] = None


class ContactCreate(BaseModel):
    display_name: str = Field(..., min_length=1, max_length=120)
    alias: Optional[str] = Field(default=None, max_length=120)


class ContactUpdate(BaseModel):
    display_name: str = Field(..., min_length=1, max_length=120)
    alias: Optional[str] = Field(default=None, max_length=120)


class ContactRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    uuid: str
    user_id: str
    display_name: str
    alias: Optional[str] = None


class SplitBase(BaseModel):
    contact_uuid: Optional[str] = None
    participant_name: str = Field(..., min_length=1, max_length=120)
    share_amount: Decimal = Field(..., ge=Decimal("0"))
    status: SplitStatus = SplitStatus.PENDING


class SplitRead(SplitBase):
    model_config = ConfigDict(from_attributes=True)

    id: str
    transaction_id: str

    @model_validator(mode="before")
    @classmethod
    def _resolve_contact_name(cls, data: Any) -> Any:
        if hasattr(data, "effective_participant_name"):
            return {
                "id": data.id,
                "transaction_id": data.transaction_id,
                "contact_uuid": data.contact_uuid,
                "participant_name": data.effective_participant_name,
                "share_amount": data.share_amount,
                "status": data.status,
            }
        return data



class TransactionDraft(BaseModel):
    """Bozza deterministica inviata alla card HITL prima della conferma (FR2)."""
    total_amount: Decimal = Field(..., gt=Decimal("0"))
    date: dt.date
    category: str = Field(..., min_length=1, max_length=80)
    description: str = Field(..., min_length=1, max_length=255)
    payer_id: str
    payer_name: str
    splits: list[SplitBase] = Field(default_factory=list)
    unresolved_participants: list[str] = Field(default_factory=list)


class TransactionUpdate(BaseModel):
    total_amount: Optional[Decimal] = Field(default=None, gt=Decimal("0"))
    date: Optional[dt.date] = None
    category: Optional[str] = Field(default=None, min_length=1, max_length=80)
    description: Optional[str] = Field(default=None, min_length=1, max_length=255)


class TransactionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    user_id: str
    total_amount: Decimal
    date: dt.date
    category: str
    description: str
    payer_id: str
    status: TransactionStatus
    splits: list[SplitRead] = Field(default_factory=list)


class BudgetUpsert(BaseModel):
    category: str = Field(..., min_length=1, max_length=80)
    monthly_limit: Decimal = Field(..., gt=Decimal("0"))
    month: int = Field(..., ge=1, le=12)
    year: int = Field(..., ge=2020, le=2100)


class BudgetRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    user_id: str
    category: str
    monthly_limit: Decimal
    month: int
    year: int


class NaturalInputRequest(BaseModel):
    user_id: str
    text: str = Field(..., min_length=1, max_length=1000)


class NaturalInputResponse(BaseModel):
    """Risposta unificata del controller per tutti gli intenti NL."""
    intent: IntentType
    draft: Optional[TransactionDraft] = None
    reply_text: Optional[str] = None
    matched_transactions: list[TransactionRead] = Field(default_factory=list)
    proposed_update: Optional[TransactionUpdate] = None
    fallback_message: Optional[str] = None
    latency_ms: int = 0
