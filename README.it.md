# Sollecito fatture

*English version: [README.md](README.md)*

## Che cosa fa

Il servizio segue al posto vostro i pagamenti dei clienti. Ogni mattina legge le fatture emesse e
i movimenti della banca, capisce da solo chi ha pagato e chi no, e prepara il sollecito giusto per
ciascuno: prima un promemoria cortese, poi uno più fermo, poi una telefonata. Non scrive mai a chi
ha già pagato, e niente di importante parte senza il vostro via libera. Legge anche le risposte dei
clienti («ho già pagato», «pago venerdì», «la fattura è sbagliata») e si comporta di conseguenza.
Meno ore spese tra fogli di calcolo ed email, meno clienti dimenticati, incassi che arrivano prima.

---

## Parte tecnica

Prototipo per aziende manifatturiere italiane, oggi provato **solo su dati sintetici** (due aziende
finte, un anno di fatture e movimenti). La parte di codice della sicurezza è fatta (accesso e
ruoli, isolamento tra aziende nel database, limiti, conservazione dei dati personali); prima di
caricare dati reali restano HTTPS, record DNS dell'invio, una copia fuori sede e cifrata dei
backup (oggi restano 14 giorni sulla stessa VM), gli accordi sulla privacy con l'azienda
(`docs/GDPR.md`) e un account d'invio del servizio per gli avvisi all'amministratore.

**Da dove partire:** questa pagina per l'insieme (in inglese, per chi valuta il progetto: `README.md`), poi `docs/README.md` (cosa leggere e quando).
Per vederlo funzionare: «Installazione» e la demo in «Avvio», qui sotto.

