import datetime as dt
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Optional

from backend.models import Contact, SplitStatus, Transaction
from backend.schemas import (
    DEFAULT_CATEGORIES,
    CustomShareInput,
    ParsedPayload,
    SettlementDraft,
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

    @staticmethod
    def _strip_italian_article(raw: str) -> str:
        text = " ".join(raw.strip().lower().split())
        prefixes = (
            "i miei ", "le mie ", "il mio ", "la mia ",
            "miei ", "mie ", "mio ", "mia ",
            "gli ", "il ", "la ", "lo ", "i ", "le ",
        )
        for pref in prefixes:
            if text.startswith(pref):
                return text[len(pref):].strip()
        return text

    @staticmethod
    def _alias_variants(term: str) -> set[str]:
        """Genera varianti singolare/plurale italiane (es. 'coinquilini' -> 'coinquilino')."""
        variants = {term}
        if len(term) > 3:
            if term.endswith("i"):
                variants.add(term[:-1] + "o")
                variants.add(term[:-1] + "e")
                variants.add(term[:-1] + "a")
            elif term.endswith("e"):
                variants.add(term[:-1] + "a")
        return variants

    def resolve_contact(
        self, raw_name: str, contacts: list[Contact]
    ) -> Optional[Contact]:
        """Restituisce la prima corrispondenza trovata su nome esatto, alias o primo nome."""
        target = self._strip_italian_article(raw_name)
        if not target:
            return None

        for contact in contacts:
            if contact.display_name.strip().lower() == target:
                return contact
            if contact.alias and contact.alias.strip().lower() == target:
                return contact

        for contact in contacts:
            if contact.display_name.strip().lower().startswith(f"{target} "):
                return contact

        return None

    def _is_self(self, name: Optional[str]) -> bool:
        if not name:
            return True
        return name.strip().lower() in USER_SELF_ALIASES

    def _resolve_participant_entries(
        self, raw_name: str, contacts: list[Contact]
    ) -> tuple[list[tuple[Optional[str], str]], list[str], list[str]]:
        """
        Risolve un partecipante singolo o un gruppo/ruolo.
        Restituisce (entries, unresolved_names, ambiguous_names).
        In caso di omonimia al singolare mantiene UNA sola voce e segnala l'ambiguità.
        """
        if self._is_self(raw_name):
            return [(None, "Tu")], [], []

        cleaned = self._strip_italian_article(raw_name)
        if not cleaned:
            return [], [], []

        # 1) Match su nome completo esatto
        exact_name_matches = [
            c for c in contacts if c.display_name.strip().lower() == cleaned
        ]
        if exact_name_matches:
            ambiguous = [raw_name.strip()] if len(exact_name_matches) > 1 else []
            return [(exact_name_matches[0].uuid, exact_name_matches[0].display_name)], [], ambiguous

        # 2) Match su soprannome/ruolo (anche plurale fallback es. 'coinquilini' -> 'coinquilino')
        variants = self._alias_variants(cleaned)
        alias_matches = [
            c for c in contacts
            if c.alias and c.alias.strip().lower() in variants
        ]
        if alias_matches:
            exact_alias = [
                c for c in alias_matches if c.alias and c.alias.strip().lower() == cleaned
            ]
            if not exact_alias:
                # Variante plurale: espande tutti i contatti del gruppo
                return [(c.uuid, c.display_name) for c in alias_matches], [], []
            ambiguous = [raw_name.strip()] if len(exact_alias) > 1 else []
            return [(exact_alias[0].uuid, exact_alias[0].display_name)], [], ambiguous

        # 3) Match sul prefisso del nome (es. 'Marco' -> 'Marco Rossi', 'Marco Bianchi')
        prefix_matches = [
            c for c in contacts if c.display_name.strip().lower().startswith(f"{cleaned} ")
        ]
        if prefix_matches:
            ambiguous = [raw_name.strip()] if len(prefix_matches) > 1 else []
            return [(prefix_matches[0].uuid, prefix_matches[0].display_name)], [], ambiguous

        return [(None, raw_name.strip())], [raw_name.strip()], []


    def _resolve_participant_key(
        self, raw_name: str, contacts: list[Contact]
    ) -> tuple[tuple[Optional[str], str], bool]:
        if self._is_self(raw_name):
            return (None, "Tu"), False
        contact = self.resolve_contact(raw_name, contacts)
        if contact is not None:
            return (contact.uuid, contact.display_name), False
        return (None, raw_name.strip()), True

    def calculate_equal_splits(
        self,
        total_amount: Decimal,
        participants: list[tuple[Optional[str], str]],
        payer_key: tuple[Optional[str], str],
    ) -> list[SplitBase]:
        """
        Divide total_amount in parti uguali tra i partecipanti (FR4, FR5).
        L'eventuale centesimo dispari viene assegnato al pagatore.
        """
        if total_amount <= Decimal("0"):
            raise ValueError("L'importo totale deve essere maggiore di zero.")
        if not participants:
            return []

        total_cents = _to_cents(total_amount)
        base_cents, remainder_cents = divmod(total_cents, len(participants))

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
        ambiguous_out: Optional[list[str]] = None,
    ) -> tuple[list[SplitBase], list[str]]:
        """
        Calcola quote personalizzate (supportando anche gruppi in custom_shares)
        e distribuisce l'eventuale residuo tra gli altri partecipanti.
        """
        total_cents = _to_cents(total_amount)
        unresolved: list[str] = []
        explicit_map: dict[tuple[Optional[str], str], int] = {}

        for item in custom_shares:
            entries, entry_unresolved, entry_ambiguous = self._resolve_participant_entries(
                item.participant_name, contacts
            )
            for name in entry_unresolved:
                if name not in unresolved:
                    unresolved.append(name)
            if ambiguous_out is not None:
                for name in entry_ambiguous:
                    if name not in ambiguous_out:
                        ambiguous_out.append(name)
            share_cents = _to_cents(item.amount)
            for key in entries:
                explicit_map[key] = explicit_map.get(key, 0) + share_cents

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
        tx_date = payload.date or reference_date or dt.date.today()
        category = payload.category if payload.category in DEFAULT_CATEGORIES else "Altro"
        description = payload.description or f"Spesa {category}"

        unresolved: list[str] = []
        ambiguous: list[str] = []

        # Risoluzione del pagatore (rilevando eventuale omonimia al singolare)
        if self._is_self(payload.payer_name):
            payer_id = user_id
            payer_name = "Tu"
            payer_key: tuple[Optional[str], str] = (None, "Tu")
        else:
            assert payload.payer_name is not None
            p_entries, p_unres, p_amb = self._resolve_participant_entries(
                payload.payer_name, contacts
            )
            for name in p_amb:
                if name not in ambiguous:
                    ambiguous.append(name)
            if p_entries and p_entries[0][0] is not None:
                payer_id = p_entries[0][0]
                payer_name = p_entries[0][1]
                payer_key = p_entries[0]
            else:
                payer_id = user_id
                payer_name = payload.payer_name.strip()
                payer_key = (None, payer_name)
                for name in p_unres:
                    if name not in unresolved:
                        unresolved.append(name)

        # Risoluzione partecipanti
        resolved_participants: list[tuple[Optional[str], str]] = []
        for raw_p in payload.participants:
            entries, entry_unresolved, entry_ambiguous = self._resolve_participant_entries(
                raw_p, contacts
            )
            for name in entry_unresolved:
                if name not in unresolved:
                    unresolved.append(name)
            for name in entry_ambiguous:
                if name not in ambiguous:
                    ambiguous.append(name)
            for key in entries:
                if key not in resolved_participants:
                    resolved_participants.append(key)

        if resolved_participants and payer_key not in resolved_participants:
            resolved_participants.insert(0, payer_key)

        # Determinazione importo totale (anche se espresso solo "a testa")
        if payload.total_amount is not None and payload.total_amount > Decimal("0"):
            total_amount = payload.total_amount.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
        elif payload.share_per_person is not None and payload.share_per_person > Decimal("0"):
            count = max(1, len(resolved_participants))
            total_amount = (payload.share_per_person * Decimal(count)).quantize(
                TWO_PLACES, rounding=ROUND_HALF_UP
            )
        else:
            raise ValueError("Importo totale mancante o non valido nella frase.")

        # Gestione mista: totale esplicito + quota "a testa" per gli altri partecipanti
        effective_custom_shares = list(payload.custom_shares)
        if (
            not effective_custom_shares
            and payload.total_amount is not None
            and payload.share_per_person is not None
            and len(resolved_participants) > 1
        ):
            non_payers = [p for p in resolved_participants if p != payer_key]
            per_person = payload.share_per_person.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
            if (
                non_payers
                and per_person * Decimal(len(resolved_participants)) != total_amount
                and per_person * Decimal(len(non_payers)) <= total_amount
            ):
                effective_custom_shares = [
                    CustomShareInput(participant_name=p[1], amount=per_person)
                    for p in non_payers
                ]

        # Calcolo quote (solo se è una spesa condivisa)
        splits: list[SplitBase] = []
        if effective_custom_shares:
            if payer_key not in resolved_participants:
                resolved_participants.insert(0, payer_key)
            splits, custom_unresolved = self.calculate_custom_splits(
                total_amount=total_amount,
                participants=resolved_participants,
                custom_shares=effective_custom_shares,
                contacts=contacts,
                payer_key=payer_key,
                ambiguous_out=ambiguous,
            )
            for name in custom_unresolved:
                if name not in unresolved:
                    unresolved.append(name)
        elif len(resolved_participants) > 1 or (
            len(resolved_participants) == 1 and resolved_participants[0] != (None, "Tu")
        ):
            if payer_key == (None, "Tu") and (None, "Tu") not in resolved_participants:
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
            split_mode="CUSTOM" if effective_custom_shares else "EQUAL",
            splits=splits,
            unresolved_participants=unresolved,
            ambiguous_participants=ambiguous,
        )



    def calculate_balances(
        self, user_id: str, transactions: list[Transaction]
    ) -> list[dict[str, Any]]:
        """
        Calcola il saldo netto aperto (quote PENDING) rispetto a ciascun partecipante
        e restituisce l'elenco dettagliato delle singole quote ancora da saldare.
        """
        balances: dict[str, Decimal] = {}
        pending_by_person: dict[str, list[dict[str, Any]]] = {}

        for tx in transactions:
            if not tx.splits:
                continue

            if tx.payer_id == user_id:
                for split in tx.splits:
                    if split.status == SplitStatus.PENDING and split.effective_participant_name != "Tu":
                        name = split.effective_participant_name
                        balances[name] = balances.get(name, Decimal("0.00")) + split.share_amount
                        pending_by_person.setdefault(name, []).append(
                            {
                                "split_id": split.id,
                                "transaction_id": tx.id,
                                "date": tx.date.isoformat(),
                                "description": tx.description,
                                "category": tx.category,
                                "amount": f"{split.share_amount.quantize(TWO_PLACES)}",
                                "direction": "CREDIT",
                            }
                        )
            else:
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
                        pending_by_person.setdefault(payer_display, []).append(
                            {
                                "split_id": split.id,
                                "transaction_id": tx.id,
                                "date": tx.date.isoformat(),
                                "description": tx.description,
                                "category": tx.category,
                                "amount": f"{split.share_amount.quantize(TWO_PLACES)}",
                                "direction": "DEBIT",
                            }
                        )

        result: list[dict[str, Any]] = []
        for name, amount in sorted(balances.items()):
            if amount == Decimal("0.00"):
                continue
            items = sorted(
                pending_by_person.get(name, []),
                key=lambda x: x["date"],
                reverse=True,
            )
            result.append(
                {
                    "participant_name": name,
                    "net_balance": f"{amount.quantize(TWO_PLACES)}",
                    "pending_splits": items,
                }
            )
        return result

    def build_settlement_draft(
     self,
     payload: ParsedPayload,
     contacts: list[Contact],
     balances: list[dict[str, Any]],
 ) -> tuple[Optional[SettlementDraft], str]:
     """
     Prepara una bozza deterministica per chiudere (totalmente o parzialmente)
     un saldo aperto con un contatto, pronta per la conferma HITL.
     """
     if not balances:
         return None, "Sei già in pari con tutti: non ci sono saldi aperti da chiudere."

     target_entry: Optional[dict[str, Any]] = None
     matched_contact: Optional[Contact] = None
     raw_target = (payload.settlement_target or "").strip()

     if raw_target:
         matched_contact = self.resolve_contact(raw_target, contacts)
         candidate_names = [raw_target.lower()]
         if matched_contact is not None:
             candidate_names.insert(0, matched_contact.display_name.strip().lower())

         # 1) Match esatto (case-insensitive)
         for cand in candidate_names:
             for b in balances:
                 if str(b["participant_name"]).strip().lower() == cand:
                     target_entry = b
                     break
             if target_entry is not None:
                 break

         # 2) Match sul primo nome
         if target_entry is None:
             cleaned = self._strip_italian_article(raw_target)
             for b in balances:
                 b_name = str(b["participant_name"]).strip().lower()
                 if b_name.startswith(f"{cleaned} "):
                     target_entry = b
                     break

         if target_entry is None:
             display = matched_contact.display_name if matched_contact else raw_target
             return None, f"Sei già in pari con {display}: non risultano saldi aperti da chiudere."
     else:
         # Nessun nome specificato: se c'è un solo saldo aperto lo seleziona subito,
         # altrimenti propone il primo e lascia scegliere all'utente nella card modale
         target_entry = balances[0]

     person_name = str(target_entry["participant_name"])
     if matched_contact is None:
         matched_contact = self.resolve_contact(person_name, contacts)

     net_bal = Decimal(str(target_entry["net_balance"])).quantize(
         TWO_PLACES, rounding=ROUND_HALF_UP
     )
     abs_bal = abs(net_bal)
     pending_count = len(target_entry.get("pending_splits") or [])

     note = ""
     if payload.settlement_amount is not None:
         proposed = payload.settlement_amount.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
         if proposed > abs_bal:
             note = (
                 f"L'importo indicato ({proposed:.2f} €) supera il saldo aperto con {person_name} "
                 f"({abs_bal:.2f} €): è stato preimpostato il saldo massimo chiudibile."
             )
             proposed = abs_bal
     else:
         proposed = abs_bal

     draft = SettlementDraft(
         participant_name=person_name,
         contact_uuid=matched_contact.uuid if matched_contact else None,
         current_net_balance=net_bal,
         proposed_amount=proposed,
         is_full_settlement=(proposed == abs_bal),
         pending_splits_count=pending_count,
     )

     if not note:
         if not raw_target and len(balances) > 1:
             note = "Seleziona il contatto e verifica l'importo da saldare prima di confermare."
         elif draft.is_full_settlement:
             note = f"Saldo totale di {proposed:.2f} € con {person_name}. Conferma per azzerare il saldo."
         else:
             note = f"Saldo parziale di {proposed:.2f} € con {person_name}. Conferma per aggiornare il residuo."

     return draft, note

