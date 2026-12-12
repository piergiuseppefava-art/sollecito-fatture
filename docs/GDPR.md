# Dati personali (GDPR): lista di controllo per il pilota

Questa è una lista di controllo tecnica e organizzativa, non un parere legale. Prima di caricare
dati reali va rivista con l'azienda del pilota e, se serve, con un consulente privacy.

## Chi fa cosa

- **L'azienda del pilota è titolare** dei dati dei propri clienti: decide perché e per quanto
  tempo si trattano.
- **Chi fornisce Sollecito è responsabile del trattamento** (art. 28): serve un contratto di
  nomina (DPA) tra azienda e fornitore, con l'elenco dei sub-responsabili qui sotto.
- **Sub-responsabili** (vanno elencati nel DPA e l'azienda deve approvarli):
  - **Anthropic** (API di Claude): riceve il testo delle risposte dei clienti per classificarle,
    solo se `replies.enabled` è acceso. Prima dell'invio il codice toglie il nostro messaggio
    citato, la firma e gli avvisi legali, e maschera IBAN e numeri lunghi. Nomi, indirizzi email
    e altri dati scritti dal cliente nel testo possono comunque arrivare. Da verificare nei
    termini di Anthropic: DPA, per quanto tempo l'API conserva i dati, trasferimento fuori UE
    (clausole contrattuali standard).
  - **Servizio di posta** (Amazon SES o Brevo, `messaging.delivery`): invia i solleciti e
    conserva i registri di consegna.
  - **Hosting** del server e del database: da scegliere, in UE.
- **In sviluppo e nella demo** si usano solo dati sintetici e Mailpit locale: nessun dato reale
  esce dal computer.

## Quali dati personali ci sono

| Dove | Dati personali | Note |
| --- | --- | --- |
| Anagrafica clienti | ditte individuali e professionisti (nome, P.IVA, indirizzo) | le società non sono persone fisiche, i loro referenti sì |
| Referenti (`contacts`) | nome, email e telefono delle persone dell'amministrazione | servono finché dura il rapporto |
| Fatture (XML archiviati in `data/archivio`) | dati delle ditte individuali | conservazione di legge: 10 anni (art. 2220 c.c.), non si anonimizzano |
| Movimenti bancari | ordinante, IBAN e causale, a volte di persone fisiche | |
| Messaggi (`messages`) | testi, oggetti e indirizzi delle email inviate e ricevute, riassunto della classificazione | si anonimizzano dopo il periodo scelto (sotto) |
| Registro (`events`) | chi ha fatto cosa; alcune descrizioni contengono indirizzi email | in sola aggiunta per sicurezza: vedi «Decisioni aperte» |
| Utenti dell'interfaccia | nome, email e accessi delle persone dell'azienda | |
| Accessi sbagliati (`login_attempts`) | impronta SHA-256 di IP ed email di chi sbaglia l'accesso | dati ridotti al minimo, tenuti un'ora: l'impronta senza segreto si inverte provando i valori possibili, quindi resta un dato personale |

## Log

I log (`app/logs.py`) servono a capire cosa ha fatto il sistema, non chi ha scritto cosa:
**nessun dato personale**. In produzione sono in JSON (`SOLLECITO_LOG=json`), una riga per
evento.

- **Contengono:** ora (UTC), livello, modulo, messaggio; per la giornata l'azienda (slug), il
  passo, i conteggi e la durata; per le richieste web metodo, percorso, esito e durata. I
  percorsi contengono al massimo numeri interni (`/clienti/123`), non nomi.
- **Non contengono:** indirizzi email, testi e oggetti dei messaggi e delle risposte, IBAN,
  query string delle richieste (contengono le ricerche, quindi nomi di clienti, e il token del
  webhook), indirizzi IP, browser, parametri delle query SQL (`hide_parameters`).
- **Come:** la regola è non passarli mai ai log. Come rete di sicurezza, email e IBAN si
  coprono anche nei messaggi e nelle eccezioni (`[email]`, `[iban]`), e dei campi aggiuntivi
  passano solo quelli di un elenco fisso. Un testo libero (per esempio una risposta copiata
  in un messaggio d'errore) non si può riconoscere: per questo il nostro codice non mette mai
  testi dei clienti nei messaggi delle eccezioni. Le librerie esterne scrivono solo da
  WARNING in su (a INFO scrivono gli URL interi). Un test fa una giornata con un sollecito
  inviato e una risposta classificata e controlla che nei log non ci siano né l'indirizzo, né
  il testo della risposta, né l'IBAN.
- **Dove e per quanto:** escono dai container verso journald della VM (driver `journald` di
  Docker) e si tengono **30 giorni** (`MaxRetentionSec=30day`, docs/DEPLOY.md). Li legge solo
  chi amministra la VM.
- **Limite:** gli errori del database possono contenere un valore nel messaggio del server
  (per esempio un vincolo violato). Email e IBAN vengono coperti; altri valori (un nome in un
  campo troppo lungo) no. È raro e resta nei 30 giorni.

## Già fatto nel prototipo

- Accesso con password (scrypt), sessioni con scadenza, tre ruoli; la sola lettura non può
  cambiare nulla (punto 2 della sicurezza).
- Ogni azienda vede solo i propri dati, anche nel database (row level security, punto 4).
- Il database chiede la password; l'app usa un utente che non può cambiare la struttura né
  cancellare il registro (punto 4).
- Indirizzi di risposta non indovinabili e risposte di estranei senza effetti (punto 3).
- Il testo dei clienti è trattato come dato non fidato e mostrato come testo semplice.
- Segreti solo in `.env`, mai nel repository; nessun dato reale nel repository.
- **Conservazione dei messaggi:** `privacy.messages_retention_months` nel file dell'azienda;
  `uv run python -m app.privacy.cli anonimizza --tenant SLUG [--esegui]` cancella testi, oggetti,
  la parte personale degli indirizzi e il riassunto dei messaggi più vecchi. Restano date,
  categoria, fatture e importi promessi, che servono a ricostruire il credito. Le pratiche
  aperte restano intere. Senza `--esegui` il comando dice solo cosa farebbe. Ogni passata lascia
  un evento nel registro, senza dati personali.

## Da fare prima del pilota

1. **DPA** firmato tra azienda e fornitore, con l'elenco dei sub-responsabili.
2. **Base giuridica e informativa:** per il recupero crediti di solito è l'esecuzione del
   contratto o il legittimo interesse; l'azienda lo conferma e aggiorna l'informativa ai propri
   clienti (anche il fatto che le risposte sono lette con l'aiuto di un'AI).
3. **Registro dei trattamenti** (art. 30): l'azienda aggiunge questo trattamento al proprio; il
   fornitore tiene il registro come responsabile.
4. **Periodo di conservazione** dei messaggi, deciso con l'azienda e scritto nel suo file
   (lorvani, l'azienda finta, ha 24 mesi). Va lanciato `anonimizza` con regolarità, per esempio
   una volta al mese da cron.
5. **Hosting in UE** con disco e backup cifrati (cifratura a riposo), HTTPS (punto 5), accesso
   al server solo con chiave.
6. **Backup:** fatto nel codice: ogni notte (03:30) database e file importati, tenuti 14 giorni
   sulla VM, con uno script che ripristina su un database vuoto e verifica il risultato
   (`scripts/ops/`, docs/DEPLOY.md). Un messaggio anonimizzato sparisce dai backup entro 14
   giorni, quando scade l'ultimo che lo contiene. Da fare prima dei dati reali: una copia
   fuori sede e cifrata (con chiave tenuta separata dal server), e una prova di ripristino
   da quella copia.
7. **Violazioni di dati:** chi avvisa chi, entro 72 ore (art. 33). Il fornitore avvisa l'azienda
   senza ritardo.
8. **Diritti degli interessati** (accesso, rettifica, cancellazione di un referente): oggi si
   fanno a mano (anagrafica dal gestionale, referenti dall'interfaccia). Va scritta la procedura.
9. **Chiave dell'API di Claude** intestata al fornitore e usata solo per questa azienda, oppure
   classificazione spenta (`replies.enabled: false`) finché il DPA con Anthropic non è a posto.

## Decisioni aperte

- **Registro `events`:** è in sola aggiunta (un trigger impedisce modifiche e cancellazioni) ed
  è la prova di chi ha fatto cosa. Alcune descrizioni contengono indirizzi email: per esempio
  «inoltrata a ...» e «mittente ... non tra i referenti». Si può accettarlo come registro di
  sicurezza con una conservazione propria, oppure scrivere da subito solo identificativi invece
  degli indirizzi. Da decidere prima del pilota.
- **Fine del rapporto:** quando l'azienda smette di usare il servizio, si esportano i suoi dati
  e si cancellano dal database e dai backup entro un termine da scrivere nel DPA.
