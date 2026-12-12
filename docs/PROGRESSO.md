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
- **Schema XSD** ufficiale in `app/importers/schemas/fatturapa/` (copie non modificate, sha256 nel README);
  `app/importers/fatturapa_schema.py` lo carica senza rete (servirà alla Fase 3).

### Decisioni prese
- Dipendenze aggiunte: `lxml`, `holidays`, `pyyaml` (approvate).
- Schema in `app/importers/schemas/fatturapa/` invece di `synthetic/xsd/` (come da piano), perché lo usa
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

## Fase 5 — Riconciliazione incassi (completata, 2026-11-04)

**Criterio "Finita quando" soddisfatto:** sul dataset seed-42 **zero abbinamenti automatici
sbagliati** e **98,5%** degli incassi da clienti abbinato senza intervento manuale (1.700 su
1.726 tra bonifici e RiBa: 1.696 identici alla verità, 4 equivalenti — vedi sotto). Il resto:
16 proposte (tutte corrette, da confermare) e 6 in coda manuale; i 4 secondi bonifici dei
pagamenti doppi restano non abbinati, come nella verità, e la loro restituzione è collegata.
Su 2.484 rate, 2.422 hanno il residuo identico alla verità; le 62 diverse dipendono tutte
dalle 16 proposte e dai 6 movimenti in coda (le chiude una persona).
Misura riproducibile: `uv run python -m synthetic.evaluate_reconciliation data/synthetic/seed-42`.
**Robustezza su altri dataset** (generati con altri seed, nel database di test): 5 scenari
completi (seed 1, 2, 3, 7, 99) e 20 ridotti (seed 100-119): **zero abbinamenti automatici
sbagliati in tutti e 25**, nessun IBAN confermato per il cliente sbagliato; senza intervento
99,2-99,5% sui completi, 91,9-99,4% sui ridotti (i valori più bassi sono più proposte, non
errori). Una sola proposta sbagliata su 25 dataset (vedi "Cosa resta aperto").
Test: 200 passati (51 nuovi: lettura causali, nomi, combinazioni, livelli, trappole,
RiBa insolute, restituzioni, comandi manuali, LLM finto, dataset ridotto). Verificato con 12
mutazioni del codice che i test colgono la rimozione di ogni regola di sicurezza (due non
erano colte: aggiunti i test mancanti).

### Fatto
- **Migrazione:** `customer_bank_accounts` (IBAN per cliente: confermato / suggerito /
  rifiutato, con chi e da quale movimento) e `reconciliation_results` (un esito per movimento:
  tipo, cliente riconosciuto e come, livello, regola, motivo della coda, movimento collegato).
  Il movimento importato resta intatto; quanto è abbinato si calcola dalle allocazioni.
- **Configurazione** `reconciliation:` in `lorvani.yaml`: tipo di movimento dalla descrizione
  dell'operazione, schema della causale RiBa, tolleranza (25 €, solo per proporre), soglia di
  somiglianza dei nomi, limiti delle combinazioni, LLM. Il formato del numero fattura viene
  da `numbering` (già presente).
- **Motore** (`app/reconciliation/engine.py`), movimenti in ordine di data contabile e solo
  fatture già emesse a quella data:
  - livello 0: giroconti (IBAN di un conto dell'azienda), spese, interessi, uscite ignorati;
    RiBa insoluta → annulla l'allocazione dell'accredito con lo stesso numero effetto e
    scadenza (la rata si riapre); restituzione di un incasso in coda → collegata;
  - livello 1: numeri di fattura nel formato normale + importo uguale a una sola combinazione
    delle loro rate → confermato; una sola fattura citata, importo minore e ordinante
    riconosciuto come quel cliente → acconto confermato (decisione A);
  - livello 2: nessun numero, cliente certo, importo uguale a una sola combinazione plausibile
    (una rata, le rate con la stessa scadenza, le più vecchie in ordine, le fatture del mese
    citato) → confermato;
  - livello 3 (proposte): numero scritto in un altro formato, nome simile (`rapidfuzz`),
    importo poco minore di una rata (spese trattenute), acconto da un ordinante diverso;
  - livello 4: LLM (spento), livello 5: coda con il motivo.
- **Comandi** `app.reconciliation.cli`: `esegui`, `coda`, `conferma`, `rifiuta`, `abbina`,
  `ignora`, `annulla`, `iban`. Le decisioni di una persona non vengono riproposte dal motore
  e lasciano un evento con l'autore; confermare o abbinare a mano insegna l'IBAN.
  `dataset` dell'importazione esegue anche la riconciliazione.
- **Valutazione** `synthetic/evaluate_reconciliation.py` (l'applicazione non legge mai la
  verità): esito per movimento, per caso difficile e per regola; residuo di ogni rata contro
  `rate_al_riferimento.csv`; ogni IBAN imparato contro il vero titolare.

### Decisioni prese
- **A (confermata):** acconto con numero di fattura confermato se l'ordinante è riconosciuto
  come il cliente della fattura; dalla rata più vecchia o da quella dichiarata ("rata 2").
- **B (confermata):** pagatore del gruppo con numero e importo esatti → confermato; IBAN solo
  suggerito. In più: IBAN confermato in automatico **solo con nome identico** al cliente,
  forma societaria compresa. Un nome senza forma societaria può essere troncato dalla banca:
  nel dataset "COLOMBO IMPIANTISTICA LOMBARDA" è la holding del gruppo, non il cliente.
- **C (confermata):** nessun abbuono. Le spese trattenute lasciano un residuo di pochi euro;
  l'esito registra la `differenza` per la soglia della Fase 6.
- **D (confermata):** LLM spento per default; `claude-opus-5-5`, effort `low`, output JSON a
  schema, fallback lato server in caso di rifiuto; sceglie solo id di rate tra quelle passate,
  confidenza massima 0,9, importi distribuiti dal codice; causale e ordinante passati come dati.
- **Niente ricerca su qualunque sottoinsieme delle rate di un cliente** (scostamento dalla
  guida): con 30 rate aperte un importo qualsiasi coincide al centesimo con un sottoinsieme
  sbagliato con buona probabilità. Si cercano solo combinazioni plausibili; la ricerca libera
  resta sulle rate delle fatture citate (fino a 16, oltre: rate più vecchie per fattura).
- **Unicità:** si conferma solo se la combinazione è unica; rate di pari importo della stessa
  fattura sono equivalenti → la più vecchia (art. 1193 c.c.: in mancanza di dichiarazione il
  pagamento va al debito scaduto, poi al più antico).
- **"Equivalenti" nella misura:** 4 acconti di un cliente cronico sono imputati dal sistema
  alla rata più vecchia, il generatore li aveva messi su una rata successiva della stessa
  fattura. Residuo della fattura identico; contati a parte, non come corretti.
- **Protezioni in più:** una rata con un abbinamento proposto non si conferma con un altro
  movimento; se la causale cita (in altro formato) una fattura diversa da quella trovata per
  importo, diventa proposta; IBAN legato a più clienti non basta a riconoscere il cliente;
  IBAN e nome in conflitto → cliente sconosciuto.
- **Idempotenza:** si elaborano i movimenti nuovi e quelli in coda decisi dal sistema; i
  movimenti in coda si riprovano nella stessa esecuzione finché qualcosa cambia, così una
  seconda esecuzione non cambia nulla.
- **Eventi** con identificativi, regola e importi, senza causale né nomi (dati personali).

### Cosa resta aperto
- **Metriche su dati sintetici:** il dataset l'abbiamo generato noi, conoscendo i casi
  difficili; le percentuali sui dati reali saranno più basse (causali e gestionali diversi).
  Vanno rimisurate sul pilota, con un campione verificato a mano.
- **Causale troncata a 140 caratteri** (limite SEPA): 2 bonifici cumulativi di Locatelli citano
  solo le prime fatture; vanno in coda con il motivo, e a cascata altri 2 dello stesso cliente.
  Potrebbe aiutare l'LLM o un abbinamento manuale assistito.
- **LLM mai provato con l'API vera** (manca la chiave): provato solo con un client finto.
  Prima di accenderlo: chiave in `.env`, prova su un campione, costi; sui dati reali va
  previsto nel DPA l'invio delle causali.
- **Ordine di importazione:** un estratto conto più vecchio importato dopo uno più recente
  verrebbe abbinato contro i residui attuali. Da gestire se il pilota lo richiede.
- **Le proposte bloccano il sollecito** delle rate interessate finché una persona decide
  (`coda`); senza dashboard (Fase 10) si usano i comandi.
- Le regole del tipo di operazione e lo schema RiBa sono quelli delle banche finte: vanno
  adattati agli estratti reali del pilota.
- **Proposta "spese trattenute" che sbaglia per coincidenza** (1 caso su 25 dataset, seed 111
  ridotto): un acconto senza causale differiva di 14,28 € dal residuo di un'altra fattura dello
  stesso cliente ed è stato proposto lì. È una proposta con il motivo esplicito, non una
  conferma. Se sui dati reali succede spesso: limitare la regola ai bonifici dall'estero
  (dove le spese trattenute esistono davvero) o ridurre la tolleranza.
- **Prima di pubblicare il prototipo (es. LinkedIn):** alcuni nomi e codici dei dati sintetici
  coincidono con realtà esistenti ("Credito Padano" è una BCC di Cremona; l'ABI 05387 usato per
  una banca dei clienti è di BPER Banca); P.IVA e IBAN hanno cifre di controllo valide e
  possono coincidere per caso con soggetti reali. Da sostituire con nomi e codici chiaramente
  di fantasia prima di mostrare schermate o rendere pubblico il repository.

## Fase 6 — Motore di escalation (completata, 2026-11-06)

**Criterio "Finita quando" soddisfatto** (precisato il 2026-11-05: "nessun sollecito
ingiustificato"; ai puntuali solo solleciti legati ai casi difficili): facendo lavorare il
motore giorno per giorno sui 12 mesi di seed-42 (1/11/2025 – 31/10/2026, 16 s) con un
operatore simulato che approva tutto, **zero solleciti ingiustificati**, zero azioni in pausa,
nei festivi o nei giorni non d'invio, zero salti o anticipi di livello. Azioni: 296 preavvisi,
105 primi solleciti, 25 secondi, 20 telefonate, 18 messe in mora, 8 segnalazioni per il
recupero legale; 82 pratiche chiuse per pagamento, 10 aperte alla fine.
Per profilo: i lievi ricevono primi e secondi solleciti (mai oltre), cronici e problematici
arrivano a messa in mora e recupero legale. **Puntuali:** 10 solleciti a 2 clienti, tutti su
rate davvero scadute e legate a casi difficili (pagamento cumulativo mensile, attesa della
nota di credito); nessun puntuale senza casi difficili è stato sollecitato.
Misura riproducibile: `uv run python -m synthetic.evaluate_dunning data/synthetic/seed-42`
(simula e annulla tutto).
**Robustezza** (altri dataset generati, importati e simulati nel database di test): 5 scenari
completi (seed 1, 2, 3, 7, 99, 12 mesi) e 10 ridotti (seed 100-109, 6 mesi): **zero solleciti
ingiustificati, zero errori di calendario e di sequenza in tutti e 15**, nessun puntuale senza
casi difficili sollecitato. Sui completi 103-118 primi solleciti e 9-11 recuperi legali l'anno;
i solleciti ai puntuali (87 in tutto) sono tutti su casi difficili veri: nota di credito
attesa, RiBa insoluta, acconto senza causale, pagamento cumulativo, scadenza sbagliata
nell'XML. Solleciti incrociati con un pagamento non ancora visibile: 7-17 l'anno.
Test: 236 passati (36 nuovi). Verificato con 20 mutazioni del codice (una regola tolta alla
volta) che i test colgono ognuna; i giorni d'invio non erano colti, aggiunto il test.

### Fatto
- **Migrazione:** `dunning_actions` (azione proposta: livello, tipo messaggio / attività /
  preavviso, canale, modello, stato, approvazione, problemi, totale, chi ha deciso e quando) e
  `dunning_action_items` (rate citate con residuo e ritardo fissati dal codice quel giorno:
  serviranno alla tabella del messaggio, Fase 7). Pratiche con `opened_on` / `closed_on` (data
  di lavoro del motore, anche simulata) e nuovo esito `below_threshold`. Vincoli: una sola
  azione in attesa per pratica; un'azione da approvare non la approva il motore.
- **Scadenzario a una data** (`app/scheduling/aging.py`): tolto il limite della Fase 4. Una
  RiBa insoluta paga la rata dall'accredito fino alla data contabile dell'insoluto; le proposte
  contano dalla loro data; gli incassi si possono tagliare a un giorno diverso
  (`payments_as_of`).
- **Configurazione** `dunning:` in `lorvani.yaml`: 5 livelli (sollecito cortese a +10 giorni
  dalla scadenza utile, fermo dopo 15, telefonata dopo 10, messa in mora via PEC dopo 15,
  recupero legale dopo 30), tutti da approvare; preavviso a 5 giorni solo per i bonifici;
  soglia 50 €; residuo minimo per rata 25 €; invio lun-gio, festivi esclusi, pause 8-25 agosto
  e 23 dicembre – 6 gennaio; estratto conto visibile il giorno dopo; pagamento parziale che
  ripete il livello; azione scartata riproposta dopo 7 giorni.
- **Motore** (`app/dunning/engine.py`), data di lavoro come parametro (mai l'orologio):
  rate sollecitabili = scadute da almeno 10 giorni, residuo ≥ 25 €, fattura non bloccata;
  pratica aperta sopra soglia, chiusa quando le rate dell'ultimo sollecito sono pagate (le più
  recenti ripartono da capo) o quando lo scaduto scende sotto soglia. Clienti saltati: blocco,
  promessa non scaduta (alla scadenza diventa mantenuta / non mantenuta), abbinamento proposto,
  movimento in coda attribuito al cliente. Contatto mancante (email o PEC) o nota di credito
  da attribuire → serve una persona. Un'azione in attesa resta tale se rate e residui non
  cambiano, altrimenti è superata e riproposta. Preavvisi una sola volta per rata. Non si torna
  indietro nel tempo; rieseguito lo stesso giorno non cambia nulla.
- **Eventi:** ogni decisione per cliente (esito e motivo) solo quando cambia rispetto al giorno
  prima; azioni proposte, approvate, scartate, superate; pratiche aperte e chiuse; promesse;
  blocchi. Solo identificativi, date e importi.
- **Comandi** `app.dunning.cli`: `esegui`, `azioni`, `pratiche`, `approva`, `scarta`, `blocca`,
  `sblocca`, `promessa`, `simula` (annulla tutto senza `--commit`).
- **Misura** `synthetic/evaluate_dunning.py`: residuo vero di ogni rata citata al giorno
  dell'estratto disponibile, dalla verità (allocazioni, note di credito, insoluti); azioni per
  mese, profilo e livello; controlli di calendario e sequenza; solleciti ai puntuali uno per
  uno con i casi difficili.

### Decisioni prese
- **Criterio della fase** (confermato): nessun sollecito ingiustificato per nessun cliente;
  ai puntuali ammessi solo quelli legati ai casi difficili, elencati.
- **Pagamento parziale** (confermato): ripete lo stesso livello con il nuovo residuo, una
  volta sola; poi si sale.
- **Preavviso** (confermato): acceso solo per i bonifici e per chi non ha una pratica aperta.
- **Primo sollecito a +10 giorni**, non +7 come nell'esempio della guida: nel dataset i
  bonifici dei puntuali arrivano fino a 7 giorni dopo la scadenza (weekend, Pasquetta) e
  l'estratto si vede il giorno dopo.
- **Residuo minimo per rata 25 €** (`min_installment_residual_eur`): senza, un puntuale
  arrivava al recupero legale per 58 € di spese bancarie trattenute su 5 rate. Chiude la
  decisione C della Fase 5: nessun abbuono, il residuo resta nello scadenzario, ma non si
  sollecita.
- **Livelli e intervalli contano dall'approvazione**, non dalla proposta: se una persona
  approva 3 giorni dopo, il livello successivo slitta di 3 giorni.
- **Le proposte di abbinamento e i movimenti in coda bloccano l'intero cliente** (come la
  guida), non solo le rate interessate: è la scelta prudente.
- **Dopo l'ultimo livello** il motore non propone altro: la pratica resta aperta finché una
  persona la chiude (recupero legale, stralcio) o il cliente paga.
- **Attività (telefonata)** anche il venerdì: i giorni d'invio valgono solo per i messaggi;
  pause e festivi valgono per tutto.
- **Simulazione:** l'operatore simulato approva ogni azione il giorno stesso; le proposte
  della riconciliazione invece restano senza decisione per tutto l'anno.

### Cosa resta aperto
- **Clienti bloccati a lungo nella simulazione:** le 16 proposte e i 6 movimenti in coda di
  seed-42 non vengono mai decisi, così alcuni clienti restano senza solleciti per mesi
  (843 giorni-cliente in tutto). Con la coda gestita ogni giorno (Fase 10) il blocco dura poco;
  la dashboard dovrà mostrare da quanto un cliente è bloccato.
- **Solleciti incrociati con il pagamento:** 10 solleciti partono il giorno dopo un pagamento
  che il motore non può ancora vedere (estratto con un giorno di ritardo). Prima di inviare
  (Fase 8) va ricontrollato il residuo con l'ultimo estratto.
- **Azioni approvate ma non inviate:** se il cliente paga tra l'approvazione e l'invio, l'invio
  (Fase 8) deve accorgersene: in questa fase "approvata" equivale a "inviata".
- **Nota di credito non attribuita:** il motore la sottrae per la soglia e chiede una persona;
  nel dataset non capita (tutte le note sono collegate).
- **Statistiche del database nella simulazione:** tutta in una transazione, autovacuum non vede
  le tabelle che crescono; lo script fa `ANALYZE` ogni mese simulato (senza, 10 minuti invece
  di 20 secondi). Nell'uso quotidiano non serve.
- **Incidente del 2026-11-05:** un `alembic downgrade` lanciato per errore sul database
  principale ha tolto due migrazioni; ricostruito da seed-42 (stessi numeri: 1.930 allocazioni
  confermate, 16 proposte, 20 annullate). In `CLAUDE.md` la regola di non farlo più.

## Fase 7 — Generazione dei testi (completata, 2026-11-06)

**Criterio "Finita quando" soddisfatto:** campione letto e approvato (tono adatto al
livello, 2026-11-06); controlli automatici senza errori. Facendo lavorare il motore sull'anno di seed-42 e
componendo il messaggio di ogni azione: **521 messaggi, zero errori nel controllo dei dati**
(ogni importo e ogni data nel testo sono tra quelli calcolati dal codice; fatture, totale e
IBAN ci sono tutti): 296 preavvisi (240 in italiano, 56 in inglese), 105 primi solleciti,
25 secondi, 18 messe in mora, 77 ringraziamenti; 20 telefonate e 8 recuperi legali hanno
una scheda.
**Robustezza** (altri dataset, database di test): seed 1, 7, 99 e ridotti 100 e 105, da 67
a 561 messaggi ciascuno, **zero errori nel controllo dei dati**; qui compaiono anche
solleciti, messe in mora e ringraziamenti in inglese (14 cortesi, 10 fermi, 5 messe in
mora, 7 ringraziamenti). Messaggi senza destinatario: solo clienti senza alcuna email o
esteri senza PEC, già segnalati dal motore (`manca_email`, `manca_pec`) e quindi da
approvare.
Campione da leggere: `uv run python -m synthetic.review_messages data/synthetic/seed-42`
→ `data/reports/messaggi/` (39 file: due per modello, lingua e tipo di cliente, più schede).
Test: 266 passati (30 nuovi). Verificato con 20 mutazioni (una regola tolta alla volta) che
i test colgono ognuna; il controllo dei dati dentro il compositore non era colto, aggiunto
il test con un modello aziendale che scrive una data e un importo a mano.

### Fatto
- **Modelli** in `config/templates/it.yaml` e `en.yaml` (sostituibili per azienda in
  `config/tenants/<slug>/templates/`): preavviso, cortese, fermo, messa in mora, conferma
  della promessa, ringraziamento. Formati di importi e date, intestazioni della tabella,
  causale suggerita, firma, note su pagamento parziale e promessa mancata, parole vietate
  nell'apertura: tutto per lingua. Segnaposti con `string.Template` (nessuna dipendenza).
- **Configurazione** `messaging:` in `lorvani.yaml`: mittente, risposta
  `{ref}@risposte...` (pratica-<id> o cliente-<id>, per la Fase 8), conto per il pagamento,
  lingue per paese ed eccezioni per cliente, commerciale in copia dal secondo sollecito,
  soglie dello storico del cliente, LLM dell'apertura (spento).
- **Compositore** (`app/messaging/compose.py`): dall'azione al messaggio in bozza
  (`messages`, stato `draft`) collegato all'azione: oggetto, apertura, tabella testo e
  HTML con i residui e i ritardi fissati dal motore, totale, dati per il bonifico, chiusura,
  firma; destinatari (amministrazione, altrimenti l'unico referente; PEC per la messa in
  mora); fatture da allegare (numero e file d'origine) in `messages.attachments`; come è
  stato composto in `messages.generation`. Prima di salvare rilegge il testo
  (`app/messaging/checks.py`): se un dato non torna il messaggio non viene salvato.
- **Apertura** (`app/ai/opening.py`): frase fissa scelta dallo storico del cliente
  (buon pagatore / ritardi occasionali / frequenti: solleciti ricevuti negli ultimi 12 mesi),
  oppure scritta da Claude se attivo. Il modello riceve solo categorie (livello, tono,
  lingua, tipo di cliente, pagamento parziale, promessa mancata): niente nomi, importi,
  date. Controlli: niente cifre, mesi o giorni, indirizzi, parole legali o minacce dove non
  previste, lunghezza. Una seconda possibilità, poi la frase fissa. Una chiamata per
  combinazione di categorie (cache). La messa in mora non passa mai dall'LLM.
- **Avvisi** (nuovo tipo di azione `notice`): ringraziamento quando si chiude pagata una
  pratica con almeno un sollecito inviato; conferma quando una persona registra una
  promessa (`promessa` del comando dei solleciti), con data e importo.
- **Attività**: scheda per chi telefona o segue il recupero (contatti, fatture, storico
  fino a quel giorno, promesse), `mostra AZIONE`.
- **Ciclo di vita:** un'azione superata o scartata scarta anche il messaggio in bozza.
- **Comandi** `app.messaging.cli`: `genera` (azioni in attesa o approvate senza messaggio:
  serve anche come anteprima per l'approvazione), `mostra`.
- **Migrazione:** `messages.attachments`, `messages.generation`; tipo di azione `notice`.

### Decisioni prese
- **Senza chiave dell'API** (confermato): LLM spento, provato solo con un client finto
  (risposta buona, risposta con cifre e "istruzioni", risposta legale, nessuna risposta).
- **Allegati PDF rimandati alla Fase 8** (confermato): ora il messaggio dice quali fatture
  allegare e da quale file XML.
- **Ringraziamento e conferma della promessa creati dal motore** (confermato).
- **Testo neutro sul numero di fatture** ("quanto indicato qui sotto"): le frasi fisse
  dicevano "alcune fatture" anche per una sola fattura.
- **Causale nei modelli, per lingua** ("Saldo fatture …" / "Invoices …"); oltre 140
  caratteri (limite SEPA) diventa "Saldo fatture cliente C0017": una causale troncata dalla
  banca è proprio uno dei casi che finiscono in coda nella riconciliazione.
- **Paragrafi su una riga** nei modelli: l'a capo lo fa il programma di posta (con i nomi
  lunghi le righe spezzate a mano uscivano frastagliate).
- **Senza referente amministrativo** si scrive all'unico contatto con email (spesso
  l'ufficio acquisti), invece di non scrivere affatto.
- **Messa in mora**: testo fisso con l'intestazione "BOZZA — modello da far validare a un
  avvocato", termine di 15 giorni nel modello, interessi D.Lgs. 231/2002 esclusi
  (`late_interest: false`, non implementato).
- **"=parola"** nelle parole vietate: vieta la parola intera ("court" ma non "courtesy",
  falso positivo trovato dai test).

### Cosa resta aperto
- **Inglese poco esercitato su seed-42:** i due clienti esteri sono puntuali e ricevono
  solo preavvisi; solleciti e messa in mora in inglese sono coperti dai test, non dal
  dataset.
- **LLM mai provato con l'API vera:** prima di accenderlo, chiave in `.env`, prova sul
  campione, confronto con le frasi fisse; nel DPA va previsto l'invio delle categorie
  (nessun dato personale).
- **Messa in mora:** il modello va fatto validare da un avvocato prima di usarlo davvero.
- **Allegati PDF e invio:** Fase 8 (che deve anche ricontrollare il residuo prima di
  inviare, vedi Fase 6).
- **Messa in mora ai clienti esteri:** non hanno PEC; il motore la segnala (`manca_pec`) e
  serve un altro canale (raccomandata o email), da decidere con l'azienda.
- **Lingue:** solo italiano e inglese; un cliente tedesco riceve l'inglese (eccezione per
  cliente in `customer_languages`).

## Fase 8 — Invio e ricezione email (completata, 2026-11-06)

**Criterio "Finita quando" soddisfatto:** con `uv run python -m scripts.demo_fase8` (database
`sollecito_demo` rifatto da zero, seed-42, giornata del 12/3/2026) in Mailpit arrivano i 5
solleciti del giorno, con le copie di cortesia in PDF ricostruite dagli XML originali; 2
solleciti proposti non partono perché il cliente aveva pagato proprio quel giorno (ricontrollo
prima dell'invio). Le 4 risposte simulate finiscono collegate alla pratica giusta: per
indirizzo `pratica-<id>@` (2), per mittente (1, con la sua pratica aperta) e una di uno
sconosciuto resta da smistare. Provato anche il webhook vero (Mailpit → server FastAPI →
risposta registrata e collegata). Test: 288 passati (22 nuovi). Verificato con 19 mutazioni
che i test colgono ognuna; "si ferma se Mailpit è spento" non era colta, aggiunto il test.

### Fatto
- **Invio** (`app/messaging/send.py`): interfaccia `Sender`, trasporto SMTP con la libreria
  standard verso Mailpit; rifiuta qualunque server non locale e qualunque trasporto diverso
  da `mailpit` (nessuna email reale in sviluppo). Email con testo e HTML, PDF allegati,
  Reply-To della pratica, Message-ID salvato nel messaggio.
- **Uscita** (`app/messaging/outbox.py`, comando `invia`): solo nei giorni d'invio (anche per
  preavvisi e avvisi); azioni approvate da più di 3 giorni superate; residui ricalcolati con
  tutti gli estratti importati e blocchi / promesse / abbinamenti in attesa ricontrollati con
  le regole del motore: se qualcosa è cambiato il messaggio non parte e l'azione è superata
  (il motore la ripropone con i dati nuovi; il livello della pratica torna all'ultima azione
  valida); senza destinatario resta in attesa; con Mailpit spento si ferma senza perdere nulla.
- **PDF** (`app/messaging/pdf.py`, `reportlab`): copia di cortesia dall'XML originale cercato
  nelle cartelle `messaging.invoice_archive`, riconosciuto per nome e impronta sha256 (righe,
  riepilogo IVA, totale, scadenze, IBAN, nota "priva di valore fiscale"); senza originale, i
  dati del database. Il parser FatturaPA ora legge righe e riepilogo IVA (non salvati).
- **Messa in mora**: non parte da sola; `esporta-pec AZIONE` la impagina in PDF, una persona
  la invia via PEC e la registra con `segna-inviata`.
- **Ricezione** (`app/messaging/inbound.py`): una sola strada per webhook di Mailpit, webhook
  generico JSON (pronto per Postmark/SES) e comando `ricevi`. Scarta le nostre email e quelle
  di altri domini, i duplicati (anche con un indice unico nel database, per webhook e lettura
  contemporanei); collega per indirizzo, per In-Reply-To/References, per mittente; se il
  cliente è noto ma la pratica no, usa la sua pratica aperta. Salva come `received` (da
  classificare, Fase 9), con il testo intatto come dato non fidato; inoltra una copia
  all'amministrazione.
- **Server** (`app/api/main.py`, FastAPI): `/health`, `/webhooks/inbound/mailpit` (scarica
  l'email grezza dall'API locale di Mailpit e recupera anche le risposte non segnalate),
  `/webhooks/inbound`; token facoltativo (`WEBHOOK_TOKEN`).
- **Demo** (`scripts/demo_fase8.py`) sul database separato `sollecito_demo` (`SOLLECITO_DB=demo`
  per comandi e server); `simula-risposta` per provare il giro a mano.
- **Migrazione:** indice unico sui Message-ID dei messaggi in entrata.

### Decisioni prese
- **Mailpit** come casella per la demo (confermato); nessun servizio reale né dominio per ora.
- **Dipendenze** (confermate): fastapi, uvicorn, reportlab; httpx solo nei test.
- **PDF dall'XML originale** (confermato), con il riepilogo dal database come riserva.
- **Database `sollecito_demo` separato** (confermato): il registro eventi è in sola aggiunta,
  una demo nel database principale resterebbe per sempre.
- **Il webhook di Mailpit non basta da solo:** verificato che con 6 email nello stesso
  secondo non parte nessuna notifica. Ogni webhook recupera quindi tutte le risposte
  mancanti, e `ricevi` può girare da cron come rete di sicurezza.
- **Messaggi troppo vecchi non si inviano** (3 giorni, in configurazione): un sollecito
  approvato e rimasto fermo va ricalcolato, non spedito con dati vecchi.
- **Nessun invio di sabato, domenica, festivi e pause anche per ringraziamenti e preavvisi.**

### Cosa resta aperto
- **Rimbalzi e consegna:** con Mailpit non si simulano; lo stato `bounced` e la segnalazione
  del contatto arriveranno con gli eventi di un servizio reale (Postmark/SES).
- **Servizio reale:** per un pilota servono dominio, SPF/DKIM/DMARC e l'invio dal dominio
  dell'azienda; il webhook generico e l'interfaccia `Sender` sono già pronti.
- **Sicurezza del server:** in sviluppo ascolta solo su 127.0.0.1; prima di esporlo servono
  `WEBHOOK_TOKEN` (o la firma del provider) e HTTPS.
- **Risposte non collegate** (mittente sconosciuto): restano senza cliente; vanno smistate
  dalla coda della dashboard (Fase 10).
- **Allegati delle risposte** (es. contabili di bonifico): si registra solo nome e tipo.
- **Messa in mora ai clienti esteri:** senza PEC serve un altro canale (vedi Fase 7).

## Fase 9 — Classificazione delle risposte (codice completato, 2026-11-08)

**Criterio "Finita quando" soddisfatto sull'insieme di verifica:** Claude Opus 5.5 (effort
`low`) classifica correttamente il 100% delle 60 risposte di verifica (mai usate per
ritoccare il prompt), stabile su 3 ripetizioni, e nessuna contestazione diventa promessa o
"già pagato" (errori critici: 0 su tutti gli insiemi e tutti i modelli provati). Misura:
`uv run python -m synthetic.evaluate_replies --insieme verifica`. Test: 389 passati
(44 nuovi). **Da chiudere:** demo con il modello vero (credito API esaurito durante le
prove: `scripts.demo_fase9` provata solo con `--senza-api`), revisione delle etichette e
insieme di risposte scritte dall'utente (vedi "Cosa resta aperto").

