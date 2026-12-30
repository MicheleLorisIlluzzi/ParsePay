# 💳 ParsePay

**ParsePay** è un'applicazione web *Natural Language First* per la gestione delle spese personali e condivise. Permette di registrare, dividere, cercare, modificare, eliminare e saldare spese scrivendo liberamente in linguaggio naturale, combinando un **Semantic Parser basato su LLM** con un **motore contabile deterministico** e controlli **Human-in-the-Loop (HITL)** prima di ogni scrittura su database.

---

## 📸 Anteprima

![Assistente, Avvisi Budget e Saldi](docs/screenshots/home.png)

| Conferma Human-in-the-Loop (HITL) | Rubrica Contatti & Ruoli |
| :---: | :---: |
| ![Card di conferma HITL](docs/screenshots/hitl-modal.png) | ![Rubrica Contatti](docs/screenshots/rubrica.png) |

| Budget del mese & Outlier | Andamento mensile impilato |
| :---: | :---: |
| ![Budget del mese](docs/screenshots/budget.png) | ![Andamento mensile](docs/screenshots/andamento.png) |

---

## ✨ Funzionalità principali


* **💬 Assistente in Linguaggio Naturale (`INSERT`, `QUERY`, `UPDATE`, `DELETE`, `SETTLE`):**
  * Inserimento di spese personali e condivise con risoluzione semantica dei gruppi e dei ruoli dalla rubrica (es. *"con i miei fratelli"*, *"con i coinquilini di Foggia"*), con grounding rigoroso sulla rubrica locale.
  * Supporto a quote paritarie (con assegnazione esatta del resto in centesimi al pagatore) e quote fisse personalizzate (`share_per_person` / `custom_shares`).
  * Interrogazioni sullo storico con risposte deterministiche da template e whitelisting ORM anti-SQL Injection.
  * Modifica ed eliminazione di transazioni esistenti con disambiguazione guidata(Card HITL).
  * Saldi totali e parziali in linguaggio naturale con chiusura **FIFO multi-mese** che preserva l'integrità dei budget mensili.
* **🛡️ Controllo Human-in-the-Loop (HITL) e Privacy Gate:**
  * Schermata iniziale obbligatoria di accettazione Privacy / Termini di Servizio (blocco lato backend con HTTP `403` finché non accettata).
  * Finestre modali bloccanti prima di qualsiasi scrittura su DB: nella card *Conferma nuova spesa* è possibile aggiungere (`+`) o rimuovere (`✕`) partecipanti con ricalcolo istantaneo delle quote, passare tra ripartizione paritaria e quote fisse, creare nuovi contatti inline, modificarne tutti gli ambiti(data,, categoria ecc..) e anche cambiare le singole quote in real-time con l'impossibilità di salvataggio sul database se somma_quote è diversa da importo_totale.
* **📋 Storico e Quote Condivise:**
  * Tabella interattiva modificabile direttamente in pagina, ricerca rapida per l'eliminazione e filtri combinati (persona, stato quote, testo libero) per il dettaglio delle spese condivise.
* **👥 Rubrica Contatti con UUID immutabili:**
  * Griglia compatta a 2 colonne con nome completo e soprannome/ruolo.
  * Rinominare un contatto aggiorna dinamicamente la visualizzazione nello storico; eliminarlo preserva lo snapshot testuale sulle spese passate senza rompere la contabilità.
  * Modale dedicata **Storico transazioni contatto** con metriche aggregate, saldo aperto e filtro per stato (*Tutte / In sospeso / Saldate*).
* **📊 Budget Mensili, Previsioni & Andamento Mensile:**
  * Fascia discreta di allerta budget in Home (visibile solo per categorie in stato `WARNING` o `EXCEEDED`).
  * **Budget del mese:** grafico a barre raggruppate Altair (*Speso finora vs Stima fine mese vs Limite*) e card compatte a 2 colonne con **isolamento statistico degli outlier** nelle proiezioni.
  * **Andamento mensile:** istogramma impilato per categoria su finestre di 6 mesi, 12 mesi o anno solare, con confronto percentuale rispetto al mese precedente.
  * Sezione dedicata per l'**impostazione e la modifica** di ciascun limite per categoria.

---

## 🏗️ Architettura e Stack Tecnologico

ParsePay separa rigorosamente l'interpretazione del linguaggio naturale dalla logica finanziaria:

```text
Utente (Streamlit UI)
   │  HTTP / JSON
   ▼
FastAPI Backend (backend/main.py)
   ├── NLParser + ILLMProvider (Google Gemini, temperature=0.0, JSON Schema + retry Pydantic v2)
   ├── AccountingEngine (calcoli in Decimal al centesimo, saldi netti, FIFO multi-mese)
   ├── QueryBuilder (whitelisting stretto dei filtri via SQLAlchemy ORM)
   ├── ForecastEngine (proiezioni mensili con isolamento outlier)
   └── DatabaseRepository ──▶ SQLite (SQLAlchemy ORM, PRAGMA foreign_keys=ON)
```

