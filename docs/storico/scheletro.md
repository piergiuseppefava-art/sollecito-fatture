# Specifica tecnica — Sistema di sollecito fatture (scheletro di riferimento)

Nov 24, 2026 · @PIER

## 1. Scopo, perimetro e ipotesi

Il sistema automatizza il ciclo di sollecito dei crediti commerciali B2B di un'azienda manifatturiera italiana: dall'importazione delle fatture emesse fino all'incasso, alla chiusura o al passaggio al legale. Questo documento è uno scheletro di riferimento: ogni sezione elenca i componenti che un sistema vendibile deve avere, per confrontarli uno a uno con un prototipo esistente.

**Nel perimetro**

- Importazione fatture e note di credito (ERP, FatturaPA XML da SDI, CSV/Excel).
- Calcolo scaduto, aging, priorità e prossima azione per ogni partita.
- Sollecito multicanale con escalation a livelli (email, PEC, telefonata assistita, lettera di messa in mora).
- Riconciliazione degli incassi (bonifici, Ri.Ba., SDD) e chiusura automatica.
- Gestione eccezioni: contestazioni, promesse di pagamento, piani di rientro, blocchi manuali.
- Interfaccia operatore, dashboard KPI, audit trail, multi-tenant (un'istanza serve più aziende clienti).

**Fuori perimetro**: emissione delle fatture, contabilità generale, azioni giudiziali (decreto ingiuntivo), valutazione del merito creditizio da fonti esterne (integrabile in seguito).

**Ipotesi di progetto**

- Clienti debitori = imprese (B2B); si applica il D.Lgs. 231/2002 sui ritardi di pagamento nelle transazioni commerciali.
- Volumi di riferimento per PMI: 500–20.000 fatture attive/anno per tenant, 50–2.000 clienti debitori.
- Il sistema non modifica mai i dati contabili dell'ERP: legge e, al massimo, scrive note o flag dedicati.
- Nessun messaggio formale (PEC, messa in mora) parte senza approvazione umana, salvo regola esplicita del tenant.

**Glossario**

| Termine | Definizione |
| --- | --- |
| Tenant | Azienda cliente del servizio (il creditore) |
| Debitore | Cliente del tenant che deve pagare |
| Partita aperta | Fattura o rata con residuo > 0 |
| Scadenza | Data di pagamento di una rata; una fattura può averne più di una |
| Pratica | Contenitore che raggruppa le partite scadute di un debitore e ne porta lo stato di sollecito |
| Livello | Gradino di escalation (L0 promemoria … L5 legale) |
| Aging bucket | Fascia di giorni di ritardo: non scaduto, 1–30, 31–60, 61–90, >90 |
| DSO | Days Sales Outstanding: crediti commerciali / fatturato × giorni del periodo |
| Promessa (PTP) | Impegno del debitore a pagare un importo entro una data |
| Insoluto Ri.Ba. | Ricevuta bancaria non pagata alla scadenza, notificata dalla banca |

## 2. Requisiti

Ogni requisito ha un ID stabile, così il confronto col prototipo può dire per ciascuno: presente, parziale o assente. Priorità: M = obbligatorio per vendere, S = importante, C = differibile.

**Requisiti funzionali**

| ID | Requisito | Priorità |
| --- | --- | --- |
| RF-01 | Importare fatture, note di credito e scadenze da almeno una fonte (ERP/API, FatturaPA XML, CSV) con import idempotente | M |
| RF-02 | Gestire fatture multi-rata: ogni scadenza è sollecitata separatamente | M |
| RF-03 | Abbinare le note di credito alle fatture e ridurre il residuo | M |
| RF-04 | Calcolare ogni giorno giorni di ritardo, aging bucket e residuo per partita e per debitore | M |
| RF-05 | Raggruppare le partite scadute dello stesso debitore in un'unica pratica e un unico messaggio | M |
| RF-06 | Applicare un piano di escalation configurabile per tenant e per segmento di debitore | M |
| RF-07 | Generare messaggi da template versionati con variabili (elenco partite, totale, IBAN, link) | M |
| RF-08 | Inviare via email, tracciare consegna, rimbalzo, apertura e risposta | M |
| RF-09 | Inviare PEC per diffide e messa in mora, conservando le ricevute di accettazione e consegna | S |
| RF-10 | Riconciliare gli incassi (estratto conto, esiti Ri.Ba.) e chiudere le partite pagate prima del prossimo invio | M |
| RF-11 | Bloccare il sollecito su partite contestate, in promessa, in piano di rientro o sospese a mano | M |
| RF-12 | Registrare promesse di pagamento e verificarle alla data promessa | M |
| RF-13 | Classificare le risposte in arrivo (pagherò, contestazione, già pagato, richiesta copia) e proporre l'azione | S |
| RF-14 | Calcolare interessi di mora e indennizzo forfettario ex D.Lgs. 231/2002 | S |
| RF-15 | Coda di approvazione umana per i livelli formali | M |
| RF-16 | Generare la lista di chiamata giornaliera con script e storico per l'operatore | S |
| RF-17 | Dashboard: scaduto totale, aging, DSO, tasso di recupero, efficacia per livello | M |
| RF-18 | Esportare il fascicolo del debitore (partite, messaggi, ricevute PEC) per il legale | S |
| RF-19 | Gestione di più aziende (tenant) con dati isolati | M |
| RF-20 | Portale debitore: estratto partite, scarico copie fattura, segnalazione pagamento o contestazione | C |

**Requisiti non funzionali**

| ID | Requisito | Valore obiettivo |
| --- | --- | --- |
| RNF-01 | Nessun sollecito su partita già incassata | 0 casi; riconciliazione eseguita prima di ogni batch di invio |
| RNF-02 | Nessun messaggio duplicato | Chiave di idempotenza per (pratica, livello, data); 0 duplicati |
| RNF-03 | Disponibilità del servizio | ≥ 99,5% mensile in orario lavorativo |
| RNF-04 | Tempo di elaborazione del batch notturno | < 15 min per 20.000 partite |
| RNF-05 | Recapito email | Rimbalzi < 2%; SPF, DKIM e DMARC allineati sul dominio del tenant |
| RNF-06 | Tracciabilità | Ogni azione nell'audit log, immutabile, con autore e timestamp |
| RNF-07 | Sicurezza | Cifratura in transito (TLS 1.2+) e a riposo; credenziali in vault; MFA per operatori |
| RNF-08 | Conformità | GDPR; conservazione e cancellazione dati configurabili |
| RNF-09 | Recupero da errore | Ogni job ripetibile senza effetti collaterali; RPO ≤ 24 h, RTO ≤ 4 h |
| RNF-10 | Configurabilità | Nuovo tenant operativo in ≤ 1 giornata senza modificare il codice |

## 3. Architettura

Il sistema è una pipeline a stadi separati: importare, riconciliare, decidere, approvare, inviare. Ogni stadio legge e scrive solo sul database, così un errore in uno stadio blocca quelli a valle invece di produrre solleciti sbagliati.

Flusso dei componenti (dallo schema):
- ERP e SDI (fatture, NC, rate, clienti) + Banca (camt.053 / CBI, esiti Ri.Ba.) → Import idempotente e normalizzazione → Database
- Casella crediti e PEC (risposte, bounce, ricevute) → Classificatore risposte (intento + confidenza) → Database
- Database multi-tenant (PostgreSQL + RLS) → Riconciliazione → Motore di regole → Coda azioni
- Coda azioni → Dispatcher (ricontrolla residuo e invia) → Canali di invio (email, PEC, telefono)
- Coda azioni (L4–L5) → Approvazione umana ← Interfaccia operatore; Approvazione umana → Dispatcher

Le azioni L4–L5 restano nella coda finché l'operatore non le approva; esiti di consegna e risposte rientrano dalla casella e aggiornano le pratiche.

**Stack di riferimento** (una scelta solida per un prodotto vendibile da una persona sola; equivalenti vanno bene)

| Componente | Scelta consigliata | Motivo |
| --- | --- | --- |
| Backend | Python 3.12 + FastAPI | Ecosistema per parsing XML/CSV, test, LLM |
| Database | PostgreSQL 16 con Row-Level Security | Transazioni, vincoli, isolamento tenant |
| Job e coda | Scheduler + coda su Postgres (o Redis/Celery) | Pipeline notturna e invii con retry |
| Frontend operatore | App web (React/Next.js o server-side con HTMX) | Coda di lavoro e schede debitore |
| Email | Provider transazionale con webhook (es. Postmark, Brevo, Amazon SES) | Tracciamento consegna e rimbalzi |
| PEC | SMTP/IMAP del gestore PEC del tenant | Valore legale delle diffide |
| Hosting | Cloud UE (es. regione Milano o Francoforte) | GDPR, latenza |
| Segreti | Secret manager del cloud | Credenziali ERP, banca, PEC |

## 4. Modello dati

Il modello separa ciò che arriva dall'ERP (fatture, scadenze, incassi: sola lettura) da ciò che il sistema decide (pratiche, azioni, messaggi). Ogni tabella ha `tenant_id` per l'isolamento; gli importi sono in centesimi interi (`BIGINT`) per evitare errori di arrotondamento.

| Entità | Ruolo | Cardinalità |
| --- | --- | --- |
| tenant | Azienda cliente del servizio, con configurazione | 1 → N su tutto |
| debtor | Cliente debitore (P.IVA, codice ERP, segmento) | 1 tenant → N debtor |
| contact | Referente amministrativo del debitore (email, PEC, telefono, ruolo) | 1 debtor → N contact |
| invoice | Fattura o nota di credito importata | 1 debtor → N invoice |
| installment | Scadenza/rata di una fattura: unità minima sollecitata | 1 invoice → N installment |
| payment | Incasso importato da banca o ERP | 1 debtor → N payment |
| allocation | Abbinamento pagamento → rata (anche parziale) | N:N tra payment e installment |
| dunning\_case | Pratica di sollecito aperta su un debitore | 1 debtor → al più 1 pratica aperta |
| case\_item | Rate incluse nella pratica | 1 case → N installment |
| action | Azione pianificata o eseguita (invio, chiamata, approvazione) | 1 case → N action |
| message | Messaggio inviato o ricevuto, con stato di consegna | 1 action → 0..N message |
| promise | Promessa di pagamento | 1 case → N promise |
| dispute | Contestazione su una o più rate | 1 case → N dispute |
| policy / policy\_step | Piano di escalation e i suoi livelli | 1 tenant → N policy |
| template | Testo versionato per canale, livello e lingua | 1 tenant → N template |
| audit\_log | Registro immutabile di ogni evento | append-only |

Schema minimo di riferimento (PostgreSQL):

```sql
CREATE TABLE debtor (
  id            UUID PRIMARY KEY,
  tenant_id     UUID NOT NULL REFERENCES tenant(id),
  erp_code      TEXT NOT NULL,
  name          TEXT NOT NULL,
  vat_number    TEXT,                       -- P.IVA, validata (checksum)
  segment       TEXT NOT NULL DEFAULT 'standard', -- strategico | standard | rischio
  language      TEXT NOT NULL DEFAULT 'it',
  credit_limit_cents BIGINT,
  do_not_contact BOOLEAN NOT NULL DEFAULT false,
  UNIQUE (tenant_id, erp_code)
);

CREATE TABLE invoice (
  id            UUID PRIMARY KEY,
  tenant_id     UUID NOT NULL,
  debtor_id     UUID NOT NULL REFERENCES debtor(id),
  doc_type      TEXT NOT NULL CHECK (doc_type IN ('TD01','TD04','TD05','TD24')), -- fattura, NC, ND, differita
  number        TEXT NOT NULL,
  issue_date    DATE NOT NULL,
  total_cents   BIGINT NOT NULL,
  currency      CHAR(3) NOT NULL DEFAULT 'EUR',
  sdi_id        TEXT,                       -- identificativo SDI
  source_hash   TEXT NOT NULL,              -- per import idempotente
  UNIQUE (tenant_id, doc_type, number, issue_date)
);

CREATE TABLE installment (
  id            UUID PRIMARY KEY,
  tenant_id     UUID NOT NULL,
  invoice_id    UUID NOT NULL REFERENCES invoice(id),
  due_date      DATE NOT NULL,
  amount_cents  BIGINT NOT NULL,
  open_cents    BIGINT NOT NULL,            -- ricalcolato dalle allocation
  payment_method TEXT NOT NULL,             -- MP05 bonifico, MP12 Ri.Ba., MP19 SDD ...
  status        TEXT NOT NULL,              -- open | paid | partially_paid | disputed | written_off
  hold_until    DATE,                       -- sospensione (promessa, accordo)
  CHECK (open_cents >= 0 AND open_cents <= amount_cents)
);

CREATE TABLE payment (
  id            UUID PRIMARY KEY,
  tenant_id     UUID NOT NULL,
  debtor_id     UUID REFERENCES debtor(id), -- NULL finché non identificato
  value_date    DATE NOT NULL,
  amount_cents  BIGINT NOT NULL,
  remittance    TEXT,                       -- causale
  bank_ref      TEXT NOT NULL,
  match_status  TEXT NOT NULL,              -- unmatched | auto | suggested | manual
  UNIQUE (tenant_id, bank_ref)
);

CREATE TABLE allocation (
  payment_id    UUID REFERENCES payment(id),
  installment_id UUID REFERENCES installment(id),
  amount_cents  BIGINT NOT NULL CHECK (amount_cents > 0),
  confidence    NUMERIC(3,2),
  PRIMARY KEY (payment_id, installment_id)
);

CREATE TABLE dunning_case (
  id            UUID PRIMARY KEY,
  tenant_id     UUID NOT NULL,
  debtor_id     UUID NOT NULL REFERENCES debtor(id),
  state         TEXT NOT NULL,              -- vedi sezione 5
  level         SMALLINT NOT NULL DEFAULT 0,
  policy_id     UUID NOT NULL,
  next_action_at TIMESTAMPTZ,
  owner_user_id UUID,
  opened_at     TIMESTAMPTZ NOT NULL,
  closed_at     TIMESTAMPTZ,
  close_reason  TEXT                        -- paid | credit_note | written_off | legal | merged
);
CREATE UNIQUE INDEX one_open_case ON dunning_case(debtor_id) WHERE closed_at IS NULL;

CREATE TABLE action (
  id            UUID PRIMARY KEY,
  case_id       UUID NOT NULL REFERENCES dunning_case(id),
  kind          TEXT NOT NULL,              -- email | pec | call | letter | approval | handover
  level         SMALLINT NOT NULL,
  scheduled_at  TIMESTAMPTZ NOT NULL,
  status        TEXT NOT NULL,              -- planned | awaiting_approval | sent | done | skipped | failed
  idempotency_key TEXT NOT NULL UNIQUE,     -- case_id:level:kind:data
  snapshot      JSONB                       -- partite e importi al momento dell'invio
);
```

Regola di coerenza: `installment.open_cents = amount_cents − Σ allocation − Σ note di credito abbinate`. Viene ricalcolato in transazione a ogni nuova allocation, mai editato a mano.

## 5. Macchina a stati della pratica

Lo stato vive sulla pratica (`dunning_case.state`), non sulla singola fattura; le rate hanno solo lo stato contabile (aperta, pagata, contestata). Ogni transizione passa da un'unica funzione `transition(case, event)` che valida, scrive lo stato e registra l'evento nell'audit.

Stati (dallo schema): open, active, promised, disputed, on_hold, legal, closed.
- open → active (primo invio); active → closed (residuo = 0); qualsiasi stato → closed se residuo = 0
- active ⇄ promised (promessa registrata; mancata → active livello +1)
- active ⇄ disputed (tutte le rate contestate; respinta → active)
- active ⇄ on_hold (sospensione manuale con motivo e scadenza; scaduta → active)
- active → legal (L5 approvato; invii automatici sospesi) → closed

Le frecce doppie indicano andata e ritorno ad `active`. `legal` esce solo verso `closed` (incassato o stralciato); `closed` è terminale: un nuovo scaduto dello stesso debitore apre una nuova pratica.

**Tabella delle transizioni** (tutto ciò che non è elencato è vietato e solleva errore)

| Da | Evento | A | Effetto collaterale |
| --- | --- | --- | --- |
| — | Rata scaduta senza pratica aperta | open | Crea pratica, aggancia le rate |
| open | Prima azione inviata | active | level = 1 |
| active | Azione di livello N eseguita | active | level = N, next\_action\_at ricalcolato |
| active | Promessa registrata | promised | hold\_until = data promessa + tolleranza |
| promised | Data superata senza incasso | active | level + 1, azione immediata |
| active | Tutte le rate residue contestate | disputed | Nessun invio; notifica referente |
| disputed | Contestazione respinta | active | Riprende dal livello raggiunto |
| active | Sospensione manuale (motivo obbligatorio) | on\_hold | Scadenza della sospensione obbligatoria, max 60 gg |
| on\_hold | Scadenza o ripresa manuale | active | — |
| active | L5 approvato | legal | Esporta fascicolo, proposta blocco ordini |
| qualsiasi tranne closed | Residuo pratica = 0 | closed | close\_reason = paid o credit\_note |
| legal | Stralcio approvato | closed | close\_reason = written\_off |
| active | Nuova rata scaduta dello stesso debitore | active | Rata aggiunta alla pratica, livello invariato |

## 6. Motore di regole ed escalation

Il motore è una funzione pura: dato lo stato di una pratica e la data di oggi, restituisce la prossima azione e quando eseguirla. Non invia nulla: scrive righe `action` che un altro componente esegue. Così è testabile in isolamento e ri-eseguibile senza effetti collaterali.

**Piano di escalation di riferimento** (default, configurabile per tenant e segmento; giorni rispetto alla scadenza più vecchia della pratica)

| Livello | Giorno | Canale | Tono / contenuto | Approvazione |
| --- | --- | --- | --- | --- |
| L0 | −5 | Email | Promemoria cortese di scadenza imminente (solo bonifico; non per Ri.Ba./SDD) | No |
| L1 | +3 | Email | Avviso di mancato pagamento, elenco partite, IBAN, richiesta di conferma | No |
| L2 | +15 | Email + attività di chiamata | Secondo sollecito, tono fermo, richiesta data di pagamento | No |
| L3 | +30 | Telefonata assistita | Chiamata dell'operatore con script; esito registrato (promessa, contestazione, irreperibile) | — |
| L4 | +45 | PEC | Diffida e costituzione in mora (art. 1219 c.c.), con interessi ex D.Lgs. 231/2002 | Sì, obbligatoria |
| L5 | +60 | Passaggio al legale | Fascicolo esportato, blocco fido proposto, pratica in stato `legal` | Sì, obbligatoria |

**Regole di valutazione, in ordine di precedenza** (la prima che scatta decide)

1. Debitore con `do_not_contact` o pratica in stato `on_hold` → nessuna azione.
2. Riconciliazione dell'ultimo estratto non ancora eseguita → rimanda il batch (protegge RNF-01).
3. Rata in contestazione aperta → esclusa dalla pratica; se restano altre rate, la pratica prosegue solo su quelle.
4. Promessa attiva con data futura → sospendi fino a data promessa + tolleranza (default 3 giorni lavorativi).
5. Promessa scaduta e non onorata → sali di un livello subito, saltando l'attesa.
6. Residuo totale della pratica sotto soglia minima (default 50 €) → solo L1, poi nessuna escalation.
7. Ultimo messaggio inviato da meno del periodo di raffreddamento (default 5 giorni lavorativi) → attendi.
8. Altrimenti → applica il prossimo livello del piano, se il suo giorno è raggiunto.

**Calendario e finestre di invio**

- I giorni si contano in giorni di calendario per le soglie, ma gli invii avvengono solo in giorni lavorativi.
- Calendario festività nazionali italiane + chiusure del tenant (tipico per il manifatturiero: 2–3 settimane in agosto, ponte di Natale). Durante la chiusura del debitore, se nota, nessun invio.
- Finestra di invio: 9:00–12:00 e 14:30–17:00, fuso Europe/Rome; mai venerdì pomeriggio per i livelli formali.
- Le Ri.Ba. si sollecitano solo dopo l'esito di insoluto dalla banca, non alla scadenza teorica.

**Modificatori per segmento**

| Segmento | Effetto |
| --- | --- |
| Strategico | Nessun invio automatico oltre L1; ogni livello successivo va in coda all'account manager |
| Standard | Piano di riferimento |
| Rischio | Giorni dimezzati, L3 anticipato, proposta di blocco ordini al superamento del fido |

**Interessi di mora e indennizzo (D.Lgs. 231/2002)**

Gli interessi decorrono dal giorno successivo alla scadenza senza bisogno di messa in mora. Tasso = tasso di riferimento BCE del semestre + 8 punti percentuali, pubblicato dal MEF ogni 1° gennaio e 1° luglio: va salvato in una tabella `legal_rate(valid_from, rate)`, mai scritto nel codice. Calcolo per periodi, interesse semplice, base 365:

```latex
I = \sum_{k} C \cdot \frac{r_k}{100} \cdot \frac{g_k}{365}
```

dove C è il residuo in mora, r\_k il tasso del semestre k e g\_k i giorni di ritardo caduti in quel semestre. Si aggiunge l'indennizzo forfettario di 40 € per fattura. Il tenant sceglie se mostrarli solo dal livello L4 o mai (molte PMI li usano come leva negoziale, non li incassano). Le formule vanno validate da un legale prima della vendita.

## 7. Comunicazioni

Ogni messaggio nasce da un template versionato e da uno snapshot delle partite congelato al momento dell'invio. Così si può sempre dimostrare cosa è stato chiesto, a chi e per quale importo.

**Template**

- Chiave: (tenant, canale, livello, lingua, versione). Un template pubblicato non si modifica: si crea una nuova versione.
- Motore di template con escape automatico (es. Jinja2 in modalità sandbox). Variabili minime: `debtor.name`, `items[]` (numero, data, scadenza, residuo), `total_open`, `days_overdue`, `iban`, `payment_reference`, `interest_amount`, `contact_operator`, `portal_link`.
- Allegati: copia PDF di cortesia delle fatture e, per L4, lettera di diffida firmata digitalmente.
- Lint prima della pubblicazione: nessuna variabile mancante, importi formattati `1.234,56 €`, date `gg/mm/aaaa`.
- Testi generati o adattati da LLM solo come bozza in coda di approvazione, mai inviati senza revisione per L4–L5.

**Canali**

| Canale | Mezzo tecnico | Prova di consegna | Note |
| --- | --- | --- | --- |
| Email | Provider transazionale (SMTP/API) dal dominio del tenant, SPF + DKIM + DMARC | Webhook: delivered, bounce, complaint, open | Reply-To su casella monitorata dal sistema |
| PEC | Gestore PEC del tenant via SMTP/IMAP | Ricevuta di accettazione e di consegna (file .eml firmati) | Valore legale; conservare le ricevute nel fascicolo |
| Telefono | Attività in coda operatore, click-to-call opzionale | Esito registrato a mano | Script per livello, campi esito obbligatori |
| Lettera | PDF generato, invio postale/raccomandata tramite servizio esterno | Ricevuta di ritorno | Opzionale |
| Portale | Link firmato con scadenza (token, 30 giorni) | Log di accesso | Il debitore vede le partite e segnala pagamento o contestazione |

**Selezione del destinatario**

1. Contatto con ruolo `amministrazione` o `contabilità fornitori` del debitore.
2. In mancanza, contatto principale; mai il commerciale del tenant come destinatario.
3. PEC: indirizzo da contatto o da registro pubblico INI-PEC, verificato prima dell'invio.
4. Indirizzo in hard bounce → marcato invalido, pratica in eccezione `contact_missing`.

**Posta in arrivo**

Una casella dedicata (es. `crediti@dominio-tenant`) viene letta via IMAP o webhook. Ogni risposta è associata alla pratica tramite intestazione `In-Reply-To` o un riferimento nel soggetto, poi classificata:

| Classe | Azione proposta |
| --- | --- |
| Promessa di pagamento (con data) | Crea `promise`, sospendi la pratica |
| Già pagato | Avvia ricerca incasso; se assente, chiedi distinta al debitore |
| Contestazione | Crea `dispute`, blocca le rate citate, notifica il referente del tenant |
| Richiesta copia documenti | Invia copia e riprendi il piano |
| Fuori sede / risposta automatica | Ignora, nessun cambio di stato |
| Altro | Coda operatore |

La classificazione può usare un LLM, ma produce solo una proposta con un livello di confidenza: sotto 0,85 va sempre in coda operatore.

## 8. Riconciliazione e integrazioni

La riconciliazione è il componente più critico: un sollecito a un cliente che ha già pagato costa più di dieci solleciti riusciti. Deve girare prima di ogni batch di invio e bloccarlo se fallisce.

**Algoritmo di abbinamento incassi** (a passi, ognuno con una confidenza)

1. Riferimento esatto: numero fattura o codice pagamento univoco trovato nella causale, importo uguale al residuo → confidenza 1,00, abbinamento automatico.
2. Debitore identificato (IBAN ordinante già noto o nome normalizzato) + importo uguale a una rata aperta → 0,95, automatico.
3. Debitore identificato + importo uguale alla somma di un sottoinsieme di rate aperte (subset-sum limitato a 10 rate, tolleranza ± 0,05 € per arrotondamenti) → 0,90, automatico.
4. Debitore identificato + importo diverso → allocazione proposta FIFO sulle rate più vecchie, confidenza 0,60, conferma operatore.
5. Debitore non identificato → coda `unmatched`, nessun effetto sulle pratiche finché l'operatore non decide.

Soglia di automatismo configurabile (default 0,90). Ogni abbinamento salva metodo e confidenza in `allocation`. Differenze piccole (abbuoni, spese bancarie, default ≤ 5 €) possono chiudere la rata con causale `abbuono` se il tenant lo consente.

**Fonti e formati**

| Integrazione | Formato / protocollo | Direzione | Frequenza |
| --- | --- | --- | --- |
| ERP (TeamSystem, Zucchetti, SAP B1, Danea, Fatture in Cloud…) | API REST se disponibile, altrimenti export CSV/ODBC schedulato | Lettura fatture, scadenze, anagrafiche, incassi registrati | Giornaliera (notturna) o ogni ora |
| SDI / FatturaPA | XML FatturaPA 1.2.x (fatture attive) dal canale del tenant o dall'intermediario | Lettura | Giornaliera |
| Banca | Estratto conto CBI (rendicontazione) o ISO 20022 camt.053; MT940 come alternativa | Lettura | Giornaliera |
| Esiti Ri.Ba. | Flusso CBI di esiti effetti (pagato / insoluto) | Lettura | Giornaliera |
| Open banking (opzionale) | API PSD2 tramite aggregatore autorizzato | Lettura movimenti | Ogni ora |
| Email / PEC | SMTP in uscita, IMAP o webhook in entrata | Entrambe | Tempo reale |
| ERP, scrittura (opzionale) | Flag «sollecitato livello N» o nota sul cliente | Scrittura | Dopo ogni invio |

**Regole di import**

- Idempotenza: chiave naturale (tipo documento, numero, data) + hash del contenuto; un re-import identico non crea nulla, uno modificato crea una nuova versione e registra la differenza nell'audit.
- Ogni import è un `import_run` con conteggi (letti, creati, aggiornati, scartati) e file sorgente conservato.
- Righe non valide (P.IVA errata, importo negativo non nota di credito, debitore sconosciuto) vanno in quarantena, non bloccano il resto.
- Data di competenza: il sistema conosce la data dell'ultimo estratto bancario importato e non sollecita rate scadute dopo quella data meno 2 giorni lavorativi (tempi interbancari).

## 9. Interfaccia operatore e KPI

L'operatore apre il sistema ogni mattina e trova una sola lista ordinata di cose da fare; tutto il resto è automatico o consultabile.

**Schermate**

| Schermata | Contenuto | Azioni |
| --- | --- | --- |
| Coda di lavoro | Attività del giorno ordinate per priorità: approvazioni L4–L5, chiamate, risposte da classificare, incassi non abbinati, eccezioni | Approva, modifica, rimanda, assegna |
| Scheda debitore | Anagrafica, contatti, partite aperte con aging, cronologia completa (messaggi, chiamate, promesse, contestazioni), fido | Sospendi, registra promessa/contestazione, invia manuale, cambia segmento |
| Riconciliazione | Incassi non abbinati e proposte con confidenza | Conferma, rialloca, marca come non pertinente |
| Configurazione | Piani di escalation, template, calendario, soglie, utenti e ruoli | Solo ruolo admin; ogni modifica nell'audit |
| Dashboard | KPI sotto | Filtri per periodo, segmento, operatore |

Priorità della coda: punteggio = residuo in mora × peso del giorno di ritardo × peso del segmento, con i compiti in scadenza oggi sempre in cima.

**Ruoli**

| Ruolo | Permessi |
| --- | --- |
| Admin tenant | Tutto, inclusa configurazione e utenti |
| Responsabile crediti | Approvazioni L4–L5, stralci, passaggio al legale |
| Operatore | Coda di lavoro, chiamate, promesse, riconciliazione manuale |
| Commerciale / lettore | Sola lettura sui propri clienti; può chiedere una sospensione motivata |

**KPI** (definizioni esatte, calcolate ogni notte e storicizzate)

| KPI | Formula | Uso |
| --- | --- | --- |
| Scaduto totale | Σ open\_cents delle rate con due\_date < oggi | Livello del problema |
| Aging | Scaduto ripartito nei bucket 1–30, 31–60, 61–90, >90 | Qualità del credito |
| DSO | (crediti commerciali aperti / fatturato degli ultimi 90 giorni) × 90 | Indicatore principale per la direzione |
| Best Possible DSO | (crediti non scaduti / fatturato 90 gg) × 90 | Separa i termini concessi dal ritardo vero |
| Ritardo medio ponderato | Σ (giorni di ritardo × importo) / Σ importo, sulle rate incassate nel periodo | Comportamento dei debitori |
| Tasso di recupero per livello | Importo incassato entro 14 gg dal livello N / importo sollecitato al livello N | Efficacia di ogni gradino e template |
| Promesse onorate | Promesse pagate entro la tolleranza / promesse scadute | Affidabilità dei debitori |
| Falsi solleciti | Solleciti su rate già pagate alla data di invio | Deve restare a 0 (RNF-01) |
| Tempo operatore | Minuti di coda per 100 pratiche | Valore del servizio da mostrare in vendita |

Il confronto DSO e tempo operatore prima/dopo l'avvio è la prova di valore per il cliente: va misurato dal giorno zero con un baseline di 3 mesi di dati storici.

## 10. Sicurezza, GDPR, audit e normativa

Il sistema tratta dati personali (referenti dei debitori) e dati finanziari di terzi per conto del tenant: tu sei responsabile del trattamento ex art. 28 GDPR, il tenant è titolare. Serve un contratto (DPA) firmato prima del primo dato reale.

**Sicurezza**

- Isolamento tenant: `tenant_id` su ogni riga + Row-Level Security nel database; test automatici che provano l'accesso incrociato e devono fallire.
- Autenticazione: SSO o password + MFA obbligatoria; sessioni con scadenza; nessuna utenza condivisa.
- Autorizzazione per ruolo (sezione 9), verificata lato server su ogni endpoint.
- Segreti (API ERP, credenziali PEC, chiavi banca) in un secret manager, mai nel codice o in file `.env` versionati; rotazione documentata.
- Cifratura TLS 1.2+ in transito, AES-256 a riposo (database, backup, file allegati).
- Link del portale debitore firmati, a scadenza, revocabili; nessun dato nell'URL oltre al token.
- Dipendenze aggiornate e scansionate; log senza dati sensibili in chiaro (IBAN e email mascherati).

**GDPR**

| Tema | Scelta |
| --- | --- |
| Base giuridica (del tenant) | Esecuzione del contratto e legittimo interesse al recupero del credito |
| Minimizzazione | Solo dati di contatto aziendali dei referenti; niente dati non necessari |
| Conservazione | Dati di pratica per la durata del credito + 10 anni (prescrizione ordinaria e obblighi civilistici), poi cancellazione o anonimizzazione; configurabile |
| Sub-responsabili | Elenco pubblicato (hosting, provider email, gestore PEC, LLM se usato), localizzati in UE o con garanzie adeguate |
| LLM | Se usato, provider con contratto che esclude l'addestramento sui dati; minimizzare i dati inviati |
| Diritti interessati | Procedura per accesso e rettifica dei dati dei referenti |
| Data breach | Procedura di notifica al titolare entro 24 h dalla scoperta |

**Audit trail**

Tabella `audit_log` append-only (nessun UPDATE/DELETE permesso al ruolo applicativo): `id, tenant_id, at, actor (utente | sistema | job), entity, entity_id, event, before JSONB, after JSONB, request_id`. Ogni invio salva anche il contenuto esatto del messaggio e lo snapshot delle partite. Serve a rispondere a «chi ha mandato cosa, quando e perché» davanti al cliente o a un giudice.

**Normativa da rispettare nei testi e nei processi** (da far validare da un legale)

- D.Lgs. 231/2002: interessi moratori automatici, indennizzo forfettario di 40 €, termini di pagamento tra imprese.
- Art. 1219 c.c.: costituzione in mora per iscritto, tramite PEC o raccomandata A/R.
- Nessuna pratica aggressiva: niente minacce di azioni non previste, niente comunicazioni a terzi sul debito, niente contatti fuori orario.
- Il sistema non fa recupero crediti per conto terzi in nome proprio: agisce come strumento del creditore. Se in futuro tu gestissi l'attività di recupero in nome tuo, servirebbe la licenza ex art. 115 TULPS.

## 11. Affidabilità, scheduling ed errori

Ogni job è idempotente e ha un ordine fisso: se uno fallisce, quelli dopo non partono, e rilanciarlo non produce doppioni.

**Pipeline giornaliera per tenant** (fuso Europe/Rome)

| Ora | Job | Precondizione | Se fallisce |
| --- | --- | --- | --- |
| 02:00 | Import ERP / SDI (fatture, NC, scadenze, anagrafiche) | — | Retry 3× con backoff; poi alert, si usa l'ultimo dato valido marcato come vecchio |
| 03:00 | Import estratto conto ed esiti Ri.Ba. | — | Retry; poi alert e **blocco invii del giorno** |
| 03:30 | Riconciliazione automatica | Import banca riuscito | Blocco invii, alert |
| 04:00 | Ricalcolo residui, aging, apertura/chiusura pratiche | Riconciliazione riuscita | Blocco invii |
| 04:30 | Motore di regole: pianifica le `action` del giorno | Ricalcolo riuscito | Nessuna azione nuova |
| 05:00 | KPI notturni e snapshot | — | Alert, non bloccante |
| 09:00–17:00 | Dispatcher: esegue le `action` dovute nella finestra di invio | Azione `planned` e, se richiesta, `approved`; ricontrollo residuo > 0 subito prima dell'invio | Azione `failed`, retry, poi coda operatore |
| continuo | Webhook email, lettura casella, ricevute PEC | — | Coda con retry e dead-letter |

**Garanzie tecniche**

- Coda di lavoro persistente (es. tabella con `SELECT … FOR UPDATE SKIP LOCKED`, o un broker) con at-least-once + chiave di idempotenza = effetto exactly-once.
- Doppio controllo prima dell'invio: il dispatcher rilegge `open_cents` della pratica nella stessa transazione che marca l'azione come `sending`.
- Kill switch per tenant e globale: sospende tutti gli invii in un clic.
- Modalità dry-run: il motore pianifica e genera i messaggi senza inviarli; obbligatoria nelle prime 2 settimane di ogni nuovo tenant.
- Limite di sicurezza: se il batch del giorno supera di 3× la media mobile a 30 giorni, si ferma e chiede conferma (protegge da import errati).

**Osservabilità**

- Log strutturati JSON con `tenant_id` e `request_id`; metriche per job (durata, righe, errori); tracciamento degli invii end-to-end.
- Alert (email/Slack/Telegram) su: job fallito, riconciliazione bloccata, tasso di bounce > 5% nel giorno, PEC senza ricevuta di consegna dopo 24 h, coda operatore > soglia.
- Health check pubblico per il monitoraggio di disponibilità (RNF-03).
- Backup giornaliero cifrato con prova di ripristino mensile (RNF-09).

## 12. Test, accettazione e checklist di confronto

Un sistema è pronto per un cliente pilota quando passa tutti gli scenari sotto su dati sintetici e poi in dry-run su 2 settimane di dati reali.

**Scenari di test obbligatori** (dato / quando / allora)

| # | Dato | Quando | Allora |
| --- | --- | --- | --- |
| T-01 | Fattura scaduta da 3 giorni, nessun incasso | Gira il motore | Un'azione L1 email pianificata, una sola |
| T-02 | Stessa situazione, motore lanciato due volte | Secondo lancio | Nessuna azione aggiuntiva (idempotenza) |
| T-03 | Bonifico con numero fattura in causale arrivato stanotte | Pipeline del mattino | Rata chiusa, nessun sollecito inviato |
| T-04 | Import banca fallito | Pipeline del mattino | Zero invii, alert inviato |
| T-05 | Fattura da 3 rate, solo la prima scaduta | Gira il motore | Sollecito solo sulla prima rata |
| T-06 | Nota di credito pari al residuo | Import | Rata chiusa con motivo `credit_note` |
| T-07 | Pagamento parziale del 60% | Riconciliazione | Residuo 40%, sollecito con importo aggiornato |
| T-08 | Un pagamento copre 4 fatture | Riconciliazione | 4 allocation, confidenza ≥ 0,90, tutte chiuse |
| T-09 | Promessa al giorno X non onorata | Giorno X + tolleranza | Escalation immediata al livello successivo |
| T-10 | Contestazione su 1 di 3 rate | Motore | Sollecito solo sulle 2 non contestate |
| T-11 | Livello L4 raggiunto | Motore | Azione in `awaiting_approval`, nessun invio finché non approvata |
| T-12 | Ri.Ba. in scadenza ieri, esito non ancora arrivato | Motore | Nessun sollecito |
| T-13 | Debitore in segmento strategico a L2 | Motore | Attività all'account manager, nessuna email automatica |
| T-14 | Hard bounce dell'unico contatto | Webhook | Contatto invalido, pratica in eccezione `contact_missing` |
| T-15 | Scadenza durante la chiusura di agosto | Motore | Invio rinviato al primo giorno lavorativo utile |
| T-16 | Utente del tenant A | Richiede una pratica del tenant B | Accesso negato (404), evento nell'audit |
| T-17 | Import con il triplo delle fatture rispetto alla media | Dispatcher | Blocco e richiesta di conferma |
| T-18 | Interessi su 100.000 € per un ritardo a cavallo di due semestri | Calcolo | Risultato uguale al calcolo manuale al centesimo |

I test T-01…T-18 vanno automatizzati (unit test sul motore, che è una funzione pura; test di integrazione sulla pipeline con database reale in container).

**Checklist di confronto con il prototipo**

| Area | Domanda di verifica | Rif. |
| --- | --- | --- |
| Dati | Gli importi sono interi in centesimi? Esistono le rate separate dalle fatture? | Sez. 4 |
| Dati | Esiste l'abbinamento pagamento→rata con importo parziale? | RF-10, Sez. 4 |
| Import | Il re-import della stessa fattura crea duplicati? | RF-01 |
| Riconciliazione | La riconciliazione gira e blocca gli invii se fallisce? | RNF-01, Sez. 11 |
| Motore | Il motore è separato dall'invio (pianifica azioni, non spedisce)? | Sez. 6 |
| Motore | Le regole di precedenza (blocchi, promesse, contestazioni, soglie, raffreddamento) ci sono tutte? | Sez. 6 |
| Stati | C'è una macchina a stati esplicita con transizioni vietate? | Sez. 5 |
| Invio | Esiste una chiave di idempotenza per ogni invio? | RNF-02 |
| Invio | Il residuo viene ricontrollato subito prima dell'invio? | Sez. 11 |
| Comunicazioni | Template versionati e snapshot delle partite salvato? | Sez. 7 |
| Comunicazioni | Le risposte in arrivo vengono lette e collegate alla pratica? | RF-13 |
| Approvazione | I livelli formali passano da una coda di approvazione? | RF-15 |
| Multi-tenant | I dati di aziende diverse sono isolati a livello di database? | RF-19 |
| Sicurezza | Segreti fuori dal codice, MFA, audit append-only? | Sez. 10 |
| Operatività | Dry-run, kill switch, alert su job falliti? | Sez. 11 |
| Valore | DSO e tempo operatore misurati prima e dopo? | Sez. 9 |

**Prompt suggerito per il confronto**

```markdown
Ti allego due cose: (1) questa specifica di riferimento per un sistema di sollecito fatture,
(2) il codice/la documentazione del mio prototipo.
Per ogni requisito RF-xx e RNF-xx, per ogni scenario T-xx e per ogni riga della checklist,
dimmi: Presente / Parziale / Assente, dove si trova nel codice (file e funzione) e cosa manca.
Poi ordina le lacune per impatto sulla vendibilità (prima ciò che può causare un sollecito sbagliato
a un cliente) e stima l'effort di ognuna (S/M/L).
Segnala anche ciò che il prototipo fa e la specifica non prevede.
```
## 13. Scostamenti voluti del prototipo

Il prototipo segue questa specifica salvo i punti sotto, scelti dopo averli misurati sui dati sintetici (dettaglio voce per voce in `docs/storico/CONFRONTO_SCHELETRO.md`). Valgono come correzioni della specifica: le lacune si chiudono senza toccarli. Sono divisi per chi decide.

**Regole del prodotto (fisse, non configurabili)**

| Punto della specifica | Nel prototipo | Perché |
| --- | --- | --- |
| Sez. 8, passo 3: somma di un sottoinsieme di rate (fino a 10, ± 0,05 €) abbinata in automatico | Solo combinazioni plausibili (una rata, stessa scadenza, le più vecchie in ordine, fatture del mese citato), confermate solo se uniche; il resto è una proposta | Con molte rate aperte un importo coincide per caso con un sottoinsieme sbagliato: si chiude una rata non pagata e si sollecita una pagata. Zero abbinamenti automatici sbagliati su 25 dataset |
| Sez. 8: abbuono automatico fino a 5 € | Nessun abbuono: il residuo resta nello scadenzario e sotto una soglia non si sollecita | Chiudere un residuo è una scrittura contabile dell'azienda (la sez. 1 esclude modifiche ai dati contabili); le spese delle banche estere superano spesso i 5 € |
| Sez. 8: documento reimportato diverso → nuova versione | Anomalia, nessuna sovrascrittura | Una fattura passata dallo SdI non si modifica: si rettifica con una nota di credito. Un file diverso è quasi sempre un errore da far guardare a una persona |
| Sez. 4–5: `open_cents` e `state` salvati | Residuo e stato calcolati dalle allocazioni, da promesse e blocchi | Una sola fonte di verità: un valore salvato può divergere da quelli da cui deriva |
| Sez. 7: testi generati da LLM come bozza da approvare | L'LLM scrive al massimo la frase d'apertura, ricevendo solo categorie (niente nomi, importi, date); la messa in mora non passa mai dall'LLM | Importi, date, fatture e IBAN li produce solo il codice, e ogni messaggio è ricontrollato prima di partire |
| Sez. 4: importi `BIGINT` in centesimi | `NUMERIC(14,2)` con `Decimal` | Equivalente: nessun numero a virgola mobile |

**Politiche dell'azienda (configurabili, con un default consigliato)**

| Punto della specifica | Default del prototipo | Perché il default |
| --- | --- | --- |
| Sez. 6: L1 a +3 giorni | Primo sollecito a +10 giorni dalla scadenza utile (non meno di 8–10) | I pagatori puntuali arrivano fino a 7 giorni dopo (weekend, ponti) e l'estratto si vede il giorno dopo: con +3 o +7 il sollecito incrocia il pagamento |
| Sez. 6, regola 6: sotto soglia solo L1 | Sotto la soglia della pratica nessun sollecito; sotto 25 € per rata la rata non si sollecita | Scelta minore: se l'azienda vuole L1 anche sotto soglia si può aggiungere |
| Sez. 8: abbuono | Assente (vedi sopra) | Se l'azienda vuole chiudere i residui piccoli, diventa un'opzione sua, da aggiungere al codice |

**Tarature tecniche (le decide chi gestisce il servizio, non l'azienda)**

| Punto della specifica | Nel prototipo | Stato |
| --- | --- | --- |
| Sez. 7: confidenza del classificatore sotto 0,85 → operatore | 0,80 per le categorie interne, 0,90 per ciò che tocca il cliente o i contatti | Da rivedere: allineare a 0,85 insieme al controllo sui mittenti sconosciuti |
| Sez. 8: soglia di automatismo 0,90 | Livelli di regole invece di punteggi: i livelli 1–2 confermano, il 3 propone, l'LLM propone soltanto | Equivalente nella sostanza; le tolleranze stanno in configurazione e si cambiano solo dopo una misura |
