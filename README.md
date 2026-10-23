# Web App finanziaria

web app di gestione del bilancio personale e condiviso in cui le spese si inseriscono in **linguaggio naturale**. Un LLM open source (Llama 3) converte il testo in dati strutturati JSON, e il sistema stima le spese future a partire dallo storico.

> Progetto d'esame di **Ingegneria del Software** — Politecnico di Bari, A.A. 2026/2027.

## Idea

Le app esistenti per tenere traccia delle spese (es. Tricount, Splitwise) richiedono di compilare form e campi a mano. Il nostro obiettivo è permettere di scrivere semplicemente:

```
"Ieri ho speso 12 euro di pizza con Marco"
```

e ottenere automaticamente una spesa registrata, categorizzata e (se serve) divisa tra i partecipanti:

```json
{
  "importo": 12.00,
  "valuta": "EUR",
  "categoria": "ristorazione",
  "data": "2026-10-11",
  "partecipanti": ["io", "Marco"]
}
```

## Funzionalità previste

- Inserimento delle spese in linguaggio naturale (parser testo → JSON tramite LLM)
- Gestione di bilancio personale e di gruppi di spesa condivisi
- Categorizzazione automatica delle spese
- Stima delle spese dei giorni successivi in base a quanto speso nell'ultimo giorno, settimana o mese
- Riepiloghi e statistiche per periodo e categoria

*L'elenco verrà raffinato con l'analisi dei requisiti.*

## Tecnologie

| Componente | Scelta |
|---|---|
| Backend | Python |
| Modello linguistico |da definire |
| Framework backend, database, frontend | da definire |

## Struttura del repository

```
├── backend/     # logica applicativa e integrazione con l'LLM
├── frontend/    # interfaccia web
├── docs/        # documentazione e stato dell'arte
└── tests/       # test automatici
```

## Come avviare il progetto

*Sezione da completare quando ci sarà un primo prototipo.*

## Pianificazione

| Scadenza | Consegna |
|---|---|
| 18 ottobre 2026 | Studio dei paper, scelta delle tecnologie, definizione strutturata dell'idea |
| Inizio novembre 2026 | Stato dell'arte (Overleaf) e analisi della concorrenza |
| Fine dicembre 2026 | Consegna del codice |

## Gruppo di lavoro

- *Michele Loris Illuzzi* — [MicheleLorisIlluzzi](https://github.com/MicheleLorisIlluzzi)
- *Davide Galano* — [davidegalano05-design](https://github.com/davidegalano05-design)

## Licenza

Da definire.
