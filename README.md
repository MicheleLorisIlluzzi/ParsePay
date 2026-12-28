# ParsePay

Applicazione web di finanza personale basata sul paradigma **Natural Language First** (Progetto di Ingegneria del Software — Gruppo 8). Il sistema consente di registrare, consultare, modificare ed eliminare spese personali e condivise tramite linguaggio naturale, separando rigorosamente l'interpretazione semantica (affidata a un LLM) dalla logica matematica e dalla persistenza dei dati (gestite da un backend deterministico).

---

## Principi Architetturali

* **LLM come Semantic Parser (Sandbox):** Il modello linguistico estrae esclusivamente intenti e parametri strutturati (JSON Schema) dal testo dell'utente. Non esegue calcoli matematici, non genera codice SQL e non formula l'output numerico finale.
* **Pattern Adapter (NFR1):** Il parser (`NLParser`) dipende solo dall'interfaccia astratta `ILLMProvider`, disaccoppiando il dominio dal fornitore esterno (`GeminiAdapter`).
* **Backend Deterministico (NFR3):** Tutte le operazioni contabili (ripartizione quote in aritmetica decimale `Decimal`, gestione del centesimo dispari), l'interrogazione del database (via SQLAlchemy ORM con query parametrizzate e whitelisting) e la generazione delle risposte testuali da template avvengono nel backend.
* **Validazione Human-in-the-Loop (HITL):** Nessuna operazione di scrittura, modifica o cancellazione da input testuale viene eseguita automaticamente. Il frontend presenta una card di riepilogo interattiva per la verifica, la correzione di eventuali errori e la disambiguazione prima del salvataggio.
* **Privacy by Design (NFR2):** Architettura predisposta per API LLM commerciali provviste di Data Processing Agreement (DPA) e Zero Retention, integrata da un gate di consenso esplicito all'accesso (Art. 5 GDPR) per la minimizzazione dei dati.

---

## Funzionalità Principali

* **Inserimento in Linguaggio Naturale:** Registrazione di spese personali o di gruppo da frasi discorsive con estrazione automatica di intento, importo, data, categoria canonica, controparti, quote e pagatore.
* **Gestione Rubrica Locale (`UUID`):** Salvataggio dei contatti per le spese condivise con identificativo univoco immutabile (`UUID`), risoluzione dinamica del nome aggiornato nelle quote storiche e fallback snapshot in caso di eliminazione del contatto, senza richiedere la registrazione delle controparti.
* **Ripartizione e Arrotondamenti Esatti:** Divisione paritaria automatica o personalizzata delle spese condivise in centesimi esatti (`Decimal`), con assegnazione deterministica di eventuali resti indivisibili al pagatore e tracciamento saldi (`PENDING` / `SETTLED`).
* **Interrogazione Storico Sicura:** Consultazione dei dati tramite linguaggio naturale con validazione dei parametri via whitelisting stretto, esecuzione tramite ORM parametrizzato (anti-SQL Injection) e risposte generate da template deterministici.
* **Gestione Storico Ibrida (CRUD):** Visualizzazione storico, modifica ed eliminazione delle transazioni sia tramite tabella interattiva (`st.data_editor`) sia tramite linguaggio naturale con disambiguazione e conferma HITL.
* **Alert Predittivi con Esclusione Outlier:** Proiezioni di spesa mensile rispetto ai budget impostati con isolamento statistico (IQR / mediana) delle spese straordinarie per evitare distorsioni del ritmo giornaliero.
* **Fallback Out-of-Domain:** Intercettazione di richieste non finanziarie (`UNSUPPORTED_INTENT`) con risposta statica guidata sulle funzionalità supportate.

---

## Stack Tecnologico

* **Backend:** Python 3.14, FastAPI, Uvicorn, Pydantic v2 (validazione runtime degli output AI e retry), SQLAlchemy 2.0 ORM
* **Frontend:** Streamlit, `httpx`, Pandas
* **Database:** SQLite in sviluppo locale (con `PRAGMA foreign_keys=ON`), predisposto per PostgreSQL via variabile `DATABASE_URL`
* **AI / LLM:** Google Gemini API (`gemini-3.5-flash-lite`) tramite SDK ufficiale `google-genai` con Structured Outputs
* **Testing:** `pytest` + FastAPI `TestClient`

---

## Struttura del Repository

```text
ParsePay/
├── backend/
│   ├── __init__.py
│   ├── database.py         # Connessione SQLAlchemy, sessioni e PRAGMA foreign_keys=ON
│   ├── models.py           # Entità ORM di dominio (User, Contact, Transaction, Split, Budget)
│   ├── schemas.py          # Schemi Pydantic v2 (ParsedPayload, DTO REST, categorie canoniche)
│   ├── repository.py       # DatabaseRepository (query esclusivamente ORM parametrizzate)
│   ├── llm_provider.py     # Interfaccia ILLMProvider e GeminiAdapter
│   ├── nl_parser.py        # NLParser con validazione Pydantic v2 e ciclo di retry
│   ├── accounting.py       # AccountingEngine (ripartizioni Decimal, resto, risoluzione contatti, saldi)
│   ├── query_builder.py    # QueryBuilder (whitelisting ORM e risposte da template)
│   ├── forecast.py         # ForecastEngine (proiezione mensile e isolamento outlier)
│   └── main.py             # TransactionController ed endpoint REST FastAPI
├── frontend/
│   └── app.py              # Interfaccia Streamlit (Gate ToS, Assistente NL, HITL, Storico, Rubrica, Budget)
├── scripts/
│   └── seed.py             # Popolamento SQLite con dataset fittizi dimostrativi
├── tests/
│   └── test_parsepay.py    # Suite automatizzata pytest (11 test su FR1–FR11 e NFR1–NFR4)
├── pytest.ini              # Configurazione pytest
├── requirements.txt        # Dipendenze Python
├── .env.example            # Template variabili d'ambiente (senza segreti)
├── .gitattributes          # Normalizzazione fine riga cross-platform (LF)
├── .gitignore
└── README.md