**Limiti dichiarati** (elenco completo in inglese, «Known limitations» in `README.md`): solo
dati sintetici; messa in servizio pronta ma non ancora in uso (`docs/DEPLOY.md`: Docker
Compose su una VM, giornata dal timer di systemd alle 8 e alle 15 ora di Roma, blocco per
azienda, finestra d'invio, log JSON senza dati personali, `/health` e `/ready`, backup notturno
con ripristino verificato, avviso all'amministratore se giornata o backup falliscono); una sola
VM, nessun monitoraggio esterno oltre all'email d'avviso; tutto su una macchina (file su disco,
invio dentro la richiesta, configurazione in YAML); controllo dei tipi (mypy) solo su
una parte del codice (il resto dopo il pilota); 15 funzioni oltre il tetto di complessità,
escluse una per una; elenchi paginati
in memoria; la demo non verifica il mittente delle risposte; con un file di configurazione
non valido il webhook risponde 503 e la risposta si salva solo se il servizio di posta
continua a riprovare (oltre la sua finestra di ritentativi si perde; nessun allarme, solo il
log). Il codice è scritto con un agente AI (Claude Code).

### Architettura

Una catena di passi separati che leggono e scrivono solo sul database: se un passo si ferma,
quelli dopo non producono solleciti sbagliati.

```
 Gestionale (FatturaPA XML o CSV)        Banca (estratto conto CSV)
                │                                    │
                └──────────► app/importers ◄─────────┘   importazione idempotente
                                   │
                                   ▼
                     PostgreSQL  (app/models, migrazioni in alembic/)
                                   │
        app/receivables    scadenzario: scadenze dai termini, residui, anzianità
                                   │
        app/reconciliation quale incasso paga quale rata (nel dubbio: coda manuale)
                                   │
        app/dunning        motore di escalation: quale azione proporre oggi
                                   │
              approvazione di una persona (web/, l'interfaccia)
                                   │
        app/messaging      testo dal modello, ogni importo e data ricontrollati
                                   │
        app/sending        ricontrollo del residuo subito prima dell'invio, poi email
                                   │
                                clienti
                                   │ risposte
                                   ▼
        app/replies        ricezione (webhook in app/api o lettura della casella),
                           classificazione con Claude, blocchi, promesse, coda manuale
```

`app/pipeline.py` mette in fila i passi di una giornata (li lancia l'interfaccia web). Tutto ciò che
cambia da un'azienda all'altra sta in `config/`, mai nel codice.

Regole che valgono ovunque:
- importi in `Decimal`, mai in virgola mobile; il pagato di una rata si calcola dalle allocazioni;
- nessun abbinamento automatico incerto: nel dubbio una proposta o la coda manuale;
- l'AI non scrive mai importi, date o IBAN: li produce il codice; il testo delle email dei
  clienti è un dato, non un'istruzione;
- ogni azione resta nel registro `events`, che il database non lascia modificare né cancellare;
- in sviluppo nessuna email reale: l'invio è permesso solo verso Mailpit locale.

Stack: Python 3.12, FastAPI (+ Jinja2 e htmx per l'interfaccia web), PostgreSQL 17 + SQLAlchemy 2 +
Alembic, API di Claude, Mailpit, pytest. Gestione delle dipendenze con `uv`.

### Installazione (macOS)

```bash
brew install uv postgresql@17 mailpit
brew services start postgresql@17
export PATH="/opt/homebrew/opt/postgresql@17/bin:$PATH"

createuser -P sollecito                       # la password va in .env
for db in sollecito sollecito_test sollecito_demo; do createdb -O sollecito $db; done

cp .env.example .env                          # URL dei database, chiave di Claude
uv sync
uv run alembic upgrade head
```

Dati di prova (un anno dell'azienda finta Lorvani) e importazione:

```bash
uv run python -m synthetic.generate
uv run python -m app.importers.cli dataset --tenant lorvani data/synthetic/seed-42
```

### Avvio

**Demo** (database separato `sollecito_demo`, copione in `docs/DEMO.md`):

```bash
mailpit                                                   # casella dei clienti: http://127.0.0.1:8025
uv run python -m scripts.demo.giornata_7_settembre        # prepara la giornata (1 minuto)
SOLLECITO_DB=demo SOLLECITO_OGGI=2026-09-07 uv run uvicorn app.api.main:app --port 8000
```

L'interfaccia si apre su http://127.0.0.1:8000 e ascolta solo su questo computer; si entra con
l'utente della demo (email e password in `data/demo/accesso-demo.txt`, scritto dalla
preparazione).

**Uso normale** (interfaccia web FastAPI + htmx, con accesso):

```bash
uv run python -m web.cli aggiungi --tenant lorvani --email nome@esempio.it --nome "Nome Cognome"
uv run uvicorn app.api.main:app --port 8000               # http://127.0.0.1:8000
```

Per ricevere le risposte dai webhook di Mailpit:
`mailpit --webhook-url http://127.0.0.1:8000/webhooks/inbound/mailpit`.

**Test:** `uv run pytest` (953 test, database di test ricreato ogni volta); l'anno intero simulato:
`uv run pytest -m lento`. Formattazione: `uv run ruff check . && uv run ruff format .`

### In produzione

Il server non va mai esposto direttamente su internet: davanti ci va un proxy HTTPS (per esempio
Caddy o nginx) sullo stesso computer. Su una VM con Docker Compose e i timer di systemd
(giornata, backup, avvisi): `docs/DEPLOY.md`.

```bash
# .env: SOLLECITO_AMBIENTE=produzione, WEBHOOK_TOKEN (32+ caratteri), URL dei database ..._APP
uv run uvicorn app.api.main:app --host 127.0.0.1 --port 8000 \
    --proxy-headers --forwarded-allow-ips 127.0.0.1
```

- `--proxy-headers` fa vedere al server l'IP vero di chi si collega: i tentativi di accesso
  sbagliati si contano anche per IP (`web/attempts.py`), e senza questa opzione un proxy li
  sommerebbe tutti insieme (5 errori di chiunque bloccherebbero tutti, sempre più a lungo).
- Nel proxy: solo HTTPS, e lo stesso limite alla dimensione delle richieste del server
  (`app/api/limits.py`: 1 MB, 101 MB per i caricamenti di fatture ed estratti, 40 MB per i
  webhook), per esempio `client_max_body_size 101m` in nginx.
- In produzione il server da solo: cookie solo su HTTPS, HSTS, niente `/docs` né catalogo dei
  componenti, token dei webhook solo nell'intestazione `X-Webhook-Token`.
- In produzione una risposta ha effetti automatici (sospensioni, promesse, blocchi) solo se il
  servizio che riceve la posta ha verificato il mittente (SPF, DKIM o DMARC): il `From` da solo
  si falsifica. Servono `messaging.inbound_authserv_id` nel file dell'azienda (intestazione
  Authentication-Results) o i verdetti `spf`, `dkim`, `dmarc` nel webhook JSON
  (`app/replies/sender_auth.py`). **La demo non applica questo controllo**: Mailpit non
  verifica nulla, e lì basta che il mittente sia un referente del cliente.

### Comandi principali

Ogni parte ha i suoi comandi da terminale (`--help` per l'elenco completo; tutti con `--tenant`):

| Parte | Comando | Esempi |
| --- | --- | --- |
| Configurazione | `uv run python -m app.config valida [slug]` | controlla il file e riassume cosa farà il sistema |
| Importazione | `uv run python -m app.importers.cli` | `dataset`, `fatture`, `anagrafica`, `estratto-conto`, `report` |
| Scadenzario | `uv run python -m app.receivables.cli` | `aggiorna`, `scadenzario --al AAAA-MM-GG` |
| Riconciliazione | `uv run python -m app.reconciliation.cli` | `esegui`, `coda`, `conferma`, `abbina`, `ignora` |
| Solleciti | `uv run python -m app.dunning.cli` | `esegui`, `azioni`, `approva`, `blocca`, `promessa`, `simula` |
| Testi e invio | `uv run python -m app.messaging.cli` | `genera`, `mostra`, `invia`, `ricevi`, `esporta-pec` |
| Risposte | `uv run python -m app.replies.cli` | `classifica`, `coda`, `collega`, `chiudi` |

Le misure sulla verità del dataset sintetico sono in `synthetic/evaluate_*.py`. L'elenco completo
dei comandi, con le opzioni, è in `CLAUDE.md`.

### Struttura delle cartelle

```
app/                 il servizio: una cartella per passo della catena (sopra)
  config/            configurazione per azienda: strutture, lettura del YAML, schema, `valida`
  models/            tabelle del database (ogni tabella ha tenant_id)
  importers/         importazione: FatturaPA XML e .p7m, CSV del gestionale, anagrafica, banca
                     (schemi XSD ufficiali in importers/schemas/)
  receivables/       scadenzario: termini, giorni lavorativi, residui, anzianità
  reconciliation/    riconciliazione degli incassi (motore a livelli, combinazioni, causali)
  dunning/           regole ed escalation dei solleciti, decisioni di una persona
  messaging/         testi: modelli, composizione, controlli, apertura con Claude, PDF
  sending/           invio: dispatcher (ricontrollo prima dell'invio) e trasporto email
  replies/           risposte: ricezione, classificazione con Claude, azioni, coda manuale
  reporting/         numeri per le pagine: panoramica, report, stima del valore del servizio
  privacy/           conservazione e anonimizzazione dei messaggi
  api/               server FastAPI: webhook, limiti delle richieste, interfaccia web montata
  pipeline.py        i passi della giornata
  db.py, identifiers.py, customer_admin.py   connessione, P.IVA e IBAN, scheda cliente
web/                 interfaccia web (Jinja2 + htmx): routes/ (indirizzi), views/ (dati delle
                     pagine), templates/, static/; utenti con `web.cli`
config/
  tenants/           un file YAML per azienda (+ testi personalizzati in <slug>/templates/)
  templates/         testi dei messaggi in italiano e inglese
  esempi/            modello commentato per una nuova azienda
  stima.yaml         ipotesi della pagina Stima, con le fonti
alembic/             migrazioni del database (viste e trigger scritti a mano)
synthetic/           generatore deterministico del dataset finto e misure sulla verità
scripts/
  demo/              la demo del 7 settembre (preparazione e prova a vuoto)
  video/             registrazione e montaggio del video LinkedIn, catture per quello di lancio
  db/                utente del database dell'app (ruolo_app)
  esempio_residui.py, prova_invio.py   verifica della Fase 1, prova dell'invio reale
tests/               test automatici, nelle stesse cartelle di app/ (+ web/, database/,
                     end_to_end/ e fixtures/)
docs/                documentazione: indice in docs/README.md
video/hyperframes/   video di lancio di 45 secondi (HyperFrames)
```

### Documentazione

Indice completo in [`docs/README.md`](docs/README.md). I principali:

| File | Contenuto |
| --- | --- |
| `docs/PROGRESSO.md` | Cosa è fatto, decisioni prese, cosa resta aperto, fase per fase |
| `docs/ONBOARDING.md` | Questionario e procedura per configurare una nuova azienda |
| `docs/GDPR.md` | Dati personali: cosa c'è, cosa è già fatto, cosa fare prima del pilota |
| `docs/DEPLOY.md` | Messa in servizio su una VM: Docker Compose, timer di systemd, backup e ripristino |
| `docs/DEMO.md` | Copione della demo dal vivo |
| `docs/GUIDA.md` | Guida in 12 fasi con cui è stato costruito il prototipo |
