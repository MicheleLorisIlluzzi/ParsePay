from abc import ABC, abstractmethod
import json
import os
from typing import Any, Optional

from dotenv import load_dotenv
from google import genai
from google.genai import errors as genai_errors
from google.genai import types

load_dotenv()


class LLMProviderError(Exception):
    """Errore controllato verso il fornitore LLM esterno (es. quota 429, sovraccarico 503)."""

    def __init__(self, message: str, status_code: int = 503) -> None:
        super().__init__(message)
        self.status_code = status_code


class ILLMProvider(ABC):
    """Interfaccia astratta per il fornitore LLM (pattern Adapter, NFR1)."""

    @abstractmethod
    def generate_structured_json(self, prompt: str, schema: str) -> str:
        """Invia il prompt con lo schema atteso e restituisce una stringa JSON grezza."""
        raise NotImplementedError


class GeminiAdapter(ILLMProvider):
    """Adattatore concreto per Google Gemini API tramite SDK google-genai."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        model_name: Optional[str] = None,
    ) -> None:
        self.api_key = api_key or os.getenv("GEMINI_API_KEY", "").strip()
        self.model_name = model_name or os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()

        if not self.api_key or self.api_key == "inserisci_qui_la_tua_api_key":
            raise ValueError(
                "GEMINI_API_KEY mancante o non configurata nel file .env."
            )

        self._client = genai.Client(api_key=self.api_key)

    def generate_structured_json(self, prompt: str, schema: str) -> str:
        schema_dict: dict[str, Any] = json.loads(schema)

        try:
            response = self._client.models.generate_content(
                model=self.model_name,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=schema_dict,
                    temperature=0.0,
                ),
            )
        except genai_errors.APIError as exc:
            code = getattr(exc, "code", 503) or 503
            if code == 429:
                raise LLMProviderError(
                    "Limite temporaneo di richieste al modello AI raggiunto (piano gratuito). "
                    "Attendi qualche secondo e riprova.",
                    status_code=429,
                ) from exc
            if code in (500, 502, 503, 504):
                raise LLMProviderError(
                    "Il servizio AI è momentaneamente sovraccarico. Riprova tra qualche secondo.",
                    status_code=503,
                ) from exc
            raise LLMProviderError(
                f"Errore dal servizio AI (codice {code}). Riprova tra poco.",
                status_code=502,
            ) from exc
        except Exception as exc:
            raise LLMProviderError(
                "Impossibile raggiungere il servizio AI. Controlla la connessione e riprova.",
                status_code=503,
            ) from exc

        if not response.text:
            raise LLMProviderError(
                "Il servizio AI ha restituito una risposta vuota. Riprova.",
                status_code=502,
            )

        return response.text.strip()