### Fatto
- **Classificatore** (`app/replies/classifier.py`): una chiamata a Claude con output JSON
  (schema con enum): categoria, altre categorie, confidenza, frammenti copiati alla lettera
  (data promessa, importo, fatture, nuovo indirizzo), documenti richiesti, riassunto.
  Il testo del cliente arriva come dato, con l'istruzione di non seguirne le istruzioni.
- **Il codice calcola, il modello copia** (`app/replies/extract.py`): ogni frammento deve
  comparire nell'email; date (italiano, inglese, tedesco, francese, con convenzioni scritte
  nel modulo), importi, numeri di fattura e indirizzi li interpreta il codice. Un frammento
  riformulato dal modello viene scartato (successo una volta con Haiku: va in coda).
- **Testo inviato al modello:** senza il nostro sollecito citato (anche se il cliente
  risponde sotto la citazione), senza firma e avvisi legali, con IBAN e numeri lunghi
  (telefoni, P.IVA, CRO) mascherati.
- **Regole di sicurezza nel codice:** contestazione vista dal modello = contestazione (ferma
  ogni altra azione automatica); soglie di confidenza per categoria (0,80; 0,90 per
  documenti e contatti); classificazione incerta o "altro" = coda manuale senza azioni.
- **Azioni** (`app/replies/actions.py`), attore `classificatore`, ognuna nel registro eventi:
  già pagato → sospensione di 5 giorni lavorativi (una volta in 90 giorni, poi decide una
  persona); promessa → promessa con conferma al cliente; data vaga → promessa senza
  conferma, da verificare; senza data / passata / oltre 60 giorni / dopo una promessa
  mancata → sospensione di 7 giorni e coda; contestazione → blocco delle fatture citate (o
  del cliente), inoltro al commerciale e a `forward_disputes_to`; documenti → avviso
  `invio_documenti` con le copie in PDF ai referenti in anagrafica (mai al mittente), in
  approvazione; DDT e certificati → coda; dilazione → sospensione di 5 giorni e coda;
  contatto sbagliato → proposta da confermare (`contatto conferma|rifiuta`); risposta
  automatica → nulla. Ogni risposta in coda sospende il sollecito di 5 giorni, una volta
  nella finestra (aggiunta mia: chi ha risposto non va sollecitato prima che lo si legga).
- **Stati delle risposte:** `received` → `classified` (gestita in automatico) o `to_review`
  (coda manuale, con "da fare") → `reviewed` (gestita da una persona). Mittente sconosciuto:
  coda senza chiamare il modello; `collega MESSAGGIO CLIENTE` e si riclassifica.
- **Dove parte:** `app.replies.cli classifica`, in automatico dopo `ricevi` e dopo i webhook
  (in sottofondo, sessione propria; un errore lascia le risposte da classificare).
- **Migrazione:** stati `classified`, `to_review`, `reviewed`; motivi di blocco
  `payment_claimed`, `under_review`. Configurazione `replies:` nel file dell'azienda.
- **Misura** (`synthetic/evaluate_replies.py`): 130 risposte etichettate in
  `synthetic/replies/` (40 sviluppo, 60 verifica, 30 difficili); cache delle risposte per
  modello e versione del prompt, ripetizioni, costo e tempi, rapporto in
  `data/reports/risposte/`. Prove: circa 2,50 $ in tutto.
- **Demo** (`scripts/demo_fase9.py`): 8 risposte simulate ai solleciti del 12/3/2026,
  classificazione, azioni e motore del giorno dopo, sul database `sollecito_demo`.
- **Corretto durante la demo:** l'avviso con i documenti era legato alla pratica e il
  motore lo superava (lo considera un suo sollecito; e ne ammette uno solo in attesa per
  pratica): ora sta fuori dalla pratica. Le rate non ancora scadute in tabella non hanno
  più un "ritardo" (era il valore assoluto dei giorni alla scadenza).

### Decisioni prese
- **Modello: Sonnet 5.5, effort `low`** (scelta dell'utente, 2026-11-08: fascia media per
  spendere meno; ~0,23 centesimi a risposta). Prima era Opus 5.5, il più preciso. Confronto con Haiku 5.5 e Sonnet 5.5
  (effort low e medium): tutti al 100% sulla verifica, ma sui casi difficili Opus 93–97%
  contro 86,7% e nessuna decisione automatica sbagliata (Haiku 2–3, Sonnet 1–2). Costo
  ~3,5 $ ogni 1.000 risposte (Haiku 0,10 $, Sonnet 2 $): irrilevante ai volumi del pilota.
  `medium` non migliora nulla.
- **Proposta sui punti critici accettata in blocco (2026-11-08):** azioni interne
  automatiche, ciò che arriva al cliente in approvazione (1B, documenti in approvazione il
  primo mese); limite alle sospensioni ripetute (2B); soglie per categoria (3B); azioni
  secondarie per i documenti (4B); promesse senza data con sospensione breve e coda (5B);
  convenzioni delle date attuali + francese + conferma per quelle vaghe (6); dilazione con
  sospensione di 5 giorni (7B); insieme di prova scritto dall'utente ora e risposte vere al
  pilota (8B poi 8C); Opus (9A); DPA e firme tolte prima dell'invio (10A).
- **Prompt v3:** "rimborso di un pagamento doppio" esplicitamente in "altro" (il caso D15
  degli insiemi difficili: da allora quell'insieme non è più del tutto indipendente).

### Cosa resta aperto
- **Demo con il modello vero fatta** (Sonnet 5.5, credito ricaricato: 5 €): 7 risposte su 7
  classificate correttamente, la fattura contestata trovata dal modello. Le prove della fase
  sono costate ~3,6 $: d'ora in poi ogni misura si concorda prima, con chiamate e costo.
- **Sonnet con il prompt v3 non è ancora stato misurato** sugli insiemi (con il prompt v1:
  100% sulla verifica, 86,7% sui difficili). Costo di una misura completa: ~0,30 $.
- **Etichette da rivedere** dall'utente, in particolare D15 (rimborso), D28 (pagato +
  richiesta del DDT), V54 (promessa condizionata), S39 (pagherà dopo il documento) e le
  convenzioni: "inizio mese" = il 10, "a marzo" = il 31, "venerdì" = il primo dopo.
- **Insieme dell'utente (8B):** 20–30 risposte tipiche scritte dall'utente, in un nuovo
  file `synthetic/replies/<nome>.yaml` (si misura con `--insieme <nome>`). Al pilota: le
  prime 100 risposte vere etichettate prima di accendere le azioni automatiche (8C).
- **Conferma della promessa con approvazione:** se `promise_confirmation.requires_approval`
  diventa vero, l'avviso (legato alla pratica, Fase 7) verrebbe superato dal motore come
  quello dei documenti: va spostato fuori dalla pratica. Oggi è falso, quindi non succede.
- **Contestazioni:** il blocco resta finché una persona non lo revoca (`sblocca`); i
  solleciti delle altre fatture del cliente continuano.
- **Avvisi del motore:** la causa del blocco ("blocco attivo sul cliente") non distingue
  già pagato, dilazione o contestazione; la dashboard (Fase 10) dovrà mostrarla.
- **Dati reali:** inviare le email dei clienti all'API va previsto nel DPA.

## Fase 10 — Dashboard (completata, 2026-11-08)

**Criterio "Finita quando" soddisfatto:** la giornata del 12/3/2026 si fa tutta dalla
dashboard, senza toccare il database: `uv run python -m scripts.demo_fase10` prepara la demo
al giorno prima, `uv run python -m scripts.verifica_fase10` apre le pagine come un utente
(`streamlit.testing`) e clicca: estratto del giorno caricato e riconciliato (3 abbinati, 1
escluso), motore (13 azioni), testi, una modifica (una seconda con un importo cambiato viene
rifiutata dal ricontrollo), un rinvio, 12 approvazioni, invio (4 partiti, 2 fermati perché il
cliente aveva pagato quel giorno), 4 risposte dal Simulatore classificate da Sonnet, avvisi
nati dalle risposte (documenti, conferma della promessa) approvati e inviati, coda delle
risposte e coda di riconciliazione svuotate (4 incassi esteri confermati, 3 vendite di
rottami escluse). Ogni azione è in `events` con il nome dell'utente. Test: 409 passati (20
nuovi: logica e pagine con `AppTest`). La prova in Chrome non è stata possibile
(estensione non collegata): verificato con lo strumento di test di Streamlit.

### Fatto
- **Dashboard** (`dashboard/app.py`, una pagina per file in `dashboard/views/`), avvio:
  `SOLLECITO_DB=demo SOLLECITO_OGGI=2026-03-12 uv run streamlit run dashboard/app.py`.
  Barra laterale: azienda, data di lavoro, nome dell'utente (senza nome le azioni sono
  disattivate), database in uso.
- **Pagine:** Panoramica (scaduto, a scadere, DSO, giorni medi di incasso, ritardo medio,
  anzianità, primi 10 clienti, fatturato/incassato e scaduto a fine mese); Giornata (i 5
  passi in ordine); Approvazioni (anteprima, modifica, rimanda, scarta, blocca il cliente,
  storia della pratica, blocchi attivi con la durata); Riconciliazione (conferma/rifiuta,
  abbinamento a mano su rate scelte, non pertinente, annulla, IBAN suggeriti); Risposte (coda
  della Fase 9: collega, contatto, riclassifica, gestita); Clienti (rate, pagamenti, messaggi,
  blocchi con il motivo vero e da quanto, promesse, note, referenti); Anomalie (risolte con
  nota; controlli sui dati attuali); Simulatore (solo demo).
- **Logica fuori dalla UI:** `app/reporting/overview.py` (panoramica), `app/messaging/edit.py`
  (modifica ricontrollata con i dati della Fase 7, originale nel registro),
  `app/customer_admin.py` (note come eventi, referenti), `app/daily.py` (passi della giornata,
  file caricati in `data/uploads/` con il nome originale), `resolve_issue`, `discard` con i
  giorni del rinvio.
- **Sicurezza:** il testo dei clienti (e ciò che il modello ne ricava: riassunto, frammenti)
  si mostra solo come testo semplice, mai markdown/HTML (test con un link nascosto).
- **Grafici:** Altair, una serie per colore della tavolozza validata, un solo asse per
  grafico, suggerimenti al passaggio del mouse, tabella dei mesi.

### Decisioni prese
- **DSO e giorni medi di incasso, entrambi** (confermato), con la definizione nel suggerimento:
  DSO = crediti aperti / fatturato degli ultimi 90 giorni × 90; giorni di incasso = media
  emissione → ultimo pagamento delle fatture saldate negli ultimi 90 giorni (più il ritardo
  medio sulla scadenza).
- **Modifica del testo completa ma ricontrollata** (confermato): importi, date, fatture, IBAN
  devono tornare con quelli calcolati, altrimenti non si salva.
- **Estratto conto giornaliero nella demo** (confermato): l'estratto annuale sintetico diviso
  in "fino al giorno prima" (importato) e "del giorno" (da caricare).
- **Simulatore solo sul database della demo** (confermato).
- **Niente login nel prototipo:** il nome si scrive nella barra laterale. Serve un accesso
  vero (e HTTPS) prima del pilota.