| Livello | Tecnologie |
| :--- | :--- |
| **Backend API** | FastAPI, Uvicorn, Pydantic v2 |
| **Database & ORM** | SQLite, SQLAlchemy 2.0 |
| **AI / Semantic Parsing** | Google GenAI SDK (`google-genai`), pattern Adapter (`ILLMProvider`) |
| **Frontend & Visualizzazione** | Streamlit, Pandas, Altair, HTTPX |
| **Testing** | Pytest, FastAPI `TestClient`, Mock LLM offline deterministico |

---

## 📁 Struttura del progetto

```text
ParsePay/
├── backend/
│   ├── accounting.py      # Motore contabile deterministico (quote, saldi, FIFO)
│   ├── database.py        # Engine SQLAlchemy, sessione e PRAGMA foreign_keys=ON
│   ├── forecast.py        # Valutazione budget mensili e isolamento outlier
│   ├── llm_provider.py    # Interfaccia ILLMProvider e adapter Google Gemini
│   ├── main.py            # Endpoint REST FastAPI e orchestratore flussi NL
│   ├── models.py          # Modelli ORM (User, Contact, Transaction, Split, Budget)
│   ├── nl_parser.py       # Prompting con context injection, validazione e retry
│   ├── query_builder.py   # Ricerche whitelisted e risposte deterministiche
│   ├── repository.py      # Accesso dati isolato (Repository pattern)
│   └── schemas.py         # Schemi Pydantic v2 e tassonomia categorie
├── frontend/
│   ├── app.py             # Interfaccia Streamlit (4 pagine + 5 modali HITL)
│   └── tips.py            # Consigli interattivi durante l'elaborazione NL
├── scripts/
│   └── seed.py            # Popolamento DB demo (30 contatti, 276 spese su 8 mesi, 7 budget)
├── tests/
│   └── test_parsepay.py   # 15 test automatizzati offline (unità + integrazione)
├── .env.example
├── pytest.ini
└── requirements.txt
```

---

## 🚀 Installazione e Avvio Locale

### 1. Clona il repository e crea l'ambiente virtuale

```bash
git clone <URL_DEL_REPOSITORY>
cd ParsePay
python3 -m venv .venv
source .venv/bin/activate        # macOS / Linux
# .venv\Scripts\activate         # Windows
pip install -r requirements.txt
```

### 2. Configura le variabili d'ambiente

Copia il file di esempio e inserisci la tua API key di Google Gemini:

```bash
cp .env.example .env
```

Contenuto di `.env`:

```env
GEMINI_API_KEY=inserisci_qui_la_tua_api_key
GEMINI_MODEL=gemini-3.5-flash-lite
DATABASE_URL=sqlite:///./parsepay.db
BACKEND_URL=[http://127.0.0.1:8000](http://127.0.0.1:8000)
```

### 3. Popola il database dimostrativo

```bash
# Avvio con schermata Privacy/ToS visibile al primo accesso:
python scripts/seed.py

# Oppure con ToS già accettati:
python scripts/seed.py --accept-tos
```

### 4. Avvia Backend e Frontend (in due terminali separati)

**Terminale 1 — Backend FastAPI:**
```bash
uvicorn backend.main:app --reload
```

**Terminale 2 — Frontend Streamlit:**
```bash
streamlit run frontend/app.py
```

Apri il browser su **`http://localhost:8501`** (documentazione Swagger API disponibile su `http://127.0.0.1:8000/docs`).

---

## 🧪 Suite di Test

I test girano completamente **offline** tramite `QueueMockLLMProvider` e database SQLite temporanei isolati (nessuna chiamata a Gemini richiesta):

```bash
pytest -v
```

Copertura principale (15 test):
* Gate Privacy/ToS (`NFR2`) e validazione + retry Pydantic v2 (`NFR4`).
* Flusso HITL, arrotondamento del centesimo dispari e blocco incongruenze contabili (`FR1–FR5`).
* Rubrica UUID, rinomina dinamica, snapshot su eliminazione e `ON DELETE CASCADE` (`FR3`).
* Whitelisting ORM, protezione anti-SQL Injection e intenti fuori dominio (`FR6`, `FR7`, `FR9`).
* Proiezione budget mensili con esclusione outlier (`FR10`).
* Modifica/eliminazione NL con disambiguazione (`FR11`).
* Context injection di rubrica e saldi, omonimia al singolare, `share_per_person` e saldo parziale FIFO multi-mese.

---

## ⚠️ Nota sull'ambiente dimostrativo

Questo progetto è un prototipo applicativo sviluppato a scopo didattico con dati fittizi. Non inserire credenziali reali o dati bancari sensibili.
