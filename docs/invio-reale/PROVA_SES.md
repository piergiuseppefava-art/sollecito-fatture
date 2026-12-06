# Prova reale dell'invio con Amazon SES

Piano approvato il 26/11/2026 (decisione dell'utente: SES in una regione UE al posto di Brevo
gratuito, che aggiunge un link di disiscrizione e un tracciamento non disattivabili). Brevo
resta disponibile nel codice. Per la prova un solo account AWS; per il pilota **un account AWS
per azienda** (un'organizzazione AWS gratuita può raccoglierli).

Nomi usati dalla prova (li usano anche il file `prova.yaml`, i permessi IAM e il modello
CloudFormation dei passi 2 e 3):

| Cosa | Nome |
|---|---|
| Regione | `eu-south-1` (Milano) |
| Dominio di invio | `prove.synapsesolutions.eu`, mittente `amministrazione@prove.synapsesolutions.eu` |
| MAIL FROM | `bounce.prove.synapsesolutions.eu` |
| Risposte | `risposte.prove.synapsesolutions.eu` |
| Configuration set | `sollecito-prova` |
| Code SQS | `sollecito-prova-esiti`, `sollecito-prova-risposte` |
| Contenitore S3 delle risposte | `sollecito-prova-risposte-<ACCOUNT_ID>`, cartella `risposte/` |
| Utente IAM del programma | `sollecito-prova` |
| DNS | Namecheap («Domain List» → `synapsesolutions.eu` → «Manage» → «Advanced DNS») |

**Dominio cambiato il 1/12/2026:** prima `prove.synapseplus.it.com` (DNS su Cloudflare), ora
`prove.synapsesolutions.eu` (DNS su Namecheap). Account AWS, configuration set, stack degli
esiti, utente IAM e chiavi nel `.env` restano quelli: non dipendono dal dominio.

**Nei campi «Host» di Namecheap** va solo la parte prima di `.synapsesolutions.eu`: Namecheap
aggiunge da sé il resto. SES mostra i nomi completi (`abc._domainkey.prove.synapsesolutions.eu`):
togli `.synapsesolutions.eu` prima di incollarli, altrimenti il nome risulta doppio. TTL
«Automatic».

### Passaggio al nuovo dominio (account AWS già pronto)

1. SES (Milano) → nuova identità `prove.synapsesolutions.eu`: passo 6 qui sotto.
2. Namecheap: i 3 CNAME DKIM e il DMARC (passo 7).
3. MAIL FROM `bounce.prove.synapsesolutions.eu` e i suoi due record (passi 8-9).
4. Attendi che SES mostri «Verified» per l'identità, DKIM «Successful» e MAIL FROM «Successful»
   (di solito minuti, al massimo 72 ore).
5. IAM → «Users» → `sollecito-prova` → «Permissions» → la policy inline → «Edit» → JSON:
   incolla il nuovo [`docs/invio-reale/aws/iam-sollecito-prova.json`](aws/iam-sollecito-prova.json)
   (sostituendo di nuovo `ACCOUNT_ID`). Cambiano solo il mittente ammesso e l'identità.
6. Prova: comandi della sezione 2 con un nuovo `--giro` (i clienti dei giri 1 e 2 sono già
   stati sollecitati).
7. Quando il nuovo dominio funziona: SES → «Identities» → `prove.synapseplus.it.com` →
   «Delete». Su Cloudflare i record di `prove` del vecchio dominio si possono togliere.

## 1. Su AWS (tu)

**Account e sicurezza**
1. Crea l'account; MFA sull'utente principale (root), poi non usarlo più.
2. Un utente amministratore per la console, con MFA.
3. «Billing» → «Budgets»: budget di 5 $/mese con avviso via email.

**Regione**
4. «Account» → «AWS Regions»: abilita **Europe (Milan) eu-south-1** se non è attiva.
5. Lavora sempre con Milano selezionata in alto a destra (la sandbox vale per regione).

**Dominio**
6. SES → «Identities» → «Create identity» → «Domain»: `prove.synapsesolutions.eu`, Easy DKIM,
   RSA 2048 bit.
7. Namecheap → «Advanced DNS» → «Host Records» → «Add new record»:

   | Tipo | Host | Valore |
   |---|---|---|
   | CNAME | `<codice1>._domainkey.prove` | `<codice1>.dkim.amazonses.com` |
   | CNAME | `<codice2>._domainkey.prove` | `<codice2>.dkim.amazonses.com` |
   | CNAME | `<codice3>._domainkey.prove` | `<codice3>.dkim.amazonses.com` |
   | TXT | `_dmarc.prove` | `v=DMARC1; p=none` |

   I tre codici sono quelli che SES mostra nell'identità («Publish DNS records»).

**MAIL FROM personalizzato** (Return-Path sul nostro dominio)
8. Sull'identità: «Custom MAIL FROM domain» → `bounce.prove.synapsesolutions.eu`; se qualcosa non
   va: «Use default MAIL FROM domain».
9. Namecheap: i record MX compaiono solo se nella sezione **«Mail Settings»** (sotto «Host
   Records», stessa pagina) scegli **«Custom MX»**. Poi «Add new record»:

   | Tipo | Host | Valore | Priorità |
   |---|---|---|---|
   | MX | `bounce.prove` | `feedback-smtp.eu-south-1.amazonses.com` | 10 |
   | TXT | `bounce.prove` | `v=spf1 include:amazonses.com ~all` | — |

10. **Configuration set** (serve già per inviare): SES → «Configuration sets» → «Create set» →
    nome `sollecito-prova`. **Non** aggiungere destinazioni di eventi (le aggiunge il modello
    CloudFormation del passo 2, solo consegne, rimbalzi e reclami) e **non** attivare
    tracciamento di aperture o clic.

**Esiti di consegna** (dopo il passo 10)
11. CloudFormation (regione Milano) → «Create stack» → «With new resources» → «Upload a
    template file»: [`docs/invio-reale/aws/sollecito-ses.yaml`](aws/sollecito-ses.yaml). Nome dello stack
    `sollecito-prova`, parametro `Nome` = `sollecito-prova` (il nome del configuration set).
    Avanti fino a «Submit»; dopo un paio di minuti lo stato è `CREATE_COMPLETE`. Crea:
    - la coda `sollecito-prova-esiti` (letta dal programma, messaggi tenuti 14 giorni) e la coda
      `sollecito-prova-esiti-scartati` (messaggi che il programma non riconosce, dopo 5 letture:
      se non è vuota, guardiamola insieme);
    - l'argomento SNS `sollecito-prova-esiti`, su cui può pubblicare solo SES da questo
      configuration set, iscritto alla coda;
    - la destinazione `esiti` del configuration set: **solo** consegne, rimbalzi, reclami,
      rifiuti e ritardi. Niente aperture, clic, «send».

    Controllo: SES → «Configuration sets» → `sollecito-prova` → «Event destinations»: una sola
    riga, `esiti`, verso SNS; nella scheda «Tracking options» nessun dominio di tracciamento.
    Il passo 3 aggiornerà lo stesso stack con le risorse delle risposte («Update stack»).

**Risposte** (dopo il passo 3 del codice)
12. Namecheap: MX `risposte.prove` → `inbound-smtp.eu-south-1.amazonaws.com` (priorità 10); contenitore S3, coda e regola di ricezione con lo stesso modello
    CloudFormation, aggiornato.

**Utente per il programma**
13. IAM → «Users» → «Create user» `sollecito-prova`, **senza** accesso alla console. «Add
    permissions» → «Create inline policy» → JSON: il testo di
    [`docs/invio-reale/aws/iam-sollecito-prova.json`](aws/iam-sollecito-prova.json), sostituendo
    `ACCOUNT_ID` (7 volte) con il numero dell'account (12 cifre, in alto a destra nella
    console). Poi «Security credentials» → «Create access key» → «Application running outside
    AWS». Nel `.env` (mai altrove):

    ```
    SES_PROVA_ACCESS_KEY_ID=...
    SES_PROVA_SECRET_ACCESS_KEY=...
    ```

    Cosa può fare: inviare solo come `amministrazione@prove…` e solo con il configuration set
    `sollecito-prova`; leggere stato dell'account, dominio e configuration set; leggere e
    cancellare messaggi dalle due code; leggere i file delle risposte. Niente altro (nessuna
    modifica a SES, IAM, DNS). `identity/*` serve nella sandbox, dove SES controlla anche i
    destinatari verificati; la condizione sul mittente resta.