### Cosa resta aperto
- **Accesso e ruoli:** chiunque raggiunga la dashboard può agire con un nome qualunque.
- **La demo svuota Mailpit:** le risposte di una demo precedente citano pratiche che, nel
  database rifatto, hanno lo stesso numero ma un altro cliente (nell'uso reale non succede).
- **Prova visiva nel browser:** da fare (estensione di Chrome non collegata); la dashboard è
  stata verificata con `streamlit.testing`, che non vede l'aspetto grafico.
- **Prestazioni:** la panoramica ricalcola lo scaduto per 12 fine mese a ogni apertura
  (meno di un secondo con il dataset sintetico); con molti più dati servirà una cache.
- **Coda di riconciliazione:** mostra anche gli arretrati dei giorni precedenti (giusto), ma
  senza filtri per cliente o importo.

## Fase 11 — Configurazione e onboarding (completata, 2026-11-12)

**Criterio "Finita quando" soddisfatto:** la seconda azienda finta, Tessitura Valbruna S.p.A.,
è nata con un commit che tocca solo `config/` (`valbruna.yaml` più i suoi modelli dei testi):
gestionale che esporta lo scadenzario in CSV (niente XML, altre colonne, cp1252), un solo
conto con l'importo in una colonna con il segno e altre parole della banca, numerazione
`FV{n}/{year}`, termini a mesi commerciali con agosto e dicembre esclusi, tre passi di
sollecito (il primo senza approvazione), tono più diretto, un cliente escluso, instradamento
a crediti / direzione / vendite. Sul suo dataset (seed 42, 28 clienti, 982 fatture, 12 mesi,
nel database di test): **zero abbinamenti automatici sbagliati**, 98,3% degli incassi senza
intervento, **zero solleciti ingiustificati**, zero errori di calendario e di sequenza, nessun
puntuale sollecitato senza casi difficili; 115 messaggi composti con zero errori nel controllo
dei dati; le scadenze calcolate dai termini coincidono con quelle del gestionale per tutte le
fatture. **Robustezza:** seed 1, 2, 3 completi e 11-14 ridotti: zero abbinamenti sbagliati e
zero solleciti ingiustificati in tutti (senza intervento 91,6-99,3%).
Lorvani: dataset seed-42 rigenerato **identico byte per byte** (2.195 file) e stesse misure di
prima su seed 42, 1, 7, 99. Test: 435 passati (26 nuovi).

### Fatto
- **Chiavi sconosciute rifiutate** (`app/config_schema.py`): una chiave scritta male è un
  errore con il percorso e il suggerimento (`dunning.send_day (forse send_days?)`).
- **Fonte dei dati**: `imports.source` (XML, scadenzario CSV o entrambi), `frequency`
  (informativa), nome dei file per sorgente; il comando `dataset` segue la configurazione.
- **Clienti esclusi** (`dunning.excluded_customers`, codice: motivo): nessuna azione né
  preavviso; esito `escluso` nel registro, avviso nella scheda cliente.
- **Instradamento** (`routing`): ruoli con nome ed email; contestazioni (`disputes`) e
  richieste di dilazione (`extensions`, nuove) inoltrate; le attività (`assign_to`) devono
  indicare un ruolo esistente e la scheda mostra a chi vanno.
- **Livello di automazione**: `dunning.approval_mode: all` forza l'approvazione di ogni passo,
  preavviso, avvisi e invio di documenti; `per_level` lascia decidere ai passi.
- **Verifica**: `uv run python -m app.config valida [slug]` controlla il file e stampa il
  riepilogo in chiaro (scadenza di esempio per ogni codice, scala con i giorni cumulati,
  pause, esclusi, instradamento) e una sezione "Da guardare" (modelli mancanti in una lingua,
  passi senza approvazione, uso dell'API, conti senza file).
- **Generatore guidato dal YAML** (`synthetic/formats.py`, sezione `synthetic:` del file):
  colonne, separatori, date, codifica e nomi dei file da `imports`; codici di pagamento da
  `payment_terms`; scenario e parole della banca da `synthetic`; fine mese a mesi commerciali
  e mesi esclusi; un solo conto; `--tenant`. `validate` legge i CSV con gli stessi formati.
- **Modello e questionario**: `config/esempi/modello.yaml` (commentato, con il numero della
  domanda accanto a ogni sezione) e `docs/ONBOARDING.md` (procedura, le 12 domande della guida
  con cosa farsi dare e quali chiavi compilano, cosa guardare dopo la prima importazione, cosa
  il file non può cambiare).
- `evaluate_reconciliation` ora ha `--importa --test-db` come le altre misure.

### Decisioni prese
- **Dati della seconda azienda dal generatore** (confermato), non file scritti a mano.
- **Interessi di mora fuori** (confermato): `late_interest` si registra soltanto.
- **Modelli dei testi in una cartella a parte** (confermato): YAML più
  `config/tenants/<slug>/templates/`, sempre senza codice.
- **Primo passo di Valbruna a +8 giorni, non +7 come nel piano:** con 7, sul seed 42, quattro
  promemoria automatici incrociavano pagamenti puntuali arrivati dopo Pasquetta (estratto
  visibile il giorno dopo). Con 8 nessuno. Regola pratica nel questionario: non prima di 8-10.
- **Correzione alla riconciliazione, non prevista nel piano (commit `3880153`, confermata
  dall'utente il 2026-11-12):**
  con termini a tre rate la terza differisce di un centesimo (333,33 / 333,33 / 333,34). Un
  bonifico cumulativo con le fatture citate si otteneva allora in due modi diversi per quel
  centesimo: finiva in coda e, riprovato dopo i pagamenti successivi, veniva imputato alle rate
  sbagliate (9 solleciti ingiustificati su Valbruna seed 42). Ora, **solo con le fatture citate
  nella causale**, due combinazioni con le stesse fatture, lo stesso numero di rate per fattura
  e importi per fattura diversi al più di 5 centesimi sono equivalenti: vale la più vecchia
  (art. 1193 c.c., come già per le rate di pari importo).
- **Ricerca delle combinazioni completa:** si fermava a 20 risultati; con rate di pari importo
  le combinazioni equivalenti superano facilmente quel numero e la "più vecchia" veniva scelta
  da un elenco troncato (un abbinamento sbagliato su Valbruna seed 3). Limite a 2.000; se lo si
  raggiunge non si conferma nulla.
- **Conferma della promessa da approvare fuori dalla pratica** (chiude il punto aperto della
  Fase 9): altrimenti `approval_mode: all` l'avrebbe fatta superare dal motore.
- `replies.forward_disputes_to` resta accettato e si somma a `routing.disputes`.

### Cosa resta aperto
- **Correzione alla riconciliazione da ricontrollare al pilota:** è misurata solo su dati
  sintetici (8 dataset di due aziende); va verificata su un campione di bonifici cumulativi
  veri di clienti con più rate.
- **Movimenti in coda riprovati dopo i successivi:** un incasso rimasto in coda viene
  riprovato quando altri abbinamenti hanno tolto l'ambiguità, ma a quel punto le rate più
  vecchie possono essere già state prese da un pagamento successivo. La correzione elimina il
  caso trovato, non il meccanismo.
- **Dati finti poco tessili:** clienti, fornitori e causali dei movimenti estranei di Valbruna
  sono quelli della carpenteria (stessi elenchi di nomi); per una demo vanno resi coerenti.
- **Dashboard e demo su Valbruna non provate:** gli script `demo_fase8/9/10` sono scritti per
  Lorvani; Valbruna è stata verificata con importazione, misure e test, non dalla dashboard.
- **Senza XML le copie in PDF non hanno le righe della fattura** (solo testata, rate, totale).
- **Excel**, interessi di mora, lingue oltre a italiano e inglese: richiedono codice (elencati
  in `docs/ONBOARDING.md`).
- **Clienti esclusi inesistenti:** un codice sbagliato in `excluded_customers` non viene
  segnalato (`valida` non legge il database).
- Dalla Fase 9, invariati: etichette da rivedere, insieme di risposte scritto da te, Sonnet
  con il prompt v3 non misurato (~0,30 $, da concordare).

## Fase 12 — Test e demo (materiali pronti, 2026-11-17; manca la prova con una persona)

**Criterio "Finita quando" non ancora verificabile da me:** una persona che non conosce il
progetto deve guardare la demo e saper spiegare cosa fa il servizio e perché le servirebbe.
Tutto il resto è pronto e provato: la demo si prepara in un minuto e la prova a vuoto
(`scripts.verifica_fase12`) rifà il copione dalla dashboard e passa (2 chiamate a Sonnet).
Test: 448 passati più quello lento sull'anno (13 nuovi).

### Fatto
- **Simulazione dell'anno come test** (`tests/end_to_end/test_anno_completo.py`, `uv run pytest -m lento`,
  circa 1 minuto, esclusa dal giro normale): dataset seed 42 completo importato, riconciliato e
  sollecitato giorno per giorno dal 1/11/2025 al 31/10/2026; zero abbinamenti automatici
  sbagliati, zero solleciti a chi aveva pagato, zero errori di calendario e di sequenza.
- **Demo del 7 settembre 2026** (`scripts/demo_fase12.py`): rifà `sollecito_demo` fino al giorno
  prima (preparazione di `demo_fase10`, ora in `prepare_day`); un **operatore simulato** chiude
  secondo la verità la coda di riconciliazione arretrata (28 movimenti), poi la riconciliazione
  si ripete; controlla che il giorno abbia ciò che il copione usa e stampa i numeri da dire.
- **Prova a vuoto** (`scripts/verifica_fase12.py`): panoramica, estratto del giorno (15 su 16
  movimenti dei clienti gestiti da soli: 7 acconti, RiBa insoluta, insoluto recuperato), la sola
  proposta confermata, 4 azioni del motore e 3 email, promessa di C.M.B. Strutture (sospeso fino
  al 18/09, conferma inviata), contestazione di Colombo Impiantistica (blocco sulla fattura
  1338/2026, inoltro al commerciale e all'ufficio qualità in Mailpit), stima.
- **Simulatore:** le risposte «Promessa» e «Contestazione» citano le fatture del messaggio
  scelto e una data (il primo venerdì dopo una settimana).
- **Pagina Stima** (`app/reporting/estimate.py`, `dashboard/views/stima.py`): ore risparmiate,
  giorni recuperati, liquidità liberata, oneri finanziari, in due scenari (prudente/ottimista);
  ipotesi con la fonte in `config/stima.yaml` (chiavi sconosciute o senza fonte rifiutate);
  accanto, quanto il sistema ha fatto davvero negli ultimi 90 giorni (98,4% degli incassi
  abbinati senza intervento sulla demo).
- **Copioni:** `docs/DEMO.md` (15 minuti nei 7 passi della guida, con battute, clic, numeri
  attesi, domande probabili, cosa fare se qualcosa va storto) e `docs/video/VIDEO.md` (3-4 minuti,
  scene con tempi e voce, come registrare).
- **Bug trovato dalla prova:** la copia della fattura in PDF si rompeva all'invio per le fatture
  con riepilogo IVA a zero (clienti esteri): `Decimal(0) or 0` dà l'intero 0. Corretto, con test.

### Decisioni prese
- **Invio reale rimandato** (decisione dell'utente): la demo usa Mailpit come casella dei
  clienti; la prova verso Gmail/Outlook con un dominio (~10-15 €/anno) e Brevo (gratuito) si fa
  prima del pilota, senza nuove dipendenze (SMTP con autenticazione).
- **Storia della demo: servizio attivo da mesi** (scelta dell'utente), azienda Lorvani,
  chiamate a Claude ammesse (2 per demo, pochi centesimi).
- **Giorno: lunedì 7 settembre 2026**, scelto su tutto l'anno: estratto ricco di casi difficili
  risolti da soli, una proposta incerta, livelli diversi da approvare, un sollecito e un
  preavviso a cui far rispondere i clienti.
- **Numeri della panoramica quelli veri del dataset** (743 mila € scaduti, 22% oltre 60 giorni,
  DSO 81), non quelli d'esempio della guida (1,2 milioni, 30%).
- **Un solo caso da risolvere con un clic invece di due** (la guida ne chiede due): con la coda
  chiusa ogni giorno, il 7/9 ha un solo movimento incerto; il bonifico cumulativo del 3/9, che
  sembrava il secondo, era in coda solo perché la preparazione non chiudeva gli arretrati prima
  di riconciliare (con la coda gestita viene abbinato da solo, e giusto). La demo mostra invece i
  casi difficili risolti da soli: racconta meglio la regola «nel dubbio chiede».
- **Ipotesi della stima dalla ricerca di mercato dell'utente** (ore 4-7 a settimana, giorni
  recuperati 3-5, costo del denaro 4,5%, ritardo di settore 7,3 giorni Cerved Q3 2025, telefonata
  25-40 minuti solo nel copione); **quota di ore risparmiate 50-70% è un'ipotesi mia**, segnata
  come tale nel file.

### Cosa resta aperto
- **Prova con una persona** che non conosce il progetto (criterio della fase): dell'utente.
- **Video** da registrare (copione in `docs/video/VIDEO.md`).
- **Invio reale** verso caselle vere (spam, lettura da telefono): prima del pilota.
- **Fonti della stima:** link al rapporto Cerved; quota di ore risparmiate da confermare con le
  interviste; i giorni recuperati sono un obiettivo, da misurare al pilota (nei dati sintetici i
  clienti non reagiscono ai solleciti, quindi non si possono misurare qui).
- **Aspetto grafico della dashboard** non visto in un browser (verifiche con `streamlit.testing`):
  da guardare prima della prima demo dal vivo.
- **Condizioni del pilota** (durata, costo, cosa misurare) da decidere prima di presentarlo.
- Dalle fasi precedenti, invariati: accesso e ruoli della dashboard, etichette delle risposte e
  insieme scritto dall'utente, correzione della riconciliazione da ricontrollare su dati veri.

## Sicurezza — da fare prima del pilota (revisione del 2026-11-22)

Rimandata per scelta dell'utente: prima la demo funzionante (LinkedIn e cliente), poi questi
punti, **tutti prima di caricare dati reali**. Già a posto: niente segreti in git, XML letto
senza rete né entità esterne, nessun SQL composto a mano, nomi dei file caricati ripuliti,
email dei clienti trattate come dati non fidati (prompt, mascheramento, regole nel codice,
testo semplice in dashboard), importi e IBAN solo dal codice, registro eventi in sola
aggiunta, invio solo a Mailpit, server dei webhook solo su 127.0.0.1.

1. ~~**Dashboard aperta sulla rete locale**~~ **fatto il 2026-11-24:** `.streamlit/config.toml`
   con `address = "127.0.0.1"` (verificato: dall'IP del Wi-Fi non risponde più) e
   `gatherUsageStats = false` (Streamlit mandava statistiche d'uso dal browser).
2. ~~**Nessun login sulla dashboard:**~~ **fatto il 2026-12-05/06** (accesso dell'interfaccia
   web, sola lettura controllata in un posto solo; HTTPS va col punto 5). il nome si scrive nella barra laterale. Serve un accesso
   protetto da password (la guida ne chiede uno solo) e HTTPS.
3. ~~**Solleciti fermabili da chiunque**~~ **fatto il 2026-12-06** (codice casuale negli
   indirizzi di risposta). (controllo sul mittente fatto il 2026-11-24, lacuna d;
   resta il codice casuale nell'indirizzo di risposta): gli indirizzi di risposta sono sequenziali
   (`pratica-123@...`); un'email da un mittente che non è tra i referenti, se collegata per
   indirizzo, può bloccare le fatture con una «contestazione» (fino a `sblocca`) o sospendere
   5 giorni con «già pagato». Il controllo sul mittente oggi c'è solo per i documenti.
   Ipotesi: contestazione e «già pagato» da mittenti sconosciuti in coda manuale; codice
   casuale nell'indirizzo di risposta.
4. ~~**PostgreSQL in `trust`:**~~ **fatto il 2026-12-06** (password, utente dell'app, row
   level security per azienda). password `scram-sha-256` in `pg_hba.conf`, ruolo applicativo
   separato da quello delle migrazioni (niente UPDATE/DELETE su `events`), row level security
   per `tenant_id`.
5. **Server esposto** (parte di codice **fatta il 2026-12-06**: in produzione token obbligatorio
   di almeno 32 caratteri, anche nell'intestazione, niente webhook di Mailpit né `/docs`;
   restano HTTPS e SPF/DKIM/DMARC, da fare con il server e il dominio del pilota): `WEBHOOK_TOKEN` (o firma del provider) e HTTPS; SPF/DKIM/DMARC sul
   dominio di invio.
6. **GDPR** (parte tecnica **fatta il 2026-12-06**: `docs/GDPR.md` e anonimizzazione dei
   messaggi; restano DPA, hosting UE, backup e le decisioni con l'azienda del pilota): DPA art. 28 con Anthropic tra i sotto-responsabili (email dei clienti, causali),
   hosting UE, cifratura a riposo, backup, conservazione dei messaggi e anonimizzazione.
7. ~~**Controllo delle librerie:**~~ **fatto il 2026-12-06** (nessuna vulnerabilità nota). `uvx pip-audit` mai eseguito (manda l'elenco dei pacchetti a
   un servizio esterno: chiedere prima).

## Riorganizzazione per la presentazione (2026-11-24)

Solo struttura, nomi e documentazione: **nessun cambiamento di comportamento**. Prima di
iniziare 448 test passati (più quello lento sull'anno); dopo ogni gruppo di spostamenti gli
stessi 448 con esito identico, test per test, più `alembic check` e `ruff`. Sette commit, uno
per gruppo. Le sezioni sopra usano i nomi di allora; ecco dove sono finiti:

| Prima | Adesso |
| --- | --- |
| `app/config.py` | `app/config/model.py` (strutture) + `app/config/loader.py` (lettura) |
| `app/config_schema.py`, `app/config_check.py` | `app/config/schema.py`, `app/config/check.py` |
| `app/scheduling/` (`python -m app.scheduling.cli`) | `app/receivables/` (`python -m app.receivables.cli`) |
| `app/balances.py` | `app/receivables/balances.py` |
| `app/ai/opening.py` | `app/messaging/opening.py` |
| `app/messaging/send.py`, `app/messaging/outbox.py` | `app/sending/transport.py`, `app/sending/dispatcher.py` |
| `app/messaging/inbound.py` | `app/replies/inbound.py` |
| decisioni di una persona in `app/replies/actions.py` | `app/replies/manual.py` |
| `app/daily.py` | `app/pipeline.py` |
| `scripts/demo_fase12.py`, `verifica_fase12.py` | `scripts/demo/giornata_7_settembre.py`, `prova_7_settembre.py` |
| `scripts/demo_fase10.py`, `verifica_fase10.py` | `scripts/demo/giornata_12_marzo.py`, `prova_12_marzo.py` |
| `scripts/demo_fase8.py`, `demo_fase9.py` | `scripts/demo/posta_12_marzo.py`, `risposte_claude.py` |
| `scripts/demo_fase1.py` | `scripts/esempio_residui.py` |

### Fatto
- `README.md`: in alto per un cliente (che cosa fa, senza gergo), sotto la parte tecnica
  (architettura, installazione, avvio, comandi, struttura delle cartelle, documentazione).
- Descrizione in testa a ogni file (mancava solo nei `__init__.py`).
- `.env.example`: aggiunta `ANTHROPIC_API_KEY` (era in `.env` ma non nell'esempio) e
  `SOLLECITO_OGGI`. Nessuna credenziale era nel codice.
- Comandi aggiornati in `CLAUDE.md`, `docs/DEMO.md`, `docs/ONBOARDING.md`,
  `docs/storico/CONFRONTO_SCHELETRO.md`. I nomi dei file di test e delle funzioni di test non sono
  cambiati (gli esiti si confrontano per nome).

### Decisioni prese
- **Testi dei messaggi restano in `config/templates/`** (con quelli dell'azienda in
  `config/tenants/<slug>/templates/`): tutto ciò che si modifica per un cliente in un posto.
- **La sezione `scheduling:` dei file YAML non cambia nome**: è configurazione delle aziende.
- **Le vecchie demo restano**, rinominate: la demo attuale ne usa le funzioni comuni. Se
  toglierle si decide più avanti.
- **I due motori (`reconciliation/engine.py` 946 righe, `dunning/engine.py` 889) e
  `messaging/compose.py` (560) non sono divisi**: una classe ciascuno, coesa; dividerla in
  più file la renderebbe meno leggibile.

### Da migliorare (non toccato in questa fase)
- **Piccole duplicazioni:** `_eur()` uguale in 3 CLI, la costante `ZERO` in 4 moduli, lo
  scheletro dei comandi (`--tenant`, sessione, stampa) ripetuto in 6 CLI.
- **Funzioni lunghe** (oltre 80 righe): `config/loader._parse` (151) e `_dunning` (118),
  `importers/customers.handle_customers_csv` (138), `importers/invoices.store_documents` (123),
  `importers/bank.make_handler` (109) e `handle_bank_csv` (106), `dunning/engine._load` (105),
  `messaging/compose.build` (105), `config/check.summary` (104), `importers/report.build_report`
  (101), `reconciliation/engine.level3` (99) e `level1` (86), `replies/classifier.decide` (93),
  `replies/inbound.ingest_raw` (93), `receivables/apply.fill_due_dates` (92); i `main` delle
  CLI e i `render` delle pagine della dashboard.
- **File appena sopra 300 righe**, lasciati: `replies/classifier.py`, `extract.py`,
  `inbound.py`, `importers/invoices.py`, `report.py`, `customers.py`, `dunning/manual.py`.
- **Nomi dei test** `test_scheduling_*.py`: lasciati per confrontare gli esiti per nome;
  si possono rinominare in `test_receivables_*` in un commit a parte.
- **Prompt di Claude nel codice** (`replies/classifier.py`, `messaging/opening.py`,
  `reconciliation/llm.py`): fanno parte del prodotto misurato, non dell'azienda; spostarli in
  file a parte solo se serve farli rivedere a chi non legge il codice.

## Lacune che possono causare un sollecito sbagliato (dal confronto con lo scheletro)

### (a) Estratto conto mancante — T-04 (fatta, 2026-11-24)

**Fatto.** Senza l'estratto aggiornato di ogni conto obbligatorio, o con movimenti importati e
non ancora riconciliati, il motore quel giorno non lavora e il dispatcher non invia nulla,
avvisi compresi (`app/reconciliation/bank_data.py`). L'estratto deve arrivare almeno
all'ultimo giorno lavorativo prima di oggi meno `bank_data_lag_days` (lunedì basta venerdì).
Fin dove arriva un estratto: data indicata (`estratto-conto --al`, campo nella pagina
Giornata), poi saldo finale letto dal file (nessun formato importato oggi lo contiene), poi
data nel nome del file, poi ultima data contabile. Movimenti elaborati e rimasti in coda non
bloccano: sospendono il cliente ipotizzato (regola che c'era già) e la pagina Giornata li
segnala. Azioni approvate rimaste ferme: tolto il blocco, ricontrollo di residui e importi;
oltre `send_max_delay_days` giorni lavorativi dall'approvazione tornano in approvazione.
Test: 14 nuovi in `tests/reconciliation/test_bank_data.py` (scritti prima, fallivano); 448 di prima con esito
identico (ai loro preparativi una riga, `make.statements_up_to_date`); test lento sull'anno e
numeri della demo del 7/9 invariati.

**Decisioni prese.**
- **«Aggiornato al» come evento, non come colonna** (`bank_statement_covered`, nessuna
  migrazione): due estratti senza movimenti hanno lo stesso contenuto e il secondo risulterebbe
  «già importato», perdendo la sua data (anche tra conti diversi). L'evento si scrive solo se
  porta una data nuova per il conto: reimportare lo stesso file resta senza effetti.
- **`statement_required`** per conto (predefinito `true`), nome inglese come le altre chiavi.
- ~~Regola dei giorni lavorativi solo per le azioni ferme per gli estratti~~ — estesa a tutte
  le azioni il 2026-11-24 (vedi sotto, «Regola unica»).
- Allarme: messaggio nella pagina Giornata, nei comandi e nel registro; l'email con la
  pipeline programmata.

**Verifica del 2026-11-24 (dopo la richiesta dell'utente).** Blocco totale solo per i movimenti
non ancora elaborati dalla riconciliazione; quelli elaborati e rimasti in coda danno un avviso
in Giornata e sospendono solo il cliente ipotizzato, se c'è (motore e dispatcher). Test:
`test_movimento_non_ancora_riconciliato_blocca`, `test_movimento_in_coda_sospende_solo_il_suo_cliente`,
`test_movimento_in_coda_senza_cliente_solo_avviso` e `test_movimento_in_coda_il_dispatcher_ferma_solo_quel_cliente`
(aggiunti; il primo ha trovato che l'avviso ignorava i movimenti senza cliente ipotizzato).

**Cosa resta aperto.**
- **camt.053 e CBI non si importano ancora:** quando arriveranno, la data del saldo finale
  entra in `record_statement` (oggi il posto c'è, il CSV non la contiene).
- **Un estratto senza movimenti e senza data nel nome** non sposta l'«aggiornato al»: va
  indicata a mano. Da verificare con le esportazioni vere del pilota.
- ~~Regola unica per le azioni approvate e non inviate~~ — decisa e fatta il 2026-11-24 (sotto).

### (e) Ri.Ba. sollecitate solo dopo l'esito della banca — T-12 (fatta, 2026-11-24)

**Fatto.** Una Ri.Ba. (`MP12`) scaduta si sollecita solo se la banca ha comunicato l'insoluto e
l'addebito è visibile nell'estratto (accredito stornato dalla riconciliazione, addebito entro
la data degli incassi del motore); prima resta fuori dal sollecito, con l'esito
`riba_in_attesa` nel registro. Le altre rate scadute dello stesso cliente si sollecitano come
prima. Oltre `dunning.riba_outcome_days` (predefinito 10) una Ri.Ba. senza esito compare nella
pagina Giornata da verificare con la banca: non si perde in silenzio (es. effetto mai
presentato). Test: 6 in `tests/reconciliation/test_riba.py` (3 fallivano prima, 3 confermano insoluto e
bonifici come prima); i 448 di prima con esito identico; test lento e demo del 7/9 invariati.

**Cosa resta aperto.**
- **Ri.Ba. «dopo incasso»:** se la banca accredita solo a incasso avvenuto e comunica
  l'insoluto fuori dall'estratto, l'esito non arriva mai come movimento: la Ri.Ba. resta in
  attesa e compare solo nell'avviso. Con il flusso CBI degli esiti (non ancora importato)
  si chiude il caso.

### (b) Nessun messaggio doppio — T-02, RNF-02 (fatta, 2026-11-24)

**Fatto.** L'invio è in due tempi: prima della consegna il messaggio passa a «in invio»
(`sending`) e si salva; dopo la consegna diventa «inviato» e si salva di nuovo. Se il processo
si interrompe nel mezzo, al giro dopo il messaggio non è più tra quelli da inviare: compare
nella pagina Giornata e nel comando `invia` come «da verificare», e una persona dice se è
partito (`verifica-invio MESSAGGIO --partito|--non-partito`, o i due pulsanti in Giornata). Un
errore di connessione (nulla consegnato) lo rimette in bozza come prima. Nel database un indice
unico impedisce due azioni di sollecito valide per la stessa pratica, livello e giorno (la
chiave di idempotenza della specifica). Migrazione `0239ef767b9e` (stato `sending`, indice;
nessun doppione nei dati esistenti). Test: 7 in `tests/messaging/test_send_once.py` (4 fallivano prima;
i due T-02 letterali passavano già); i 448 di prima con esito identico; test lento e demo
invariati.

**Decisioni prese.**
- **Al massimo una volta, non almeno una volta:** dopo un'interruzione il sistema non rimanda
  da solo. Meglio un messaggio da verificare che un sollecito doppio al cliente.
- Il dispatcher ora salva (commit) messaggio per messaggio: un invio riuscito resta registrato
  anche se un messaggio successivo fallisce.

**Cosa resta aperto.**
- Con un servizio di posta reale (Postmark, SES) la verifica si potrà fare in automatico con il
  Message-ID, già salvato prima della consegna.

### (c) Limite di volume e interruttore degli invii — T-17 (fatta, 2026-11-24)

**Fatto.** Se i messaggi pronti del giorno superano il triplo della media dei messaggi inviati
per giorno d'invio negli ultimi 30 giorni (e sono più di 10), il dispatcher non invia nulla e
chiede la conferma di una persona: casella «confermo l'invio di N messaggi» nella pagina
Giornata, `invia --conferma-volume` da comando; blocco e conferma restano nel registro con il
nome. Soglie in `messaging.volume_guard` (`factor`, `window_days`, `min_messages`). Interruttore
dell'azienda: «Sospendi gli invii» con il motivo (pagina Giornata, `sospendi-invii`) fino a
«Riprendi gli invii»; interruttore generale per tutte le aziende: `SOLLECITO_INVII_SOSPESI=1`
in `.env`. Gli interruttori fermano l'invio, non il motore. Test: 7 in
`tests/messaging/test_send_guard.py` (5 fallivano prima, 2 confermano che i volumi normali partono); i
448 di prima con esito identico; test lento e demo del 7/9 invariati (3 messaggi, sotto la
soglia minima).

**Decisioni prese.**
- **Soglia minima di 10 messaggi:** senza, una nuova azienda (media zero) resterebbe ferma per
  tre solleciti. Per il primo periodo resta valida la regola dell'onboarding (`approval_mode:
  all`).
- **Media per giorno d'invio** (lunedì-giovedì, festivi e pause esclusi), non per giorno di
  calendario: altrimenti il limite sarebbe più basso del dovuto.

**Cosa resta aperto.**
- Interruttore generale da `.env`: si cambia riavviando i comandi e il server; un pulsante
  generale servirà con l'accesso per ruoli (amministratore del servizio).

### (d) Risposte da mittenti sconosciuti e soglia 0,85 (fatta, 2026-11-24)

**Fatto.** Una risposta collegata a una pratica (per indirizzo o riferimenti) ma arrivata da
chi non è un referente attivo del cliente non ha effetti sul sollecito: niente blocchi,
promesse, sospensioni, nemmeno la sospensione breve delle risposte incerte; va nella coda
manuale con il motivo. Da soli partono solo la richiesta di documenti (che in quel caso passa
comunque dall'approvazione, come prima) e la risposta automatica. Una risposta collegata a mano
da una persona vale come verificata. Soglia di confidenza per agire da soli portata a 0,85
(specifica, sez. 7) in `lorvani.yaml`, nel modello e nei valori predefiniti; 0,90 resta per ciò
che tocca il cliente o i contatti. Test: 5 in `tests/replies/test_reply_senders.py` (4 fallivano
prima); i 448 di prima con esito identico (uno, il collegamento a mano, ha guidato la regola
della risposta verificata); test lento e demo invariati.

**Decisioni prese.**
- **Solo l'indirizzo esatto di un referente attivo** agisce da solo; lo stesso dominio no (vedi
  sotto, «Dominio del cliente»).
- **Effetto della soglia 0,85:** sulle risposte di prova in cache, il 4,7% di quelle di Sonnet
  (18 su 380) ha confidenza tra 0,80 e 0,85: d'ora in poi le legge una persona.

**Cosa resta aperto.**
- **Codice casuale nell'indirizzo di risposta** (`pratica-<id>-<codice>@`), dal punto 3 della
  sicurezza: cambia il formato degli indirizzi (e un test esistente), da fare con quel punto.
- Mittente falsificato (stesso indirizzo del referente): si chiude con i controlli SPF/DKIM/
  DMARC del servizio di posta reale (punto 5 della sicurezza).

### Regola unica per le azioni approvate e non inviate (decisione dell'utente, 2026-11-24)

**Regola cambiata.** Un'azione approvata e non inviata entro `send_max_delay_days` giorni
**lavorativi dall'approvazione** torna in approvazione (una persona la rivede con i dati di
oggi), qualunque sia il motivo per cui non è partita: estratti mancanti, interruttore, giorni
non d'invio, approvazione e invio in giorni diversi. Prima: giorni di calendario dalla data
dell'azione e azione superata (messaggio scartato, il motore la riproponeva); dalla lacuna (a)
la regola nuova valeva solo per le azioni ferme per gli estratti.
**Test cambiato perché la regola voluta è cambiata:** `test_azione_troppo_vecchia_non_si_invia`
(superata) → `test_azione_troppo_vecchia_torna_in_approvazione` (stesso scenario: approvata
lunedì 11/5, invio lunedì 18/5, 5 giorni lavorativi). Gli altri 447 test di partenza con esito
identico; test lento e demo del 7/9 invariati.
Effetto pratico: un'azione approvata giovedì e inviata martedì (3 giorni lavorativi, 5 di
calendario) ora parte; prima era superata. Se c'è già un'altra proposta in attesa per la stessa
pratica, l'azione vecchia è superata come prima.

### Dominio del cliente e «aggiungi come referente» (decisione dell'utente, 2026-11-24)

**Fatto.** Una risposta senza indirizzo della pratica né riferimenti, da un mittente con il
dominio dei referenti di **un solo** cliente, si collega a quel cliente (modo `dominio`) e si
classifica, ma senza effetti automatici: resta in coda manuale (regola della lacuna d). Domini
di posta pubblici (gmail.com, libero.it, PEC dei gestori…, elenco `PUBLIC_DOMAINS` in
`app/replies/inbound.py`) e domini comuni a più clienti non collegano: resta come prima
(collegamento a mano). Nella coda, «Aggiungi come referente» (pagina Risposte, `referente
MESSAGGIO [--ruolo administration]`): il mittente diventa un referente attivo del cliente, con
ruolo `other` per default (riconosciuto, ma non destinatario dei solleciti); poi «Classifica di
nuovo» fa agire la risposta. Test: 4 in `tests/replies/test_reply_senders.py` (2 fallivano prima, 2
confermano domini pubblici e condivisi); 493 test passati; test lento e demo invariati.
- **Mai un sollecito di livello più basso di quello della pratica** (verifica chiesta
  dall'utente, 2026-11-24): prima della regola unica un'azione era superata solo perché
  vecchia, non per il livello. Nell'uso normale le due azioni non convivono (il livello dopo
  arriva dopo 10-15 giorni e un'azione in approvazione impedisce nuove proposte), ma nulla lo
  vietava: con intervalli brevi o due approvazioni a mano partivano entrambe. Ora il
  dispatcher, prima dell'invio, supera un sollecito se nella pratica c'è un'azione di livello
  più alto approvata o eseguita. Test `test_mai_un_sollecito_di_livello_inferiore_a_quello_della_pratica`
  (falliva prima).

## Estratti conto camt.053 e CBI (piano approvato il 2026-11-24)

Ordine: camt.053, continuità e quadratura dei saldi (con sblocco manuale), CBI RH, generatore
nei tre formati. **Il lavoro si chiude solo con i file reali della banca del pilota** (chiesti
dall'utente); fino ad allora le fixture sono nostre, validate contro lo schema ufficiale.

### Passo 1 — camt.053 (fatto, 2026-11-24)

**Fatto.** Lettore puro `app/importers/bank_formats/camt053.py` (XML senza rete, DTD né
entità; nomi locali degli elementi, quindi .001.02 e .001.08 allo stesso modo): per ogni
conto IBAN, saldo iniziale (`OPBD`/`PRCD`) e finale (`CLBD`) con le date, movimenti
contabilizzati (`BOOK`; quelli in attesa contati e saltati) con segno, date, causale
(`RmtInf`), ordinante o beneficiario con IBAN, riferimento della banca, tipo di operazione
(`AddtlNtryInf`, codici `BkTxCd`, causale ABI). Formato riconosciuto dal contenuto
(`detect_format`), conto dall'IBAN del file (non configurato: rifiutato). «Aggiornato al» dal
saldo finale, conto per conto, anche senza movimenti. Stesso conto e stessi giorni già
importati in un altro formato: file rifiutato con l'anomalia `estratto_in_altro_formato` (vale
anche per il CSV). Movimenti salvati con la stessa funzione e la stessa chiave per tutti i
formati. Schema ufficiale in `app/importers/schemas/camt053/` (con l'impronta); migrazione `8f914e425898`
(tipi di file `bank_statement_camt053` e `bank_statement_cbi`). Pagina Giornata: si caricano
anche file `.xml`. Test: 11 in `tests/importers/test_camt053.py`; 505 passati; misura della
riconciliazione con il CSV reimportato identica alla Fase 5 (98,5%, zero sbagliati); test
lento e demo invariati.

**Cosa resta aperto.**
- Schema della versione .001.08 non disponibile allo stesso indirizzo: la sua fixture si
  legge ma non è validata.
- ~~Distinte con più `TxDtls` come un solo movimento~~ — divise il 2026-11-25 (sotto).

### Passo 2 — Quadratura e continuità dei saldi, con sblocco manuale (fatto, 2026-11-24)

**Fatto.** Per ogni conto di un estratto con i saldi (oggi camt.053): quadratura (saldo
iniziale + movimenti contabilizzati = saldo finale) e continuità (saldo iniziale = saldo finale
dell'estratto precedente dello stesso conto, per data). Se uno dei due non torna, i movimenti
si importano comunque, con l'anomalia `saldi_non_quadrano` o `saldi_non_continui`, e resta un
blocco (`bank_statement_broken`) che ferma motore e invio come un estratto mancante (solo per
i conti con `statement_required`). Sblocco manuale: pagina Giornata (motivo e nota) o
`sblocca-estratto BLOCCO --motivo nessun_movimento|reimportato --nota "..."`; nome, motivo e
nota obbligatori, nel registro (`bank_statement_block_released`). Saldi di ogni estratto nel
registro (`bank_statement_balance`). Fixture generate da `tests/fixtures/estratti/genera.py`
(le tre di prima identiche byte per byte; tre nuove, validate). Test: 9 in
`tests/importers/test_statement_balances.py`; 514 passati; test lento e demo invariati.

**Decisioni prese.**
- Il primo estratto con i saldi di un conto non ha un precedente: si controlla solo la quadratura.
- Reimportare lo stesso file non ripete i controlli (file già importato).
- Un estratto arrivato dopo, che riempie il buco, non toglie da solo il blocco: lo sblocco resta
  di una persona («reimportato», con la nota).

### Passo 4 — Generatore anche in camt.053 (fatto, 2026-11-24, prima del CBI)

**Fatto.** `uv run python -m synthetic.generate --estratti camt053` scrive lo stesso dataset
(stesso seed, stessa verità, tutti gli altri file identici byte per byte) con gli estratti in
camt.053: un file per conto, un estratto per giorno di calendario anche senza movimenti, saldi
che quadrano e continuano (`synthetic/writers/camt053.py`). Validi contro lo schema ufficiale;
`synthetic/validate.py` li rilegge in modo indipendente (schema, quadratura, continuità,
riferimenti contro la verità). Il comando `dataset` importa anche gli XML camt.053 della
cartella. **Misura della riconciliazione sui due formati, seed 42: rapporti identici riga per
riga** (98,5% senza intervento, zero sbagliati); anche la misura dei solleciti dell'anno è
identica (diverso solo il tempo di esecuzione). Il dataset CSV generato oggi coincide con quello
esistente in ogni file (nel manifest compare in più il parametro `foreign_terms`, aggiunto al
generatore dopo l'ultima rigenerazione). Test: 1 nuovo in `tests/end_to_end/test_synthetic.py` (movimenti
camt.053 letti dall'applicazione identici al CSV campo per campo); 515 passati; test lento e demo
invariati.

### Passo 3 — CBI RH: fermo, manca il tracciato ufficiale

Il tracciato «RH» (saldi e movimenti, manuale CBI-RND-001) non è pubblico: cercato in rete,
trovato solo l'elenco delle funzioni CBI (RH-EF = «Saldi e movimenti Euro e altre divise»,
manuale CBI-RND-001), senza le posizioni dei campi. Scriverlo a memoria significherebbe
inventare le posizioni e far confermare l'errore alle nostre fixture. **Serve il manuale
CBI-RND-001 (lo fornisce la banca) o un file RH reale.** La struttura è pronta: `ParsedStatement`
comune, controlli dei saldi, rifiuto dei formati misti, tipo di file `bank_statement_cbi`.

### Distinte camt.053 divise nelle loro operazioni (fatto, 2026-11-25)

**Fatto.** Un movimento con due o più operazioni (`TxDtls`), ognuna con il suo importo
(`AmtDtls/TxAmt`, in mancanza `InstdAmt`) e con la somma uguale al movimento, si importa come un
movimento per operazione: sua causale, suo ordinante, suo riferimento (`Refs/AcctSvcrRef` o
`EndToEndId`, altrimenti `<distinta>/<n>`), tipo di operazione dell'operazione (`AddtlTxInf`).
Il collegamento con il movimento originale è nella nuova colonna
`bank_transactions.batch_reference` (migrazione `3b38cdbe5308`) e nel `source_ref`. Importi
mancanti, in un'altra valuta o che non sommano: resta un solo movimento con le causali unite,
come prima. La quadratura dei saldi non cambia (la somma delle parti è il movimento). Il
generatore camt.053 ora manda gli accrediti Ri.Ba. dello stesso giorno in distinta (61 nel
2025-26 di seed 42); `validate` le riconosce in modo indipendente. **Misura della
riconciliazione sul seed 42 in camt.053 con le distinte: rapporto identico al CSV riga per
riga** (98,5%, zero sbagliati). Fixture `camt053_distinte.xml` (valida contro lo schema): una
distinta che somma, una che non somma, una senza importi. Test: 4 nuovi in
`tests/importers/test_camt053.py`; 519 passati; test lento e demo invariati.

## Invio email reale con Brevo (piano approvato il 2026-11-25)

Decisioni dell'utente: Brevo per il pilota (Amazon SES Milano resta l'alternativa
documentata); risposte su un sottodominio del cliente; un dominio di prova nostro; `dnspython`
approvato per controllare i record DNS. Un account Brevo **per ogni azienda**, non condiviso:
se Brevo ne sospende uno per reclami, gli altri non sono toccati. Protezioni del primo periodo
(approvazione di tutto e lista degli indirizzi ammessi) attive in modo predefinito per ogni
nuova azienda; si tolgono solo con una modifica esplicita nel file. Ordine: trasporto e
protezioni, poi eventi (consegna, rimbalzi, reclami), poi guida DNS e controllo dei record;
la prova reale (passo 4) la fa l'utente.

### Passo 1 — Trasporto Brevo e protezioni (fatto, 2026-11-25)

**Fatto.** Nuova sezione `messaging.delivery` del file dell'azienda (`DeliveryConfig`):
`provider` (`mailpit` predefinito, `brevo`), `account` (prefisso delle chiavi nel .env,
predefinito `BREVO_<SLUG>`: le chiavi sono `<account>_SMTP_LOGIN` e `<account>_SMTP_KEY`, mai
nel YAML; un valore che sembra una chiave è rifiutato), `live_from` (obbligatorio con Brevo),
`safeguards` (predefinito `true`) e `allowlist` (indirizzi o `@dominio`, obbligatoria con le
protezioni). In `app/sending/transport.py`: `BrevoSender` (SMTP con STARTTLS su
smtp-relay.brevo.com:587, risposta del server salvata in `provider_message_id`), `sender_for(cfg)`
che sceglie il trasporto di un'azienda, `TenantSenders` per il codice che lavora su più aziende
(ricezione e classificazione delle risposte, server, dashboard), `mailpit_sender()` per le
risposte simulate e le demo.

Nessuna email vera per sbaglio:
- il servizio reale si usa solo con `provider: brevo` nel file **e**
  `SOLLECITO_AMBIENTE=produzione` **e** `MAIL_TRANSPORT=brevo` nel .env; manca una delle tre
  → Mailpit (che accetta solo un server locale);
- `SOLLECITO_DB=demo` → sempre Mailpit; il dispatcher rifiuta un servizio reale su un database
  `*_demo`; le demo e le risposte simulate usano sempre `mailpit_sender()`;
- nei test una fixture automatica (`tests/conftest.py`) toglie le variabili dell'invio e tutte
  le `BREVO_*`: senza chiavi il trasporto reale non si può creare;
- domini riservati (`.example`, `.test`, `.invalid`, `.localhost`, example.com/net/org) mai,
  nemmeno in produzione senza protezioni;
- con le protezioni: tutto da approvare (`approval_mode` forzato ad `all`, anche se il file dice
  `per_level`) e solo verso la lista ammessa; il messaggio fuori lista non parte, resta
  approvato e si registra (`dispatch_recipient_refused`, una volta al giorno); dopo
  `send_max_delay_days` torna in approvazione come gli altri;
- il trasporto rifiuta un mittente diverso da quello dell'azienda (nessuna email di
  un'azienda dall'account di un'altra).

Le protezioni non scadono da sole: dopo un mese da `live_from`, `valida` lo segnala tra le cose
da guardare. Scelta prudente sulla frase «si tolgono solo con una modifica esplicita». `valida`
mostra il servizio, l'account, la lista ammessa e, se su questa macchina si usa comunque
Mailpit, il perché. Una copia interna delle risposte (`forward_replies_to`) non inviata non fa
più cadere la ricezione: si registra nel log, la risposta è salvata.

Cambiamento di un test esistente: `test_mai_email_reali_in_sviluppo` ora si aspetta il messaggio
«mailpit o brevo» (prima «solo mailpit»); il resto del test è uguale. Test: 23 nuovi in
`tests/messaging/test_real_sending.py`, tra cui l'account Brevo di un'azienda sospeso (e i suoi invii
fermati con l'interruttore) mentre la seconda azienda invia con il suo; 542 passati.

### Passo 2 — Esiti di consegna: consegnato, rimbalzi, reclami (fatto, 2026-11-25)

**Fatto.** `app/sending/delivery.py` legge gli eventi dall'API di Brevo
(`GET /v3/smtp/statistics/events`, a pagine, con la chiave API dell'account dell'azienda
`<account>_API_KEY` nel .env) dall'ultima lettura con 2 giorni di margine, al massimo 90 giorni;
li registra una volta sola (`delivery_event`, idempotente) e ne applica gli effetti. Si legge
con `messaging.cli esiti` e dal pulsante «Ricevi e classifica» della pagina Giornata; per le
aziende che, su questa macchina, inviano a Mailpit non fa nulla. Il webhook al posto della
lettura arriverà con il server in HTTPS (passo 5 del piano): gli effetti sono gli stessi.

Collegamento evento → messaggio: tag `sollecito-<id>` (il trasporto Brevo aggiunge
`X-Mailin-Tag`), altrimenti Message-ID o risposta del server SMTP salvata all'invio; l'indirizzo
dell'evento deve essere tra i destinatari e il messaggio dell'azienda dell'account. Nel dubbio
nessun effetto (contato come «non collegato»). **Da verificare con la prova reale (passo 4):**
la documentazione non dice se Brevo conserva il nostro Message-ID via SMTP, né se il tag
arriva nell'API degli eventi; per questo ci sono i tre modi.

Effetti:
- consegnato → messaggio «consegnato»;
- rimbalzo temporaneo → niente; dopo 72 ore senza consegna diventa definitivo;
- rimbalzo definitivo (hardBounces, invalid) → referente con quell'indirizzo disattivato;
  messaggio «respinto» se nessun destinatario diretto l'ha ricevuto; senza altri indirizzi il
  cliente resta senza email (evento `contact_missing`, scenario T-14) e il passo successivo
  esce con `manca_email`, quindi passa da una persona;
- bloccato o errore del servizio → messaggio «respinto», il referente resta;
- segnalato come spam o disiscrizione → blocco del cliente con il nuovo motivo
  `spam_complaint` («segnalato come spam»), fino a revoca (migrazione `c7d2e19a4b60`);
- aperture e clic ignorati;
- allarme se in un giorno d'invio i respinti superano il 5% degli inviati (`bounce_rate_alarm`,
  ricontrollati gli ultimi 7 giorni).
La pagina Giornata, al passo «Invio», mostra allarmi, clienti bloccati per spam e solleciti
respinti negli ultimi 30 giorni, e dice se i messaggi vanno a Mailpit o a Brevo.

Scelta da far notare: un sollecito respinto resta un passo eseguito della pratica (non si
rifà da solo); la persona corregge l'indirizzo e lo rimanda. Test: 17 nuovi in
`tests/messaging/test_delivery.py` (lettura e paginazione, T-14, secondo referente, 72 ore, spam,
allarme, eventi di un'altra azienda ignorati, sincronizzazione); 559 passati.

### Passo 3 — Guida DNS per l'azienda e controllo dei record (fatto, 2026-11-25)

**Fatto.** In `docs/ONBOARDING.md` la sezione «Dominio e mittente: la guida da mandare
all'azienda», scritta per chi non è tecnico (perché serve, chi lo fa, cosa fare, cosa sono le
righe, i due errori più comuni), più le note per noi; aggiornati la procedura (passi 7 e 8) e la
domanda 10 del questionario (account Brevo dell'azienda, chi gestisce il DNS). Record che Brevo
chiede oggi (dal suo centro assistenza): codice Brevo (TXT `brevo-code:`), DKIM (due CNAME
`brevo1`/`brevo2._domainkey` verso `dkim.brevo.com`, o il vecchio TXT `mail._domainkey`),
DMARC (TXT su `_dmarc`, si parte con `p=none`); SPF non richiesto; MX del sottodominio delle
risposte verso Brevo. I valori li genera il pannello di Brevo per ogni account: la guida non li
riporta.

`uv run python -m app.config valida SLUG --dns` (nuovo `app/config/dns_check.py`, con
`dnspython`, dipendenza approvata): codice Brevo, DKIM, un solo DMARC con la sua politica, un
solo SPF, MX delle risposte verso Brevo; esito «ok», «da guardare» o «manca» per riga, codice
d'uscita 1 se manca qualcosa; per le aziende su Mailpit non controlla nulla. Provato il
resolver su un dominio pubblico (brevo.com). Scheda della prova reale per l'utente in
`docs/invio-reale/PROVA_INVIO_REALE.md` (dominio, account Brevo, record, caselle, cosa guardare).

Test: 5 nuovi in `tests/messaging/test_dns_check.py` (DNS finto: tutto a posto, dominio vuoto, errori
frequenti, DNS lento, `valida --dns`); 564 passati; test lento passato; preparazione della demo
del 7 settembre con gli stessi numeri (e quelli di `docs/DEMO.md`); prova a vuoto con Claude
non eseguita (2 chiamate, non necessaria: nessun cambiamento nel percorso delle risposte).

**Resta aperto:** passo 4 (prova reale con il dominio di prova, la fa l'utente: vedi
`docs/invio-reale/PROVA_INVIO_REALE.md`), passo 5 (webhook di consegna e ricezione delle risposte da
Brevo, con il server in HTTPS: punto 5 della sicurezza).

**Dominio di prova su Cloudflare (2026-11-25).** La prova reale userà
`prove.synapseplus.it.com` (zona `synapseplus.it.com` su Cloudflare; mittente
`amministrazione@prove…`, risposte su `risposte.prove…`). `docs/invio-reale/PROVA_INVIO_REALE.md` riscritto
per Cloudflare: nomi da scrivere nel campo «Nome» (`prove`, `brevo1._domainkey.prove`,
`brevo2._domainkey.prove`, `_dmarc.prove`, `risposte.prove`) e avvertenza sui CNAME DKIM in
«Solo DNS» (Cloudflare propone «Con proxy»). Una riga sullo stesso errore nella guida per le
aziende (`docs/ONBOARDING.md`). `valida --dns` ora riconosce i CNAME DKIM dietro il proxy:
quando il CNAME non si vede e il nome risponde con indirizzi di Cloudflare (elenco pubblicato
da Cloudflare) la riga DKIM è «manca» e dice di mettere «Solo DNS». Controllato il DNS vero il
25/11: nessun record di Brevo ancora; il dominio principale ha DMARC `p=quarantine; pct=5`, che
`prove` eredita finché non ha il suo `_dmarc.prove` (nella scheda: `p=none` per la prova).
Test: 1 nuovo (proxy su A e AAAA, un solo CNAME dietro il proxy, indirizzi non Cloudflare);
565 passati.

**Azienda di prova per l'invio reale (2026-11-25).** `scripts/prova_invio.py`: `prepara` scrive
`config/tenants/prova.yaml` (dal file di Lorvani: «Officine Prova S.r.l.», mittente
`amministrazione@prove.synapseplus.it.com`, Brevo con account `BREVO_PROVA`, protezioni del
primo periodo con le caselle dell'utente nella lista ammessa, testi con le frasi fisse,
classificazione spenta) e crea nel database principale 4 clienti finti con referenti le
caselle; `mostra` stampa destinatari e testi. Il file è in `.gitignore` (caselle personali).
`valida prova --dns`: codice Brevo, DKIM, DMARC `p=none` ok; MX delle risposte assente
(facoltativo in questa prova). Messaggi del 25/11 in attesa di approvazione: azioni 5871–5874
(tre primi solleciti, uno in inglese, uno con due fatture; un preavviso). Test: 565 passati con
il file di prova presente.

**Prova reale, preparazione (2026-11-26).** `prepara` rifatto al 26/11 (`live_from` 26/11):
nessun cliente nuovo, le 4 bozze del 25/11 (azioni 5871–5874) restano in approvazione, con il
motore che le ritrova identiche (nei testi solo date di fatture e scadenze). Chiavi
`BREVO_PROVA_*` lette dal .env e accettate da Brevo, senza inviare nulla: login SMTP (235) e API
(200). Due problemi trovati e risolti:
- **Certificati:** il Python di python.org di questa macchina non aveva l'elenco delle autorità
  (manca «Install Certificates», poi eseguito dall'utente) e rifiutava ogni HTTPS. Per non
  dipendere dalla macchina, SMTP e API di Brevo ora usano `tls_context()` con l'elenco di
  `certifi`, **dipendenza diretta approvata** (prima c'era solo tramite httpx e requests).
  Provato contro Brevo vero con i certificati del sistema tolti. Test: 2 nuovi; 567 passati,
  test lento passato.
- **IP autorizzati:** l'API di Brevo rifiutava la chiave (401) dall'IP di casa non autorizzato
  nell'account; l'SMTP no. L'utente ha aggiunto l'IP. Nota per il pilota in
  `docs/ONBOARDING.md`: l'account Brevo dell'azienda deve autorizzare l'IP fisso del server.

Fuori da questo lavoro: `ruff format --check` segnala `tests/fixtures/estratti/genera.py`
(già così prima, non toccato).

**Prova reale, invio e mail-tester (2026-11-26).** Azioni 5871–5874 approvate e inviate con
Brevo alle caselle dell'utente: tutte e 4 **in spam** su Gmail e Outlook («simile a messaggi
identificati come spam»), autenticazione a posto (SPF, DKIM `prove.synapseplus.it.com`, DMARC
pass). **Brevo conserva il nostro Message-ID** (risposta SMTP «queued as <…sollecito-…>» e
intestazione ricevuta). Copie della 5871 a mail-tester (script fuori dal repository, database
non toccato, indirizzo nella lista ammessa solo per l'invio): 6,1 → **7,3** dopo HTML completo,
frase finale, MX delle risposte e tracciamento anonimizzato. Cosa resta e da dove viene:
- −2 blocklist (SpamCop, Hostkarma) sull'IP condiviso di Brevo 77.32.148.25 (Mailspike lo dà
  «very good»): non dipende da noi;
- −0,5 «il testo contiene errori» = 2 immagini senza `alt`: sono le immagini di tracciamento
  che Brevo inserisce (anche anonimizzato), dentro la prima cella della tabella; il nostro HTML
  è pulito (doctype, lang, charset, un solo html/body);
- `HEADER_FROM_DIFFERENT_DOMAINS` (+0,2): Return-Path di Brevo (vedi «branded subdomain» in
  `docs/ONBOARDING.md`).
Scoperte su Brevo: **il solo testo non esiste** (un messaggio senza HTML arriva convertito in
solo HTML con l'immagine di tracciamento: 6,5, peggio); **Brevo aggiunge da solo
`List-Unsubscribe`** con disiscrizione in un clic: se un cliente la usa, Brevo smette di
consegnargli i solleciti; da noi l'evento blocca il cliente e passa da una persona (già così),
ma va detto all'azienda. Il sottodominio di invio `prove` non ha MX (il mittente non riceve
posta). Decisione dell'utente: si tiene l'HTML.

## Invio reale con Amazon SES (piano approvato il 2026-11-26)

Decisione dell'utente dopo la prova con Brevo: niente riscaldamento su Brevo; il link di
disiscrizione che Brevo aggiunge (non removibile sotto Enterprise: un debitore smetterebbe di
ricevere i solleciti con un clic) e il tracciamento non disattivabile rendono Brevo gratuito
inadatto. Si passa ad **Amazon SES in regione UE (Milano, eu-south-1)**; Brevo resta nel codice.
Decisioni: **un account AWS per azienda** (per la prova uno solo); `boto3` approvato; risorse
di esiti e risposte con un modello CloudFormation. Passi: 1 trasporto, 2 esiti (SNS → SQS, letti
dal programma: niente server esposto), 3 risposte (ricezione SES → S3 + SQS), 4 `valida --dns` e
`--ses`, scheda, prova reale e mail-tester. Fatti verificati sulla documentazione AWS: Milano
riceve email ma non ha l'SMTP di invio (serve l'API, quindi `boto3`); SES sostituisce il
Message-ID; nessuna immagine di tracciamento senza un configuration set con eventi di apertura;
nessun `List-Unsubscribe` senza `ListManagementOptions`.

### Passo 1 — Trasporto SES (fatto, 2026-11-26)

**Fatto.** `messaging.delivery.provider: ses` con `region` (solo regioni `eu-*`: i dati restano
in Europa) e `configuration_set` obbligatori; chiavi dell'utente IAM dell'azienda nel .env
(`SES_<SLUG>_ACCESS_KEY_ID`, `SES_<SLUG>_SECRET_ACCESS_KEY`; prefisso predefinito `SES_<SLUG>`).
`SesSender` (`app/sending/transport.py`): API SESv2 `SendEmail` con il messaggio costruito da
`build_email`; destinatari della busta = quelli controllati (lista ammessa, domini riservati,
mittente dell'azienda, come per Brevo); etichetta `sollecito=<id>` per gli esiti; mai
`ListManagementOptions` e un'email con `List-Unsubscribe` è rifiutata; il Message-ID salvato è
quello di SES (`<id>@eu-south-1.amazonses.com`, da confermare con l'invio reale); destinatario
non verificato nella sandbox = destinatario rifiutato (il messaggio resta approvato); altri
errori di SES fermano l'invio. Client AWS creato solo con le chiavi dell'azienda (mai
`~/.aws` né `AWS_*`) e i certificati di `certifi`. Le tre condizioni per l'invio reale valgono
anche per SES (`MAIL_TRANSPORT=ses`). Nei test le variabili `SES_*` e `AWS_*` sono tolte.
`scripts/prova_invio.py prepara` scrive la prova per SES (`--servizio brevo` per Brevo).
Scheda per l'utente `docs/invio-reale/PROVA_SES.md`, permessi IAM in `docs/invio-reale/aws/iam-sollecito-prova.json`.
Cambiamento di un test esistente: il messaggio di `MAIL_TRANSPORT` sconosciuto ora dice
«mailpit, ses o brevo». Test: 20 nuovi in `tests/messaging/test_ses_sending.py`; 587 passati; test lento
passato. **Resta:** `valida --dns` per le aziende SES non fa ancora nulla (passo 4); Website
URL per la richiesta di produzione (dall'utente).

### Passo 2 — Esiti di consegna da SES (fatto, 2026-11-26)

**Fatto.** Modello CloudFormation `docs/invio-reale/aws/sollecito-ses.yaml` (parametro `Nome` = nome del
configuration set, creato a mano prima): coda SQS `<Nome>-esiti` (14 giorni, cifrata da SQS,
dopo 5 letture fallite i messaggi vanno in `<Nome>-esiti-scartati`), argomento SNS su cui può
pubblicare solo SES da quel configuration set e account, iscrizione «raw» alla coda,
destinazione `esiti` del configuration set con **solo** `delivery`, `bounce`, `complaint`,
`reject`, `deliveryDelay` (niente `send`, `open`, `click`: rispetto al piano tolto anche
`send`, che non serve). `SqsEvents` (`app/sending/delivery.py`) legge la coda a ogni `esiti` e
«Ricevi e classifica» (fino a 1000 messaggi per volta), con le chiavi dell'azienda; l'indirizzo
della coda si ricava dal numero dell'account (`sts:GetCallerIdentity`, che non chiede permessi:
i permessi IAM restano quelli del passo 1). Gli eventi vanno negli stessi effetti di Brevo
(`apply_events`). Corrispondenze: `Delivery` → consegnato; `Bounce` `Permanent` → definitivo
(referente disattivato); `Bounce` `Transient`/`Undetermined` → non consegnato, referente attivo
(SES lo manda quando ha già smesso di ritentare: l'indirizzo esiste); `DeliveryDelay` →
temporaneo (72 ore, come Brevo); `Complaint` → blocco del cliente per spam; `Reject` → non
consegnato. Collegamento al messaggio dal tag `sollecito` dell'invio, altrimenti
dall'identificativo di SES. **I messaggi si tolgono dalla coda solo dopo il commit** (funzione
`after_commit` sulla sessione); se la transazione si annulla restano e si rileggono senza
effetti doppi; i messaggi non riconosciuti restano in coda (contati come «illeggibili»).
Test: 21 nuovi in `tests/messaging/test_ses_events.py` (eventi nella forma della documentazione SES,
coda e STS finti, controllo del modello e dei permessi IAM); 608 passati.
**Da verificare con la prova reale:** forma esatta degli eventi ricevuti, che SES accetti la
destinazione SNS con questi permessi, rimbalzo e reclamo con il simulatore di SES.

### Prima prova reale con SES (2026-11-26, sandbox)

Stato letto con l'utente `sollecito-prova` (solo letture): sandbox (200/giorno, 1/s), dominio
verificato, DKIM 2048 attivo (3 CNAME giusti), MAIL FROM `bounce.prove…` verificato,
configuration set senza tracciamento, una sola destinazione `esiti` (solo consegne, rimbalzi,
reclami, rifiuti, ritardi), coda creata dallo stack. All'avvio SES mette in coda un avviso di
testo («Successfully validated SNS topic…»): ora `esiti` lo toglie senza effetti. Invio di
un messaggio (azione 5875, clienti del `--giro 2`) a Gmail: **Message-ID confermato**
(`<id>@eu-south-1.amazonses.com`, uguale a quello salvato), SPF, DKIM (`d=prove…`) e DMARC
PASS, esito «consegnato» letto dalla coda e collegato dal tag, coda svuotata dopo il commit.
**Arrivato in Spam** su Gmail: autenticazione a posto, quindi reputazione del dominio di
prova (nuovo, sotto `it.com`), probabile apprendimento della casella dai 4 messaggi Brevo
finiti in Spam con lo stesso mittente, contenuto (pagamento, IBAN, PDF) da mittente nuovo.
Nel pilota il mittente sarà il dominio dell'azienda, con la sua storia. mail-tester e altre
caselle non provati (nella sandbox serve verificare ogni destinatario: rimandato all'uscita
dalla sandbox). Una sola lettura di troppo, fatta a mano, ha mandato l'avviso di SES nella
coda degli scartati (`sollecito-prova-esiti-scartati`): si può svuotare dalla console.
**Resta:** passo 3 (risposte), passo 4 (`valida --dns`/`--ses`), richiesta di produzione
(manca il Website URL), azioni 5876-5878 in attesa (5876 verso Outlook).

### Cambio del dominio di prova: `prove.synapsesolutions.eu` (2026-12-01)

Decisione dell'utente: un dominio di primo livello al posto di un sottodominio di `it.com`, per
credibilità (`synapsesolutions.it` era già registrato da altri; scelto `synapsesolutions.eu`,
registrato dall'utente, DNS su **Namecheap** invece di Cloudflare). Gli invii restano su un
sottodominio, **`prove.synapsesolutions.eu`**, perché un'eventuale cattiva reputazione delle
prove non tocchi il dominio principale (MAIL FROM `bounce.prove…`, risposte `risposte.prove…`).
**Fatto (parte A):** `DOMAIN` in `scripts/prova_invio.py`, `config/tenants/prova.yaml` (fuori
dal repository: solo il dominio sostituito, il resto invariato), permessi IAM
(`docs/invio-reale/aws/iam-sollecito-prova.json`: mittente ammesso e identità), `docs/invio-reale/PROVA_SES.md` (nomi,
record per Namecheap, MX solo con «Custom MX», sezione «Passaggio al nuovo dominio», Website
URL), nota in cima a `docs/invio-reale/PROVA_INVIO_REALE.md` (scheda Brevo, ora storica). Nessun test usa
il dominio; nessun cambiamento di comportamento. I risultati delle prove precedenti qui sopra
restano con il vecchio dominio.
**Resta (parte B, utente):** identità SES, DKIM, DMARC e MAIL FROM sul nuovo dominio, policy
IAM aggiornata, prova con un nuovo `--giro`, poi cancellazione della vecchia identità. I 3
messaggi in bozza della prova (2090-2092, azioni 5876-5878) hanno ancora l'indirizzo di risposta
sul vecchio dominio (si salva quando il testo è generato): non vanno inviati. Pagina online su
`synapsesolutions.eu` per la richiesta di produzione.
**Parte B fatta dall'utente (2026-12-01), stato letto con `sollecito-prova` (solo letture):**
account in sandbox e sano (200/giorno, 1/s); identità `prove.synapsesolutions.eu` verificata,
DKIM RSA 2048 `SUCCESS`, MAIL FROM `bounce.prove…` `SUCCESS`; configuration set senza
tracciamento con la sola destinazione `esiti`; coda esiti vuota. DNS pubblico: 3 CNAME DKIM,
DMARC `p=none` su `prove`, MX e SPF di `bounce.prove` giusti (la radice ha già posta Google e un
suo DMARC). La vecchia identità non è più leggibile con la nuova policy (AccessDenied):
cancellata secondo l'utente. Azioni 5876-5878 scartate; `prepara --giro 3`: clienti P201-P204,
azioni 5879-5881 in attesa con risposta su `risposte.prove.synapsesolutions.eu`.
**Prova sul nuovo dominio (2026-12-01, sandbox):** azione 5880 (sollecito cortese in inglese,
1 PDF) verso Outlook. Message-ID `<id>@eu-south-1.amazonses.com` salvato, esito «consegnato»
letto dalla coda (messaggio 2094 `delivered`). **Arrivato in Posta in arrivo**; intestazioni
(lette dall'utente): SPF, DKIM (`d=prove.synapsesolutions.eu`) e DMARC pass, compauth pass,
SCL 1, nessun `List-Unsubscribe`, nessuna immagine, Return-Path su `bounce.prove…`. Primo
messaggio di prova non finito in spam (con Brevo e con il vecchio dominio: Spam su Gmail).
Gmail sul nuovo dominio non ancora provato: azione 5879 in attesa (5881 anche).

### Niente frase finale nei modelli (decisione dell'utente, 2026-12-01)

Tolta dai modelli comuni `it` ed `en` la frase dopo la firma («Questo messaggio, inviato da …
riguarda esclusivamente le fatture indicate»): basta quella sul rispondere (`closing`). La voce
`footer` resta, vuota: un'azienda può rimetterla nel suo modello. Test: il sollecito italiano e
quello inglese finiscono con la firma; nuovo test per la frase scritta da un'azienda; 610
passati. I testi già generati non cambiano (bozze 5879 e 5881 della prova: hanno ancora la
frase).

## Nuovo aspetto della dashboard (piano approvato il 2026-12-03)

Per la demo su LinkedIn e per i clienti: l'aspetto di serie di Streamlit sembrava uno strumento
interno. Decisione dell'utente: lo stesso stile del suo futuro sito personale (riferimento:
il template Framer «Nouva»): carattere **Onest**, fondo blu notte `#080C12`, riquadri
`#0E131D`/`#121926`, testo bianco e grigio-azzurro `#99A0B0`, blu `#5B7BFF` per gli incassi e
arancio `#F0894A` per ciò che chiede attenzione (dai colori della foto del template), titoli in
due toni, bottone principale bianco. Non si copiano logo, foto né testi del template. Approvata
un'anteprima HTML della Panoramica, poi il piano in 6 passi (1 base comune, 2 menu, 3
Panoramica, 4 Giornata/Approvazioni/Riconciliazione, 5 Risposte/Clienti/Stima, 6 Anomalie e
Simulatore). Nessun cambiamento alla logica del servizio.

### Passi 1-3 — Base, menu e Panoramica (fatti, 2026-12-03)

**Fatto.**
- **Tema** in `.streamlit/config.toml` (colori, carattere, angoli, bordi, tabelle, grafici);
  `toolbarMode = "minimal"` (niente «Deploy» né menu degli sviluppatori).
- **Carattere Onest tenuto nel progetto** (`dashboard/static/fonts/`, 193 KB, dal repository
  `google/fonts`, licenza OFL accanto) e servito da Streamlit (`enableStaticServing`): il
  browser non chiede nulla a Google Fonts.
- **`dashboard/style.css`** (caricato da `ui.inject_style`) e **`dashboard/ui.py`**: intestazione
  con titolo in due toni, riquadri dei numeri, fila «cose da fare», barre, classifica, marchio,
  importi compatti in `Decimal` (`743 mila €`, `3,32 mln €`). Ogni testo nei pezzi HTML passa
  da `html.escape`; il testo delle email dei clienti resta in `common.untrusted`.
- **Barra laterale:** marchio «Sollecito» (segnaposto finché l'utente non ha il suo) con
  l'etichetta DEMO, riquadro con il nome dell'azienda; il selettore compare solo se nel
  database ci sono più aziende. Menu fatto a mano (`st.navigation` nascosta e `st.page_link`)
  con icone e il numero di cose in attesa (`common.pending`: estratti non aggiornati alla data
  di lavoro, azioni da approvare, movimenti in coda, risposte da leggere, anomalie aperte);
  Simulatore in fondo, separato.
- **Panoramica** come l'anteprima: saluto e scaduto nel titolo, cose da fare, sette riquadri,
  anzianità dello scaduto con la quota oltre 60 giorni, primi 6 clienti, grafico mese per mese
  (barre fatturato/incassato e linea dello scaduto, asse in «mln»), tabella dei mesi.
- Le prove a vuoto (`prova_7_settembre`, `prova_12_marzo`) leggono i numeri dai riquadri nuovi.
- Test: 15 nuovi (`tests/test_dashboard_ui.py`, conteggi in `tests/test_dashboard.py`); 625
  passati. Controllo a occhio in Chrome a 1200×585 (lo schermo dell'utente).

**Trovato strada facendo:** DOMPurify (il filtro HTML di `st.html`) scarta un blocco `<style>`
che contiene «<» seguito da una lettera: l'SVG della grana va scritto con `%3C`. Un test
controlla che `style.css` non contenga «<».

**Resta:** passi 4-6. Il saluto segue l'ora vera («Buon pomeriggio» se si registra dopo le 13).
Le altre pagine hanno già tema e carattere, non ancora i pezzi nuovi.

### Passo 4 — Giornata, Approvazioni, Riconciliazione (fatto, 2026-12-03)

Richiesta dell'utente: tutto più intuitivo e facile da usare.

**Fatto.**
- **Giornata in cinque passi numerati** (estratto, solleciti, approvazioni, invio, risposte), ognuno
  con una riga che spiega cosa fa e uno stato («Fatto», «Da fare», «Dopo il passo prima», «Quando
  vuoi»); il primo passo da fare è evidenziato. Estratto: tabella dei conti, contatori dei
  movimenti di oggi, caricamento chiuso in «Carica un altro estratto» quando è tutto aggiornato.
- **Un solo bottone «Prepara i solleciti di oggi»** al posto di «Esegui il motore» + «Genera i
  testi»: motore del giorno e testi insieme (un errore nei testi non ferma il motore).
  «Genera i testi mancanti» compare solo se serve. Il messaggio separa le azioni da approvare
  dagli avvisi che partono senza approvazione (prima diceva «4 da approvare» quando erano 2).
- **Approvazioni a schede:** cliente, livello, importo e ritardo in testa, fatture in tabella,
  anteprima dell'email (A, Cc, oggetto, testo, allegati); «✅ Approva» in evidenza, Modifica,
  Rimanda, Scarta e Blocca in menu a comparsa; per le telefonate la scheda completa in un
  riquadro apribile.
- **Riconciliazione a schede:** chi ha pagato e come è stato riconosciuto, il testo della banca,
  «Perché chiede a te», la proposta in tabella con «✅ Conferma»; «Tutto in ordine.» quando la
  coda è vuota.
- Avviso arancione quando manca il nome dell'utente (spiega perché i bottoni sono spenti); bottoni
  spenti visibili come tali.
- Prove a vuoto (`prova_7_settembre`, `prova_12_marzo`): bottoni trovati per chiave (`ok12`,
  `conf7`, `ignbtn7`, `save12`…), non più per riquadro apribile. Passi 1-4 del 7 settembre
  provati sulla demo senza API: proposta confermata, 2 azioni approvate, 3 email in Mailpit.
- Test: 4 nuovi (preparazione dei solleciti, modifica del testo dalla scheda, movimento escluso
  dalla scheda, messaggio); 629 passati.

**Resta:** passi 5-6 (Risposte, Clienti, Stima; Anomalie, Simulatore). Le prove a vuoto intere
chiamano Claude (2 e ~4 chiamate): da rifare con il via dell'utente.

### Passo 5 — Risposte, Clienti, Stima (fatto, 2026-12-03)

**Fatto.**
- **Risposte a schede:** cliente (o «Cliente non riconosciuto» con il selettore «Di quale
  cliente è?»), categoria, mittente e sicurezza del classificatore in %; «Cosa ha capito il
  sistema» (riassunto, date in formato italiano, fatture, punti verdi per ciò che ha già fatto,
  arancio per ciò che resta da fare); il testo del cliente resta in `common.untrusted`. Quello
  che scrive il modello passa da `html.escape` (niente markdown né link). «✅ Gestita» in
  evidenza con una nota facoltativa; «Classifica di nuovo» e «Aggiungi come referente» accanto.
- **Clienti:** ricerca del cliente, scheda in testa (scaduto, pratica aperta, blocchi attivi,
  esclusione), riquadri con a scadere, rate scadute e ritardo massimo, dettagli in una riga;
  rate e pagamenti in tabelle nel nuovo stile (metodi e stati in parole), messaggi inviati
  mostrati come email. La colonna «Da confermare» compare solo se serve.
- **Stima:** numeri dell'azienda in un riquadro, i due scenari affiancati (l'ottimista in blu),
  «Già fatto dal sistema» negli ultimi 90 giorni, ipotesi e fonti in tabella.
- Prove a vuoto: risposte chiuse per chiave (`done12`, `note12`), Stima letta dai riquadri.
- Test: 2 nuovi (risposta gestita dalla scheda con escape del riassunto; Clienti e Stima);
  631 passati. Controllo a occhio in Chrome con due risposte finte inserite nella demo (poi
  rifatta).

**Resta:** passo 6 (Anomalie, Simulatore). L'importo della promessa in Clienti usa ancora un
campo numerico del browser (convertito con `Decimal(str(...))`, com'era prima).

### Passo 6 — Anomalie e Simulatore (fatto, 2026-12-03): restyle completo

**Fatto.**
- **Anomalie** raggruppate per tipo (titolo in parole: «Rate non quadrano», «Scadenza non
  plausibile»…), contatori in testa, una scheda compatta per anomalia (cliente, documento,
  messaggio) con «Risolta» in un menu a comparsa (nota obbligatoria, come prima). I controlli
  sui dati di oggi in tabella; la colonna «Documento» solo se serve. Tolto il riferimento
  tecnico «body 1». Il messaggio viene dai file importati: passa da `html.escape`.
- **Simulatore** in due passi numerati (a quale email risponde, cosa risponde), bottone di invio
  in evidenza e «Vai alla Giornata →»; se non c'è nulla di inviato, spiega quale passo fare prima.
- Test: 1 nuovo (anomalia risolta dalla pagina, con escape); 632 passati.

**Restyle finito:** tutte le pagine hanno tema, carattere e pezzi nuovi. Restano: la prova a
vuoto intera dei due copioni (chiamano Claude) e, per il video LinkedIn, la demo con i nomi
coperti.


## Video per LinkedIn (2026-12-03)

**Fatto.**
- Prova a vuoto intera del 7 settembre con la dashboard nuova (2 chiamate a Claude): passata.
- `ffmpeg` installato con brew (per il montaggio del video), con il via dell'utente.
- **Nomi coperti** (`synthetic.generate --nomi-coperti`, cartella `seed-42-coperto`): i clienti
  diventano «Cliente Alfa S.r.l.»… (alfabeto NATO e stelle, con la forma giuridica originale),
  i referenti «Referente Alfa», le email `…@cliente-alfa.example`, i fornitori e gli altri
  ordinanti dei movimenti estranei «Fornitore Uno S.r.l.»… La sostituzione avviene subito dopo
  la creazione dei clienti e non usa numeri casuali: stessi conteggi, stessi casi, stessi
  importi (controllato sul manifest e da un test). Se la banca aveva troncato il nome, il nome
  coperto perde la forma giuridica (resta un riconoscimento per nome parziale).
- La demo si prepara dai dati coperti con `SOLLECITO_DEMO_DATI=seed-42-coperto`: stessa
  giornata (1 proposta, 2 approvazioni, 3 email). Cercati i nomi originali nel database della
  demo e in Mailpit: nessuno. Restano solo parole di settore nelle causali verso i fornitori
  («Pagamento ft. … Siderurgica»).
- `docs/video/LINKEDIN.md`: preparazione, sette scene di circa 75 secondi con le scritte, testo del
  post con l'avviso sui dati sintetici.

**Decisioni.** Officine Metalliche Lorvani (l'azienda della demo, inventata) resta con il suo
nome. I PDF allegati nella demo coperta si fanno dai dati del database (l'archivio XML in
configurazione è quello del dataset originale, con impronte diverse): lo dicono loro stessi.

**Poi, su richiesta dell'utente («non puoi fare tutto tu?»), il video l'ha fatto il programma:**
- `scripts/video/registra.py` (Playwright con il Chrome installato, via `uv run --with`, non
  dipendenza del progetto; fotogrammi presi da Chrome invece del video di Playwright, che
  voleva scaricare un suo ffmpeg) e `scripts/video/monta.py` (Pillow per fondo e scritte,
  ffmpeg di sistema). Risultato: `data/video/sollecito_linkedin.mp4`, 1080×1080, 86 secondi,
  8 MB (fuori dal repository).
- Registrato in due parti: le risposte e la Stima dallo stato già classificato, le scene 1-4
  da una demo rifatta; 2 chiamate a Claude in tutto per la registrazione (più 2 per la prova).
- Corretto strada facendo, perché si vedeva nel video:
  - la Panoramica salutava con l'ora vera («Buonasera»): con una data di lavoro diversa da oggi
    dice «Buongiorno»;
  - la scheda di una risposta mostrava la data vera di arrivo (dicembre) in una demo di settembre:
    se è dopo la data di lavoro non si mostra;
  - il riepilogo delle risposte diceva «blocco 1 dispute su fattura …»: ora «sollecito bloccato
    sulla fattura … (contestazione, blocco 1)», con il numero per `sblocca`; nel database della
    demo già classificato il testo è stato riscritto uguale;
  - Clienti: la promessa era scritta con le parole interne («open — email, classificatore»): ora in
    italiano, e la testa della scheda mostra «promette di pagare il 18/09».

**Resta:** l'utente guarda il video e lo pubblica con il testo del post.
## Dashboard in ordine: la pagina Oggi (2026-12-03)

L'utente, rivisto il video: «proprio non mi piace l'interfaccia grafica», perché **disordinata**.
Tre bozze statiche (A una cosa alla volta, B cruscotto chiaro, C una sola coda): scelta la **A**,
«vorrei che ci fosse quel tipo di ordine». Piano in tre passi, approvato.

**Passo 1 — Oggi e il nuovo menu (fatto).**
- `dashboard/views/oggi.py` (era `giornata.py`): la pagina iniziale è una lista numerata delle
  cose da fare, in ordine, con un pulsante per riga e la prima evidenziata. Prima ciò che blocca
  (estratto non coerente, invii sospesi o interrotti, email non consegnate, Ri.Ba. senza esito:
  prima erano avvisi sparsi), poi estratto conto, incassi incerti, solleciti del giorno, testi
  mancanti, approvazioni, invio, risposte. Le righe dicono il caso concreto («Cliente Atlante SAS
  ha pagato 6.712,71 €: importo inferiore di 13,63…»). Le cose fatte diventano una riga di spunte.
  «Quando vuoi»: ricevi le risposte, IBAN nuovi, anomalie, movimenti di oggi, sospensione degli
  invii. Sotto, la situazione in tre numeri e una barra dell'anzianità.
- La logica è quella della Giornata (stesse funzioni, stessi `act`): cambia la pagina. I
  pulsanti hanno una chiave `do-<riga>` (`do-prepare`, `do-send`, `do-receive`, `do-texts`).
- `dashboard/views/andamento.py` (era `panoramica.py`): i numeri e i grafici, senza le cose da
  fare.
- Menu: Oggi (con il numero delle cose da fare), Clienti, Andamento, Stima (+ Simulatore nella
  demo). Approvazioni, Riconciliazione, Risposte e Anomalie fuori dal menu: si aprono dalle righe.
  Barra laterale: marchio, menu, azienda, data di lavoro, nome.
- Pulsanti principali blu (come la bozza A), non più bianchi.
- Prove della demo (`prova_12_marzo`, `prova_7_settembre`) con `do(...)` sulla pagina Oggi.

**Passo 2 — Schede una alla volta (fatto).**
- Approvazioni, Riconciliazione, Risposte e Anomalie mostrano una scheda per volta, nella
  colonna centrale: in alto «Da approvare · 1 di 2» con i trattini e l'interruttore «Vedi
  tutte»; sotto la scheda «← Precedente» e «Salta →»; in cima «← Oggi». Dopo un'azione la scheda
  esce dalla coda e arriva la successiva (`common.pager`, `common.pager_nav`).
- Un pulsante principale per scheda («✅ Approva e passa al prossimo», «✅ Conferma e passa al
  prossimo», «✅ Gestita, passa alla prossima», «✅ Risolta, passa alla prossima»); il resto in un
  solo menu: «Rimanda, scarta o blocca» (tre schede interne), «Rifiuta o escludi». Le chiavi dei
  campi e dei pulsanti sono quelle di prima: test e prove della demo funzionano uguali
  (`prova_12_marzo` accende «Vedi tutte» per rimandare l'ultima azione).
- Tolti i contatori sopra le code (li dice già «1 di N») e accorciati i titoli.

**Passo 3 — Rifinitura e video nuovo (fatto, 2026-12-04).**
- Clienti, Stima e Simulatore nella stessa colonna centrale di Oggi.
- Il motivo «importo in tolleranza» della riconciliazione scrive l'importo all'italiana
  («inferiore di 13,63 € a una rata»), non più «13.63».
- `docs/DEMO.md`, `VIDEO.md`, `LINKEDIN.md` e `ONBOARDING.md` parlano di Oggi, delle sue righe
  e dei pulsanti nuovi (Controlla, Prepara, Apri, Invia, Ricevi, Leggi).
- `scripts/video/registra.py` registra lo stesso racconto partendo da Oggi: estratti dalla
  prima riga, «Controlla →», «Prepara», le schede di approvazione con «Salta →», «Invia»,
  «Leggi →». Due didascalie nuove in `monta.py` (scene 1 e 4). Video rifatto:
  `data/video/sollecito_linkedin.mp4`, 85 secondi, 2 chiamate a Claude.

**Aperto:** il riordino della dashboard è chiuso; restano i 7 punti di sicurezza
(dopo la demo, come deciso il 22/11).

## Redesign dell'interfaccia (piano approvato il 2026-12-05)

L'utente non vuole più né la dashboard Streamlit né il video: nuova direzione in
`docs/storico/Prompt_Redesign_Gestionale_Sollecito_Fatture.md` (SaaS B2B «Premium Fintech», palette di
blu, sidebar navy, Lucide, niente emoji). **Decisioni dell'utente:** FastAPI + Jinja2 + htmx
(non React), font Onest, e gli adattamenti alle regole del progetto:
- «Registra pagamento» → «Abbina un incasso» (movimento della banca + rata): il pagato viene
  sempre dalle allocazioni;
- niente inserimento o modifica a mano di fatture e clienti: importazione (XML, anagrafica),
  note e «aggiungi referente»;
- editor del sollecito: testo modificabile, importi, date, giorni e IBAN campi bloccati
  compilati dal codice; anteprima dalla stessa funzione che fa l'email;
- sollecito «personalizzato» attraverso gli stessi controlli del motore (niente doppioni, niente
  invio a chi ha pagato o contesta);
- Automazioni e Impostazioni in sola lettura dal file YAML dell'azienda;
- dati dimostrativi = il dataset sintetico, con l'etichetta «Dati dimostrativi» sempre visibile.

Sette passi: 1 base e accesso · 2 dashboard · 3 fatture e dettaglio · 4 solleciti · 5 clienti,
scadenzario, incassi · 6 report, automazioni, impostazioni · 7 telefono, revisione, demo e video
rifatti, poi via Streamlit.

### Passo 1 — Base, accesso e componenti (fatto, 2026-12-05)
- **Pacchetto `web/`** montato sul server FastAPI che c'era (`app.api.main`, dopo i webhook):
  `uv run uvicorn app.api.main:app --port 8000`. Pagine con Jinja2, aggiornamenti con htmx
  (`hx-boost` per passare da una pagina all'altra senza ricaricare), CSS scritto a mano
  (`web/static/css/app.css`), `app.js` per menu, ricerca, pannello laterale, finestra di
  conferma e messaggi a comparsa (testi sempre con `textContent`).
- **Dipendenze:** `jinja2` (approvata); htmx 2.0.11 e Lucide 1.88.0 copiati in
  `web/static/vendor` con le licenze (BSD-0, ISC); icone disegnate nella pagina da
  `web/icons.py` (tracciati presi dagli SVG del pacchetto: `icon-nodes.json` di Lucide non
  aveva tutte le icone). Nessuna richiesta a servizi esterni dal browser.
- **Accesso (punto 2 della sicurezza, parte web):** tabelle `users` e `web_sessions` con
  `tenant_id` (migrazione `f2b6a04f616a`, applicata anche a `sollecito_demo`). Password con
  scrypt della libreria standard, minimo 10 caratteri; nel database solo l'impronta del codice
  di sessione; cookie HttpOnly, SameSite=Lax, Secure in produzione; scadenza 12 ore; codice
  CSRF per sessione su ogni POST più controllo dell'Origin; 5 tentativi sbagliati per indirizzo
  o email in 15 minuti, poi stop; stesso messaggio per email sconosciuta e password sbagliata;
  accessi, uscite e tentativi rifiutati nel registro `events`. Ruoli: amministratore, ufficio
  crediti, sola lettura (il blocco delle azioni per la sola lettura arriva con le prime azioni).
  Utenti da `web.cli` (password chiesta a schermo, mai come argomento).
- **Intestazioni di sicurezza:** CSP `script-src 'self'` (niente JavaScript in linea né
  `eval`: htmx con `allowEval: false`), `X-Frame-Options: DENY`, `nosniff`, `no-store` sulle
  pagine.
- **Struttura:** barra laterale navy con le 9 voci del documento in gruppi (Gestione, Analisi,
  Sistema), voce attiva con indicatore, profilo e «Esci» in basso, barra comprimibile (ricordata
  dal browser); intestazione con percorso, titolo, ricerca globale (clienti per nome, P.IVA e
  codice; fatture per numero; solo nell'azienda di chi cerca; ⌘K), «Dati dimostrativi» fuori
  produzione, data di lavoro, notifiche e avatar. Su telefono la barra laterale diventa un
  pannello che si apre dal menu e la ricerca un'icona.
- **Notifiche** (`web/notifications.py`): le stesse cose da fare della pagina Oggi, dalla più
  urgente. I conteggi sono stati spostati da `dashboard/common.py` in `app/reporting/pending.py`
  (la dashboard Streamlit li importa da lì, invariata).
- **Componenti** (`web/templates/macros.html`) e catalogo su `/componenti` (non in
  produzione): colori, tipografia, numeri principali con confronto e sparkline
  (`web/charts.py`, SVG dal codice), pulsanti, badge dei 7 stati, livelli di sollecito,
  tabella con selezione, campi, avvisi, stati vuoti, caricamento, suggerimenti, pannello
  laterale, finestra di conferma, messaggi a comparsa.
- Le altre voci mostrano per ora uno stato vuoto che dice in quale passo arrivano; la dashboard
  mostra già le cose da fare di oggi.
- Guardato con Playwright a 1440 e 390 pixel di larghezza (accesso, dashboard, notifiche,
  ricerca, catalogo, pannello, conferma, messaggio, barra compressa, menu su telefono):
  corretti il pulsante del menu visibile su schermo grande, la ricerca sovrapposta su telefono,
  i numeri principali che andavano a capo, due badge uguali, un `eval` di htmx bloccato dalla CSP.
- Test: 18 nuovi in `tests/web/test_web.py`; 653 passati, `alembic check` e `ruff` puliti.

**Aperto:** l'utente guarda l'interfaccia nel browser; poi il passo 2 (dashboard). Per la demo
serve un utente nel database `sollecito_demo` (creato `giulia.ferri@lorvani.example`, operatore
inventato; la password la imposta l'utente con `web.cli password`). Le prove della demo e il
video passeranno alla nuova interfaccia al passo 7.

### Passo 2 — Dashboard (fatto, 2026-12-05)
- **Stato delle fatture** (`app/reporting/invoices.py`, servirà anche a Fatture e Clienti):
  uno solo per fattura, nell'ordine deciso dall'utente: Pagata → In contestazione → Sollecito
  inviato → Scaduta → Parzialmente pagata → In scadenza → Da saldare. «In scadenza» = la prima
  rata aperta scade entro `scheduling.due_soon_days` giorni (nuova voce nel file dell'azienda,
  7 per Lorvani, Valbruna e il modello). Per ogni fattura anche residuo, ritardo, ultimo
  sollecito e prossima azione in parole (approva, ferma, promessa, passo della pratica).
  Note di credito escluse. Date di lavoro (`planned_on`, data contabile), non dell'orologio:
  la demo su una data simulata torna.
- **Numeri** (`app/reporting/dashboard.py`): Da incassare, Fatture scadute, Insoluti (confronto
  con 30 giorni prima), Solleciti inviati (ultimi 30 giorni), Incassato nel mese (stessi giorni
  del mese prima), Fatture recuperate (delle sollecitate negli ultimi 90 giorni, quante pagate
  per intero; confronto con i 90 giorni prima). Ogni numero con andamento di 6 mesi, freccia
  e colore separati (più insoluti = rosso, più incassi = verde, più credito = neutro) e una
  spiegazione al passaggio del mouse. Sulla demo al 7/9: 0,8 secondi.
- **Grafici** (`web/charts.py`, SVG dal codice, regole della skill dataviz): incassi per mese
  (12 mesi, il mese in corso più chiaro), evoluzione degli insoluti (area con linea verticale
  al passaggio), fatture per stato (barre orizzontali con conteggio, residuo nel suggerimento),
  solleciti inviati e incassato dopo un sollecito (due grafici affiancati: niente doppio asse).
  Suggerimento con mouse e tastiera, testo con `textContent`; sotto ogni grafico «Vedi i dati»
  con la tabella. Ogni grafico è disegnato in due misure (pagina e telefono) perché le scritte
  di un SVG rimpiccioliscono con lui.
- **Pagina:** saluto, 6 numeri, incassi accanto a «Da fare oggi», grafici, «Fatture che
  richiedono attenzione» (le 8 più pesanti per residuo × ritardo, con collegamenti a fattura e
  cliente; su telefono diventano schede), «Attività recenti» (solleciti, incassi, scadenze,
  risposte degli ultimi 15 giorni, al massimo 3 per tipo) e «Azioni rapide».
- **Azioni rapide:** «Prepara i solleciti» e «Ricevi le risposte» fanno quello che facevano i
  pulsanti della pagina Oggi (motore + testi; esiti di consegna + risposte con classificazione,
  che chiama Claude per ogni risposta nuova); la pagina si aggiorna con il messaggio. Vietate
  al ruolo sola lettura (403) e senza codice CSRF; in caso di errore si annulla tutto.
  «Abbina un incasso» e «Importa fatture» portano alle sezioni (passi 5 e 3).
- Guardata con Playwright a 1440, 1024 e 390 pixel: nessun errore nella console.
- Test: 10 nuovi in `tests/web/test_web_dashboard.py`; 663 passati, `alembic check` e `ruff` puliti.

**Aperto:** l'utente guarda la dashboard; poi il passo 3 (fatture e dettaglio). I collegamenti
a `/fatture/N` e `/clienti/N` portano per ora alla pagina «in arrivo».

### Passo 3 — Fatture e dettaglio (fatto, 2026-12-05)
Confermati dall'utente: dipendenza `python-multipart`, azioni sulle righe selezionate solo
esporta e contestazione, «Visualizza documento» = download dell'XML originale.
- **Elenco `/fatture`** (`web/routes/invoices.py`, `web/views/invoices.py`): colonne del
  documento (selezione, numero, cliente, emissione, scadenza, importo, residuo, ritardo, stato,
  ultimo sollecito, azioni); ricerca per numero o cliente mentre si scrive; schede per stato
  con il conteggio; cliente; periodo su emissione o scadenza; «solo aperte»; ordinamento dalle
  intestazioni (numeri per anno e numero: 91/2026 prima di 126/2026); pagine da 25, 50 o 100.
  I filtri stanno nell'indirizzo (preferiti e «indietro» funzionano, niente campi vuoti).
  Sopra la tabella: quante fatture, importo e residuo di quelle filtrate.
- **Esportazione CSV** di quelle filtrate o delle selezionate: punto e virgola, decimali con la
  virgola, UTF-8 con BOM per Excel; un nome che comincia con «=», «+», «-» o «@» diventa testo
  (niente formule eseguite dal foglio di calcolo).
- **Contestazione** (singola o sulle selezionate) con motivo obbligatorio: blocco `dispute`
  sulla sola fattura (`dispute_invoice` in `app/dunning/manual.py`, evento con l'autore); il
  motore non la sollecita finché resta; niente doppioni; pagate saltate. «Togli
  contestazione» dal dettaglio (`undo_dispute`). I blocchi su tutto il cliente si vedono ma si
  tolgono dalla scheda cliente (passo 5).
- **Dettaglio** nel pannello laterale (la tabella resta sotto) o a pagina intera
  `/fatture/N`, stesso contenuto (`app/reporting/invoice_detail.py`): totale, pagato, residuo
  con barra; cliente, P.IVA, date, ritardo, ultimo sollecito, prossima azione; rate; cronologia
  (importazione, emissione, scadenze, solleciti e attività, risposte con la classificazione,
  promesse, contestazioni e blocchi, incassi abbinati con chi li ha confermati, note, saldo)
  con data, ora quando il sistema la conosce, autore; comunicazioni (email inviate e
  risposte) con il testo mostrato solo come testo. Le voci dopo la data di lavoro non
  compaiono (la demo non mostra il futuro). Dopo un'azione si aggiornano pannello o pagina e
  l'elenco sotto.
- **Note sulla fattura** (`add_invoice_note`, evento `invoice_note`, in sola aggiunta).
- **Importazione** dal pannello: XML, p7m, zip o CSV (zip aperti solo per quei tipi, senza
  percorsi, 20 MB per file, 100 MB in tutto); poi scadenzario aggiornato; reimportare non crea
  doppioni. Riepilogo per file.
- **XML originale:** il database teneva solo nome e impronta del file; ora ogni importazione
  salva una copia in `data/archivio/<azienda>/<sha256>.<estensione>` (`app/importers/archive.py`,
  fuori da git; i test usano una cartella temporanea). Si scarica sempre come allegato, mai
  aperto nel browser. Le fatture importate prima di oggi non hanno la copia finché non si
  reimportano i file (la preparazione della demo lo fa).
- **Errore trovato nel browser:** il codice CSRF stava su `#shell` e il pannello laterale è
  fuori: ogni azione dal pannello veniva rifiutata (403). Ora sta sul `<body>`; un test lo
  controlla. Corretto anche un collegamento che ereditava `hx-select` dall'elenco e svuotava il
  pannello.
- Sola lettura: vede tutto, nessuna azione (403 anche senza codice CSRF).
- Guardato con Playwright a 1440 e 390 pixel (elenco, filtri, selezione, pannello, pagina,
  importazione, download): nessun errore nella console. Su telefono la tabella diventa schede.
- Test: 12 nuovi in `tests/web/test_web_invoices.py`; 675 passati, `alembic check` e `ruff` puliti.

**Aperto:** l'utente guarda le fatture; poi il passo 4 (solleciti). «Sollecita» e «Abbina un
incasso» del dettaglio portano per ora alle sezioni «in arrivo» (passi 4 e 5).

### Passo 4 — Solleciti (fatto, 2026-12-05)
Confermati dall'utente: il sollecito personalizzato si approva subito nella stessa schermata
(in attesa il motore lo sostituirebbe con la sua proposta su tutte le rate); «Approva e invia
ora» di un solo sollecito con una piccola aggiunta al dispatcher. Nessuna dipendenza nuova.
- **Pagina `/solleciti`** (`web/routes/dunning.py`, `web/views/dunning.py`, dati in
  `app/reporting/dunning.py`), quattro schede con il conteggio; si apre dove c'è da lavorare:
  - *Da approvare*: cliente, fatture, importo, ritardo, livello con le barre (badge
    «personalizzato» per quelli creati a mano), canale, destinatario (avviso se manca),
    approvazione in blocco dei selezionati con conferma;
  - *Pronti da inviare*: «Invia ora» con conferma (quanti e a chi; in sviluppo solo Mailpit),
    con tutti i controlli del dispatcher; volume anomalo → messaggio e pulsante «Invia comunque»
    (conferma di una persona, come `invia --conferma-volume`); per la PEC «Lettera» (PDF) e
    «PEC inviata»;
  - *Attività*: telefonate e recupero legale approvati, «Fatta» con l'esito obbligatorio
    (`complete_task` in `app/dunning/manual.py`, evento `dunning_task_done` con l'autore);
  - *Inviati*: storico con data d'invio, canale, esito (pagato dopo, pagato in parte, risposta
    con la sua classificazione, consegnato, non consegnato, invio da verificare) e prossima
    azione della pratica; ricerca, livello, canale, esito, periodo nell'indirizzo; pagine.
  Avvisi in cima: invii sospesi, oggi non è giorno d'invio, invii interrotti da verificare.
  «Prepara i solleciti di oggi» anche qui.
- **Scheda del sollecito `/solleciti/N`**: riepilogo (cliente, canale, destinatari, fatture,
  importo, ritardo; esito e prossima azione se inviato); a lato i **dati calcolati dal codice**
  (rate con scadenza, giorni e residuo, totale, IBAN), non modificabili. **Testo modificabile**
  finché è da approvare, con i pulsanti delle variabili `{cliente}`, `{fatture}`, `{importo}`,
  `{scadenza}`, `{giorni_ritardo}`, `{iban}`: le sostituisce il codice
  (`app/messaging/edit.py`: `VARIABLES`, `prepare_edit`), poi il controllo di sempre rifiuta
  importi, date o IBAN non calcolati. **Anteprima** mentre si scrive, senza salvare, con la
  stessa funzione del salvataggio e lo stesso documento HTML che parte (`html_document`), in un
  iframe senza script; se nel testo modificato resta la tabella del codice, nell'HTML torna la
  tabella vera. «Approva» salva prima il testo sullo schermo (e lo ricontrolla); «Approva e
  invia ora» chiede conferma e manda solo questo sollecito; se l'invio non riesce l'approvazione
  resta e il messaggio lo dice. «Rimanda» (3, 7, 14 o 30 giorni, con il motivo: è lo scarto
  con `retry_days`) e «Scarta» con il motivo. Per la PEC lettera e «Segna come inviata», per le
  attività la scheda e «Fatta».
- **Invio di un solo sollecito:** `Outbox.dispatch(..., only=...)` e
  `pipeline.send_messages(..., only=...)`: stessi controlli (sospensione, estratti, giorno
  d'invio, volume, ricontrollo di importi e blocchi, destinatari).
- **Nuovo sollecito `/solleciti/nuovo`** (`app/dunning/personalized.py`): cliente (tra quelli
  con fatture scadute) o direttamente dalla fattura («Sollecita» del dettaglio porta qui con
  solo quella fattura scelta); fatture scadute non pagate con i residui di oggi; livello e
  canale. Stessi controlli del motore: cliente escluso o bloccato, promessa aperta, abbinamento
  in attesa, movimento in coda, estratti non aggiornati → non si crea e la pagina dice perché;
  fatture contestate o bloccate non si possono scegliere; Ri.Ba. senza esito escluse. **Niente
  doppioni:** se il cliente ha già un sollecito da approvare, da inviare o un'attività da fare,
  la pagina porta a quello. I livelli partono da quello già raggiunto nella pratica (uno più
  basso verrebbe superato prima dell'invio); proposto quello che sceglierebbe il motore. Testo
  dal modello del livello (frasi fisse, nessuna chiamata a Claude), modificabile con le
  variabili; l'anteprima crea e compone dentro una transazione che si annulla subito, quindi è
  esattamente ciò che verrà creato. «Crea e approva» (approvato a nome di chi lo crea, evento
  `dunning_action_manual`) o «Crea, approva e invia ora». Entra nella pratica come un passo
  normale: il motore lo stesso giorno non ne propone un altro e il livello successivo conta da
  qui.
- Sola lettura: vede tutto, nessuna azione (403).
- Guardato con Playwright a 1440 e 390 pixel su una copia della demo (`sollecito_prova4`, la
  demo vera non è stata toccata): elenco, scheda, variabili, errore del controllo dei dati,
  pronti, storico con filtri, nuovo sollecito da email e da attività, creazione. Corretti:
  colonne che andavano a capo, pulsante «Apri» fuori posto su telefono, tabella dei dati
  bloccati che sbordava; l'anteprima di un testo modificato perdeva la tabella HTML.
- Test: 21 nuovi in `tests/web/test_web_dunning.py`; tutti passati, `alembic check` e `ruff` puliti.

**Aperto (risolto nel passo 5):** «Abbina un incasso» porta ora agli incassi del cliente. Lo
storico degli inviati della demo è quasi tutto simulato, senza email: l'esito «risposta» lì non
compare.

### Passo 5 — Clienti, scadenzario, incassi (fatto, 2026-12-05)
Confermati dall'utente: estratti conto caricabili dalla pagina Incassi (CSV o camt.053, come il
comando); promesse e blocchi gestiti dalla scheda del cliente. Nessuna dipendenza nuova.
Tre commit (5a, 5b, 5c).
- **Clienti `/clienti`** (`app/reporting/customers.py`, `web/views/customers.py`,
  `web/routes/customers.py`): nome, partita IVA, contatto, fatture aperte, insoluto, scaduto,
  ultimo pagamento (data contabile dell'ultimo incasso bancario confermato) e **stato**, in
  quest'ordine di priorità: escluso (configurazione) › bloccato › promessa aperta › in
  sollecito (con il livello) › scaduto (con i giorni) › in regola. Ricerca, schede per stato,
  ordinamento, pagine, CSV.
- **Scheda del cliente `/clienti/N`**: insoluto, scaduto, a scadere, **ritardo medio** (rate
  saldate negli ultimi 12 mesi con un incasso: ultimo incasso − scadenza; % puntuali), scaduto
  per fascia di ritardo (le fasce di `aging_buckets`), anagrafica in sola lettura. Schede:
  fatture aperte (le pagate sono in Fatture), pagamenti, solleciti e messaggi (il testo delle
  risposte solo come testo, mai interpretato), promesse e blocchi, note, referenti. Azioni con
  l'autore, dalle funzioni dei comandi: nota, referente (aggiungi, principale, attiva o
  disattiva), promessa (con l'avviso di conferma se acceso), blocco con motivo e scadenza,
  sblocco; «Nuovo sollecito» porta al sollecito personalizzato del cliente.
- **Scadenzario `/scadenzario`** (`app/reporting/schedule.py`): rate aperte per scadenza
  effettiva (primo giorno lavorativo), scadute / imminenti (entro `scheduling.due_soon_days`) /
  future, note di credito escluse. **Calendario** del mese fatto a mano (nessuna libreria):
  totale e numero di rate per giorno, una barra rossa, arancione o blu per il tipo più urgente,
  il giorno scelto a lato (o i prossimi giorni). **Lista** a schede (scadute, imminenti, in
  attesa di pagamento, tutte) con cliente, periodo, residuo da/a, ordinamento, pagine. CSV con
  fascia di ritardo e scadenza spostata. Metodi di pagamento in parole (bonifico, RiBa...).
- **Incassi `/incassi`** (`app/reporting/payments.py`, `web/views/payments.py`,
  `web/routes/payments.py`), quattro schede:
  - *Da verificare*: la coda della riconciliazione, con ordinante e causale solo come testo e il
    perché. Proposta → «Conferma», «Rifiuta» (motivo) o «Non paga fatture» (motivo). Senza
    proposta → **abbinamento a mano**: cliente (quello riconosciuto, se c'è), rate aperte con
    l'importo precompilato col residuo; il server controlla che ogni importo non superi il
    residuo e il totale non superi il movimento (in `Decimal`), poi `manual.allocate`. Il
    browser mostra il totale in centesimi interi e disattiva «Abbina» se qualcosa non torna, ma
    decide sempre il server. Da una fattura («Abbina un incasso» → `/incassi?fattura=N`) la
    coda mostra i movimenti del suo cliente e quelli senza cliente.
  - *Movimenti*: tutti i movimenti con esito e tipo, cliente e fatture; ricerca, conto,
    entrate/uscite, periodo, esito; «Annulla abbinamento» con il motivo.
  - *IBAN da confermare*: conferma o rifiuto.
  - *Estratti conto*: copertura per conto rispetto al giorno richiesto, estratti che non
    quadrano con lo **sblocco** (motivo e nota obbligatori, come `sblocca-estratto`),
    **caricamento** CSV o camt.053 (conto e «aggiornato al» facoltativi): stessa funzione della
    dashboard (`pipeline.import_bank_statement`), idempotente, poi scadenze e riconciliazione.
  «Riconcilia ora» lancia lo stesso motore dei comandi (nel dubbio mette in coda). L'LLM della
  riconciliazione si usa solo se acceso in configurazione (per lorvani è spento: nessuna
  chiamata a Claude). Gli avvisi sugli estratti portano alla scheda Estratti conto.
- **Corretto:** il macro `badge` non trasformava il tono in classe (badge tutti grigi, anche
  nella scheda del sollecito del passo 4).
- Sola lettura: vede tutto, nessuna azione (403).
- Guardato con Playwright a 1440 e 390 pixel su una copia della demo (`sollecito_prove5`, la
  demo vera non è stata toccata): elenco e scheda cliente con nota, promessa e blocco;
  calendario, giorno scelto, mese precedente, lista con filtri; caricamento degli estratti del
  7 settembre dalla pagina (15 incassi abbinati, 1 proposta), rifiuto, abbinamento a mano con
  importo oltre il residuo rifiutato, annullamento, conferma IBAN. Corretti: nomi e importi che
  andavano a capo, contatto diviso su telefono, scheda della lista persa cambiando filtro,
  moduli nascosti che comparivano.
- Test: 11 in `tests/web/test_web_customers.py`, 6 in `tests/web/test_web_schedule.py`, 8 in
  `tests/web/test_web_payments.py`; 721 passati, `alembic check` e `ruff` puliti.

**Aperto:** l'utente guarda clienti, scadenzario e incassi; poi il passo 6 (report,
automazioni, impostazioni). Nella demo del 7 settembre la coda degli incassi si riempie solo
caricando gli estratti del giorno (`data/demo/estratti/`), come nel copione.

### Passo 6 — Report, automazioni, impostazioni (fatto, 2026-12-05)
Confermati dall'utente: interruttore degli invii nelle Automazioni (solo amministratori),
«Cambia la mia password» nelle Impostazioni, Stima come seconda scheda dei Report, e le ultime
pagine Streamlit (risposte, anomalie, simulatore) dentro questo passo (6d). Nessuna dipendenza
nuova. Sei commit (6a, 6b, 6c, tre per il 6d).
- **Report `/report`** (`app/reporting/report.py`, `web/views/report.py`): periodo (3, 6, 12
  mesi, anno, date libere; la fine non va oltre oggi) e cliente. Indicatori: fatturato, incassato,
  insoluto e scaduto, giorni medi di incasso e di ritardo, tasso di recupero (fatture sollecitate
  poi pagate), solleciti per fattura sollecitata, pagate senza solleciti. Grafici SVG fatti a mano
  (`web/charts.py`, ora con la scala comune `top=`): fatturato e incassato per mese, scaduto per
  fascia, primi clienti per insoluto, solleciti per livello. CSV con il punto e virgola e i numeri
  all'italiana. **Scheda Stima** (`?scheda=stima`): le ipotesi di `config/stima.yaml`, fatturato
  annuo proposto dagli ultimi 90 giorni (arrotondato alle migliaia), ritardo misurato o del
  settore; errori sul campo per i valori non validi.
- **Automazioni `/automazioni`** (`web/views/automations.py`), in sola lettura dal file
  dell'azienda: scala dei solleciti con i giorni cumulati, canali, regole (pagamenti parziali,
  approvazione, periodi di pausa), prossimo giorno di invio, ultimo giro, conti e servizio di
  invio. Modelli dei testi in un pannello per lingua (l'italiano prima), con i segnaposto
  evidenziati e spiegati. **Interruttore degli invii**: solo l'amministratore sospende (motivo
  obbligatorio) o riprende, con `pause_sending`/`resume_sending`; si vede chi ha sospeso, quando
  e perché, e se è acceso `SOLLECITO_INVII_SOSPESI`.
- **Impostazioni `/impostazioni`**: azienda, conti, importazioni, utenti in sola lettura (gli
  utenti si gestiscono col comando `web.cli`), scheda Account con **cambio della password**
  (`web/auth.change_password`: password attuale, ripetizione, almeno 10 caratteri, diversa dalla
  vecchia; chiude le altre sessioni; tentativi sbagliati contati come per l'accesso). Il menu del
  profilo porta qui.
- **Risposte dei clienti** (scheda «Risposte» dei Solleciti, `web/views/replies.py`,
  `web/routes/replies.py`): la coda di `review_queue`, le più delicate prima; cosa ha capito il
  sistema e cosa ha già fatto, il testo del cliente in un riquadro tratteggiato **solo come
  testo** (provato con un tag e una frase di «istruzioni»: restano testo). Azioni dei comandi con
  l'autore: gestita (nota facoltativa), classifica di nuovo, collega a un cliente, conferma o
  rifiuta il nuovo referente proposto, aggiungi il mittente come referente. L'avviso porta qui.
- **Anomalie dei file importati** (`/fatture/anomalie`, pulsante «Anomalie» con il conteggio
  nelle Fatture, e dall'avviso): anomalie registrate da segnare come risolte con la nota
  (`resolve_issue`), più i controlli sui dati di oggi, che spariscono da soli.
- **Simulatore** (riquadro «Simula una risposta» nella dashboard, solo con `SOLLECITO_DB=demo`
  e solo per chi può agire; altrove la pagina non esiste): email inviata, frase d'esempio
  modificabile, mittente diverso facoltativo (controllato: niente a capo né più indirizzi);
  spedisce **solo a Mailpit**, poi «Ricevi le risposte». Frasi e funzioni spostate in
  `web/views/simulator.py`, la pagina Streamlit le importa da lì. Il server ora può chiudere il
  pannello laterale (`HX-Trigger: drawer-close`).
- **Corretto:** `parse_amount` legge i separatori delle migliaia («1.500» = 1500, «8.000.000»
  accettato); prima «1.500» valeva 1,5.
- Guardato con Playwright a 1440 e 390 pixel su una copia della demo (`sollecito_prove6`, la
  demo vera non è stata toccata; l'amministratore di prova e le tre risposte finte esistevano
  solo lì): report con filtri e grafici, stima, sospensione e ripresa degli invii, modelli,
  cambio password, risposte (gestita), anomalie (risolta), simulatore senza email inviate.
  Nessun errore nella console. Corretti: indicatori che non si aggiornavano col filtro, spazi fra
  le sezioni, nota della pausa che usciva dal riquadro, nome `company` che copriva quello del menu.
- Test: 6 in `tests/web/test_web_report.py`, 7 in `tests/web/test_web_automations.py`, 4 in
  `tests/web/test_web_settings.py`, 5 in `tests/web/test_web_replies.py`, 3 in
  `tests/web/test_web_anomalies.py`, 6 in `tests/web/test_web_simulator.py` (Mailpit finto); 751
  passati, `alembic check` e `ruff check` puliti.

**Aperto:** l'interfaccia nuova ora copre tutte le pagine Streamlit; la vecchia dashboard resta
finché l'utente non decide di toglierla (passo 7 o dopo). Nel passo 7: le schede lunghe su
telefono (primi clienti del report, risposte), il simulatore provato con Mailpit acceso e una
demo con email inviate (nella demo del 7 settembre non ce ne sono finché non si invia).
`tests/fixtures/estratti/genera.py` non è formattato secondo `ruff format` (già prima del
passo 6, non toccato).

### Passo 7 — Telefono, revisione, demo e video, via Streamlit (fatto, 2026-12-05)
Confermati dall'utente: un video nuovo sull'interfaccia nuova; Streamlit tolto del tutto dopo
che demo e video hanno funzionato. Nessuna dipendenza nuova (tolta `streamlit`). Quattro commit
(7a, 7b, 7c, 7d).
- **7a, telefono e rifinitura.** Giro automatico con Playwright su circa 90 pagine e schede a
  390, 768 e 1440 pixel (una copia della demo, `sollecito_prove7`): nessun errore nella console,
  nessuna risposta 4xx/5xx, nessun controllo senza azione. Sul telefono: tabelle in schede a
  due colonne (etichetta sopra il valore, celle «–» nascoste, valori lunghi su tutta la riga,
  `markCells` in `app.js`), menu a tendina dei filtri alti come i campi (la regola `flex` stava
  sul controllo), sfumatura sulle schede che scorrono di lato (`data-more`), indicatori più
  compatti, calendario con la sola barra colorata, «Da fare oggi» prima dei grafici, rate della
  fattura in schede, IBAN che vanno a capo. Sul desktop: filtri su una riga, celle un po' più
  strette sotto i 1600 pixel così fatture e clienti stanno interi a 1440. Tolta la pagina
  provvisoria «in costruzione» (`coming.html`, `section`), non più raggiungibile.
- **7b, demo.** `giornata_7_settembre` crea anche l'utente della demo (Giulia Ferri, operatore;
  password in `data/demo/accesso-demo.txt`, fuori da git, riusata se c'è già) e indica il
  server FastAPI. `prova_7_settembre` rifà il copione nell'interfaccia web con il client di
  FastAPI (accesso, estratto conto, conferma, prepara/approva/invia, «Simula una risposta»,
  «Ricevi le risposte», stima) e controlla promessa, blocco, coda vuota e inoltro in Mailpit:
  provata su un database `*_demo` di prova, il copione regge. `docs/DEMO.md` riscritto per le
  pagine nuove (numeri presi dalle pagine), Mailpit senza webhook.
  **Corretto:** dopo il webhook di Mailpit le risposte si classificavano con la data vera invece
  di `SOLLECITO_OGGI` (nella demo una promessa «venerdì 18 settembre» sarebbe risultata
  passata); test in `tests/replies/test_replies_db.py`. Nella Stima il ritardo di partenza dice che è
  sugli ultimi 90 giorni (12,5 giorni), mentre il Report lo misura sul periodo scelto (9 giorni
  sui 12 mesi): non è una contraddizione, ma in demo sembrava.
- **7c, video.** `scripts/video/registra.py` guida l'interfaccia web (accesso, scene 1-6 sulle
  pagine nuove, azioni fuori scena con il percorso della prova a vuoto; `SOLLECITO_URL` per un
  altro server); `monta.py` con il carattere e i blu dell'interfaccia e scritte nuove. Video
  nuovo: `data/video/sollecito_linkedin_2026-12-05.mp4` (circa 86 secondi, nomi coperti; il
  vecchio è rimasto). `docs/video/LINKEDIN.md` e `docs/video/VIDEO.md` aggiornati.
- **7d, via Streamlit.** Tolti `dashboard/`, `.streamlit/`, `scripts/demo/prova_12_marzo.py` e
  la dipendenza `streamlit`. I test delle funzioni dell'app usate dalle azioni di una persona
  sono in `tests/web/test_azioni_operatore.py`; tolti quelli che aprivano le pagine Streamlit
  (`test_dashboard.py`, `test_dashboard_ui.py`). Frasi d'esempio del simulatore in
  `web/views/simulator.py`. `giornata_12_marzo` crea l'utente della demo. CLAUDE.md e README
  aggiornati (la guida in `docs/GUIDA.md` resta com'era: racconta il piano iniziale).
  Pillow resta, arriva con reportlab (serve a `monta.py`).
- Chiamate a Claude nel passo: 4 (2 per la prova a vuoto, 2 per il video), pochi centesimi.
- Test: 714 passati (meno di prima perché i test delle pagine Streamlit sono andati via con
  lei), `alembic check` e `ruff check` puliti.

**Aperto:** il redesign in 7 passi è finito. Dopo l'ultima registrazione gli estratti in
`data/demo/estratti/` sono quelli con i nomi coperti: per la demo con i nomi normali si
rilancia `giornata_7_settembre` (riscrive i file). Restano i 7 punti di sicurezza rimandati
dopo la demo e `tests/fixtures/estratti/genera.py` da formattare con `ruff format`.

## Video di lancio con HyperFrames (2026-12-06)

- **Cosa:** video da 45 secondi, 16:9, 1920×1080 a 30 fps, fatto con HyperFrames (HTML e GSAP)
  in `video/hyperframes/sollecito/`. Sette scene: problema, prodotto, importa e riconcilia,
  sollecito, controllo umano con le risposte classificate, quadro della giornata, chiusura
  con i contatti. Uscita in `video/hyperframes/sollecito/renders/` (fuori dal repository).
- **Dati:** solo la demo del 7 settembre con i nomi inventati (non quelli coperti). Catture
  dell'interfaccia con `uv run --with playwright python -m scripts.video.cattura_lancio`
  (2 chiamate a Claude per le risposte); numeri, fatture, IBAN e risposte nel video vengono da
  lì. Nessuna metrica, cliente o testimonianza inventati; «Dati dimostrativi» e «Invio di prova:
  ambiente dimostrativo» a schermo.
- **Audio:** nessuna voce. Musica minimal dal catalogo HeyGen (si riscarica con
  `audio_request.json`, non è nel repository) e 26 effetti sonori sincronizzati sui movimenti,
  CC0 o Pixabay (`assets/sfx/CREDITS.md`).
- **Decisioni:** contatti finali email e LinkedIn; GitHub fuori finché il progetto non ha un
  repository (la riga è pronta, commentata, in `compositions/s7-chiusura.html`); rosso solo su
  ciò che è scaduto.

**Aperto:** versione 9:16; link GitHub quando ci sarà il repository; i 7 punti di sicurezza
prima di un pilota reale.

## Sicurezza prima del pilota (2026-12-06)

Ordine deciso con l'utente: punti 2, 3, 4 (password e utente dell'app, poi row level
security), 5 (parte di codice), 7 (`pip-audit`, permesso dato), 6 (GDPR).

- **Punto 2, sola lettura.** Il ruolo si controlla nella dipendenza comune di ogni POST
  (`web/main.py`, `action_ctx`), non più rotta per rotta; aperti a tutti solo uscita, cambio
  della propria password e prova del catalogo (`OPEN_TO_ALL`). Il test
  `test_sola_lettura_non_cambia_nulla` prende l'elenco delle azioni dall'applicazione e le prova
  tutte: senza il controllo centrale trovava una rotta scoperta
  (`/clienti/{id}/referente/{id}/{azione}`). Chi è in sola lettura riceve 403 anche per
  un'azione che non esiste (prima 404).
- **Punto 3, indirizzi di risposta.** `pratica-<id>-<codice>@` e `cliente-<id>-<codice>@`, codice
  casuale di 10 caratteri esadecimali (`secrets`). La risposta si collega cercando l'indirizzo
  esatto (senza maiuscole) tra i messaggi inviati: un indirizzo inventato o senza codice non
  collega nulla e passa agli altri collegamenti (riferimenti, mittente). Nessuna migrazione:
  l'indirizzo era già salvato sul messaggio, e quelli vecchi della demo continuano a funzionare.
- **Punto 4a, password e utente dell'app.**
  - `pg_hba.conf`: `peer` dal Mac (solo l'utente del sistema), `scram-sha-256` da rete; copia
    della versione precedente in `pg_hba.conf.prima-della-sicurezza` accanto all'originale.
  - Utente `sollecito_app` creato da `scripts/db/ruolo_app.py` (`--genera` scrive gli URL
    `..._APP` in .env con una password a caso): legge e scrive i dati, nel registro `events`
    solo aggiunta, niente struttura, trigger, `alembic_version`. Permessi dati dalla migrazione
    `a41c7e9d2b58` (solo se l'utente esiste) e dallo script, più i privilegi predefiniti per le
    tabelle nuove.
  - `app/db.py`: server, comandi e script usano `..._APP` se c'è (in produzione è obbligatorio);
    migrazioni, test e demo rifatte da zero usano il proprietario (`admin=True`).
  - Test in `tests/database/test_db_roles.py` (si collegano come `sollecito_app`; contano solo i rifiuti
    per permessi, codice 42501). Verificato anche dal vivo: sei URL, password sbagliata
    rifiutata, demo rifatta e interfaccia usata come `sollecito_app`.
- **Punto 4b, isolamento per azienda (row level security).**
  - Migrazione `b7e3f0a9c215`: su 17 tabelle con `tenant_id` una regola `per_azienda` che mostra
    e accetta solo le righe dell'azienda della sessione (`sollecito.tenant_id`). Chiusa per
    difetto: senza azienda indicata l'utente dell'app non vede nulla. Fuori `users` e
    `web_sessions` (servono a scoprire l'azienda di chi entra) e `tenants`. La vista dei
    residui legge con i permessi di chi la usa (`security_invoker`). Il proprietario non ha il
    limite (migrazioni, test, demo rifatte).
  - `app/db.py`: `bind_tenant(session, id)` imposta l'azienda; un evento su ogni inizio di
    transazione la reimposta, quindi vale anche dopo i commit (`set_config` locale alla
    transazione: niente residui sulle connessioni riusate). Chiamato dove il codice scopre
    l'azienda: `sync_tenant`, i comandi `--tenant`, `web.cli`, l'accesso web (sessione e
    registro), il webhook delle risposte, la classificazione di tutte le aziende, gli script di
    misura e `prova_invio`.
  - Test in `tests/database/test_db_roles.py`: ogni tabella con `tenant_id` ha la regola (tranne le due
    dell'accesso), un'azienda non vede né scrive i dati di un'altra, l'azienda resta dopo i
    commit veri, senza azienda nessuna riga.
  - Provato dal vivo come `sollecito_app`: riconciliazione e anno di solleciti con risultati
    identici a quelli del proprietario; demo con comandi (prepara, genera, approva), webhook
    delle risposte (con codice: collegata dall'indirizzo; senza: dal mittente noto) e pagine.
  - **Velocità.** Sui dati salvati l'anno simulato richiede 27 s contro 24 del proprietario.
    Le misure con `--importa --test-db` invece, che importano e simulano in una sola
    transazione con statistiche vecchie, sono molto più lente come utente dell'app (216 s
    contro 27): PostgreSQL crede le tabelle quasi vuote e con le regole sceglie cicli
    annidati. Per quelle misure si usa il proprietario (`TEST_DATABASE_URL_APP= uv run ...`).
    Aggiunto l'indice `allocations (tenant_id, installment_id)` (migrazione `cb8bbd241edf`),
    che la vista dei residui usa per rata (da 377 a 216 s in quel caso).
- **Punto 5, parte di codice** (`app/api/main.py`). Con `SOLLECITO_AMBIENTE=produzione` il
  server non parte senza `WEBHOOK_TOKEN` di almeno 32 caratteri; il token si può mandare
  nell'intestazione `X-Webhook-Token` (non finisce nei log degli indirizzi, a differenza di
  `?token=`, che resta per Mailpit); il webhook di Mailpit risponde 404 e la documentazione
  automatica dell'API (`/docs`, `/redoc`, `/openapi.json`) è spenta. HTTPS e SPF/DKIM/DMARC
  dipendono da dove andrà il server e dal dominio: si fanno con il pilota (`valida --dns` c'è).
- Test: 730 passati, `alembic check` e `ruff check` puliti.
- **Punto 7, librerie.** `pip-audit` (permesso dell'utente) sulle 58 versioni bloccate in
  `uv.lock`, sviluppo compreso: «No known vulnerabilities found». Al servizio esterno vanno solo
  nomi e versioni dei pacchetti. Non coperti: htmx e Lucide in `web/static/vendor` (copiati a
  mano: si controllano a ogni aggiornamento) e gli strumenti npm del video, che non fanno parte
  dell'app. Da rifare prima del pilota e a ogni aggiornamento delle dipendenze.
- **Punto 6, GDPR.**
  - `docs/GDPR.md`: ruoli (azienda titolare, fornitore responsabile, Anthropic, servizio di
    posta e hosting sub-responsabili), dove sono i dati personali, cosa c'è già, cosa fare prima
    del pilota (DPA, base giuridica e informativa, registro, conservazione, hosting UE cifrato,
    backup, violazioni, diritti) e decisioni aperte. È una lista di controllo, non un parere
    legale.
  - Conservazione: `privacy.messages_retention_months` nel file dell'azienda (lorvani 24, nel
    modello 24 come esempio; senza la riga non si anonimizza nulla). Comando
    `uv run python -m app.privacy.cli anonimizza --tenant SLUG [--al ...] [--esegui]`: oggetto e
    testo diventano una nota, via l'HTML, degli indirizzi resta il dominio, via i nomi dei file
    ricevuti e, della classificazione, riassunto, nuovo contatto e motivi. Restano date,
    categoria, fatture, importi e date promessi, indirizzo di risposta e collegamenti. Pratiche
    aperte escluse. Colonna `messages.anonymized_at` (migrazione `65c845aa5b7d`), evento
    `messages_anonymized` senza dati personali. Test in `tests/database/test_privacy.py`.
  - **Decisione aperta:** il registro `events` è in sola aggiunta e alcune descrizioni hanno
    indirizzi email (inoltri, mittenti sconosciuti): accettarlo come registro di sicurezza o
    scrivere solo identificativi.
- Test: 736 passati, `alembic check` e `ruff check` puliti.

**Aperto dopo la sicurezza:** HTTPS e SPF/DKIM/DMARC (con il server e il dominio del pilota),
DPA e decisioni privacy con l'azienda (`docs/GDPR.md`), poi le rifiniture del video.

## Sicurezza, punto 8: test di sicurezza (2026-12-06)

Prova d'insieme dopo i 7 punti: lettura del codice (accesso, sessioni, permessi, file caricati e
scaricati, esportazioni, webhook, email in arrivo, XML), `bandit` e `vulture` con `uvx` (non
aggiunti al progetto) e attacchi dal vivo sul server della demo e sul database con due aziende.
Verificati: accesso obbligatorio ovunque, cookie inutile dopo l'uscita, ritorno dopo l'accesso
mai fuori dal sito, CSRF e origine, isolamento tra aziende anche scrivendo nel database (0 righe),
testi pericolosi sempre come testo, anteprime delle email in un riquadro senza script, SQL nei
filtri, XML senza entità esterne, limiti degli zip, webhook non chiamabile da altre pagine web.
Gli avvisi di `bandit` erano falsi allarmi. Corretti:
- **Dimensione delle richieste** (media, solo in produzione): la pagina di accesso accettava 50 MB
  senza accesso. Ora `app/api/limits.py`: 413 oltre 1 MB (101 MB per i caricamenti, 40 MB per i
  webhook), sia con `Content-Length` sia mentre il corpo arriva.
- **Tentativi di accesso dietro un proxy** (bassa): si contano per IP; documentato nel README
  («In produzione») l'avvio con `--proxy-headers`, altrimenti tutti condividerebbero l'IP del
  proxy.
- **CSV del Report** (bassa): il nome del cliente ora passa da `cell()` come nelle altre
  esportazioni (un nome che comincia con «=» resta testo in Excel).
- Rifiniture: HSTS in produzione, token dei webhook solo nell'intestazione in produzione, anche
  `/componenti/pannello` e `/componenti/prova` spenti in produzione.

## Repository su GitHub (2026-12-06)

Creato **privato**: https://github.com/piergiuseppefava-art/sollecito-fatture (ramo `main`,
remote `origin`). Prima del caricamento controllata la storia: nessun `.env` (solo
`.env.example`), nessuna cartella `data/`, nessuna chiave o password vera. Decisione
dell'utente: diventa pubblico solo quando il codice sarà pulito; fino ad allora il link non va
nel video (da privato non si apre per chi guarda).

## Riordino delle cartelle (2026-12-06)

Richiesta dell'utente: progetto in ordine e facile da leggere, togliendo ciò che non serve.
Il codice era già pulito (`ruff`; `vulture` con `uvx` ha trovato due sole funzioni mai usate,
tolte: `messaging.pdf.project_path`, `synthetic.util.it_amount`). Spostamenti:
- **Test** in `tests/<parte>/` come in `app/`: `importers`, `receivables`, `reconciliation`,
  `dunning`, `messaging` (con l'invio), `replies`, `web` (con la stima e le azioni
  dell'operatore), `database` (vincoli, ruoli, migrazioni, privacy), `end_to_end` (dataset
  sintetico, anno intero, seconda azienda). `tests/fixtures/` e `conftest.py` restano.
- **Schemi XSD**: `schemas/` → `app/importers/schemas/`.
- **Demo**: una sola, quella del 7 settembre; parti comuni in `scripts/demo/comune.py`. Tolte le
  demo superate delle Fasi 8-10 (`posta_12_marzo`, `risposte_claude`, `giornata_12_marzo`):
  restano nella storia di git. I comandi citati sopra per quelle fasi non esistono più.
- **Documenti**: indice `docs/README.md`; `docs/invio-reale/` (prove SES e Brevo, modelli AWS),
  `docs/video/` (copioni), `docs/storico/` (specifica, confronto, brief del redesign).
  `GUIDA`, `PROGRESSO`, `ONBOARDING`, `GDPR` e `DEMO` restano in `docs/`.
- README: stato della sicurezza, «Da dove partire», struttura e documenti aggiornati.
  `ruff format --check` ora pulito su tutto il repository (anche il generatore delle fixture
  camt.053, con file generati identici).


## Video di lancio: nuova chiusura (2026-12-10)

Richiesta dell'utente: il video non deve presentarsi come in cerca di un'azienda pilota. La scena
finale (`compositions/s7-pilota.html` → `s7-chiusura.html`) ora risponde alla domanda d'apertura:
«Smetti di inseguire i pagamenti.», con il
marchio in grande su cui il timbro rosso «Scaduta» della prima scena lascia il posto alla spunta
blu (due effetti sonori nuovi, `pop` e `chime`). Restano i contatti, come firma discreta, ora
con il link GitHub del progetto (decisione dell'utente, anche se il repository è ancora privato:
finché non diventa pubblico chi guarda non lo apre). Tolta dalla firma l'email personale: restano nome, LinkedIn e
GitHub (richiesta dell'utente). Rifatto il render in `renders/`.
`SPEC.md` aggiornato; `check` senza errori.

## Repository pronto per i recruiter (2026-12-11)

Richiesta dell'utente: far vedere il progetto a recruiter italiani ed esteri.
- **README in inglese** (`README.md`): cosa fa, perché è interessante (regole di sicurezza
  sui soldi, l'LLM solo per il linguaggio), numeri misurati sulla verità sintetica, quattro
  schermate della demo in `docs/img/` (ridotte a 1600 px dalle catture del video), architettura,
  stack, sicurezza, come è stato costruito (con Claude Code, detto apertamente), avvio locale.
  Il README italiano completo è ora `README.it.md` (collegati a vicenda; aggiornati
  `docs/README.md`, `CLAUDE.md`, `app/__init__.py`).
- **Licenza** (`LICENSE`): tutti i diritti riservati, codice pubblicato per essere letto e
  valutato (scelta dell'utente: il servizio potrebbe diventare a pagamento).
- **CI** (`.github/workflows/test.yml`): su ogni push e pull request, PostgreSQL 17 vero,
  `ruff check` e `format --check`, utente `sollecito_app` creato con `scripts.db.ruolo_app`
  (quindi anche i test della row level security), `alembic upgrade head` e `check`, `pytest`.
  Provata in locale prima del push su un PostgreSQL usa e getta (porta 5499, senza `.env`):
  738 passati. Badge in cima al README.
- **Email dei commit**: in questo repository `user.email` è l'indirizzo noreply di GitHub
  dell'utente, così i commit compaiono sul suo profilo senza mostrare l'email personale. I 192
  commit precedenti restano con l'indirizzo della macchina (riscriverli cambierebbe la storia).

- **Push fatto, CI verde su GitHub** (2 min 24 s). Azioni portate a `checkout@v7` e
  `setup-uv@v7` (Node.js 24) dopo l'avviso di GitHub sulla fine di Node.js 20.

**Aperto:** rendere pubblico il repository (decisione dell'utente); il video, quando c'è un
link pubblico, in cima al README.

## Correzioni dalla valutazione tecnica (2026-12-11)

Una valutazione tecnica del repository (fatta fuori da questa sessione) ha trovato un
difetto High, tre Medium e quattro Low. Piano concordato con l'utente, con le sue correzioni
(memoria di scrypt, niente attese nella richiesta, intestazioni di autenticazione false, cache
con data di modifica). Un commit per correzione, ognuno con il suo test:
- **Doppio invio in concorrenza (High, riprodotto: 2 email per 1 sollecito).**
  `Outbox.claim`: da bozza a «in invio» con una sola UPDATE condizionata sullo stato; consegna
  solo chi la vince. Test con due connessioni e dati salvati davvero
  (`tests/messaging/test_send_concurrency.py`, fixture che svuota il database alla fine).
- **Mittente falsificabile (Medium).** `app/replies/sender_auth.py`: in produzione un referente
  non verificato (SPF, DKIM, DMARC) vale come mittente sconosciuto, nessun effetto automatico.
  Conta solo la prima Authentication-Results con l'identificativo del nostro servizio
  (`messaging.inbound_authserv_id`) o i verdetti del webhook JSON (`spf`, `dkim`, `dmarc`,
  `dkim_domain`, `spf_domain`). Colonna `messages.sender_authenticated` (migrazione
  `b2f3a42e2345`). Demo e sviluppo senza controllo (Mailpit non verifica): scritto nei README.
- **Errori del database sullo schermo (Low).** `web/errors.py`: un errore di SQLAlchemy va nel
  log del server, all'utente un testo generico; usato da tutte le azioni dell'interfaccia.
- **Configurazione (Low).** `load_tenant_config` rilegge il file solo se cambia (data di
  modifica e dimensione): interfaccia e webhook vedono la stessa versione, senza riavvii.
- **Password (Low).** scrypt N=2^17 con `maxmem` esplicito (senza: errore oltre 32 MB), al
  massimo due impronte insieme (circa 256 MB), calcolo fuori dal ciclo degli eventi
  (`run_in_threadpool`), impronte vecchie rifatte al primo accesso riuscito. Nei test il
  costo è 2^12 (`fast_passwords` in `tests/conftest.py`), un test prova quello vero.
- **Tentativi di accesso (Medium).** Tabella `login_attempts` (migrazione `ccdc9160b25f`) al
  posto del dizionario in memoria: condivisa dai processi, solo impronte SHA-256 delle chiavi
  (dati ridotti al minimo: un'impronta senza segreto si inverte provando i valori possibili),
  righe oltre un'ora cancellate a ogni errore. Per IP blocco progressivo (30 s, poi il doppio,
  fino a 15 minuti), per email un ritardo (5 s, fino a un minuto) e non più 15 minuti di
  blocco. Risposta immediata «riprova tra N secondi». **Unica tabella senza `tenant_id`**
  (decisione dell'utente): è un registro di sicurezza che dura un'ora, non contiene dati di
  un'azienda, e una colonna vuota metà delle volte avrebbe rispettato la regola solo sulla
  carta (con RESTRICT avrebbe anche impedito di cancellare un'azienda). Tolta dalla migrazione
  prima del push; sul database principale e sulla demo la colonna è stata tolta a mano (niente
  `alembic downgrade` sul principale, regola di `CLAUDE.md`), `alembic check` pulito.
- **Avvisi di SQLAlchemy.** Tolte le tre chiamate a `Result.tuples()`: i test non danno più
  avvisi.
- **README:** sezione «Known limitations» (e riassunto in `README.it.md`), con il rimando a
  «How it was built»; numero dei test aggiornato.
- Test: 777 passati, `ruff` e `alembic check` puliti. Migrazioni applicate anche al database
  principale e alla demo.

**Lasciato all'utente:** l'esercizio 9 della valutazione (filtro LIKE sul dominio del
mittente); poi l'utente ha chiesto di farlo (sotto, «Caratteri jolly di LIKE»).
**Aperto:** paginazione in SQL e scadenzario senza caricare tutte le rate; container, deploy,
scheduler, log strutturati, monitoraggio, backup; controllo statico dei tipi; scadenza della
sessione per inattività (`web_sessions.last_seen_at` esiste ma non si aggiorna).

### Seconda revisione delle correzioni (2026-12-11)

L'utente ha rifatto girare tutto da zero (777 test, doppio invio corretto) e ha deciso:
- `login_attempts` **senza `tenant_id`** (sopra), prima del push; riga sulla valutazione in
  «Known limitations» tenuta. Eccezione scritta in `CLAUDE.md`. Push fatto, CI verde.

Poi, un commit per punto:
- **Test isolati dai dati veri:** `tests/conftest.py` svuota `DATABASE_URL`,
  `DEMO_DATABASE_URL` e i loro `_APP` (load_dotenv non li rimette): un test che dimentica di
  sostituire una dipendenza fallisce invece di aprire il database principale
  (`tests/database/test_no_main_database.py`). Anche il test lento sull'anno passa.
- **Un file YAML non valido non ferma le altre aziende:** webhook e classificazione lo
  saltano e scrivono l'errore nel log; un errore di sintassi YAML ora è `ConfigError`.
- **Requisito di Authentication-Results** scritto in `config/esempi/modello.yaml`,
  `docs/ONBOARDING.md` e `app/replies/sender_auth.py`: il server di ricezione deve aggiungere
  sempre la sua intestazione e cancellare quelle con lo stesso identificativo arrivate da
  fuori; altrimenti campo vuoto e verdetti nel webhook JSON.
- **Dati personali:** non «nessun dato personale» ma «dati ridotti al minimo, tenuti
  un'ora» (un'impronta SHA-256 senza segreto si inverte); `login_attempts` aggiunta alla
  tabella di `docs/GDPR.md`. Scelta la formulazione, non un HMAC con un segreto in più.
- **Accesso:** ogni tentativo si prenota (salvato) prima di contare quelli degli altri, così
  le richieste in parallelo dallo stesso IP si vedono a vicenda; una prenotazione si toglie
  se l'accesso riesce o è respinto per i troppi errori. La route `/accedi` è una funzione
  normale con i campi `Form` (FastAPI la esegue in un thread).
- Test: 783 passati, `ruff` e `alembic check` puliti.

**Poi (stesso giorno), su richiesta dell'utente, insieme:**
- **Webhook con un file non valido:** prima l'email di quell'azienda veniva scartata con 200
  e il servizio di posta non la rimandava più (risposta del cliente persa). Ora, se nessuna
  azienda corrisponde e un file non è valido, l'esito è `da_riprovare`: il webhook generico
  risponde **503 con Retry-After** e niente si salva; il recupero da Mailpit non si ferma e
  lascia l'email lì per il giro dopo. Scelto il 503 invece di una cartella «da smistare»:
  non perde nulla e non crea un deposito di email grezze (dati personali) da smaltire a mano.
- **Interfaccia senza route async:** tutte le 36 azioni sono funzioni normali (FastAPI le
  esegue in un thread). Il modulo lo legge una volta `action_ctx` (`form_data`); i file
  caricati li legge la dipendenza `uploads`, dopo CSRF e ruolo (verificato da un test: chi
  non può agire non fa leggere nessun file). Il cambio password usa la stessa prenotazione
  dei tentativi dell'accesso. Un test fallisce se torna una route async.
- Test: 787 passati; prova col server vero sulla demo (accesso, azione, CSRF, tentativo
  sbagliato registrato, poi righe cancellate).

### Caratteri jolly di LIKE (esercizio 9 della valutazione, 2026-12-11)

L'utente ha rinunciato all'esercizio e ha chiesto di correggerlo. `%` e `_` nei valori non
fidati ora sono lettere (`startswith`/`endswith`/`contains` con `autoescape=True`):
- **dominio del mittente** (`app/replies/inbound.py`): con un mittente `x@%` la risposta si
  collegava al cliente se tutti i referenti erano di uno solo («stesso dominio»);
- **numeri di fattura citati** (`app/replies/actions.py`, dal testo del cliente letto dal
  modello): `%` trovava una fattura qualsiasi del cliente;
- **riferimento degli esiti di consegna** (`app/sending/delivery.py`, dal servizio di posta:
  rischio basso, l'indirizzo si ricontrolla dopo).
Prima i test (falliti tutti sul codice vecchio), poi la correzione. La ricerca dell'interfaccia
(`web/search.py`) faceva già l'escape. Test: 793 passati.

### Terza revisione, blocco 1 (2026-12-11)

Regole dell'utente: prima un test che fallisce, poi la correzione, poi `ruff check`,
`ruff format --check`, `alembic check` e `pytest`; un commit per correzione; niente push.
- **Campo mancante nella configurazione:** un `iban` assente in `bank_accounts` dava
  `KeyError` e il webhook rispondeva 500 per tutte le aziende (saltava solo i `ConfigError`).
  Ora i dizionari letti dal file sanno il proprio percorso (`bank_accounts[0].iban
  mancante`), e `KeyError`, `TypeError`, `ValueError`, `AttributeError` di `_parse`
  diventano `ConfigError` con il nome del file. Il campo mancante è anche un `KeyError`
  (`MissingField`): chi lo intercettava come tale non cambia. Test: errore leggibile anche
  da `valida` (senza traceback), e con quel file accanto la risposta per Lorvani si salva.
  Un caso del test (escalation come testo) dava già un errore chiaro: sostituito con uno
  che dava davvero `AttributeError`.
- **README:** tra i limiti, il 503 con un file non valido (la risposta si perde oltre la
  finestra di ritentativi del servizio di posta; nessun allarme, solo il log). Nessun test:
  è documentazione.
- **Sessione scaduta per inattività:** `last_seen_at` si aggiorna in `auth.current` al
  massimo ogni 5 minuti (`UPDATE` condizionato, commit subito perché le pagine in lettura
  non salvano); oltre `IDLE_MINUTES = 30` la sessione non vale più, anche prima delle 12
  ore. Precisione di 5 minuti, scritta nel modulo. Il test «nessuna scrittura se recente»
  passava già prima (non si scriveva mai): fa da protezione. L'utente dell'app ha il
  permesso di aggiornare `web_sessions` (verificato su principale e demo).
  Con questo è chiuso il punto «scadenza della sessione per inattività» tra gli aperti.
- Test: 804 passati, `ruff` e `alembic check` puliti. Commit locali, nessun push.

### Terza revisione, blocco 2: passi 1-3 e misure (2026-12-12)

L'utente ha confermato solo i passi 1-3 del piano (misura, ordine stabile, guardia di
equivalenza), poi stop per decidere tra (a) interventi economici e (b) riscrittura in SQL.
Correzioni dell'utente per i passi successivi: `lower()` con una collation Unicode (quella
del database o "und-x-icu") e `COLLATE "C"` solo per l'ordinamento; la guardia resta per
sempre tra stato calcolato in Python e in SQL.
- **Ordine stabile:** a pari merito decide l'id, nello stesso verso (fatture, clienti,
  scadenzario). Test: 34 casi, tutti falliti prima.
- **Guardia di equivalenza** (`tests/web/test_web_list_equivalence.py`): pagine di oggi
  contro una copia congelata di filtri, ordinamento e paginazione sopra `invoice_rows`,
  `due_rows`, `customer_rows`; ogni stato presente nel dataset, nomi con accenti e ß.
  Passa per costruzione (nessuna riscrittura ancora); verificata introducendo tre errori
  (spareggio, confine dell'importo, `lower` al posto di `casefold`): li prende tutti.
  Scoperta: senza `ANALYZE` dopo un'importazione nella stessa transazione `invoice_rows`
  impiega 9 s invece di 25 ms (piani senza statistiche): la guardia fa `ANALYZE`.
- **Misura:** `synthetic.generate --scala 10` (22.480 fatture, 400 clienti, 25.701 rate,
  dati validi) e `scripts/misure/liste.py` (database di test, salvato e `ANALYZE`;
  proprietario e `sollecito_app` con RLS; mediana di 5). Importazione e riconciliazione:
  9 minuti. Tempi (RLS): fatture 811 ms, scadenzario 607, clienti 611; `installment_lines`
  640. La RLS non costa quasi nulla. Profilo della pagina fatture: ~120 ms nel database,
  ~450 ms a costruire 48.000 oggetti ORM, il resto in cicli Python e ordinamento. Sonde:
  la stessa lettura come tuple 93 ms; aggregazione per fattura in SQL con pagina e totali
  86 ms (limite inferiore della strada b). Rate aperte: 9.029 su 25.701.

### Terza revisione, blocco 2: strada (a) (2026-12-12)

Scelta dell'utente: strada (a), interventi economici senza logica duplicata. La guardia di
equivalenza passa prima e dopo ogni commit (anche il test lento sull'anno intero).
- **ANALYZE a fine importazione** (fatture ed estratti; `import_dataset` e il caricamento di
  un estratto una volta sola, dopo la riconciliazione). L'utente dell'app non è
  proprietario: lo fa la funzione `sollecito_analyze()` (SECURITY DEFINER, elenco fisso di
  tabelle, migrazione d7e1f3a9c204), che l'app può solo chiamare; scelta invece del
  privilegio MAINTAIN, che permetterebbe anche REINDEX, CLUSTER e LOCK TABLE. Test: la
  stima delle righe del pianificatore (`pg_class.reltuples`) coincide con le righe dopo
  l'importazione (dati non salvati: solo l'import può averla aggiornata). Migrazione
  applicata al principale e alla demo.
- **Rate come tuple, aperte filtrate dal database** (`installment_lines`): colonne invece
  di oggetti ORM, `open_only` nel `WHERE`, scadenza utile calcolata una volta per data.
  Test: nessun oggetto ORM costruito, dal database solo le rate aperte, stesse righe.
- **Indici:** nessuno. L'`EXPLAIN ANALYZE` della lettura delle rate (109 ms) mostra letture
  complete delle tabelle (servono tutte le rate dell'azienda) e il tempo nell'ordinamento
  di 25.701 righe; un indice non accorcerebbe nessuna delle due.

Misure a 22.480 fatture (`scripts/misure/liste.py`, utente dell'app con RLS, mediana di 5;
come proprietario i tempi sono uguali entro pochi ms):

| | prima | dopo |
|---|---:|---:|
| `installment_lines` (tutte le rate) | 640 ms | 213 ms |
| `installment_lines` (solo aperte) | 559 ms | 84 ms |
| `invoice_rows` | 740 ms | 321 ms |
| fatture: prima pagina | 811 ms | 401 ms |
| fatture: «Scaduta», per stato, pagina 20 | 757 ms | 332 ms |
| fatture: ricerca, 100 righe | 733 ms | 326 ms |
| scadenzario: lista delle scadute | 607 ms | 110 ms |
| scadenzario: calendario del mese | 599 ms | 100 ms |
| clienti: prima pagina | 611 ms | 113 ms |

La pagina fatture resta sulla soglia dei 400 ms fissata dall'utente: niente riscrittura in
SQL; proposto un filtro predefinito, in attesa di decisione.

### Terza revisione, blocco 2: chiave del numero e guardia su file (2026-12-12)

Decisioni dell'utente sulla pagina fatture (rimasta a 401 ms con la strada (a)):
- **Chiave di ordinamento del numero memorizzata** (`number_key`, `functools.lru_cache`
  indicizzata sul numero, 200.000 voci al massimo; niente colonna nel database): ogni
  pagina ordina tutte le fatture e l'espressione regolare girava su ogni riga a ogni
  richiesta.
- **Nessun filtro predefinito.** "Solo aperte" come predefinito resta un'opzione per aziende
  con anni di storico (lì le pagate sono la gran parte e rallentano ogni pagina), non ora:
  chi cerca una fattura (una contestazione, un cliente che dice di aver già pagato, una
  verifica del commercialista) deve trovarla subito anche se è pagata, senza sapere che c'è
  un filtro da togliere. Con 22.480 fatture la pagina sta già sotto i 400 ms. "Ultimi 12
  mesi" sul dataset sintetico non si può misurare: copre esattamente 12 mesi.

Misure a 22.480 fatture, utente dell'app con RLS (mediana di 5; come proprietario uguali
entro pochi ms). "Prima" = prima della strada (a); "strada (a)" = tuple, aperte nel
`WHERE`, ANALYZE; "dopo" = anche la chiave memorizzata:

| | prima | strada (a) | dopo |
|---|---:|---:|---:|
| `installment_lines` (tutte le rate) | 640 ms | 213 ms | 193 ms |
| `installment_lines` (solo aperte) | 559 ms | 84 ms | 80 ms |
| `invoice_rows` | 740 ms | 321 ms | 320 ms |
| fatture: prima pagina | 811 ms | 401 ms | 364 ms |
| fatture: «Scaduta», per stato, pagina 20 | 757 ms | 332 ms | 333 ms |
| fatture: ricerca, 100 righe | 733 ms | 326 ms | 331 ms |
| scadenzario: lista delle scadute | 607 ms | 110 ms | 114 ms |
| scadenzario: calendario del mese | 599 ms | 100 ms | 100 ms |
| clienti: prima pagina | 611 ms | 113 ms | 118 ms |

La chiave fa risparmiare ~37 ms dove si ordinano tutte le fatture (prima pagina, numero
come ordinamento predefinito); le due misure filtrate ordinano poche righe e non cambiano.
I ~65 ms del profilo erano gonfiati dal profilatore. Il resto della pagina è
`invoice_rows` (lettura delle rate e calcolo dello stato in Python): sceso sotto i 400 ms,
niente riscrittura in SQL.

**Guardia degli elenchi con i risultati attesi su file** (`tests/web/test_web_lists_expected.py`,
file in `tests/fixtures/elenchi/`, 1,4 MB, 461 richieste): al posto della copia congelata
del codice vecchio, tolta nello stesso commit. Per ogni richiesta (filtri, ordinamento,
pagina 1, 2, ultima e oltre la fine) ciò che la pagina mostra: righe, conteggi per stato,
totali, pagine; niente id (cambiano da un giro all'altro), importi come testo, chiavi
ordinate, indentazione fissa, una riga per voce, il menu dei clienti una volta sola. Ora
controlla anche il calcolo degli stati, non solo filtri e ordinamento.
- Rigenerazione: `SOLLECITO_AGGIORNA_ATTESI=1 uv run pytest tests/web/test_web_lists_expected.py`,
  poi si rivede il diff. Con `CI=true` il test fallisce: in CI non si rigenera mai.
- Rigenerare due volte dà file identici; un test controlla che rileggere e riscrivere i file
  non cambi nulla (formato stabile).
- Prima di togliere la vecchia guardia, le stesse tre mutazioni sono state provate su
  entrambe: spareggio col segno invertito e `>` al posto di `>=` sull'importo minimo
  (scadenzario), `lower()` al posto di `casefold()` nella ricerca (fatture). Entrambe le
  guardie le colgono tutte e tre.

Commit: 6091998 (ANALYZE), d99195b (tuple), 27bcde7 (misure), f60f436 (chiave), 94a0cec
(guardia). Restano da proporre i piani dei blocchi 3 e 4.

### Terza revisione, blocco 3: passi 1-8 (2026-12-12)

Piano confermato dall'utente: una sola VM, Docker Compose e timer di systemd, con
`pg_try_advisory_lock` al posto del blocco che aspetta. Decisioni: la giornata invia le
azioni approvate alle 8 e alle 15; finestra d'invio `messaging.send_window` (anche per il
pulsante); backup tenuti 14 giorni sulla VM, copia fuori sede cifrata tra le cose da fare
prima dei dati reali (README); il passo 9 (Dockerfile, Compose, systemd, docs/DEPLOY.md, job
Docker in CI) si verifica insieme. Docker installato in locale con colima (Homebrew: colima,
docker, docker-compose; `~/.docker/config.json` per il plugin compose).

1. **Data di lavoro in Europe/Rome** (`app/clock.py`): un container gira in UTC e tra
   mezzanotte e le 2 sarebbe ancora ieri. Un test fallisce se in `app/` o `web/` compaiono
   `date.today()`, `datetime.today()`, `datetime.utcnow()` o `datetime.now()` senza fuso.
2. **La giornata** (`python -m app.daily --tenant SLUG | --tutte`): scadenzario,
   riconciliazione, esiti, risposte in attesa, motore, testi, invio delle approvate,
   conservazione; un commit per passo, un passo fallito ferma quell'azienda e non le altre.
   **Non importa file** (fatture ed estratti arrivano dall'interfaccia o dai comandi); se gli
   estratti non sono aggiornati il riepilogo dice «Invio fermo: estratti conto non
   aggiornati: ...». Test: rilanciata non crea doppioni; l'azione approvata parte al giro
   dopo; sabato e 2 giugno non parte nulla.
3. **Blocco per azienda** (`app/locks.py`): `pg_try_advisory_lock` su una connessione
   dedicata, `pg_advisory_unlock` in un `finally` (il blocco di sessione resterebbe sulla
   connessione tornata nel pool), connessione buttata se nemmeno quello riesce. Lo prende
   anche il pulsante «Invia» («giornata in corso, riprova tra poco»). Giornata occupata:
   uscita 75. Test: due giornate lanciate insieme, una sola lavora; aziende diverse in
   parallelo; dopo l'invio dal pulsante la giornata prende il blocco. Provato anche che il
   test fallisce senza blocco e senza `pg_advisory_unlock`.
4. **Finestra d'invio** (`messaging.send_window`, predefinita 08:00-18:00): un giro
   recuperato la sera prepara ma non invia. Con `SOLLECITO_OGGI` (demo, video) non vale. Nei
   test l'ora è fissata a mezzogiorno (`tests/conftest.py`).
5. **Log JSON senza dati personali** (`app/logs.py`, `SOLLECITO_LOG=json`): email e IBAN
   coperti anche nelle eccezioni, campi aggiuntivi da un elenco fisso, richieste senza query
   string né IP, log degli accessi di uvicorn spento, librerie esterne da WARNING (httpx a
   INFO scriveva l'URL con il token: trovato dal test), `hide_parameters` sugli engine.
   Alembic non spegne più i logger già creati (`disable_existing_loggers=False`).
   `docs/GDPR.md`: sezione «Log» (30 giorni in journald).
6. **`/ready`** separato da `/health`: database entro 2 secondi, 503 senza dettagli.
7. **Segreti da file montati** (`app/secret_files.py`, `/run/secrets`): ambiente, poi file,
   poi `.env`. `.dockerignore`: fuori `.env`, dati, configurazione delle aziende, test.
8. **Backup e ripristino verificato** (`scripts/ops/`): `pg_dump` e conteggi dalla stessa
   istantanea (`pg_export_snapshot`), file importati, caricamenti e configurazione, manifest
   con impronte; ripristino solo su database vuoto, poi verifica di revisione, righe per
   tabella e azienda, row level security, permessi dell'utente dell'app,
   `sollecito_analyze()` e file. Test con `pg_dump` vero su due database usa e getta. CI:
   client di PostgreSQL 17 (quello di Ubuntu è il 16).
- **Avviso all'amministratore** (`app/alerts.py`, destinatario in `config/servizio.yaml`):
  ultime righe del registro per email con il trasporto dell'azienda indicata (in sviluppo
  Mailpit). L'unità systemd con `OnFailure=` e il suo test arrivano con il passo 9.

Resta il passo 9: Dockerfile, `deploy/compose.yaml`, unità systemd (giornata alle 8 e alle
15 ora di Roma, backup alle 2:30, `OnFailure=`), journald 30 giorni, `docs/DEPLOY.md`, job
Docker in CI. Poi il blocco 4.

### Terza revisione, blocco 3: passo 9, messa in servizio (2026-12-12)

- **Immagine** (`Dockerfile`): due stadi, `uv sync --frozen --no-dev`, utente non root (uid
  10001), `tzdata` e client di PostgreSQL 17 (PGDG), `SOLLECITO_LOG=json`, controllo di salute
  su `/health`. Niente segreti né dati (controllato anche sulla storia dell'immagine).
- **Compose** (`deploy/compose.yaml`): `db` senza porte verso l'esterno; `migrate` (utente
  dell'app e migrazioni, come proprietario) prima del `web`; `web` su `127.0.0.1:8000`;
  `giornata`, `backup`, `avviso` solo dai timer (profilo `attivita`). Segreti in due cartelle
  montate su `/run/secrets` (scelta invece dei `secrets:` di Compose: i nomi delle credenziali
  dell'invio cambiano per azienda); il web non vede mai quelle del proprietario. Log dei
  container in journald (30 giorni, `deploy/journald/sollecito.conf`).
- **Timer** (`deploy/systemd/`): giornata alle 8 e alle 15, backup alle 2:30, ora di Roma,
  `Persistent=true`; uscita 75 non è un errore; `OnFailure=` lancia
  `sollecito-avviso@.service` (ultime 80 righe del registro per email). Verificati con
  `systemd-analyze` (colima e CI): le 8 di Roma sono le 6 UTC il 29/3 e le 7 UTC il 25/10.
- **Provato in locale con colima**, da volumi vuoti: avvio, `/health`, `/ready`, log JSON
  senza query string, nessun `.env` nel container, utente dell'app non superutente; dataset
  ridotto importato, giornata (riepilogo «Invio fermo: estratti conto non aggiornati»),
  rilanciata, backup e ripristino verificato su un database nuovo, anche con il comando della
  guida (password in `PGPASSWORD`). L'avviso, senza servizio reale, esce con 1 e lo dice.
- Trovato provando: un'azienda configurata ma non ancora importata faceva fallire la giornata
  (un avviso a ogni giro): ora si salta e il riepilogo lo dice.
- **CI**: job `docker` con la stessa sequenza e gli orari dei timer.
- `docs/DEPLOY.md`: preparazione della VM, controlli, aggiornamento, backup e ripristino,
  prova in locale.

Restano prima dei dati reali: HTTPS (proxy sulla VM), DNS dell'invio, copia fuori sede
cifrata dei backup, accordi sulla privacy. Poi il blocco 4 (piano da proporre).

### Terza revisione, blocco 3: chiusura (2026-12-12)

**Commit del blocco 3**, in ordine:

- `81a4df3` Data di lavoro in Europe/Rome (`app/clock.py`)
- `2755bd4` Giornata: un unico comando idempotente per ogni azienda
- `923c45e` Giornata e pulsante Invia: blocco esclusivo per azienda
- `5fb389e` Invio: finestra oraria `messaging.send_window` (08:00-18:00)
- `b1ba4a2` Log JSON senza dati personali
- `d42ebe9` `/ready` separato da `/health`
- `b64f834` Segreti da file montati, mai nell'immagine
- `e19cbf5` Backup e ripristino verificato
- `6052a2c` Avviso all'amministratore quando un servizio non riesce
- `d6cb26c` Progresso: blocco 3, passi 1-8
- `1ef0d9b` Giornata: azienda configurata ma non importata si salta senza errore
- `e9d1d3a` Messa in servizio: Dockerfile, Compose, timer di systemd, journald
- `8bc8692` CI: job Docker con giornata, backup e ripristino verificato
- `ded30ed` Progresso: blocco 3, passo 9
- `e18c546` Prova in locale: immagine costruita con BuildKit (docker-buildx)
- `8c7142a` README: limiti aggiornati alla messa in servizio
- `f097e95` CI e timer: orari controllati in UTC, backup alle 3:30
- `51ef273` DEPLOY: prova completa in locale, passo per passo

**Esito della CI.**

- Passi 1-8 (`d6cb26c`): verde.
- Passo 9 (`ded30ed`): `test` verde, `docker` fallito al primo passo.
  `systemd-analyze calendar` scrive la riga «(in UTC)» solo se la macchina non è in UTC.
  Il runner è in UTC; colima, dove l'avevo provato, era in ora di Roma.
- Corretto in `f097e95`: il controllo gira con `TZ=UTC` e legge «Next elapse». Provato prima
  in locale con systemd 255, 258 e 259.
- Con il controllo corretto è emerso un errore vero: il backup delle 2:30 il 29/3/2026 non
  sarebbe partito. Quell'ora a Roma non esiste e systemd salta al giorno dopo; a ottobre c'è
  due volte. Il backup ora parte alle **3:30**; le righe sopra che dicono 2:30 valgono fino a
  questo commit. Aggiunto un test: nessun timer tra le 2 e le 3.
- `f097e95`: verde, compresi entrambi i job. Nel job `docker`: `/health` e `/ready`, giornata
  con «Invio fermo: estratti conto non aggiornati», backup, «Ripristino verificato».
- Dopo `f097e95` solo documentazione.

**Builder.**

- Installato `docker-buildx`; l'immagine si costruisce con BuildKit come in CI.
- Confronto con il vecchio builder: stessa configurazione, utente 10001, `TZ=Europe/Rome`,
  stessi file e librerie (impronte uguali), nessun segreto nella storia dell'immagine.

**Test:** 940, più quello lento sull'anno intero.

**Punti aperti.**

- Prima dei dati reali:
  - HTTPS (proxy sulla VM);
  - record DNS dell'invio;
  - copia fuori sede e cifrata dei backup;
  - accordi sulla privacy (DPA) con l'azienda;
  - un account d'invio del servizio per gli avvisi. Oggi gli avvisi passano dal trasporto
    dell'azienda indicata in `config/servizio.yaml`: con Mailpit restano nel registro.
- Prova a mano della sequenza «Prova completa in locale» di `docs/DEPLOY.md`.
- Mai provati su una VM vera:
  - timer che scattano davvero;
  - `OnFailure=` fino all'email;
  - permessi `chown 10001` delle cartelle dei segreti.
  Finora solo `systemd-analyze` (sintassi e orari) e Compose in locale e in CI.
- Limiti che restano:
  - una sola VM;
  - nessun monitoraggio esterno oltre all'email d'avviso;
  - dati solo sintetici;
  - il webhook con configurazione non valida risponde 503 senza avviso (solo log).
- Immagine di 589 MB. `/etc/timezone` dell'immagine dice UTC: non conta, perché `TZ` e
  `app/clock.py` usano Europe/Rome in modo esplicito.
- Blocco 4 (mypy, funzioni lunghe): piano da proporre e far confermare prima di iniziare.

### Terza revisione, blocco 4: qualità del codice (2026-12-12)

**Commit**, in ordine:

- `ff0f6e0` Controllo dei tipi: mypy in CI su models, sending, locks, auth, attempts
- `e704720` Guardia su file del dettaglio fattura
- `22e3907` Dettaglio fattura diviso per parti della cronologia
- `352581d` Guardia su file della configurazione
- `95f5bc8` Lettura della configurazione divisa per sezione
- `c12b501` Complessità: regola C901 di ruff con tetto 15
- `e5942df` Controllo dei tipi: app/receivables (modalità normale)
- `1f70a47` Controllo dei tipi: app/reconciliation (modalità normale)
- `8d88edd` Controllo dei tipi: app/dunning (modalità normale)
- questo commit: README, CLAUDE.md e progresso

**Controllo dei tipi (mypy).**

- Dipendenze di sviluppo: `mypy`, `types-PyYAML`, `lxml-stubs`, `types-reportlab`. Non
  entrano nell'immagine Docker: controllato nel job `docker` della CI.
- Moduli controllati:
  - con le opzioni di `--strict` (date una per una: `strict` non si dà per modulo):
    `app/models`, `app/sending`, `app/locks.py`, `web/auth.py`, `web/attempts.py`;
  - in modalità normale: `app/receivables`, `app/reconciliation`, `app/dunning`.
- `app/sending` è controllato con `--strict`, che comprende la modalità normale. La
  conferma diceva sia «--strict sui 5 moduli iniziali» sia «normale su sending»: ho
  applicato la regola più stretta.
- Errori corretti: 56 nei moduli iniziali, poi 3, 31 e 22. Nessun bug trovato; sono:
  - annotazioni mancanti;
  - campi facoltativi nel database che in quei punti ci sono sempre;
  - variabili riusate con tipi diversi;
  - conteggi che mypy vede come possibili `None`.
- Dove la riga c'è per chiave esterna: `session.get_one` o `.one()`.
- Nel motore dei solleciti, `required(valore, cosa)`: se il valore manca dà un errore con il
  nome del campo, mai un valore di ripiego che sposterebbe una data.
- Unico `type: ignore`: in `app/logs.py`, con codice e motivo. Un test vieta quelli senza.
- **Gli altri moduli dopo il pilota:**

  | Moduli | Errori misurati il 12/12 (modalità normale) |
  | --- | --- |
  | messaging | 53 |
  | web/views | 37 |
  | reporting | 27 |
  | importers | 18 |
  | replies | 18 |
  | api, config | 5 ciascuno |
  | web/routes | 4 |
  | web/main, web/cli | 3 ciascuno |
  | privacy | 2 |
  | daily, pipeline | 1 ciascuno |

**Funzioni lunghe.**

- Prima di dividerle, due guardie nuove con i risultati attesi su file, mai rigenerati in CI.
  Gli aiuti comuni a tutte le guardie stanno in `tests/expected.py`.
- **Dettaglio fattura:** il dettaglio di ogni fattura del dataset ridotto. Ai dati si
  aggiungono, con ore fisse, un sollecito inviato, risposta e promessa nella stessa pratica,
  un blocco tolto e una nota. Le ore sono in UTC: il fuso di PostgreSQL cambia da una
  macchina all'altra.
- **Configurazione:**
  - per lorvani, valbruna e il modello, il risultato completo della lettura, tipi compresi;
  - per 48 file sbagliati, il messaggio esatto;
  - l'ordine dei controlli: per ogni caso, un file con quell'errore e tutti quelli dopo.
- Provato che le guardie fermano i cambiamenti: un ordine della cronologia, un titolo, una
  tupla diventata lista, un controllo spostato.
- **`invoice_detail`:** da 202 righe e complessità 89 a 40 righe e complessità 9, più
  funzioni per parte della cronologia (nessuna sopra 13). Parti e query nello stesso ordine
  di prima.
- **`_parse`:** da 162 righe e complessità 72 a 55 righe e complessità 13, più funzioni
  per sezione (nessuna sopra 13). Controlli nello stesso ordine.
- `_dunning` e `check.summary` restano come sono (decisione del 12/12).
- **Regola C901 di ruff con tetto 15.** Le 15 funzioni di oggi sopra il tetto (11 in `app/`,
  4 in `synthetic/`) sono escluse una per una con `# noqa: C901  # motivo`.
  `tests/core/test_complexity.py` controlla che le esclusioni siano esattamente quelle
  necessarie, ognuna con il motivo.
- Ruff conta la complessità in modo diverso da radon (`_parse` per radon aveva 72).
- Ho scartato RUF100 (esclusioni inutili) perché segnalava 31 `noqa` vecchi in `scripts/` e
  `tests/`, fuori da questo blocco.

**Pydantic: non adottato (decisione del 12/12).** La validazione scritta a mano resta.

- **Guadagno:** circa il 20% delle righe di `schema.py`, `loader.py` e `model.py` (250–350
  su circa 1.400).
- **Messaggi:** Pydantic li dà in inglese. Oggi sono in italiano per chi configura
  un'azienda, con il percorso e il suggerimento della chiave più simile. Mantenerli vorrebbe
  dire tradurre circa 25 tipi d'errore.
- **Conversioni silenziose:** in modalità normale `"1"` diventa `1` e un numero decimale
  diventa `Decimal`, contro la regola «mai float». Servirebbe la modalità stretta campo per
  campo.
- **Copie modificate:** circa 40 punti usano `dataclasses.replace`. Con Pydantic
  diventerebbe `model_copy`, che non rivalida i valori.
- **Il problema vero** (`_parse` troppo lunga) è già risolto dalla divisione.
- **Quando riparlarne:** se la configurazione diventa modificabile dall'interfaccia, o se le
  aziende diventano molte.

**Test:** 953, più quello lento sull'anno intero, che è passato dopo le modifiche al motore
dei solleciti.

**Punti aperti.**

- mypy sugli altri moduli dopo il pilota (tabella sopra).
- Le 15 funzioni escluse da C901 si dividono quando si toccano.
- I punti aperti del blocco 3 restano:
  - HTTPS;
  - DNS dell'invio;
  - copia fuori sede cifrata dei backup;
  - DPA;
  - account d'invio del servizio per gli avvisi;
  - prova a mano di `docs/DEPLOY.md`, ferma al passo a.
