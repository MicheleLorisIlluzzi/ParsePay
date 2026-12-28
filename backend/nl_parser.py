from datetime import date
import json
from typing import Optional

from pydantic import ValidationError

from backend.llm_provider import ILLMProvider
from backend.models import IntentType
from backend.schemas import DEFAULT_CATEGORIES, ParsedPayload


FALLBACK_MESSAGE = (
    "Mi dispiace, posso aiutarti solo con la gestione delle tue finanze su ParsePay.\n"
    "Ecco cosa puoi chiedermi:\n"
    "• Registrare una spesa personale o condivisa (es. \"Ho pagato 30€ di pizza con Marco\")\n"
    "• Interrogare lo storico spese (es. \"Quanto ho speso in Ristoranti questo mese?\")\n"
    "• Modificare o eliminare una spesa esistente (es. \"Cambia la pizza di ieri a 28€\")"
)


class NLParserError(Exception):
    """Eccezione sollevata quando NLParser non riesce a ottenere un payload valido dopo i retry."""
    pass


# Schema JSON OpenAPI compatibile con Gemini Structured Outputs.
# Manteniamo tipi primitivi (NUMBER/STRING) lato API e affidiamo la conversione
# rigorosa in Decimal e date a Pydantic v2 in validate_with_pydantic (NFR4).
PARSED_PAYLOAD_API_SCHEMA: dict = {
    "type": "OBJECT",
    "properties": {
        "intent": {
            "type": "STRING",
            "enum": [intent.value for intent in IntentType],
        },
        "total_amount": {"type": "NUMBER", "nullable": True},
        "date": {"type": "STRING", "nullable": True},
        "category": {"type": "STRING", "nullable": True},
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
        "date_from": {"type": "STRING", "nullable": True},
        "date_to": {"type": "STRING", "nullable": True},
        "target_description": {"type": "STRING", "nullable": True},
        "new_amount": {"type": "NUMBER", "nullable": True},
        "new_category": {"type": "STRING", "nullable": True},
    },
    "required": ["intent", "participants", "custom_shares"],
}


class NLParser:
    """
    Semantic parser e intent router (NFR3, NFR4).
    Traduce testo libero italiano in un ParsedPayload validato con Pydantic v2.
    """

    def __init__(self, provider: ILLMProvider, max_retries: int = 2) -> None:
        self.provider = provider
        self.max_retries = max_retries
        self._schema_str = json.dumps(PARSED_PAYLOAD_API_SCHEMA)

    def _build_prompt(
        self,
        text: str,
        reference_date: date,
        previous_error: Optional[str] = None,
    ) -> str:
        categories_list = ", ".join(DEFAULT_CATEGORIES)

        base_prompt = f"""Sei il parser semantico di ParsePay, un'app di finanza personale.
Il tuo UNICO compito è classificare l'intento dell'utente ed estrarre i parametri della frase in JSON valido.
NON eseguire calcoli di ripartizione, NON inventare dati non presenti e NON rispondere in modo conversazionale.

Data odierna di riferimento: {reference_date.isoformat()}
Categorie canoniche ammesse (scegli SEMPRE una di queste): {categories_list}

Regole per l'intento (campo "intent"):
1. INSERT_EXPENSE: l'utente vuole registrare una spesa personale o condivisa.
   - "total_amount": importo totale numerico positivo (es. 25.50).
   - "date": data in formato YYYY-MM-DD (risolvi "oggi", "ieri", "l'altro ieri" rispetto a {reference_date.isoformat()}; se non specificata usa null).
   - "category": scegli la categoria più adatta tra quelle canoniche sopra.
   - "description": breve descrizione pulita (es. "Pizza con Marco", "Spesa supermercato").
   - "payer_name": usa "Tu" se ha pagato l'utente o non è specificato; altrimenti il nome di chi ha anticipato (es. "Marco").
   - "participants": lista vuota [] se la spesa è solo personale; se è condivisa inserisci tutti i partecipanti inclusi nella divisione usando "Tu" per l'utente (es. "Ho pagato 30€ di pizza con Marco" -> ["Tu", "Marco"]).
   - "custom_shares": lista vuota [] se la divisione è paritaria o personale; compilala SOLO se l'utente specifica importi diversi per singole persone (es. "Marco 10€ e io 20€").

2. QUERY_HISTORY: l'utente chiede informazioni sulle proprie spese passate (es. "Quanto ho speso in Ristoranti questo mese?", "Mostrami le spese di ieri").
   - Compila eventuali filtri estratti: "category", "date_from", "date_to" (in formato YYYY-MM-DD), "target_description", "payer_name".

3. UPDATE_TRANSACTION: l'utente vuole modificare una spesa già salvata (es. "Cambia la pizza di ieri a 28€").
   - Compila "target_description" (parola chiave per trovare la spesa), eventuale "date" o "category" della spesa originale, e i nuovi valori in "new_amount" e/o "new_category".

4. DELETE_TRANSACTION: l'utente vuole eliminare una spesa già salvata (es. "Elimina la spesa del cinema di ieri").
   - Compila "target_description", eventuale "date" e/o "category" per individuare la spesa.

5. UNSUPPORTED_INTENT: qualsiasi richiesta fuori dominio (meteo, ricette, traduzioni, programmazione, investimenti in borsa, chiacchiere generiche).
   - Restituisci "intent": "UNSUPPORTED_INTENT" e lascia null/vuoti tutti gli altri campi.

Frase utente:
\"\"\"{text}\"\"\"
"""

        if previous_error:
            base_prompt += (
                "\nATTENZIONE - Il tentativo precedente ha prodotto un JSON non valido per lo schema Pydantic.\n"
                f"Errore di validazione rilevato:\n{previous_error}\n"
                "Correggi il JSON rispettando rigorosamente tutti i tipi (date YYYY-MM-DD, importi > 0)."
            )

        return base_prompt

    def validate_with_pydantic(self, raw_json: str) -> ParsedPayload:
        """
        Valida a runtime il JSON grezzo restituito dall'LLM tramite Pydantic v2 (NFR4).
        """
        cleaned = raw_json.strip()
        if cleaned.startswith("```"):
            # Difesa nel caso un provider racchiuda comunque il JSON in blocchi Markdown
            lines = cleaned.splitlines()
            cleaned = "\n".join(lines[1:-1]).strip()

        payload = ParsedPayload.model_validate_json(cleaned)

        if not payload.validate_schema():
            raise ValueError(
                "Payload semanticamente incompleto: per INSERT_EXPENSE è obbligatorio total_amount > 0."
            )

        return payload

    def parse(self, text: str, reference_date: Optional[date] = None) -> ParsedPayload:
        """
        Esegue il parsing con ciclo di retry/riparazione fino a max_retries (NFR4).
        """
        ref_date = reference_date or date.today()
        last_error: Optional[str] = None

        for _attempt in range(self.max_retries + 1):
            prompt = self._build_prompt(
                text=text,
                reference_date=ref_date,
                previous_error=last_error,
            )
            raw_json = self.provider.generate_structured_json(prompt, self._schema_str)

            try:
                return self.validate_with_pydantic(raw_json)
            except (ValidationError, ValueError) as exc:
                last_error = str(exc)

        raise NLParserError(
            f"Impossibile estrarre un payload valido dopo {self.max_retries + 1} tentativi. "
            f"Ultimo errore: {last_error}"
        )