**Sandbox e uscita**
14. Nella sandbox (200 email al giorno, 1 al secondo, solo verso indirizzi verificati): SES →
    «Identities» → «Create identity» → «Email address» per ciascuna casella di prova, e clic sul
    link che arriva.
15. Uscita: «Account dashboard» → «Request production access»: Transactional, Website URL
    (`https://synapsesolutions.eu`: prima deve esserci online almeno una pagina del servizio), Additional contacts (la tua email), English. Se AWS chiede i
    dettagli, il testo è nella sezione «Testo per AWS» qui sotto. Prima risposta entro 96 ore.

## 2. Comandi della prova

```sh
# azienda finta «prova» con SES (config/tenants/prova.yaml, fuori dal repository)
uv run python -m scripts.prova_invio prepara --caselle CASELLA1 CASELLA2
# clienti già sollecitati (es. dalla prova con Brevo): altri quattro con --giro 2, 3...
uv run python -m scripts.prova_invio prepara --giro 2 --caselle CASELLA1 CASELLA2
uv run python -m app.config valida prova
uv run python -m scripts.prova_invio mostra
uv run python -m app.dunning.cli approva --tenant prova AZIONE
SOLLECITO_AMBIENTE=produzione MAIL_TRANSPORT=ses \
  uv run python -m app.messaging.cli invia --tenant prova
# esiti di consegna (dopo qualche minuto): legge e svuota la coda sollecito-prova-esiti
SOLLECITO_AMBIENTE=produzione MAIL_TRANSPORT=ses \
  uv run python -m app.messaging.cli esiti --tenant prova
```

