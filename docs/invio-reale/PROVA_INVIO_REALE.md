# Prova reale dell'invio (passo 4 del piano dell'invio reale)

> **Scheda storica (Brevo, novembre 2026).** Dal 26/11/2026 l'invio reale si prova con Amazon
> SES (`docs/invio-reale/PROVA_SES.md`) e dal 1/12/2026 il dominio di prova è `prove.synapsesolutions.eu`
> (DNS su Namecheap), non più `prove.synapseplus.it.com` su Cloudflare. I nomi qui sotto sono
> quelli della prova con Brevo; `scripts.prova_invio prepara --servizio brevo` usa ora il nuovo
> dominio, che in Brevo andrebbe autenticato da capo.

Prima del pilota: un dominio nostro (`prove.synapseplus.it.com`), un account Brevo nostro,
qualche sollecito vero mandato solo a caselle nostre. Serve a vedere con gli occhi ciò che i test non possono vedere.

## 1. Cosa preparare (tu)

**Dominio della prova:** `synapseplus.it.com`, DNS su Cloudflare. Gli invii partono dal
sottodominio **`prove.synapseplus.it.com`** (mittente `amministrazione@prove.synapseplus.it.com`,
risposte su `risposte.prove.synapseplus.it.com`): il dominio principale e la sua posta non si
toccano.

1. **Un account Brevo gratuito** intestato a te (non al cliente):
   - «Mittenti, domini e IP» → «Domini» → aggiungi **`prove.synapseplus.it.com`** (il
     sottodominio, non il dominio principale) → scegli l'inserimento manuale dei record (non il
     collegamento automatico a Cloudflare: così vedi e controlli ogni riga) e tieni aperta la
     pagina con i valori;
   - «SMTP e API»: crea una **chiave SMTP** (prendi anche il login SMTP mostrato nella stessa
     pagina) e una **chiave API**; tienile per te, non scriverle in chat né nel repository;
   - **tracciamento di aperture e clic**: «Transazionale» → «Impostazioni» → «Tracciamento»
     (Transactional → Settings → Tracking). Sui piani normali Brevo **non lo spegne**: si può
     solo **anonimizzare** (aperture e clic non collegati al destinatario); lo spegnimento
     completo lo concede su richiesta, ai clienti Enterprise. Non esiste un'intestazione SMTP
     che lo spenga per il singolo messaggio (verificato il 26/11/2026). Conseguenza: Brevo
     aggiunge comunque all'HTML un'immagine di tracciamento esterna, che SpamAssassin vede
     (`T_REMOTE_IMAGE`, `HTML_IMAGE_ONLY_*` se il testo è corto). Noi i dati di apertura non
     li usiamo (gli esiti ignorano aperture e clic): anonimizzare è la scelta giusta.
