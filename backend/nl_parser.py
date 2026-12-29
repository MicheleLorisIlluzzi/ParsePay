import datetime as dt
import json
from typing import Any, Optional

from pydantic import ValidationError

from backend.llm_provider import ILLMProvider
from backend.schemas import DEFAULT_CATEGORIES, ParsedPayload


class NLParserError(Exception):
    """Sollevata quando l'output dell'LLM resta invalido anche dopo i tentativi di retry."""


FALLBACK_MESSAGE: str = (
    "Mi dispiace, posso aiutarti solo con la gestione delle tue finanze su ParsePay. "
    "Ecco cosa puoi chiedermi:\n"
    "• Registrare una spesa personale o condivisa (es. \"Ho pagato 30€ di pizza con Marco\")\n"
    "• Saldare un debito o un credito (es. \"Marco mi ha ridato 10€\" o \"Ho saldato con Davide\")\n"
    "• Interrogare lo storico spese (es. \"Quanto ho speso in Ristoranti questo mese?\")\n"
    "• Modificare o eliminare una spesa esistente (es. \"Cambia la pizza di ieri a 28€\")"
)


PARSED_PAYLOAD_API_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "intent": {
            "type": "STRING",
            "enum": [
                "INSERT_EXPENSE",
                "SETTLE_BALANCE",
                "QUERY_HISTORY",
                "UPDATE_TRANSACTION",
                "DELETE_TRANSACTION",
                "UNSUPPORTED_INTENT",
            ],
        },
        "total_amount": {"type": "NUMBER", "nullable": True},
        "share_per_person": {"type": "NUMBER", "nullable": True},
        "date": {"type": "STRING", "nullable": True},
        "date_from": {"type": "STRING", "nullable": True},
        "date_to": {"type": "STRING", "nullable": True},
        "category": {
            "type": "STRING",
            "enum": DEFAULT_CATEGORIES,
            "nullable": True,
        },
        "description": {"type": "STRING", "nullable": True},
        "payer_name": {"type": "STRING", "nullable": True},
        "participants": {
            "type": "ARRAY",
            "items": {"type": "STRING"},
        },
        "custom_shares": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "participant_name": {"type": "STRING"},
                    "amount": {"type": "NUMBER"},
                },
                "required": ["participant_name", "amount"],
            },
        },
        "target_description": {"type": "STRING", "nullable": True},
        "new_amount": {"type": "NUMBER", "nullable": True},
        "new_category": {
            "type": "STRING",
            "enum": DEFAULT_CATEGORIES,
            "nullable": True,
        },
        "settlement_target": {"type": "STRING", "nullable": True},
        "settlement_amount": {"type": "NUMBER", "nullable": True},
    },
    "required": ["intent"],
}


