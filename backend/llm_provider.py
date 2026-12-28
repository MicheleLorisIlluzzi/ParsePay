from abc import ABC, abstractmethod
import json
import os
from typing import Any, Optional

from dotenv import load_dotenv
from google import genai
from google.genai import types

load_dotenv()


class ILLMProvider(ABC):
    """
    Interfaccia astratta per il fornitore LLM (pattern Adapter, NFR1).
    Disaccoppia NLParser da Google Gemini, consentendo il passaggio trasparente
    a Vertex AI o altri provider senza modificare la logica applicativa.
    """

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
        """
        Invoca Gemini con Structured Outputs (response_mime_type='application/json')
        e temperatura 0.0 per massimizzare il determinismo nell'estrazione.
        """
        schema_dict: dict[str, Any] = json.loads(schema)

        response = self._client.models.generate_content(
            model=self.model_name,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=schema_dict,
                temperature=0.0,
            ),
        )

        if not response.text:
            raise RuntimeError("Gemini API ha restituito una risposta vuota.")

        return response.text.strip()
