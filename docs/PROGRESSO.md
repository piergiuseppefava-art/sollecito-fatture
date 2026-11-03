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
  *Corretto in Fase 4:* l'altra convenzione non è "fine mese + 60 giorni" (darebbe l'1/3) ma
  "2 mesi commerciali dopo il mese della fattura, poi fine mese".
- Lo scenario ridotto (`--small`) con alcuni seed (1 su 200 provati) non trova un mese con
  4 fatture dello stesso cliente per il caso cumulativo: si ferma con un messaggio chiaro.
  I test usano un seed fisso; lo scenario completo non ha mai fallito.
- Non generati: file firmati `.p7m` (Fase 3), fatture con reverse charge o split payment,
  clienti ditte individuali con codice fiscale personale, bonifici con causale SEPA
  strutturata (RF). Da aggiungere se le interviste mostrano che servono.
- Le banche dei clienti e i loro ABI sono inventati; i comuni e i CAP sono reali.

## Fase 3 — Importazione (completata, 2026-11-03)

**Criterio "Finita quando" soddisfatto:** `uv run python -m app.importers.cli dataset --tenant
lorvani data/synthetic/seed-42` importa tutto il dataset senza errori (40 clienti, 77 referenti,
2.141 fatture con 2.484 rate, 45 note di credito tutte collegate, 2.049 movimenti) in ~25 s.
Rilanciato, salta tutti i 2.190 file e lascia identico il contenuto di ogni tabella (verificato
con un'impronta md5 delle righe, `updated_at` compreso). Il report elenca le anomalie e trova
**tutte e sole** quelle iniettate nella Fase 2 (4 per tipo). Test: 86 passati (37 nuovi).
Il database di sviluppo contiene ora il dataset seed-42 importato.

### Fatto
- **Configurazione** (`app/config.py`): carica e controlla `config/tenants/<slug>.yaml`
  (P.IVA e IBAN validi, colonne obbligatorie, conti esistenti, ruoli dei referenti) e crea o
  aggiorna il tenant; se la P.IVA nel database è diversa si ferma.
  Nel YAML: mappature dei CSV (`imports`) e `payment_terms` (codice gestionale → termini).
- **Lettura** (funzioni pure): FatturaPA con più documenti per file e namespace tolleranti;
  buste `.p7m` DER o base64, anche annidate (firma non verificata: il file è già passato
  dallo SdI); CSV generico con separatori, decimali, date e codifica da configurazione.
- **Fatture** (`app/importers/invoices.py`): cliente cercato per P.IVA (poi codice gestionale,
  poi codice fiscale) e creato se manca; rate dalle `DettaglioPagamento`; note di credito
  collegate alla fattura rettificata, anche se arriva dopo (seconda passata).
- **Scadenzario del gestionale** (`invoices_csv.py`): stesso formato comune dell'XML, stesse
  regole. Il generatore ora produce anche `scadenzario_gestionale.csv` (latin-1, virgola,
  date ISO; versione generatore 2): importare XML o CSV dà lo stesso stato del database.
- **Anagrafica** (`customers.py`): clienti e referenti senza doppioni; i referenti spariti
  dall'anagrafica vengono segnalati, non cancellati.
- **Estratto conto** (`bank.py`): Dare/Avere → importo con segno, conto dal nome del file
  o da `--conto`, tipo operazione salvato a parte dalla causale.
- **Anomalie**: tabella `import_issues` (impronta univoca: reimportare non le duplica) più
  controlli calcolati sui dati attuali nel report (`report.py`): a video per tipo e in CSV in
  `data/reports/`. Ogni file importato lascia un evento `file_imported` con i conteggi.
- **Comando** `app/importers/cli.py`: `tenant`, `fatture`, `anagrafica`, `estratto-conto`,
  `dataset`, `report`.
- Controlli di P.IVA e IBAN spostati in `app/identifiers.py` (il generatore li riusa).

### Decisioni prese
- **Rate inaffidabili** (confermato): senza `DatiPagamento` o con rate che non sommano al
  totale → una rata pari al totale senza scadenza; scadenza fuori da [data fattura, +365 gg]
  → rata con l'importo dell'XML ma senza scadenza. La scadenza la calcolerà la Fase 4.
- **XSD non valido** → importato con un avviso, se i dati necessari ci sono (confermato).
- **Rifiutati** (nulla di parziale nel database, solo l'anomalia): emittente diverso
  dall'azienda, XML/p7m/CSV illeggibile, colonne mancanti, conto non riconosciuto.
- **Documento già presente** (stessa chiave tipo + numero + data): saltato se uguale; se
  diverso, anomalia e **nessuna sovrascrittura** (un documento emesso non si modifica).
- **Clienti**: i documenti creano il cliente ma non lo modificano; l'anagrafica prevale
  (i valori vuoti non cancellano). Un codice gestionale con P.IVA diversa non abbina: anomalia
  (nel dubbio non si collega). Email dei referenti salvate in minuscolo.
- **Movimenti**: `dedup_key` = hash del contenuto + numero di occorrenza tra righe identiche
  nello stesso file; non dipende dalla riga, quindi gli estratti sovrapposti non duplicano.
- Dipendenza aggiunta: `asn1crypto` (approvata). Excel (`openpyxl`) rimandato al pilota.
- Colonne aggiunte oltre al piano: `bank_transactions.operation` (tipo operazione della banca,
  utile per riconoscere RiBa e insoluti) e `invoices.related_document_number/date`
  (riferimento come scritto nel documento, per collegare le note di credito arrivate prima).
- Campioni `.p7m` dei test firmati con un certificato di prova usa e getta (chiave non salvata);
  `.gitignore` li ammette solo in `tests/fixtures/`.

### Cosa resta aperto
- **Fase 4**: le 12 rate senza scadenza vanno calcolate dai termini (`payment_terms`); la
  riduzione delle rate da parte delle note di credito (allocazioni) non è ancora fatta.
- Le anomalie non si possono ancora segnare come risolte (servirà la dashboard, Fase 10).
- Se la banca cambia il testo di un movimento tra due esportazioni, la `dedup_key` cambia e
  il movimento risulterebbe doppio: da verificare con gli estratti reali del pilota.
- Cambio legittimo di P.IVA di un cliente (fusioni): oggi richiede un intervento manuale.
- Nessun endpoint API per caricare i file: solo comando da terminale.

## Fase 4 — Scadenzario (completata, 2026-11-03)

**Criterio "Finita quando" soddisfatto:** i test coprono tutti i codici di termine (DF, FM,
rate multiple, giorno fisso, rimessa diretta, mesi esclusi, due convenzioni di fine mese) e i
casi limite: 31 gennaio a 30 giorni (anche bisestile), 31/12 a 60FM, Ferragosto 2025/2026/2027,
Natale, Capodanno, Pasquetta, San Francesco (festa nazionale dal 2026). Le scadenze calcolate
coincidono con quelle del generatore per ogni giorno dal 2025 al 2028. Sul dataset seed-42 tutte
le 2.484 rate (scadenze e importi) e le 45 applicazioni delle note di credito coincidono con la
verità. Test: 149 passati (63 nuovi). Verificato con mutazioni che i test colgono gli errori
(un caso scoperto così è stato aggiunto: nota di credito parziale).

### Fatto
- `app/scheduling/terms.py`: sintassi `<giorni>[-<giorni>...]<DF|FM>[+<giorno fisso>]`, rate di
  pari importo (resto sull'ultima), mesi esclusi con slittamento al giorno N del mese dopo.
- `calendar.py`: giorni lavorativi con festivi nazionali; patrono solo se configurato
  (`scheduling.holidays_subdivision`). Scadenza utile = primo lavorativo uguale o successivo.
- `apply.py` (idempotente, un evento per ogni modifica, nessuna scrittura se non c'è nulla da fare):
  - scadenze mancanti dai termini: eccezione per cliente (`payment_terms_overrides`) >
    codice del gestionale (`payment_terms`) > `scheduling.default_terms`;
  - la "rata unica da calcolare" creata dall'importazione (riconosciuta dall'anomalia
    `senza_dati_pagamento` / `rate_non_quadrano`) si divide secondo i termini;
  - note di credito collegate → allocazione confermata `credit_note` dalla rata più vecchia.
- `aging.py`: rate e saldi a una data qualsiasi (`as_of`): contano le fatture emesse entro la
  data e le allocazioni confermate con origine (data contabile o data della nota) entro la data.
  Giorni di ritardo dalla scadenza utile, fasce configurabili, per cliente: scaduto per fascia,
  a scadere, senza scadenza, rata più vecchia, credito disponibile, saldo netto, abbinamenti
  in attesa.
- Report: `rata_senza_scadenza` (avviso) e `scadenza_xml_diversa_dai_termini` (informativo,
  per l'onboarding). Sul dataset sintetico entrambi a zero.
- Comandi: `app.scheduling.cli aggiorna` e `scadenzario [--al] [--csv]` (CSV rate e saldi in
  `data/reports/`); `dataset` dell'importazione esegue anche l'aggiornamento.

### Decisioni prese (confermate)
- Giorni di ritardo dalla scadenza utile, sia per le fasce sia per il sollecito.
- Festivi solo nazionali per default; patrono opzionale (la libreria lo applica alla provincia).
- Divisione della rata unica solo se creata dall'importazione come "da calcolare" e senza
  allocazioni. Una rata unica con importo esplicito e data scartata, con termini a più rate,
  resta senza scadenza (quale data a quale rata è incerto) e il report la segnala.
- Note di credito dalla rata più vecchia; credito che avanza e note non collegate restano
  credito disponibile del cliente, non attribuito a rate.
- Mesi esclusi aggiunti ora come opzione (generale, per codice gestionale o per cliente).
- **Correzione rispetto al piano:** la seconda convenzione di fine mese è
  `add_months_then_eom` (N/30 mesi commerciali dopo il mese della fattura, poi fine mese: 31/12
  a 60FM → 28/02), non "fine mese + N giorni" (darebbe l'01/03). Ammessa solo con giorni
  multipli di 30.
- Una nota di credito si collega solo a una fattura dello stesso cliente (prima bastava il numero).

### Cosa resta aperto
- **Convenzione di fine mese da verificare con il pilota:** la guida indica come più diffusa
  "data + N giorni, poi fine mese"; molti gestionali usano invece i mesi commerciali. La
  differenza è grande (fattura del 31/01 a 30FM: 31/03 contro 28/02). Il controllo
  `scadenza_xml_diversa_dai_termini` del report lo rivelerà sui dati reali.
- Le cifre dello scadenzario nel database di sviluppo sono gonfiate (tutto risulta scaduto)
  finché la Fase 5 non abbina gli incassi alle rate.
- Calcolo a una data passata: un'allocazione annullata (es. RiBa insoluta) non conta nemmeno
  nei giorni prima dell'annullamento. Da rivedere se la simulazione della Fase 6 ne ha bisogno.
- Le anomalie d'importazione sulle rate (`senza_dati_pagamento` ecc.) restano nel report anche
  dopo il calcolo della scadenza: andranno segnate come risolte dalla dashboard (Fase 10).
