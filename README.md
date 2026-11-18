# ParsePay

Applicazione web di finanza personale basata sul paradigma **Natural Language First**. Il sistema consente di registrare, consultare, modificare ed eliminare spese personali e condivise tramite linguaggio naturale, separando rigorosamente l'interpretazione semantica (affidata a un LLM) dalla logica matematica e dalla persistenza dei dati (gestite da un backend deterministico).

---

## Principi Architetturali

* **LLM come Semantic Parser (Sandbox):** Il modello linguistico estrae esclusivamente intenti e parametri strutturati (JSON Schema) dal testo dell'utente. Non esegue calcoli matematici, non genera codice SQL e non formula l'output numerico finale.
* **Backend Deterministico:** Tutte le operazioni contabili (ripartizione quote, arrotondamenti), l'interrogazione del database (via ORM con query parametrizzate e whitelisting) e la generazione delle risposte testuali avvengono nel backend.
* **Validazione Human-in-the-Loop (HITL):** Nessuna operazione di scrittura, modifica o cancellazione da input testuale viene eseguita automaticamente. Il frontend presenta una card di riepilogo interattiva per la verifica, la correzione di eventuali errori e la disambiguazione prima del salvataggio.
* **Privacy by Design:** Architettura progettata per API LLM commerciali provviste di Data Processing Agreement (DPA) e Zero Retention, integrata da un disclaimer esplicito all'accesso (Art. 5 GDPR) per la minimizzazione dei dati.

---

## Funzionalità Principali

* **Inserimento in Linguaggio Naturale:** Registrazione di spese personali o di gruppo da frasi discorsive con estrazione automatica di intento, importo, data, categoria, controparti, quote e pagatore.
* **Gestione Rubrica Locale:** Salvataggio dei contatti per le spese condivise con identificativo univoco (`UUID`) senza richiedere la registrazione delle controparti.
* **Ripartizione e Arrotondamenti:** Divisione paritaria automatica o personalizzata delle spese condivise, con assegnazione deterministica di eventuali resti indivisibili al pagatore.
* **Interrogazione Storico Sicura:** Consultazione dei dati tramite linguaggio naturale con validazione dei parametri via whitelisting, esecuzione tramite ORM e risposte generate da template deterministici.
* **Gestione Storico Ibrida (CRUD):** Visualizzazione dashboard/storico, modifica ed eliminazione delle transazioni sia tramite interfaccia grafica tradizionale sia tramite linguaggio naturale con conferma HITL.
* **Alert Predittivi:** Proiezioni di spesa con esclusione statistica degli outlier per avvisare l'utente in caso di superamento del budget mensile.
* **Fallback Out-of-Domain:** Intercettazione di richieste non finanziarie con risposta statica sulle funzionalità supportate.

---

## Stack Tecnologico

* **Backend:** Python, [es. FastAPI], Pydantic (validazione runtime degli output AI), [es. SQLAlchemy / SQLModel]
* **Frontend:** [es. React / Vue / Next.js]
* **Database:** [es. SQLite in locale / PostgreSQL]
* **AI / LLM:** [es. API Provider scelto con supporto Structured Output]

---

## Struttura del Repository

```text
.
├── backend/                # API REST, logica deterministica, ORM, modulo parsing LLM
│   ├── app/
│   ├── tests/
│   └── requirements.txt
├── frontend/               # Interfaccia web, dashboard e card HITL
│   ├── src/
│   └── package.json
├── docs/                   # Documentazione di progetto e contratto API
├── .env.example            # Template variabili d'ambiente (senza segreti)
├── .gitattributes          # Normalizzazione fine riga cross-platform (LF)
├── .gitignore
└── README.md
```

---

## Setup e Avvio Locale (macOS & Windows)

### 1. Clonazione e Configurazione Ambiente

```bash
git clone github.com/davidegalano05-design/ParsePay
cd [nome-cartella-repo]
```

Creare il file `.env` a partire dal template `.env.example` e inserire la propria API key locale (il file `.env` è escluso dal versionamento):

**macOS / Linux:**
```bash
cp .env.example .env
```

**Windows (PowerShell):**
```powershell
Copy-Item .env.example .env
```

### 2. Avvio Backend

```bash
cd backend
python -m venv .venv
```

Attivazione del virtual environment:

* **macOS / Linux:** `source .venv/bin/activate`
* **Windows (PowerShell):** `.\.venv\Scripts\Activate.ps1`

Installazione dipendenze e avvio server:

```bash
pip install -r requirements.txt
# Comando di avvio (es. FastAPI con Uvicorn):
uvicorn app.main:app --reload
```

### 3. Avvio Frontend

In un secondo terminale:

```bash
cd frontend
npm install
npm run dev
```

---

## Workflow Git

* `main`: codice stabile e testato. Nessun push diretto.
* `dev`: branch di integrazione principale.
* `feat/<nome-feature>` / `fix/<nome-fix>`: branch di lavoro per ogni singola attività, da unire su `dev` tramite **Pull Request** previa code review incrociata.

---

## Privacy e Dati di Test

Ai fini dello sviluppo e del collaudo del prototipo accademico, l'applicazione utilizza tier API gratuiti elaborando **esclusivamente dataset fittizi**. Non inserire dati personali reali, cognomi completi, IBAN o credenziali bancarie durante i test.

---

## Autori

* Davide Galano - davidegalano05-design / davidegalano05@gmail.com
* Michele Loris Illuzzi - MicheleLorisIlluzzi / illuzzimichele05@gmail.com
