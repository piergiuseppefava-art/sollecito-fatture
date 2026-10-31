# Progresso

## Fase 0 — Stack (completata, 2026-10-31)

- Python 3.12 gestito con `uv` (`pyproject.toml`, `uv.lock`, `.venv` locale).
- PostgreSQL 17 installato con Homebrew e avviato come servizio (`brew services`).
  Ruolo applicativo dedicato `sollecito` con password (non il superutente), database
  `sollecito` e `sollecito_test`. Credenziali solo in `.env` (permessi 600, escluso da git).
- Dipendenze approvate: sqlalchemy, alembic, psycopg[binary], python-dotenv; in dev pytest, ruff.
- Struttura cartelle come da guida; `alembic/versions` escluso da ruff (migrazioni congelate).

## Fase 1 — Modello dati (completata, 2026-10-31)

**Criterio "Finita quando" soddisfatto:** la migrazione Alembic crea tutte le tabelle;
`scripts/demo_fase1.py` inserisce un cliente, una fattura da 1.220,00 € in due rate da
610,00 € e un bonifico parziale da 400,00 €; la vista restituisce rata 1 = 210,00
(partial), rata 2 = 610,00 (open), fattura = 820,00. Coperto anche da test automatico.
Test: 23 passati (`uv run pytest`).

### Fatto
- 13 tabelle: le 12 della guida + `source_files` (origine dei dati importati: nome file,
  sha256, tipo). Le righe importate hanno `source_file_id` + `source_ref` (riga/blocco).
- Vista `v_installment_balance`: residuo = importo − allocazioni **confermate**; espone
  anche l'importo proposto in attesa (`has_pending_match`), che bloccherà il sollecito.
- `app/balances.py`: interrogazioni dei residui, con tenant obbligatorio.
- Trigger di integrità (nella migrazione):
  - allocazione confermata ≤ dovuto della rata e ≤ disponibile dell'origine, con lock
    delle righe per le conferme concorrenti; solo accrediti positivi; stessa valuta;
    nota di credito vera (TD04/TD08) e dello stesso cliente;
  - allocazioni: rata, origine, importo e metodo immutabili; una conferma si può solo
    annullare (con motivo obbligatorio); un'annullata non si modifica; si cancellano solo
    le proposte;
  - niente rate su una nota di credito;
  - `events` in sola aggiunta (UPDATE, DELETE, TRUNCATE rifiutati).

### Decisioni prese
- **Isolamento tra aziende nel database:** ogni tabella ha `tenant_id` e `UNIQUE (tenant_id, id)`;
  tutte le FK sono composte `(tenant_id, x_id)`. Impossibile collegare dati di aziende diverse.
- **Tenant:** nel database solo slug, ragione sociale, paese + P.IVA. Firma, dominio, IBAN,
  termini e regole stanno in `config/tenants/<slug>.yaml` (slug = nome file).
- **Chiave unica fatture:** (tenant, tipo documento, numero, data). Il tipo documento è
  aggiunto rispetto alla guida per le numerazioni separate (es. sezionale note di credito).
- **Note di credito:** riducono le rate tramite allocazioni (origine `credit_note_id`),
  così il residuo ha una sola formula. Collegamento al documento rettificato in
  `invoices.related_invoice_id`.
- **Allocazioni con stato** `proposed / confirmed / cancelled`: la RiBa insoluta annulla
  l'allocazione senza cancellarla; i limiti di importo valgono alla conferma (le proposte
  alternative sullo stesso movimento sono ammesse).
- **Movimenti bancari con segno:** accrediti positivi, addebiti (insoluti) negativi;
  `dedup_key` unica per tenant per l'idempotenza.
- Importi `NUMERIC(14,2)` ↔ `Decimal`; date-ora `timestamptz`; ID `BIGINT` identity.
- Stati come `VARCHAR` + `CHECK` (non enum nativi); `ON DELETE RESTRICT` ovunque.
- `installments.due_date` può essere vuota (con `due_date_source` coerente): se manca
  nell'XML la calcolerà lo scadenzario.
- `invoices.total_amount` senza vincolo di segno (il segno contabile dipende dal tipo
  documento); le rate invece sono sempre > 0.

### Aspetti normativi considerati
- **Conservazione fiscale (art. 2220 c.c., 10 anni):** nessuna cancellazione a cascata,
  documenti emessi non modificati (rettifiche solo con note di credito), allocazioni
  annullate e non cancellate. Il sistema **non** è un sistema di conservazione a norma:
  gli originali restano nella conservazione dell'azienda; qui si tengono copie di lavoro.
- **GDPR:** i dati personali sono soprattutto nei `contacts` (nomi, email, telefoni dei
  referenti), nel testo dei `messages` e nel codice fiscale delle ditte individuali.
  Il registro `events` deve contenere identificativi e motivi, non testo delle email,
  così resta conservabile anche quando altri dati vanno cancellati o anonimizzati.
- **Accountability (art. 5.2 e 32 GDPR):** ogni azione registrata in `events` in sola
  aggiunta; origine di ogni dato importato tracciata.

### Cosa resta aperto
- **Sicurezza ambiente locale:** Homebrew ha creato il cluster con autenticazione `trust`
  per le connessioni locali (chiunque sul Mac si connette senza password). Accettabile
  solo in sviluppo; prima di caricare dati reali passare a `scram-sha-256` in `pg_hba.conf`.
- **Per il pilota/produzione:** ruolo per le migrazioni separato dal ruolo applicativo,
  che non deve poter fare UPDATE/DELETE/TRUNCATE su `events` né disabilitare trigger;
  row level security per `tenant_id` come seconda difesa; hosting UE, cifratura a riposo,
  backup; politica di conservazione dei messaggi e procedura di anonimizzazione dei
  contatti da concordare con l'azienda (DPA art. 28).
- **Rimandato alle fasi in cui serve:** IBAN imparati per cliente (Fase 5), legame
  pratica ↔ rate e contenuto dei messaggi (Fase 6–7), termini per cliente (Fase 4),
  totale da `DatiRiepilogo` se manca `ImportoTotaleDocumento` e gestione delle fatture
  TD01 con importo negativo (Fase 3).
- `updated_at` si aggiorna solo dalle scritture ORM (non da SQL diretto).
- Repository GitHub privato non ancora creato (da fare quando vuoi: `gh repo create --private`).
