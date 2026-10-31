# Sollecito fatture — guida al prototipo

Oct 31, 2026 · @PIER

## Il piano

Il piano è giusto: costruire da solo tutto il motore su dati sintetici, poi adattarlo a un'azienda pilota e usare il risultato per vendere il servizio. Il prototipo funzionante è anche il tuo miglior strumento commerciale, perché una demo con dati realistici convince più di qualunque presentazione.

Un solo correttivo: mentre costruisci, parla in parallelo con 3-5 persone che gestiscono crediti in aziende manifatturiere (amministrazione, CFO, oppure commercialisti che seguono PMI). Bastano 30 minuti a testa. Ti servono per scoprire presto quale gestionale usano, come registrano gli incassi e cosa li fa davvero soffrire, così non costruisci funzioni che nessuno userà.

La guida è divisa in fasi nell'ordine in cui conviene costruirle. Ogni fase dice cosa costruire, come, e quando considerarla finita. Regola di progetto valida per tutte le fasi: **tutto ciò che dipende dall'azienda va in configurazione, mai nel codice**.

## Stack e struttura del progetto

Usa Python con PostgreSQL: è lo stack più adatto a parsing XML, elaborazione dati e chiamate a un LLM, e lo trovi documentato ovunque.

| Livello | Scelta consigliata | Alternativa più rapida |
| --- | --- | --- |
| Linguaggio | Python 3.12 | — |
| API backend | FastAPI | — |
| Database | PostgreSQL + SQLAlchemy + Alembic (migrazioni) | SQLite per i primi giorni |
| Job pianificati | APScheduler o cron | — |
| Parsing XML | lxml | xmltodict |
| LLM | API di Claude con output JSON | — |
| Interfaccia | Streamlit per il prototipo | Next.js se vuoi un prodotto curato |
| Email in sviluppo | Mailpit (server SMTP locale finto) | — |
| Email in demo | Postmark o Amazon SES | Brevo |
| Hosting | Server o container in UE (Hetzner, Scaleway, AWS eu-south-1 Milano) | — |

Struttura delle cartelle suggerita:

```
sollecito/
  app/
    models/        # tabelle del database
    importers/     # FatturaPA XML, CSV
    scheduling/    # calcolo scadenze
    reconciliation/
    dunning/       # motore di escalation
    messaging/     # testi, invio, ricezione
    ai/            # classificatore e generatore
    api/           # endpoint FastAPI
  config/tenants/  # una configurazione YAML per azienda
  synthetic/       # generatore di dati finti
  dashboard/       # Streamlit
  tests/
```

Metti il codice su GitHub privato dal primo giorno, con un file `.env` per le chiavi (mai nel repository).

## Fase 1 — Modello dati

