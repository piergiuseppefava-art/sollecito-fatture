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

## Fase 2 — Dataset sintetico (completata, 2026-11-03)

**Criterio "Finita quando" soddisfatto:** `uv run python -m synthetic.generate` produce 12 mesi
di dati (1/11/2025 – 31/10/2026) e `uv run python -m synthetic.validate data/synthetic/seed-42`
conferma che tutti i 2.186 XML (2.141 fatture + 45 note di credito) passano la validazione
contro lo schema XSD ufficiale FatturaPA 1.2.3. Stesso seed ⇒ file identici byte per byte
(sha256 in `manifest.json`). Test: 49 passati (26 nuovi).

### Fatto
- **Azienda finta** "Officine Metalliche Lorvani S.r.l." in `config/tenants/lorvani.yaml`
  (P.IVA, sede, REA, due conti: uno per i bonifici, uno per le RiBa, numerazione documenti).
- **Generatore** in `synthetic/`, deterministico (un `Random` per fase, derivato dal seed):
  - 40 clienti (20 puntuali, 10 lievi, 6 cronici, 4 problematici; 2 esteri DE/FR),
    fatturato concentrato (primo cliente ~14%), termini 30DF/60FM/90FM/60-120FM,
    ~1/3 a RiBa; ~180 fatture/mese, ~15 M€ di imponibile, righe da catalogo carpenteria;
  - pagamenti per profilo, acconti dei cronici, bonifici cumulativi per chi paga insieme
    le rate con la stessa scadenza, RiBa con insoluti, clienti esteri con spese trattenute;
  - movimenti estranei: stipendi, F24, fornitori, energia, competenze, giroconti tra i
    conti, incassi da terzi (rottami, assicurazione, interessi).
- **Casi difficili** forzati almeno 4 volte ciascuno ed etichettati nella verità:
  bonifico cumulativo "saldo fatture <mese>", parziale senza causale, numero fattura scritto
  male, pagatore del gruppo con P.IVA/IBAN diversi, RiBa insoluta, nota di credito su
  fattura scaduta, spese trattenute, pagamento doppio (con restituzione); in più, per la
  Fase 3: XML senza `DatiPagamento`, scadenza XML non plausibile, rate che non quadrano
  col totale (manca l'IVA), clienti senza email amministrativa. Termini misti per costruzione.
- **Output** in `data/synthetic/seed-<seed>/` (ignorato da git): `fatture/*.xml`,
  `estratto_conto_<conto>.csv` (uno per conto), `anagrafica_clienti.csv`, `verita/`
  (`movimenti`, `allocazioni`, `rate_al_riferimento`, `profili_clienti`, `scenari`), `manifest.json`.
- **Validazione indipendente** (`synthetic/validate.py`): rilegge i file e controlla XSD,
  aritmetica di righe/riepilogo/totale/rate, cifre di controllo di P.IVA e IBAN, coerenza
  della verità con estratti conto e fatture, copertura dei casi. Verificato che segnala
  errori introdotti apposta. Provato su 200 seed dello scenario ridotto e 30 di quello completo.
- **Schema XSD** ufficiale in `schemas/fatturapa/` (copie non modificate, sha256 nel README);
  `app/importers/fatturapa_schema.py` lo carica senza rete (servirà alla Fase 3).

### Decisioni prese
- Dipendenze aggiunte: `lxml`, `holidays`, `pyyaml` (approvate).
- Schema in `schemas/fatturapa/` invece di `synthetic/xsd/` (come da piano), perché lo usa
  anche l'importatore.
- **RiBa:** un accredito per effetto alla scadenza (primo giorno lavorativo), insoluto come
  addebito separato più commissione (non la distinta cumulativa).
- **Termini:** "120 gg in due rate" = `60-120FM`; fine mese = data fattura + N giorni, poi
  fine di quel mese. La scadenza nell'XML è quella nominale (non spostata al lavorativo).
- **Verità:** le note di credito riducono la rata con un'allocazione (come nel modello dati);
  una RiBa insoluta resta come allocazione annullata con riferimento all'addebito; il
  secondo bonifico del pagamento doppio non è allocato (eccedenza da restituire); le spese
  trattenute lasciano un residuo di pochi euro aperto (abbuono da decidere in Fase 5).
- **Movimenti oltre la data di riferimento** (31/10/2026) non sono nell'estratto conto: le
  rate restano aperte, così il dataset ha scaduto e a scadere per il sollecito.
- **Numerazione:** nel 2025 prosegue da dove sarebbe l'azienda a novembre (~1.900 fatture),
  formato `n/aaaa`, note di credito `NCn/aaaa`, nomi file `IT<P.IVA>_<progressivo>.xml`.
- **Email dei clienti** su domini `.example` (riservati, RFC 2606): anche con un errore di
  configurazione SMTP nessun messaggio può arrivare a un'azienda reale. P.IVA inventate con
  cifra di controllo valida: possono coincidere per caso con aziende reali, restano locali.
- L'anagrafica riporta il pagamento come lo esporta un gestionale (codice `BB60FM`,
  `RB30DF`... e descrizione): la mappatura sui codici termini va in configurazione (Fase 3).

### Cosa resta aperto
- **Convenzione fine mese da verificare con l'azienda:** su una fattura del 31/12 a 60FM
  la nostra regola dà il 31/03, l'altra convenzione diffusa il 28/02 (vedi test).
- Lo scenario ridotto (`--small`) con alcuni seed (1 su 200 provati) non trova un mese con
  4 fatture dello stesso cliente per il caso cumulativo: si ferma con un messaggio chiaro.
  I test usano un seed fisso; lo scenario completo non ha mai fallito.
- Non generati: file firmati `.p7m` (Fase 3), fatture con reverse charge o split payment,
  clienti ditte individuali con codice fiscale personale, bonifici con causale SEPA
  strutturata (RF). Da aggiungere se le interviste mostrano che servono.
- Le banche dei clienti e i loro ABI sono inventati; i comuni e i CAP sono reali.