2. **I record su Cloudflare**: dashboard → `synapseplus.it.com` → «DNS» → «Record» →
   «Aggiungi record», una riga per volta. Nel campo **«Nome»** si scrive solo la parte che
   precede `.synapseplus.it.com`: Cloudflare aggiunge da solo il resto e sotto il campo mostra il
   nome completo, che deve finire con `.prove.synapseplus.it.com` (una sola volta). Se Brevo
   mostra il nome completo, togli `.synapseplus.it.com` prima di incollarlo (incollarlo intero
   funziona lo stesso, mai due volte). I valori si incollano senza virgolette; TTL «Auto».

   | Tipo | Nome (campo «Nome» di Cloudflare) | Valore | Stato proxy |
   |---|---|---|---|
   | TXT | `prove` | `brevo-code:…` (dal pannello Brevo) | — |
   | CNAME | `brevo1._domainkey.prove` | `b1.….dkim.brevo.com` (dal pannello Brevo) | **Solo DNS** |
   | CNAME | `brevo2._domainkey.prove` | `b2.….dkim.brevo.com` (dal pannello Brevo) | **Solo DNS** |
   | TXT | `_dmarc.prove` | `v=DMARC1; p=none; rua=mailto:rua@dmarc.brevo.com` (o quello proposto da Brevo) | — |
   | MX | `risposte.prove` | `inbound1.sendinblue.com`, priorità **10** | — |
   | MX | `risposte.prove` | `inbound2.sendinblue.com`, priorità **20** | — |

   > **Attenzione ai due CNAME DKIM: «Stato proxy» su «Solo DNS» (nuvoletta grigia).**
   > Cloudflare propone «Con proxy» (nuvoletta arancione) come predefinito. Con il proxy, da
   > fuori il CNAME non si vede più (al suo posto ci sono indirizzi di Cloudflare), Gmail e gli
   > altri non trovano la chiave DKIM e la firma fallisce. Se una riga è già arancione: «Modifica»
   > → clic sulla nuvoletta finché diventa grigia → «Salva». TXT e MX non hanno la nuvoletta.
   > `valida --dns` lo segnala come «dietro il proxy di Cloudflare».

   - **MX delle risposte** (documentazione di Brevo sull'inbound parsing, letta il 26/11/2026):
     due righe MX con lo stesso nome `risposte.prove`; in Cloudflare «Tipo» MX, «Nome»
     `risposte.prove`, «Server di posta» `inbound1.sendinblue.com` e «Priorità» 10, poi la
     seconda con `inbound2.sendinblue.com` e 20 (i nomi restano `sendinblue.com`, il vecchio
     nome di Brevo). Anche senza ricezione attiva servono: oggi il `Reply-To` punta a un
     dominio che non esiste nel DNS, cosa che i filtri antispam possono notare.
     In Brevo, per ricevere: il dominio di invio già verificato (il dominio delle risposte
     deve essere diverso da quello di invio: `risposte.prove` va bene) e un webhook di tipo
     `inbound` creato via API (`POST /v3/webhooks` con `type: inbound`,
     `events: [inboundEmailProcessed]`, `domain: risposte.prove.synapseplus.it.com`, `url`
     del nostro server). Il webhook vuole il server raggiungibile da fuori (HTTPS, passo 5):
     finché non c'è, le risposte restano da Brevo. Da verificare con una risposta vera: se
     senza webhook compaiono comunque in `GET /v3/inbound/events` (ultimi 30 giorni); se sì,
     si possono leggere come gli esiti, senza server esposto.
   - SPF non serve.
   - **DMARC di `prove`:** il dominio principale ha già
     `v=DMARC1; p=quarantine; pct=5; …`; senza un record proprio, `prove` lo eredita (il 5% dei
     messaggi che non superano i controlli finirebbe in spam). Con `_dmarc.prove` a `p=none` la
     prova parte in sola osservazione, senza toccare il record del dominio principale.
   - Facoltativo: Cloudflare «Email Routing» (gratuito) può inoltrare
     `amministrazione@prove.synapseplus.it.com` a una tua casella, se lo attivi sul sottodominio.
     Aggiunge da solo i suoi MX e un SPF su `prove`: va bene, non tocca i record di Brevo.

   Poi «Verifica» nel pannello di Brevo (con Cloudflare di solito bastano pochi minuti) e il
   nostro controllo: `uv run python -m app.config valida <slug> --dns`.
3. **Le caselle di prova**: una Gmail, una Outlook.com (o Hotmail), una Libero, con le app sul
   telefono. Se puoi, anche una casella aziendale su Microsoft 365.

Quando hai fatto, scrivimi il nome del dominio e gli indirizzi delle caselle (solo quelli: le
chiavi restano a te). Io preparo un file d'azienda di prova con `provider: brevo`, la lista
ammessa con le tue caselle e un comando che manda 3–4 solleciti di esempio (con e senza PDF,
italiano e inglese) e poi legge gli esiti. Le chiavi le metti tu nel .env, il comando lo
lanci tu: vedrai prima l'elenco esatto dei destinatari.

## 1b. Comandi della prova

```sh
# azienda finta «prova» (config/tenants/prova.yaml, fuori dal repository) e 4 messaggi di oggi
uv run python -m scripts.prova_invio prepara --caselle CASELLA1 CASELLA2
uv run python -m app.config valida prova --dns     # record DNS
uv run python -m scripts.prova_invio mostra         # destinatari e testi, prima di approvare
uv run python -m app.dunning.cli approva --tenant prova AZIONE   # uno per messaggio
# chiavi nel .env: BREVO_PROVA_SMTP_LOGIN, BREVO_PROVA_SMTP_KEY, BREVO_PROVA_API_KEY
SOLLECITO_AMBIENTE=produzione MAIL_TRANSPORT=brevo \
  uv run python -m app.messaging.cli invia --tenant prova
uv run python -m app.messaging.cli esiti --tenant prova   # dopo qualche minuto
```

Le due variabili dell'invio reale vanno sulla riga di comando, non nel .env: così ogni invio
reale è una scelta esplicita. Lorvani resta su Mailpit comunque (`provider` del suo file).

## 2. Cosa guardare (insieme)

Per ogni casella, dal computer e **dal telefono**:

- **Dove arriva**: posta in arrivo, promozioni, spam.
- **Come appare il mittente**: nome e indirizzo (`Ufficio amministrazione
  <amministrazione@…>`), senza «tramite brevo.com», «via sendinblue» o simili; anteprima della
  prima riga.
- **Niente aggiunto da Brevo**: nessun logo, nessun piè di pagina «Sent with Brevo», nessun
  link di disiscrizione aggiunto, link non riscritti (passando il dito sul link si vede
  l'indirizzo vero).
- **Allegato PDF** apribile; testo e HTML uguali a quelli di Mailpit.
- **Autenticazione** («Mostra originale» in Gmail, «Visualizza origine» in Outlook): DKIM `pass`
  con il nostro dominio, DMARC `pass`.
- **Risposta**: «Rispondi» va a `pratica-…@risposte.…` (con l'MX impostato la risposta arriva
  a Brevo; senza webhook, vedere se compare in `GET /v3/inbound/events`).
- **Esiti**: `messaging.cli esiti` vede le consegne; si controlla quale dei tre collegamenti
  funziona (tag `sollecito-<id>`, Message-ID nostro, risposta del server SMTP) e se Brevo
  conserva il nostro Message-ID. Un indirizzo Gmail inventato e inesistente, messo nella
  lista ammessa (rimbalzo definitivo), e la segnalazione come spam da una casella di prova
  chiudono il giro.

Esito da annotare in `docs/PROGRESSO.md`, con le schermate del telefono.
