import datetime as dt
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional

from backend.models import Contact, SplitStatus, Transaction
from backend.schemas import (
    DEFAULT_CATEGORIES,
    CustomShareInput,
    ParsedPayload,
    SplitBase,
    TransactionDraft,
)

USER_SELF_ALIASES = {"tu", "io", "me", "me stesso", "me stessa", "utente"}
TWO_PLACES = Decimal("0.01")


def _to_cents(amount: Decimal) -> int:
    """Converte un importo Decimal in centesimi interi esatti."""
    return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _from_cents(cents: int) -> Decimal:
    """Riconverte centesimi interi in Decimal con 2 cifre decimali."""
    return (Decimal(cents) / Decimal(100)).quantize(TWO_PLACES)


class AccountingEngine:
    """
    Motore contabile deterministico (FR3, FR4, FR5, NFR3).
    Esegue tutte le ripartizioni in aritmetica decimale esatta.
    """

    def resolve_contact(
        self, raw_name: str, contacts: list[Contact]
    ) -> Optional[Contact]:
        """
        Risolve un nome testuale contro la rubrica UUID dell'utente (FR3):
        1) corrispondenza esatta su display_name o alias (case-insensitive);
        2) corrispondenza univoca sul prefisso del nome (es. 'Marco' -> 'Marco Rossi'
           solo se esiste un unico contatto che inizia con 'Marco ').
        """
        target = raw_name.strip().lower()
        if not target:
            return None

        # 1) Match esatto su display_name o alias
        for contact in contacts:
            if contact.display_name.strip().lower() == target:
                return contact
            if contact.alias and contact.alias.strip().lower() == target:
                return contact

        # 2) Match univoco sul primo nome (evita ambiguità tra due 'Marco')
        prefix_matches = [
            c for c in contacts
            if c.display_name.strip().lower().startswith(f"{target} ")
        ]
        if len(prefix_matches) == 1:
            return prefix_matches[0]

        return None

    def _is_self(self, name: Optional[str]) -> bool:
        if not name:
            return True
        return name.strip().lower() in USER_SELF_ALIASES

    def calculate_equal_splits(
        self,
        total_amount: Decimal,
        participants: list[tuple[Optional[str], str]],
        payer_key: tuple[Optional[str], str],
    ) -> list[SplitBase]:
        """
        Divide total_amount in parti uguali tra i partecipanti (FR4, FR5).
        L'eventuale centesimo dispari (resto della divisione intera in centesimi)
        viene assegnato al pagatore, garantendo somma(quote) == total_amount.
        """
        if total_amount <= Decimal("0"):
            raise ValueError("L'importo totale deve essere maggiore di zero.")
        if not participants:
            return []

        total_cents = _to_cents(total_amount)
        base_cents, remainder_cents = divmod(total_cents, len(participants))

        # Individua l'indice del pagatore per assegnargli il resto (default: primo partecipante)
        payer_index = 0
        for idx, participant in enumerate(participants):
            if participant == payer_key:
                payer_index = idx
                break

        splits: list[SplitBase] = []
        for idx, (contact_uuid, display_name) in enumerate(participants):
            cents = base_cents + (remainder_cents if idx == payer_index else 0)
            is_payer = (contact_uuid, display_name) == payer_key
            splits.append(
                SplitBase(
                    contact_uuid=contact_uuid,
                    participant_name=display_name,
                    share_amount=_from_cents(cents),
                    status=SplitStatus.SETTLED if is_payer else SplitStatus.PENDING,
                )
            )
        return splits

    def calculate_custom_splits(
        self,
        total_amount: Decimal,
        participants: list[tuple[Optional[str], str]],
        custom_shares: list[CustomShareInput],
        contacts: list[Contact],
        payer_key: tuple[Optional[str], str],
    ) -> tuple[list[SplitBase], list[str]]:
        """
        Calcola quote personalizzate (FR4, FR5).
        Se l'utente specifica solo alcune quote esplicite (es. 'Marco 10€ su 30€'),
        distribuisce il residuo (20€) in parti uguali tra gli altri partecipanti.
        """
        total_cents = _to_cents(total_amount)
        unresolved: list[str] = []
        explicit_map: dict[tuple[Optional[str], str], int] = {}

        # Risolve i nomi presenti in custom_shares
        for item in custom_shares:
            key, is_unresolved = self._resolve_participant_key(item.participant_name, contacts)
            if is_unresolved:
                unresolved.append(item.participant_name)
            explicit_map[key] = explicit_map.get(key, 0) + _to_cents(item.amount)

        # Unisce i partecipanti espliciti e quelli della lista participants senza duplicati
        ordered_participants: list[tuple[Optional[str], str]] = []
        for key in list(participants) + list(explicit_map.keys()):
            if key not in ordered_participants:
                ordered_participants.append(key)

        explicit_sum = sum(explicit_map.values())
        remaining_participants = [p for p in ordered_participants if p not in explicit_map]

        if explicit_sum > total_cents:
            raise ValueError(
                f"La somma delle quote personalizzate ({_from_cents(explicit_sum)} €) "
                f"supera l'importo totale ({total_amount.quantize(TWO_PLACES)} €)."
            )

        remaining_cents = total_cents - explicit_sum
        if not remaining_participants and remaining_cents != 0:
            raise ValueError(
                f"La somma delle quote personalizzate ({_from_cents(explicit_sum)} €) "
                f"non coincide con il totale ({total_amount.quantize(TWO_PLACES)} €)."
            )

        # Distribuisce l'eventuale residuo tra i partecipanti senza quota esplicita
        rem_map: dict[tuple[Optional[str], str], int] = {}
        if remaining_participants:
            base_cents, extra_cents = divmod(remaining_cents, len(remaining_participants))
            rem_payer_idx = 0
            for idx, p in enumerate(remaining_participants):
                if p == payer_key:
                    rem_payer_idx = idx
                    break
            for idx, p in enumerate(remaining_participants):
                rem_map[p] = base_cents + (extra_cents if idx == rem_payer_idx else 0)

        splits: list[SplitBase] = []
        for contact_uuid, display_name in ordered_participants:
            key = (contact_uuid, display_name)
            cents = explicit_map.get(key, rem_map.get(key, 0))
            is_payer = key == payer_key
            splits.append(
                SplitBase(
                    contact_uuid=contact_uuid,
                    participant_name=display_name,
                    share_amount=_from_cents(cents),
                    status=SplitStatus.SETTLED if is_payer else SplitStatus.PENDING,
                )
            )

        return splits, unresolved

    def _resolve_participant_key(
        self, raw_name: str, contacts: list[Contact]
    ) -> tuple[tuple[Optional[str], str], bool]:
        if self._is_self(raw_name):
            return (None, "Tu"), False
        contact = self.resolve_contact(raw_name, contacts)
        if contact is not None:
            return (contact.uuid, contact.display_name), False
        return (None, raw_name.strip()), True

    def build_transaction_draft(
        self,
        payload: ParsedPayload,
        user_id: str,
        contacts: list[Contact],
        reference_date: Optional[dt.date] = None,
    ) -> TransactionDraft:
        """
        Trasforma un ParsedPayload validato in una TransactionDraft pronta
        per la revisione Human-in-the-Loop (FR2), senza scrivere sul database.
        """
        if payload.total_amount is None or payload.total_amount <= Decimal("0"):
            raise ValueError("Importo totale mancante o non valido nella frase.")

        total_amount = payload.total_amount.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
        tx_date = payload.date or reference_date or dt.date.today()
        category = payload.category if payload.category in DEFAULT_CATEGORIES else "Altro"
        description = payload.description or f"Spesa {category}"

        unresolved: list[str] = []

        # Risoluzione del pagatore
        if self._is_self(payload.payer_name):
            payer_id = user_id
            payer_name = "Tu"
            payer_key: tuple[Optional[str], str] = (None, "Tu")
        else:
            assert payload.payer_name is not None
            payer_contact = self.resolve_contact(payload.payer_name, contacts)
            if payer_contact is not None:
                payer_id = payer_contact.uuid
                payer_name = payer_contact.display_name
                payer_key = (payer_contact.uuid, payer_contact.display_name)
            else:
                # Fallback sicuro: assegna provvisoriamente a user_id e segnala nella card HITL
                payer_id = user_id
                payer_name = payload.payer_name.strip()
                payer_key = (None, payer_name)
                unresolved.append(payer_name)

        # Risoluzione partecipanti (rimuove duplicati preservando l'ordine)
        resolved_participants: list[tuple[Optional[str], str]] = []
        for raw_p in payload.participants:
            key, is_unresolved = self._resolve_participant_key(raw_p, contacts)
            if is_unresolved and raw_p.strip() not in unresolved:
                unresolved.append(raw_p.strip())
            if key not in resolved_participants:
                resolved_participants.append(key)

        # Calcolo quote (solo se è una spesa condivisa)
        splits: list[SplitBase] = []
        if payload.custom_shares:
            splits, custom_unresolved = self.calculate_custom_splits(
                total_amount=total_amount,
                participants=resolved_participants,
                custom_shares=payload.custom_shares,
                contacts=contacts,
                payer_key=payer_key,
            )
            for name in custom_unresolved:
                if name not in unresolved:
                    unresolved.append(name)
        elif len(resolved_participants) > 1 or (
            len(resolved_participants) == 1 and resolved_participants[0] != (None, "Tu")
        ):
            # Se l'utente ha menzionato solo l'amico ("con Marco"), include anche "Tu"
            if len(resolved_participants) == 1 and payer_key == (None, "Tu"):
                resolved_participants.insert(0, (None, "Tu"))
            splits = self.calculate_equal_splits(
                total_amount=total_amount,
                participants=resolved_participants,
                payer_key=payer_key,
            )

        return TransactionDraft(
            total_amount=total_amount,
            date=tx_date,
            category=category,
            description=description,
            payer_id=payer_id,
            payer_name=payer_name,
            splits=splits,
            unresolved_participants=unresolved,
        )

    def calculate_balances(
        self, user_id: str, transactions: list[Transaction]
    ) -> list[dict[str, str]]:
        """
        Calcola il saldo netto aperto (quote PENDING) rispetto a ciascun partecipante:
        - valore > 0: il contatto ti deve soldi (hai pagato tu la spesa);
        - valore < 0: devi soldi al contatto (ha anticipato il contatto).
        """
        balances: dict[str, Decimal] = {}

        for tx in transactions:
            if not tx.splits:
                continue

            if tx.payer_id == user_id:
                # Hai pagato tu: ogni quota PENDING non tua è un credito verso quel contatto
                for split in tx.splits:
                    if split.status == SplitStatus.PENDING and split.effective_participant_name != "Tu":
                        name = split.effective_participant_name
                        balances[name] = balances.get(name, Decimal("0.00")) + split.share_amount
            else:
                # Ha pagato un contatto: la tua quota PENDING è un debito verso il pagatore
                payer_display = next(
                    (
                        s.effective_participant_name
                        for s in tx.splits
                        if s.contact_uuid == tx.payer_id
                    ),
                    "Contatto",
                )
                for split in tx.splits:
                    if split.status == SplitStatus.PENDING and split.contact_uuid is None and split.participant_name == "Tu":
                        balances[payer_display] = (
                            balances.get(payer_display, Decimal("0.00")) - split.share_amount
                        )

        return [
            {
                "participant_name": name,
                "net_balance": f"{amount.quantize(TWO_PLACES)}",
            }
            for name, amount in sorted(balances.items())
            if amount != Decimal("0.00")
        ]