Senza lo stack del passo 11, `esiti` si ferma con «coda sollecito-prova-esiti inesistente».
Il primo messaggio della coda è l'avviso di SES «Successfully validated SNS topic…»: `esiti`
lo toglie senza effetti.
Nella sandbox SES accetta solo destinatari verificati: per provare un rimbalzo e un reclamo
senza uscire dalla sandbox ci sono gli indirizzi del simulatore di SES
(`bounce@simulator.amazonses.com`, `complaint@simulator.amazonses.com`), da aggiungere per
quella prova alla lista ammessa.

Da verificare con il primo invio: il Message-ID dell'email ricevuta è
`<id restituito da SES>@eu-south-1.amazonses.com` (è quello che salviamo); nessuna intestazione
`List-Unsubscribe`, nessuna immagine nell'HTML, link non riscritti; `DKIM-Signature` con
`d=prove.synapsesolutions.eu`; Return-Path su `bounce.prove…`.

## Testo per AWS (richiesta di produzione)

> We are building a B2B accounts-receivable service for Italian manufacturing companies. On
> behalf of each client company, we send transactional payment reminders about specific,
> already-issued invoices to the accounting contacts of that company's business customers.
> These are existing commercial relationships: every recipient is a customer who received the
> invoices, and every message refers to their own overdue or upcoming invoices. We send no
> marketing, newsletters or purchased lists. Expected volume per client: 200–1,500 emails per
> month, at most a few dozen per day, sent on business days after a person approves them.
> Recipients come from the client's accounting system (verified invoice contacts). Bounces and
> complaints are received through a configuration set with SNS/SQS. A hard bounce
> automatically deactivates the address. A complaint stops all further reminders to that
> customer until a person reviews it. Open and click tracking is disabled. Messages are
> authenticated with DKIM (Easy DKIM), a custom MAIL FROM subdomain, and DMARC. Replies go to a
> dedicated subdomain received by SES, and a person reviews them. We are currently in a pilot
> phase with a test domain (prove.synapsesolutions.eu), sending only to our own mailboxes.