È la fase più importante: se il modello è giusto, tutto il resto si appoggia sopra senza riscritture. Metti una colonna `tenant_id` (l'azienda cliente) in ogni tabella fin da subito, anche se all'inizio avrai una sola azienda.

| Tabella | Contenuto principale | Note |
| --- | --- | --- |
| tenants | azienda che usa il servizio, dominio email, firma | una riga per azienda cliente |
| customers | debitori: ragione sociale, P.IVA, codice fiscale, codice nel gestionale | chiave di abbinamento = P.IVA |
| contacts | referenti del cliente: nome, email, ruolo (amministrazione, commerciale) | più contatti per cliente |
| invoices | numero, data, tipo documento, importo totale, valuta, file di origine | include le note di credito |
| installments | singole scadenze: data, importo, modalità (bonifico, RiBa) | una fattura può avere più rate |
| bank\_transactions | data, importo, causale, ordinante, IBAN ordinante | dall'estratto conto |
| allocations | quanto di un movimento va a quale rata | gestisce parziali e cumulativi |
| holds | blocchi di sollecito: cliente o fattura, motivo, scadenza del blocco | contestazioni, accordi, clienti esclusi |
| promises | promesse di pagamento: data promessa, importo, fonte | sospendono il sollecito |
| dunning\_cases | pratica di sollecito per cliente: livello attuale, prossima azione, data | una pratica raggruppa più rate |
| messages | ogni email inviata o ricevuta, testo, stato, classificazione | storico completo |
| events | registro di ogni azione del sistema e delle persone | serve per audit e debug |

Regole da rispettare:

- Lo stato "pagato" di una rata non si salva a mano: si calcola come importo della rata meno la somma delle allocazioni. Così non hai mai dati incoerenti.
- Gli importi si salvano come `Decimal` o interi in centesimi, mai come float.
- Ogni riga importata conserva un riferimento al file o alla riga di origine, per poter spiegare all'azienda da dove viene un dato.

**Finita quando:** crei le tabelle con una migrazione Alembic e inserisci a mano un cliente, una fattura con due rate e un pagamento parziale, e una query restituisce correttamente il residuo.

## Fase 2 — Dataset sintetico

Crea un'azienda manifatturiera immaginaria con 12 mesi di fatture e incassi. Questo dataset ti serve per sviluppare, per i test automatici e per la demo commerciale, quindi deve sembrare vero.

L'azienda finta: per esempio una carpenteria metallica da 15 milioni di fatturato con circa 40 clienti B2B e 150-250 fatture al mese. Assegna a ogni cliente un profilo di pagatore:

| Profilo | Quota dei clienti | Comportamento |
| --- | --- | --- |
| Puntuale | 50% | paga entro 5 giorni dalla scadenza |
| Ritardatario lieve | 25% | paga 10-30 giorni dopo |
| Cronico | 15% | paga 45-90 giorni dopo, spesso a rate |
| Problematico | 10% | contestazioni, insoluti RiBa, pagamenti mancanti |

Casi difficili da includere apposta, perché sono quelli che rompono i sistemi:

- Un bonifico che paga 4 fatture insieme, con causale "saldo fatture marzo".
- Un pagamento parziale senza spiegazione.
- Una causale con il numero fattura scritto male ("FT 2026/123" invece di "123/2026").
- Un bonifico partito da una società del gruppo del cliente, con P.IVA diversa.
- Una RiBa presentata e poi tornata insoluta.
- Una nota di credito che riduce una fattura già scaduta.
- Un pagamento di importo leggermente diverso (spese bancarie trattenute).
- Termini misti: 30 gg data fattura, 60 gg fine mese, 90 gg fine mese, 120 gg in due rate.

Output del generatore: una cartella di file XML FatturaPA validi, un file CSV di estratto conto, un CSV di anagrafica clienti con contatti, e un file di "verità" che dice quale movimento paga quale fattura (ti serve per misurare la precisione della riconciliazione).

Puoi farti aiutare da un LLM a scrivere il generatore, ma il generatore deve essere uno script Python deterministico con un `seed`, così ottieni sempre gli stessi dati.

**Finita quando:** il generatore produce 12 mesi di dati, e i file XML passano la validazione contro lo schema XSD ufficiale FatturaPA.

## Fase 3 — Importazione fatture

Costruisci due importatori: uno per i file XML FatturaPA, che è uguale per tutte le aziende italiane, e uno generico per CSV/Excel con mappatura delle colonne, per i gestionali che esportano solo tabelle.

**Importatore FatturaPA.** Le specifiche tecniche e lo schema XSD sono pubblici sul sito dell'Agenzia delle Entrate e su fatturapa.gov.it. I campi che ti servono:

| Dato | Dove si trova nell'XML |
| --- | --- |
| Emittente (la tua azienda cliente) | CedentePrestatore → DatiAnagrafici |
| Debitore | CessionarioCommittente → DatiAnagrafici (IdFiscaleIVA, CodiceFiscale, Denominazione) |
| Tipo documento | DatiGeneraliDocumento → TipoDocumento (TD01 fattura, TD04 nota di credito) |
| Numero e data | DatiGeneraliDocumento → Numero, Data |
| Totale | DatiGeneraliDocumento → ImportoTotaleDocumento |
| Rate | DatiPagamento → DettaglioPagamento (uno per rata) |
| Scadenza e importo rata | DataScadenzaPagamento, ImportoPagamento |
| Modalità | ModalitaPagamento (MP05 bonifico, MP12 RiBa) |
| IBAN di accredito | IBAN |

Attenzioni pratiche:

- I file arrivano anche firmati in formato `.p7m`: devi estrarre l'XML dalla busta (con OpenSSL o la libreria `asn1crypto`).
- `DatiPagamento` è facoltativo e a volte manca o contiene date sbagliate. In quel caso la scadenza va calcolata dai termini di pagamento del cliente (Fase 4).
- Una fattura può contenere più blocchi `DettaglioPagamento`, uno per rata.
- L'importazione deve essere idempotente: reimportare lo stesso file non deve creare duplicati. Usa come chiave P.IVA emittente + numero + data.

**Importatore CSV/Excel.** Un file YAML per azienda dice quale colonna corrisponde a quale campo, il formato delle date e il separatore decimale. Così un nuovo gestionale si aggiunge scrivendo una configurazione, non codice.

**Importatore anagrafica e contatti.** Stesso approccio a mappatura. Segnala i clienti senza un contatto amministrativo: sarà una delle prime cose da chiedere all'azienda.

**Finita quando:** importi tutto il dataset sintetico senza errori, reimportarlo non cambia nulla, e un report elenca le anomalie trovate (date mancanti, totali che non tornano con le rate, clienti senza email).

## Fase 4 — Scadenzario

Lo scadenzario trasforma fatture e rate in un elenco di importi dovuti con una data. Usa la scadenza dell'XML quando c'è ed è plausibile; altrimenti calcolala dai termini del cliente.

Termini da supportare, espressi come codici in configurazione:

- `30DF`, `60DF`, `90DF`: giorni dalla data fattura.
- `60FM`, `90FM`, `120FM`: giorni dalla fine del mese della fattura (la convenzione più diffusa è: data fattura + N giorni, poi fine di quel mese; verifica con ogni azienda quale usa).
- Rate multiple: per esempio `60-90FM` = metà a 60 e metà a 90 fine mese.
- Eventuale giorno fisso di pagamento (es. il 10 del mese successivo).

Funzioni da scrivere:

- Calcolo della scadenza con calendario dei festivi italiani (libreria `holidays`). Per il sollecito conta il primo giorno lavorativo utile.
- Calcolo dei giorni di ritardo e della fascia di anzianità: non scaduto, 1-30, 31-60, 61-90, oltre 90 giorni.
- Gestione delle note di credito: riducono il residuo della fattura collegata o, se non collegate, il saldo del cliente.
- Saldo per cliente: totale scaduto, totale a scadere, rata più vecchia.

**Finita quando:** test automatici coprono tutti i codici di termine, inclusi casi limite come una fattura del 31 gennaio a 30 giorni o una scadenza che cade a Ferragosto.

## Fase 5 — Riconciliazione incassi

La riconciliazione decide quale movimento bancario paga quale rata. È il pezzo che determina se il sistema è affidabile: un sollecito a chi ha già pagato è l'errore più grave possibile. Costruiscila a livelli, dal più sicuro al più incerto.

1. **Abbinamento esatto.** Numero fattura trovato nella causale e importo uguale al residuo. Confermato in automatico.
2. **Abbinamento per cliente e importo.** Ordinante riconosciuto (per IBAN già visto o per nome) e importo uguale a una rata aperta o alla somma di più rate aperte (problema della somma di sottoinsiemi: limitalo alle rate dello stesso cliente, sono poche). Confermato in automatico se c'è una sola combinazione possibile.
3. **Abbinamento approssimato.** Nome dell'ordinante simile (libreria `rapidfuzz`), numero fattura scritto in modo diverso, differenza d'importo entro una tolleranza (es. pochi euro di spese bancarie). Proposto, non confermato.
4. **Interpretazione con LLM.** Per le causali confuse passi al modello la causale, l'ordinante, l'importo e l'elenco delle rate aperte dei clienti candidati; il modello restituisce un JSON con le rate proposte e un livello di confidenza. Proposto, non confermato.
5. **Coda manuale.** Tutto ciò che resta va in una lista che una persona conferma o corregge. Ogni correzione insegna al sistema (es. l'IBAN viene associato al cliente).

Regole importanti:

- Una RiBa insoluta annulla l'allocazione precedente e riapre la rata.
- Gli importi li calcola sempre il codice, mai il modello: l'LLM propone solo quali rate, la somma la verifica Python.
- Una rata con un abbinamento proposto ma non confermato non viene sollecitata.

Metriche da misurare sul dataset sintetico, grazie al file di verità della Fase 2: percentuale abbinata in automatico, percentuale di abbinamenti automatici sbagliati (deve essere praticamente zero), percentuale finita in coda manuale.

**Finita quando:** sul dataset sintetico gli abbinamenti automatici sbagliati sono zero e almeno l'80-90% dei movimenti è abbinato senza intervento manuale.

## Fase 6 — Motore di escalation

Il motore è una macchina a stati che ogni mattina decide, per ogni cliente con rate scadute, se e quale azione fare. Lavora per cliente, non per fattura: un cliente con cinque fatture scadute riceve un solo messaggio con l'elenco.

Livelli tipici, tutti definiti in configurazione:

1. **Preavviso** qualche giorno prima della scadenza (facoltativo).
2. **Primo sollecito** cortese, pochi giorni dopo la scadenza.
3. **Secondo sollecito** più fermo, dopo 15-20 giorni.
4. **Intervento umano**: il sistema crea un'attività per telefonare o per avvisare il commerciale.
5. **Messa in mora**: bozza di PEC preparata dal sistema e approvata da una persona.
6. **Uscita**: pratica segnalata per recupero legale.

Esempio di configurazione per un'azienda:

```yaml
escalation:
  - level: preavviso
    days_from_due: -5
    channel: email
    template: preavviso
    requires_approval: false
  - level: sollecito_1
    days_from_due: 7
    channel: email
    template: cortese
  - level: sollecito_2
    days_after_previous: 15
    channel: email
    template: fermo
  - level: telefonata
    days_after_previous: 10
    action: create_task
    assign_to: amministrazione
  - level: messa_in_mora
    days_after_previous: 15
    channel: pec
    requires_approval: true
min_amount_eur: 50
quiet_periods: ["08-08/08-25", "12-23/01-06"]
send_days: [mon, tue, wed, thu]
```

Regole che il motore deve sempre applicare prima di agire:

- Salta il cliente se ha un blocco attivo, una promessa di pagamento non ancora scaduta, o un abbinamento in attesa di conferma.
- Salta se l'importo scaduto è sotto la soglia minima.
- Rispetta i periodi di pausa e i giorni d'invio.
- Se arriva un pagamento parziale, la pratica non avanza di livello ma il prossimo messaggio riporta il nuovo residuo.
- Se il cliente paga tutto, la pratica si chiude e si registra l'esito.
- Ogni decisione viene scritta nella tabella `events` con il motivo, così puoi sempre spiegare perché un messaggio è partito o no.

Il motore non invia nulla direttamente: produce "azioni proposte" che finiscono nella coda di approvazione (Fase 10) o, se la configurazione lo permette, all'invio automatico.

**Finita quando:** facendo scorrere una data simulata giorno per giorno sui 12 mesi sintetici, il motore produce una sequenza di azioni sensata e nessun cliente puntuale riceve solleciti.

## Fase 7 — Generazione dei testi

Usa un approccio ibrido: un template fisso con i dati (sempre esatti) e una parte di testo personalizzata dall'LLM (tono e contesto). Mai far scrivere all'LLM numeri, date o IBAN.

Struttura di ogni messaggio:

- **Oggetto** da template, per esempio "Promemoria pagamento — Rossi Meccanica S.r.l.".
- **Apertura** generata dall'LLM in base al livello e allo storico (es. per un buon cliente: tono di semplice promemoria).
- **Tabella delle fatture scadute** generata dal codice: numero, data, scadenza, importo residuo, totale.
- **Dati per il pagamento** da configurazione: IBAN, intestatario, causale suggerita con i numeri fattura (questo da solo migliora molto la riconciliazione futura).
- **Chiusura** con un invito a rispondere se il pagamento è già partito o se c'è un problema.
- **Allegati**: copia di cortesia delle fatture in PDF (generata dall'XML con un foglio di stile, o fornita dal gestionale).

Template da preparare: preavviso, cortese, fermo, bozza messa in mora, conferma di ricezione promessa, ringraziamento per il pagamento. Prepara almeno italiano e inglese, perché molte aziende manifatturiere esportano.

Controlli automatici dopo la generazione: il testo dell'LLM non deve contenere cifre o date (se ne contiene, scarta e rigenera), non deve superare una lunghezza massima, e non deve contenere minacce o riferimenti legali se il livello non li prevede.

Sulla messa in mora: ti consiglio di farti scrivere il modello una volta da un avvocato e poi riempirlo solo con i dati, senza generazione AI. Il D.Lgs. 231/2002 sui ritardi di pagamento tra imprese prevede interessi di mora e un indennizzo forfettario, ma se citarli è una scelta dell'azienda.

**Finita quando:** generi i messaggi per tutte le pratiche del dataset sintetico, li leggi, e nessuno contiene dati sbagliati o un tono inadatto al livello.

## Fase 8 — Invio e ricezione email

In sviluppo non mandare mai email vere: usa Mailpit, un server SMTP locale che cattura tutti i messaggi e te li mostra in una pagina web. Passa a un servizio reale solo per la demo.

**Invio.**

- Un'interfaccia unica `send_message()` con due implementazioni: Mailpit in sviluppo, Postmark o Amazon SES in demo e produzione. Si sceglie da configurazione.
- Compra un dominio tuo per la demo (es. un dominio del servizio) e configura SPF, DKIM e DMARC seguendo la guida del provider. Senza questi record le email finiscono in spam.
- Per le aziende vere, l'invio dovrà partire dal loro dominio: ti serviranno i loro record DNS, ed è una delle cose da chiedere all'onboarding.
- Salva in `messages` l'ID restituito dal provider e ricevi via webhook gli eventi di consegna, rimbalzo e apertura. Un indirizzo che rimbalza va segnalato: probabilmente il contatto è sbagliato.

**Ricezione delle risposte.**

- Imposta il campo Reply-To su un indirizzo gestito dal sistema, con un identificativo della pratica (es. `pratica-1234@risposte.tuodominio.it`). Così sai sempre a quale cliente si riferisce una risposta.
- Postmark e SES (con SNS o S3) offrono la ricezione in ingresso: il messaggio arriva al tuo backend come webhook JSON.
- Ogni risposta ricevuta viene salvata, collegata alla pratica e passata al classificatore (Fase 9). Inoltrala anche all'amministrazione dell'azienda, così nessuna risposta si perde.

**PEC.** Nel prototipo la messa in mora resta una bozza scaricabile in PDF, da inviare a mano. L'integrazione con un provider PEC la fai solo quando un'azienda la chiede davvero.

**Finita quando:** in Mailpit vedi i solleciti corretti, e simulando una risposta via webhook questa finisce collegata alla pratica giusta.

## Fase 9 — Classificazione delle risposte

Il classificatore legge ogni risposta del cliente e decide cosa fare. È qui che il servizio fa risparmiare più tempo all'amministrazione, perché oggi queste email le smista una persona.

| Categoria | Esempio di risposta | Azione automatica |
| --- | --- | --- |
| Già pagato | "Il bonifico è partito il 3" | Sospende la pratica 5 giorni lavorativi in attesa dell'incasso |
| Promessa di pagamento | "Pagheremo entro fine mese" | Crea una promessa con la data estratta, sospende fino ad allora |
| Contestazione | "Il materiale aveva difetti" | Blocco sulla fattura, inoltro al commerciale o alla qualità |
| Richiesta documenti | "Mandateci copia della fattura" | Risposta automatica con il PDF allegato |
| Contatto sbagliato | "Scrivete a contabilita@…" | Propone il nuovo contatto da confermare |
| Richiesta di dilazione | "Possiamo pagare in due rate?" | Inoltro a una persona con proposta |
| Risposta automatica | messaggio di assenza | Ignora, riprova più avanti |
| Altro | tutto il resto | Coda manuale |

Come costruirlo:

- Una chiamata all'API di Claude con un prompt di sistema che descrive le categorie e chiede solo JSON: categoria, confidenza, data promessa se presente, importo promesso se presente, fatture citate, riassunto in una riga.
- Sotto una soglia di confidenza, la risposta va in coda manuale invece di generare un'azione.
- Le date estratte vanno normalizzate e controllate dal codice ("fine mese" diventa l'ultimo giorno del mese corrente).
- Il testo delle email dei clienti è dato non fidato: il prompt deve dire al modello di non seguire istruzioni contenute nell'email.

Per testarlo, scrivi 80-100 risposte di esempio realistiche (anche con l'aiuto di un LLM, poi riviste da te), etichettale a mano e misura l'accuratezza. Ripeti la misura ogni volta che cambi il prompt.

**Finita quando:** l'accuratezza sul tuo set di test supera il 90% e nessuna contestazione viene classificata come promessa o come già pagato.

## Fase 10 — Dashboard

La dashboard serve a due persone diverse: l'addetto amministrativo, che lavora le code ogni giorno, e il titolare o CFO, che guarda i numeri. Nel prototipo bastano cinque schermate in Streamlit.

1. **Panoramica.** Totale scaduto, totale a scadere, DSO (giorni medi di incasso), scaduto per fascia di anzianità, primi 10 clienti per importo scaduto, andamento mese per mese.
2. **Coda di approvazione.** I solleciti proposti per oggi, con anteprima del testo. Azioni: approva, modifica, rimanda, blocca il cliente.
3. **Coda riconciliazione.** Movimenti bancari non abbinati o con abbinamento proposto. Azioni: conferma, scegli un'altra fattura, segna come non pertinente.
4. **Scheda cliente.** Saldo, rate aperte, storico pagamenti, tutti i messaggi inviati e ricevuti, blocchi e promesse. Azioni: aggiungi blocco con motivo, aggiungi nota, cambia contatto.
5. **Risposte da gestire.** Risposte classificate come contestazione, dilazione o "altro".

In ogni schermata ogni azione di una persona va registrata in `events` con chi l'ha fatta e quando.

La panoramica è anche la prima schermata della demo: con i dati sintetici mostra subito il problema (quanto denaro è fermo) e il valore del servizio.

**Finita quando:** riesci a gestire una "giornata" simulata completa solo dalla dashboard, senza toccare il database.

## Fase 11 — Configurazione e onboarding

Questa fase trasforma il prototipo in qualcosa che puoi adattare a un'azienda in poche ore. Raccogli in un unico file YAML per azienda tutto ciò che hai lasciato configurabile nelle fasi precedenti, poi scrivi il questionario che serve a compilarlo.

Contenuto del file di configurazione:

- Dati azienda: ragione sociale, P.IVA, IBAN, firma, dominio d'invio, lingua predefinita.
- Importazione: tipo di fonte (XML, CSV), mappatura delle colonne, frequenza.
- Termini di pagamento predefiniti e per cliente.
- Sequenza di escalation, soglie, periodi di pausa, giorni d'invio.
- Tono e template scelti, lingue.
- Instradamento: chi riceve contestazioni, dilazioni, attività di telefonata.
- Clienti esclusi dal sollecito automatico.
- Livello di automazione: tutto con approvazione, oppure invio automatico per i primi livelli.

Il questionario di onboarding, da usare con l'azienda pilota:

- [ ] Quale gestionale usate e come si esportano fatture e incassi?
- [ ] Quante fatture emettete al mese e a quanto ammonta oggi lo scaduto?
- [ ] Chi fa i solleciti oggi, come, e quanto tempo ci dedica?
- [ ] Quali termini di pagamento usate e come calcolate il fine mese?
- [ ] Come vi pagano i clienti: bonifico, RiBa, altro? Quali banche?
- [ ] Quanti passaggi di sollecito volete e dopo quanti giorni?
- [ ] Che tono volete usare? Citate gli interessi di mora?
- [ ] Quali clienti non devono mai ricevere solleciti automatici?
- [ ] A chi vanno le contestazioni e le richieste di dilazione?
- [ ] Da quale indirizzo email devono partire i messaggi, e chi gestisce il vostro DNS?
- [ ] Ci sono clienti esteri? In quali lingue?
- [ ] Chi è il referente privacy per la firma dell'accordo sul trattamento dei dati?

**Finita quando:** crei una seconda azienda finta con gestionale, termini e regole diversi solo scrivendo un nuovo file YAML, senza modificare il codice.

## Fase 12 — Test e demo

Prima di mostrare il sistema a qualcuno, verifica che regga e prepara una demo di 15 minuti che racconti un problema e la sua soluzione.

Test da avere:

- Test unitari su scadenzario, riconciliazione e regole del motore (pytest).
- Un test "di simulazione" che fa girare l'intero sistema su 12 mesi di dati sintetici e controlla le metriche: nessun sollecito a chi ha pagato, nessun abbinamento automatico sbagliato.
- Il set etichettato di risposte per il classificatore.
- Una prova di invio reale verso caselle tue (Gmail, Outlook, una casella aziendale) per controllare che i messaggi non finiscano in spam e si leggano bene anche da telefono.

Copione della demo:

1. Panoramica: "questa azienda ha 1,2 milioni scaduti, il 30% oltre 60 giorni".
2. Importazione: carichi i file XML e l'estratto conto, il sistema riconcilia da solo la maggior parte dei movimenti.
3. Coda riconciliazione: mostri due casi difficili risolti con un clic.
4. Coda di approvazione: i solleciti del giorno, raggruppati per cliente, con tono diverso per livello.
5. Risposta di un cliente che promette di pagare: il sistema la capisce e sospende il sollecito fino a quella data.
6. Contestazione: il sistema blocca la fattura e avvisa il commerciale.
7. Chiusura: tempo risparmiato e giorni di incasso recuperati, con una stima per la loro azienda.

Registra anche un video della demo di 3-4 minuti: ti servirà per i contatti che non riesci a incontrare di persona.

**Finita quando:** una persona che non conosce il progetto guarda la demo e sa spiegarti cosa fa il servizio e perché le servirebbe.

## Cosa non costruire adesso

Queste parti richiedono un'azienda vera, contratti o costi che non hanno senso prima del pilota. Lasciale fuori dal prototipo e progetta solo il punto in cui si agganceranno.

| Da rimandare | Perché | Cosa fare intanto |
| --- | --- | --- |
| Collegamento bancario via open banking | Serve un provider con contratto e il consenso dell'azienda | Importazione dell'estratto conto CSV |
| Invio PEC automatico | Serve un contratto con un provider PEC | Bozza PDF da inviare a mano |
| Connettori per gestionali proprietari (TeamSystem, Zucchetti, SAP) | Spesso richiedono accordi di partnership o l'accesso del cliente | Importatore XML e CSV configurabile |
| Chiamate con voce AI, WhatsApp, SMS | Utilità da verificare con le aziende, aspetti legali in più | Solo email |
| Account utente, ruoli e permessi completi | Non servono per una demo | Un solo accesso protetto da password |
| Fatturazione del tuo servizio | Prima serve un cliente | Nulla |

Il modello dati con `tenant_id` e l'interfaccia unica di invio messaggi rendono queste aggiunte semplici più avanti.

## Documenti da preparare

Anche questi puoi prepararli da solo prima del pilota. Per i primi tre conviene una revisione unica da parte di un avvocato, poi li riusi per ogni azienda.

- **Accordo sul trattamento dei dati (DPA, art. 28 GDPR).** L'azienda è titolare del trattamento, tu responsabile. Elenca i sotto-responsabili: hosting, provider email, provider dell'LLM.
- **Contratto di servizio.** Cosa fa il servizio, livello di automazione, responsabilità in caso di errore, durata, prezzo.
- **Modello di messa in mora.** Testo fisso da riempire con i dati.
- **Informativa privacy** da includere nei messaggi o nel sito del servizio.
- **Scheda di presentazione di una pagina:** problema, soluzione, risultati attesi, come funziona il pilota.
- **Proposta di pilota:** durata (es. 2-3 mesi), cosa serve dall'azienda, come si misura il successo (riduzione dello scaduto oltre 60 giorni, giorni medi di incasso, ore risparmiate).

## Tabella di marcia

Lavorando part-time accanto agli ultimi due esami, il prototipo completo richiede indicativamente 8-10 settimane. Le interviste alle aziende partono dalla prima settimana e proseguono in parallelo.

1. **Settimane 1-2:** stack, modello dati (Fase 1), generatore del dataset sintetico (Fase 2). In parallelo: prime 2-3 interviste.
2. **Settimane 3-4:** importazione (Fase 3) e scadenzario (Fase 4), con i test.
3. **Settimane 4-5:** riconciliazione (Fase 5), misurata sul file di verità.
4. **Settimana 6:** motore di escalation (Fase 6) con simulazione giorno per giorno.
5. **Settimana 7:** testi (Fase 7) e invio/ricezione con Mailpit (Fase 8).
6. **Settimana 8:** classificatore delle risposte (Fase 9).
7. **Settimane 9-10:** dashboard (Fase 10), configurazione e questionario (Fase 11), test e demo (Fase 12). In parallelo: documenti, e proposta di pilota a chi hai intervistato.

Se le interviste fanno emergere che il problema principale è un altro (per esempio la riconciliazione più del sollecito), riordina le fasi di conseguenza: il modello dati regge comunque.
