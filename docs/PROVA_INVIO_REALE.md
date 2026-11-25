# Prova reale dell'invio (passo 4 del piano dell'invio reale)

Prima del pilota: un dominio nostro, un account Brevo nostro, qualche sollecito vero mandato
solo a caselle nostre. Serve a vedere con gli occhi ciò che i test non possono vedere.

## 1. Cosa preparare (tu)

1. **Un dominio nuovo, usato solo per la prova.** Un `.it` o un `.com` da un registrar
   italiano o europeo con il pannello DNS modificabile (TXT, CNAME, MX): Aruba, Register.it,
   OVH vanno tutti bene. Costo: circa 10–15 € l'anno. Un nome neutro, per esempio
   `prova-solleciti.it` (va controllato che sia libero). Nessun servizio aggiuntivo (hosting,
   posta a pagamento); se il registrar offre gratis l'inoltro della posta, attivalo verso una
   tua casella per `amministrazione@<dominio>`.
2. **Un account Brevo gratuito** intestato a te (non al cliente), con quel dominio:
   - «Mittenti, domini e IP» → «Domini» → aggiungi il dominio → scegli l'inserimento manuale
     dei record e copia i valori che ti mostra;
   - «SMTP e API»: crea una **chiave SMTP** (prendi anche il login SMTP mostrato nella stessa
     pagina) e una **chiave API**; tienile per te, non scriverle in chat né nel repository;
   - nelle impostazioni delle email transazionali, se ci sono, **spegni il tracciamento di
     aperture e clic**.
3. **I record DNS** nel pannello del registrar (gli stessi della guida per i clienti in
   `docs/ONBOARDING.md`, «Dominio e mittente»):

   | Tipo | Nome | Valore |
   |---|---|---|
   | TXT | (vuoto / `@`) | `brevo-code:…` (dal pannello Brevo) |
   | CNAME | `brevo1._domainkey` | `b1.….dkim.brevo.com` (dal pannello Brevo) |
   | CNAME | `brevo2._domainkey` | `b2.….dkim.brevo.com` (dal pannello Brevo) |
   | TXT | `_dmarc` | `v=DMARC1; p=none; rua=mailto:rua@dmarc.brevo.com` (o quello proposto da Brevo) |
   | MX | `risposte` | dal pannello Brevo, quando si attiva la ricezione (facoltativo in questa prova) |

   SPF non serve. Poi «Verifica» nel pannello di Brevo (può servire qualche ora).
4. **Le caselle di prova**: una Gmail, una Outlook.com (o Hotmail), una Libero, con le app sul
   telefono. Se puoi, anche una casella aziendale su Microsoft 365.

Quando hai fatto, scrivimi il nome del dominio e gli indirizzi delle caselle (solo quelli: le
chiavi restano a te). Io preparo un file d'azienda di prova con `provider: brevo`, la lista
ammessa con le tue caselle e un comando che manda 3–4 solleciti di esempio (con e senza PDF,
italiano e inglese) e poi legge gli esiti. Le chiavi le metti tu nel .env, il comando lo
lanci tu: vedrai prima l'elenco esatto dei destinatari.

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
- **Risposta**: «Rispondi» va a `pratica-…@risposte.…` (se l'MX è impostato, la risposta
  arriva nel pannello di Brevo).
- **Esiti**: `messaging.cli esiti` vede le consegne; si controlla quale dei tre collegamenti
  funziona (tag `sollecito-<id>`, Message-ID nostro, risposta del server SMTP) e se Brevo
  conserva il nostro Message-ID. Un indirizzo Gmail inventato e inesistente, messo nella
  lista ammessa (rimbalzo definitivo), e la segnalazione come spam da una casella di prova
  chiudono il giro.

Esito da annotare in `docs/PROGRESSO.md`, con le schermate del telefono.