class NLParser:
    """
    Semantic Parser isolato (FR1, FR9, NFR1, NFR4).
    Converte frasi in italiano in ParsedPayload validato con ciclo di retry.
    """

    def __init__(self, provider: ILLMProvider, max_retries: int = 2) -> None:
        self.provider = provider
        self.max_retries = max_retries
        self._schema_str = json.dumps(PARSED_PAYLOAD_API_SCHEMA, ensure_ascii=False)

    def _build_prompt(
        self,
        user_text: str,
        reference_date: dt.date,
        user_context: Optional[str] = None,
        retry_error: Optional[str] = None,
    ) -> str:
        categories_str = ", ".join(DEFAULT_CATEGORIES)
        context_block = (
            f"\nRUBRICA E SALDI APERTI DELL'UTENTE (solo nomi, ruoli e saldi netti):\n{user_context}\n"
            if user_context
            else ""
        )
        retry_block = (
            f"\nErrore di validazione rilevato nel tentativo precedente (correggi il JSON):\n{retry_error}\n"
            if retry_error
            else ""
        )


        return (
            "Sei il Semantic Parser di ParsePay, un'app italiana di finanza personale.\n"
            "Il tuo unico compito è interpretare la frase dell'utente e restituire un JSON conforme allo schema.\n"
            "Non eseguire calcoli aritmetici complessi e non inventare dati assenti.\n\n"
            f"DATA ODIERNA DI RIFERIMENTO: {reference_date.isoformat()}\n"
            f"CATEGORIE CANONICHE AMMESSE: {categories_str}\n"
            f"{context_block}\n"
            "INTENTI SUPPORTATI:\n"
            "- INSERT_EXPENSE: registra una nuova spesa (personale o condivisa) oppure un nuovo debito/credito legato a una spesa.\n"
            "- SETTLE_BALANCE: chiusura totale o parziale di un debito/credito già aperto (es. restituzione soldi, 'ho saldato', 'mi ha ridato 5 €', 'ho dato 10 € a X per scalare il debito').\n"
            "- QUERY_HISTORY: interrogazione dello storico spese (totali, elenchi per categoria, parola chiave o periodo).\n"
            "- UPDATE_TRANSACTION: modifica di una spesa già esistente.\n"
            "- DELETE_TRANSACTION: eliminazione di una spesa già esistente.\n"
            "- UNSUPPORTED_INTENT: qualsiasi richiesta estranea alla gestione delle spese.\n\n"
            "PRINCIPI DI ESTRAZIONE:\n"
            "1. Rubrica e gruppi: usa sempre i nomi esatti dalla rubrica quando riconosci una persona, un nome breve/ruolo o un gruppo (es. 'coinquilini', 'fratello'). Usa 'Tu' per indicare l'utente.\n"
            "2. Spese (INSERT_EXPENSE): 'payer_name' è chi ha pagato ('Tu' se non specificato). In 'participants' elenca tutti i coinvolti ([] se personale). "
            "Lascia 'custom_shares' vuoto se la spesa è personale o divisa in parti uguali; compilalo quando le quote non sono paritarie (inclusi debiti/crediti diretti verso una persona o quote esplicite per singoli/gruppi). "
            "Se l'utente indica una quota pro-capite ('a testa' / 'ciascuno'), compilala in 'share_per_person' (lasciando 'total_amount' null se non menzionato).\n"
            "3. Saldi (SETTLE_BALANCE): indica in 'settlement_target' il nome esatto del contatto (sfruttando i saldi aperti se l'utente non fa il nome ma il debito/credito è univoco). "
            "Lascia 'settlement_amount' null per saldare tutto, oppure inserisci l'importo numerico positivo per un saldo parziale.\n"
            "4. Date, ricerche e modifiche: risolvi date relative ('oggi', 'ieri', 'questo mese', 'settimana scorsa') in YYYY-MM-DD rispetto alla data odierna. "
            "Per QUERY_HISTORY usa 'category', 'date_from', 'date_to' e 'target_description' (parola chiave opzionale). "
            "Per UPDATE_TRANSACTION/DELETE_TRANSACTION usa 'target_description' (più 'new_amount' e/o 'new_category' in caso di modifica).\n"
            f"{retry_block}\n"
            f"FRASE DELL'UTENTE:\n{user_text}"
        )

    def parse(
        self,
        user_text: str,
        reference_date: Optional[dt.date] = None,
        user_context: Optional[str] = None,
    ) -> ParsedPayload:
        ref_date = reference_date or dt.date.today()
        last_error: Optional[str] = None

        for _ in range(self.max_retries + 1):
            prompt = self._build_prompt(
                user_text=user_text,
                reference_date=ref_date,
                user_context=user_context,
                retry_error=last_error,
            )
            raw_json = self.provider.generate_structured_json(
                prompt=prompt,
                schema=self._schema_str,
            )
            try:
                data = json.loads(raw_json)
                payload = ParsedPayload.model_validate(data)
                if not payload.validate_schema():
                    raise ValueError(
                        "Per INSERT_EXPENSE è necessario un importo totale o una quota pro-capite positiva."
                    )
                return payload
            except (json.JSONDecodeError, ValidationError, ValueError) as exc:
                last_error = str(exc)

        raise NLParserError(
            f"Impossibile validare l'output LLM dopo {self.max_retries + 1} tentativi: {last_error}"
        )
