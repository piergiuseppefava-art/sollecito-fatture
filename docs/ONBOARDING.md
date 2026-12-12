# Onboarding di un'azienda

Tutto ciò che cambia da un'azienda all'altra sta in un file: `config/tenants/<slug>.yaml`
(più, se l'azienda vuole testi suoi, `config/tenants/<slug>/templates/<lingua>.yaml`).
Questo documento serve a compilarlo: il questionario da fare all'azienda, che cosa farsi
dare, e come verificare il risultato. Il modello commentato è `config/esempi/modello.yaml`;
due esempi completi sono `lorvani.yaml` (XML FatturaPA, due banche, cinque passi) e
`valbruna.yaml` (solo CSV del gestionale, una banca, tre passi).

## Procedura

1. **Intervista** (un'ora) con chi fa oggi i solleciti, seguendo il questionario qui sotto.
2. **File di prova**: un mese di fatture, l'anagrafica clienti, due o tre mesi di estratto conto.
   Dati reali: prima va firmato l'accordo sul trattamento dei dati (domanda 12).
3. **Configurazione**: copiare `config/esempi/modello.yaml` in `config/tenants/<slug>.yaml` e
   compilarlo.
4. **Verifica del file**: `uv run python -m app.config valida <slug>`. Una chiave scritta male è
   un errore (con il suggerimento della chiave giusta). Il riepilogo stampato dice in chiaro che
   cosa farà il sistema: va riletto con l'azienda, soprattutto termini, scala dei solleciti e
   la sezione "Da guardare".
5. **Importazione di prova**: `uv run python -m app.importers.cli dataset --tenant <slug> <cartella>`
   e lettura del report delle anomalie (vedi "Che cosa guardare dopo la prima importazione").
6. **Simulazione**: `uv run python -m app.dunning.cli simula --tenant <slug> --dal ... --al ...`
   (senza `--commit` non salva nulla) per vedere quanti solleciti sarebbero partiti e a chi.
7. **Primo mese**: `dunning.approval_mode: all`, così ogni messaggio passa da una persona.
   Con l'invio reale (`messaging.delivery.provider: brevo`) è automatico: le protezioni del
   primo periodo (approvazione di tutto e solo gli indirizzi di `allowlist`) restano finché non
   si scrive `safeguards: false` nel file; dopo un mese `valida` lo ricorda.
8. **Invio reale**: account Brevo dell'azienda, record DNS (guida più sotto, da mandare
   all'azienda), chiavi nel .env del server, **IP fisso del server autorizzato nell'account
   Brevo dell'azienda** (nota più sotto), controllo con
   `uv run python -m app.config valida <slug> --dns`.

## Questionario

Per ogni domanda: perché serve, che cosa farsi dare, dove va la risposta.

### 1. Quale gestionale usate e come si esportano fatture e incassi?

- Serve a scegliere la fonte: gli XML FatturaPA (uguali per tutti, già con rate e scadenze)
  oppure lo scadenzario esportato dal gestionale in CSV.
- Farsi dare: 20-30 XML (anche `.p7m`) oppure l'esportazione dello scadenzario con una riga
  per rata; l'anagrafica clienti con codice, P.IVA, email dell'amministrazione, codice di
  pagamento; un esempio di numero fattura e di nota di credito.
- Dove va: `imports.source`, `imports.fatturapa`, `imports.invoices_csv`,
  `imports.customers_csv` (colonne, separatore, codifica, formato di date e importi),
  `imports.frequency`, `numbering`.
- Attenzione: Excel non è ancora letto (va esportato in CSV); se manca l'email
  dell'amministrazione il sollecito viene proposto ma resta da completare a mano.

### 2. Quante fatture emettete al mese e a quanto ammonta oggi lo scaduto?

- Serve a capire i volumi (code di lavoro, costo dell'API) e ad avere il numero di partenza
  con cui confrontare i risultati. Non va nel file.
- Dopo l'importazione: `uv run python -m app.receivables.cli scadenzario --tenant <slug>`
  deve dare uno scaduto vicino a quello dichiarato; se è molto diverso, mancano incassi o
  le scadenze sono calcolate in un altro modo (domanda 4).

### 3. Chi fa i solleciti oggi, come, e quanto tempo ci dedica?

- Serve a decidere chi approva, chi telefona e chi riceve le copie; il tempo dedicato oggi è
  il termine di paragone per la demo.
- Dove va: `routing.roles` (ruolo, nome, email), `dunning.escalation[].assign_to` per le
  attività, `messaging.forward_replies_to` per la copia delle risposte;
  `messaging.inbound_authserv_id` è l'identificativo del servizio che riceve le risposte
  (per Amazon SES `amazonses.com`), per verificarne il mittente in produzione. **Requisito:**
  quel server deve aggiungere sempre la sua intestazione Authentication-Results e cancellare
  quelle con lo stesso identificativo arrivate da fuori; se non lo fa (va verificato con il
  servizio), un'intestazione falsa in cima all'email passerebbe il controllo: in quel caso
  lasciare vuoto il campo e passare i verdetti `spf`, `dkim`, `dmarc` nel webhook JSON.

### 4. Quali termini di pagamento usate e come calcolate il fine mese?

- È la domanda su cui si sbaglia più facilmente: una fattura del 31 gennaio a "30 giorni fine
  mese" scade il 31 marzo con una convenzione e il 28 febbraio con l'altra.
- Farsi dare: l'elenco dei codici di pagamento del gestionale con la descrizione; tre fatture
  di fine mese con la scadenza calcolata dal gestionale; se agosto e dicembre sono "esclusi" e
  a che giorno slittano; i clienti con condizioni particolari.
- Dove va: `payment_terms` (codice → termini e modalità), `payment_terms_overrides`,
  `scheduling.end_of_month`, `scheduling.excluded_months`, `scheduling.excluded_shift_day`,
  `scheduling.default_terms`.
- Verifica: il riepilogo di `valida` mostra per ogni codice la scadenza di una fattura del
  31/01; il report dell'importazione segnala `scadenza_xml_diversa_dai_termini` quando il
  calcolo non coincide con la scadenza scritta nel documento.

### 5. Come vi pagano i clienti: bonifico, RiBa, altro? Quali banche?

- Farsi dare: un estratto conto esportato dall'home banking di ogni banca (CSV), con almeno
  una RiBa accreditata e, se possibile, una insoluta; quali conti ricevono i bonifici e quali
  le RiBa.
- Dove va: `bank_accounts`, `imports.bank_statement_csv` (colonne; importo in due colonne
  Dare/Avere oppure in una con il segno; nome del file di ogni conto),
  `reconciliation.operation_categories` (come quella banca chiama accrediti RiBa, insoluti,
  spese, giroconti), `reconciliation.riba_effect_pattern`. La tolleranza
  (`reconciliation.amount_tolerance`) non si chiede: è una taratura nostra (vedi "Tarature").
- Attenzione: assegni e contanti non hanno un movimento riconoscibile; vanno abbinati a mano.
- Formato: se la banca fornisce il camt.053 (XML ISO 20022) è il migliore: conto, saldi e
  data «aggiornato al» sono nel file, anche nei giorni senza movimenti. Un conto si importa
  in un solo formato per periodo: lo stesso giorno già importato in un altro formato è
  rifiutato (i movimenti risulterebbero doppi).
- Estratto ogni giorno: senza l'estratto aggiornato di un conto il sistema non sollecita e non
  invia nulla. Chiedere come arriverà ogni giorno e con quale nome: la data nel nome del file
  (`..._2026-09-07.csv` o `..._20260907.csv`) dice fin dove arriva anche se quel giorno non ci
  sono movimenti; altrimenti vale l'ultima data contabile, o la si indica all'importazione.
  Un conto che non riceve pagamenti dei clienti si segna `statement_required: false`.
- Ri.Ba.: si sollecitano solo dopo l'insoluto comunicato dalla banca. Chiedere in quanti
  giorni arriva di solito l'esito: oltre `dunning.riba_outcome_days` (predefinito 10) una
  Ri.Ba. senza esito compare nella pagina Oggi, tra le cose da sistemare.

### 6. Quanti passaggi di sollecito volete e dopo quanti giorni?

- Dove va: `dunning.escalation` (un elemento per passo: giorni, canale, modello, attività),
  `dunning.reminder` (preavviso prima della scadenza), `dunning.min_amount_eur`,
  `dunning.send_days`, `dunning.quiet_periods`, `dunning.partial_payment`,
  `messaging.send_window` (ore in cui si invia, predefinito 08:00-18:00: «A che ora è
  meglio che i clienti ricevano i solleciti?»).
- Consiglio: il primo passo non prima di 8-10 giorni dalla scadenza. I pagamenti puntuali
  arrivano fino a una settimana dopo (fine settimana, ponti) e l'estratto conto si vede il
  giorno dopo: con 7 giorni, sui dati di prova, il promemoria incrociava il pagamento.
- Residui piccoli: «Sotto quale cifra una rata rimasta aperta di pochi euro non va
  sollecitata?» → `dunning.min_installment_residual_eur` (default 25 €). Sono quasi sempre
  spese trattenute dalla banca del cliente (quelle estere arrivano a 15-20 €). Il residuo resta
  nello scadenzario: chiuderlo come abbuono è una decisione contabile dell'azienda, che il
  sistema non prende (vedi "Che cosa il file non può cambiare").
- Livello di automazione: `dunning.approval_mode: all` (una persona approva tutto) oppure
  `per_level` con `requires_approval: false` sui primi passi. La messa in mora (canale `pec`)
  non parte mai da sola.

### 7. Che tono volete usare? Citate gli interessi di mora?

- Farsi dare: due solleciti veri inviati di recente (il primo e uno "fermo").
- Dove va: i modelli per passo (`template` in `dunning.escalation`); testi propri in
  `config/tenants/<slug>/templates/it.yaml`, sostituendo solo le voci che cambiano (saluto,
  aperture, chiusura, firma). Importi, date, fatture e IBAN li scrive sempre il codice.
- Interessi di mora: oggi la risposta si registra soltanto (`messaging.late_interest`); il
  calcolo secondo il D.Lgs. 231/2002 non è ancora nel sistema. La messa in mora è una bozza da
  far validare a un avvocato.

### 8. Quali clienti non devono mai ricevere solleciti automatici?

- Tipicamente: società del gruppo, clienti con un accordo in corso, clienti seguiti dalla
  direzione, enti pubblici.
- Dove va: `dunning.excluded_customers` (codice gestionale: motivo). Il motore non propone
  nulla per loro e la scheda del cliente lo dice. Per una sospensione temporanea si usa
  invece un blocco dalla dashboard.

### 9. A chi vanno le contestazioni e le richieste di dilazione?

- Dove va: `routing.disputes` (oltre al commerciale del cliente, preso dall'anagrafica) e
  `routing.extensions`; i ruoli sono quelli di `routing.roles`.
- Che cosa succede: una contestazione blocca il sollecito delle fatture citate finché una
  persona non lo sblocca; una richiesta di dilazione lo sospende per qualche giorno
  (`replies.extension_days`) e arriva a chi deve decidere.

### 10. Da quale indirizzo devono partire i messaggi, e chi gestisce il vostro DNS?

- Dove va: `messaging.from_name`, `messaging.from_address`, `messaging.reply_to` (un
  sottodominio dedicato alle risposte, es. `{ref}@risposte.azienda.it`).
- Dove va (invio reale): `messaging.delivery` (servizio, account, data di partenza, indirizzi
  ammessi nel primo periodo).
- Fuori dal file: un account Brevo intestato all'azienda (uno per azienda, mai condiviso), i
  record DNS della guida «Dominio e mittente» qui sotto, le chiavi nel .env del server
  (`BREVO_<SLUG>_SMTP_LOGIN`, `..._SMTP_KEY`, `..._API_KEY`). Chiedere: chi gestisce il DNS
  (fornitore del dominio, web agency, informatico), chi ha le credenziali del pannello, se il
  dominio ha già SPF e DMARC (per esempio per Microsoft 365 o Google Workspace). Chi
  amministra l'account Brevo (serve per autorizzare l'IP del nostro server).
- In sviluppo non parte nessuna email reale: solo Mailpit.

### 11. Ci sono clienti esteri? In quali lingue?

- Dove va: `messaging.languages_by_country`, `messaging.foreign_language`,
  `messaging.customer_languages` (eccezioni per cliente).
- Oggi ci sono i modelli in italiano e in inglese. La messa in mora ai clienti esteri non ha
  la PEC: serve un altro canale, da decidere con l'azienda.

### 12. Chi è il referente privacy per la firma dell'accordo sul trattamento dei dati?

- Non va nel file, ma viene prima di tutto il resto: senza accordo (art. 28 GDPR) non si
  caricano dati reali.
- Da prevedere nell'accordo: referenti dei clienti e testo delle email; invio all'API di
  Claude delle risposte dei clienti (`replies.enabled`) e, se accesi, delle causali
  (`reconciliation.llm`); tempi di conservazione; hosting in UE.

## Dominio e mittente: la guida da mandare all'azienda

Testo da inviare a chi gestisce il dominio dell'azienda, insieme ai valori che il pannello di
Brevo genera per l'account (pagina «Mittenti, domini e IP» → «Domini» → «Autentica»). I valori
cambiano da account ad account: non vanno copiati da questa guida.

> **Perché serve.** I solleciti partiranno dal vostro indirizzo (per esempio
> amministrazione@vostrazienda.it), ma li consegnerà un servizio specializzato, Brevo. Perché
> Gmail, Outlook, Libero e gli altri non li considerino falsi o spam, dovete dichiarare nel
> vostro dominio che Brevo è autorizzato a scrivere a vostro nome. Si fa una volta sola, in
> circa 20 minuti, e non tocca né il vostro sito né la vostra posta.
>
> **Chi lo fa.** Chi gestisce il vostro dominio: il fornitore (Aruba, Register.it, OVH, GoDaddy…),
> la vostra web agency o il vostro informatico. Servono le credenziali del pannello del dominio.
>
> **Cosa fare.**
> 1. Accedete al pannello del vostro fornitore e aprite la sezione del dominio chiamata «DNS»,
>    «Gestione DNS» o «Gestione zona».
> 2. Aggiungete le righe che vi mandiamo, una per una. Ogni riga ha tre cose: il **tipo** (TXT,
>    CNAME o MX), il **nome** (a volte chiamato «host»: per esempio `_dmarc` o `risposte`; se è
>    vuoto o c'è `@` vuol dire il dominio stesso) e il **valore** da copiare esattamente,
>    senza spazi in più.
> 3. **Non cancellate e non modificate le righe che ci sono già.** Unica eccezione: se esiste già
>    una riga di tipo TXT che comincia con `v=DMARC1` o con `v=spf1`, non aggiungetene un'altra
>    uguale: diteci cosa c'è scritto e vi diciamo noi come procedere.
> 4. Salvate e avvisateci. Le modifiche impiegano da pochi minuti a 24 ore (raramente 48) per
>    diventare visibili: il controllo lo facciamo noi e vi confermiamo.
>
> **Cosa sono le righe, in breve.**
> - **Codice Brevo** (TXT sul dominio, comincia con `brevo-code:`): dimostra che il dominio è
>   vostro.
> - **DKIM** (due CNAME, `brevo1._domainkey` e `brevo2._domainkey`): una firma digitale su ogni
>   messaggio; dimostra che viene davvero da voi e non è stato alterato.
> - **DMARC** (TXT su `_dmarc`, comincia con `v=DMARC1`): dice a chi riceve cosa fare con le
>   email false a vostro nome. Partiamo con `p=none`, «solo osservazione», che non blocca nulla;
>   dopo qualche settimana di invii regolari vi proporremo di renderlo più severo.
> - **Risposte** (MX sul nome `risposte`): fa arrivare a noi le risposte dei clienti ai
>   solleciti, su un indirizzo dedicato come pratica-123-a1b2c3d4e5@risposte.vostrazienda.it. La vostra
>   posta normale non cambia.
> - **SPF**: per Brevo non serve. Se ne avete già uno (per esempio per Microsoft 365) resta com'è.
>
> **Se qualcosa non torna.** Se il pannello non accetta un valore perché troppo lungo, o se un
> nome viene completato da solo con il vostro dominio (diventando
> `_dmarc.vostrazienda.it.vostrazienda.it`), scriveteci: sono i due errori più comuni e si
> risolvono in un minuto.
>
> **Se il dominio è su Cloudflare.** Le due righe CNAME (`brevo1._domainkey` e
> `brevo2._domainkey`) vanno salvate con «Stato proxy» su **«Solo DNS»** (nuvoletta grigia), non
> «Con proxy» (arancione), che Cloudflare propone da solo: con il proxy la firma non funziona.

Note per noi:
- Brevo può anche scrivere i record da solo se l'azienda collega il suo fornitore di dominio
  (procedura guidata nel pannello): comoda, ma richiede che l'azienda dia l'accesso a Brevo.
- Il controllo: `uv run python -m app.config valida <slug> --dns` (codice Brevo, DKIM, un solo
  DMARC, un solo SPF, MX delle risposte verso Brevo, CNAME DKIM dietro il proxy di Cloudflare).
  Poi «Verifica» nel pannello di Brevo.
- **Tracciamento delle aperture nell'account Brevo dell'azienda:** «Transazionale» →
  «Impostazioni» → «Tracciamento», scegliere l'anonimizzazione. Spegnerlo del tutto Brevo lo
  concede solo su richiesta, ai clienti Enterprise; nessuna intestazione SMTP lo spegne per il
  singolo messaggio. L'immagine di tracciamento che Brevo aggiunge all'HTML pesa sul punteggio
  antispam (prova del 26/11/2026, `docs/invio-reale/PROVA_INVIO_REALE.md`).
- **Dominio di ritorno (Return-Path) e «branded subdomain».** Brevo di norma usa un suo
  dominio per il mittente della busta (Return-Path), quindi l'SPF passa per il dominio di Brevo
  e non è allineato al nostro (DMARC passa comunque grazie al DKIM). SpamAssassin lo nota
  (`HEADER_FROM_DIFFERENT_DOMAINS`, −0,25 nella prova del 26/11/2026). Brevo lo risolve con il
  «branded subdomain» della nuova procedura di configurazione del dominio, che secondo il suo
  centro assistenza è in distribuzione graduale e non ancora disponibile per tutti gli account;
  nessuna fonte trovata dice se è legato al piano (gratuito compreso). Come controllare:
  «Mittenti, domini e IP» → «Domini» → il dominio, e vedere se compare l'opzione del
  sottodominio marchiato; altrimenti chiedere al supporto di Brevo. Peso modesto: non è una
  condizione per partire.
- **IP del server autorizzato nell'account Brevo dell'azienda.** Brevo accetta le chiamate
  all'API solo dagli indirizzi IP autorizzati nell'account («Sicurezza» → «IP autorizzati»,
  https://app.brevo.com/security/authorised_ips): da un IP sconosciuto risponde 401
  («unrecognised IP address»), anche con la chiave giusta. L'invio (SMTP) passa lo stesso, ma
  gli esiti di consegna (`messaging.cli esiti`, rimbalzi, segnalazioni di spam) non si leggono
  e chi è stato segnalato come spam non viene bloccato. Perciò: server con **IP fisso**, e
  l'amministratore dell'account dell'azienda lo aggiunge prima della data di partenza (un IP
  per ogni server da cui leggiamo, compreso quello di riserva). Non togliere il blocco per
  comodità: protegge la chiave API se finisse in mani sbagliate. Verificato nella prova reale
  del 26/11/2026: dall'IP di casa, non autorizzato, l'API rispondeva 401.
- MX delle risposte (inbound parsing di Brevo): due righe sul sottodominio delle risposte,
  `inbound1.sendinblue.com` con priorità 10 e `inbound2.sendinblue.com` con priorità 20 (nomi
  ancora `sendinblue.com`). Il sottodominio delle risposte deve essere diverso da quello di
  invio. La ricezione si attiva con un webhook `inbound` creato via API (`POST /v3/webhooks`,
  `type: inbound`, `events: [inboundEmailProcessed]`, `domain` delle risposte, `url` del
  nostro server), che richiede il server in HTTPS (passo 5 del piano dell'invio reale).
  L'MX va messo comunque dall'inizio: senza, l'indirizzo di risposta non esiste nel DNS.
- DMARC: passare a `p=quarantine` solo dopo aver letto qualche settimana di rapporti e
  verificato che anche gli altri servizi che usano il dominio (posta, gestionale, sito) siano
  allineati; altrimenti si bloccano le email dell'azienda stessa.

## Che cosa guardare dopo la prima importazione

- **Report delle anomalie** (lo stampa `dataset`): documenti rifiutati, clienti senza email,
  rate senza scadenza, scadenze diverse dai termini.
- **Scaduto totale** contro quello dichiarato (domanda 2).
- **Coda di riconciliazione** (`uv run python -m app.reconciliation.cli coda --tenant <slug>`):
  se molti incassi finiscono in coda, quasi sempre manca una regola in
  `operation_categories` o la numerazione in `numbering` non è quella vera.
- **Simulazione dei solleciti** su un periodo passato: nessun sollecito a chi aveva pagato.

## Tarature: non chiederle all'azienda

Stanno nel file, ma non sono politiche dell'azienda: l'azienda non saprebbe che cosa
rispondere. Le fissiamo noi con le misure sui dati sintetici e le riguardiamo al pilota sui dati
veri. Si cambiano solo dopo una misura (`synthetic.evaluate_reconciliation`,
`synthetic.evaluate_replies`).

- Riconciliazione: `amount_tolerance` (differenza massima per *proporre*, mai confermare),
  `name_similarity`, `truncated_name_min_length`, `max_combination_items`, `refund_max_days`.
- Classificazione delle risposte: `replies.threshold` e `replies.threshold_external`
  (confidenza minima per agire da soli), `replies.model`, `replies.effort`, `replies.max_calls`.
- Modelli dell'AI (`reconciliation.llm`, `messaging.opening_llm`): modello, sforzo, limiti di chiamate.

## Regole che nessun file cambia

Sono le garanzie del servizio, da presentare come tali: non sono opzioni, e se l'azienda chiede
di toglierle la risposta è no (ne pagherebbe per prima le conseguenze).

- **Nel dubbio non si abbina in automatico.** Un incasso si conferma da solo solo se l'abbinamento
  è unico; altrimenti diventa una proposta per una persona. Niente ricerca di gruppi di rate che
  «tornano per caso» con l'importo.
- **Il pagato si calcola dagli incassi abbinati**, non si scrive a mano; lo stesso vale per lo
  stato delle pratiche.
- **Il sistema non tocca la contabilità:** niente abbuoni o stralci automatici; una fattura emessa
  non si sovrascrive (si rettifica con una nota di credito).
- **Gli importi, le date, le fatture e l'IBAN li scrive il codice**, mai l'AI; ogni messaggio
  viene ricontrollato prima di partire, anche dopo una modifica a mano.
- **La messa in mora non parte mai da sola** e non passa mai dall'AI.
- **Prima di ogni invio si ricontrolla il residuo:** se il cliente ha pagato, il sollecito non parte.
- **Il testo delle email dei clienti è un dato, non un'istruzione.**
- **Tutto resta nel registro eventi**, che non si modifica né si cancella.

## Che cosa il file non può cambiare

Richiedono lavoro sul codice: file Excel, un gestionale che esporta le rate in un formato
non tabellare, lingue oltre a italiano e inglese (servono i modelli), interessi di mora,
abbuoni (chiusura dei residui piccoli, se l'azienda li vuole: opzione da aggiungere),
canali diversi da email e PEC, regole di abbinamento specifiche di un cliente.
