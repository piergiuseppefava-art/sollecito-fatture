# Copione della demo (15 minuti)

Una giornata di lavoro in **Officine Metalliche Lorvani S.r.l.**, carpenteria metallica
immaginaria in provincia di Bergamo: 40 clienti, circa 180 fatture al mese, servizio attivo da
novembre 2025. Oggi è **lunedì 7 settembre 2026**.

La storia in una frase: *il denaro fermo nei crediti costa, inseguirlo a mano costa ore; il
servizio fa da solo quello che è certo e porta alla persona solo quello che richiede una
decisione.*

I numeri qui sotto sono quelli della prova a vuoto (`scripts.demo.prova_7_settembre`): se la demo è
preparata con lo script, escono uguali.

---

## Prima di cominciare (10 minuti prima)

1. Database: `brew services start postgresql@17`
2. Mailpit, in un terminale: `mailpit` (senza webhook: le risposte dei clienti si leggono con
   «Ricevi le risposte», come nella prova a vuoto)
3. Preparazione (1 minuto, nessuna chiamata a Claude):
   `uv run python -m scripts.demo.giornata_7_settembre`
   Deve finire con «Controlli del giorno superati» e i numeri da dire. Crea anche l'utente della
   demo: email e password in `data/demo/accesso-demo.txt`.
4. Interfaccia, in un altro terminale:
   `SOLLECITO_DB=demo SOLLECITO_OGGI=2026-09-07 uv run uvicorn app.api.main:app --port 8000`
5. Nel browser, due schede: http://127.0.0.1:8000 (accedere come Giulia Ferri, ufficio crediti)
   e Mailpit (http://127.0.0.1:8025), che nella demo è **la casella dei clienti e dei colleghi**.
   Zoom del browser al 110-125% se si proietta.
6. Tenere a portata di mano la cartella `data/demo/estratti/` (i due estratti conto del giorno).

Costo: 2 chiamate a Claude a ogni demo (le due risposte dei clienti), pochi centesimi.
Per riprovare da capo: rilanciare il punto 3 (svuota anche Mailpit).

---

## 1. Dashboard e Report — il problema (2 minuti)

**Dashboard** (si apre da sola): in alto gli indicatori, a destra **Da fare oggi** in ordine di
urgenza; al mattino il primo è «Carica l'estratto conto di oggi».

> «Questa è la situazione di Lorvani stamattina. **743 mila euro di fatture scadute** e non
> pagate, 153 fatture. Più di un quinto è scaduto da oltre due mesi.»

**Report e statistiche** (ultimi 12 mesi):

> «Tra la fattura e l'incasso passano in media **83 giorni**. E il problema è concentrato:»

- **Clienti con più scaduto**: «Coperture Bianchi & Figli da sola ha **173 mila euro
  scaduti**, quasi un quarto del totale».
- **Scaduto per ritardo**: 419 mila entro 30 giorni, 166 mila oltre i 60.
- Il grafico mostra, mese per mese, fatturato e incassato sulla stessa scala.

> «In un'azienda così, una persona dell'amministrazione passa **4-7 ore a settimana** ad
> abbinare bonifici e fare solleciti. E una telefonata di sollecito costa 25-40 minuti.»

## 2. Estratto conto — il lavoro che sparisce (2 minuti)

**Dashboard → «Carica l'estratto conto di oggi»** (porta in **Incassi → Estratti conto**, dove
si vede quali conti mancano). Scegliere i due file di `data/demo/estratti/`
(`..._orobica_2026-09-07.csv` e `..._padano_2026-09-07.csv`), poi **Importa e riconcilia**.

Esito atteso: «2 estratti importati, 15 incassi abbinati»; dei 18 movimenti, 2 riconosciuti
come non pertinenti (bolletta, commissione) e **1 proposto** da confermare.

> «Ogni mattina l'estratto conto della banca. Il sistema ha abbinato da solo quasi tutto, e
> non solo i casi facili:»

- **7 acconti parziali** (es. Coperture Bianchi & Figli: «Acconto fattura 2264/2025»): abbinati
  alla rata giusta, il resto rimane aperto.
- **Una RiBa tornata insoluta** di Rota & Valsecchi Macchine Agricole (8.436,43 €): il sistema
  riapre la rata e la rimette tra quelle da sollecitare.
- **Un insoluto recuperato**: Bertoli Coperture ha pagato con bonifico la RiBa insoluta di
  agosto (17.418,83 €).

Scheda **Movimenti** per farli vedere, con l'esito di ognuno.

## 3. Incassi da verificare — quando non è sicuro, chiede (1 minuto)

**Incassi → Da verificare.** Un solo movimento:

> «Constructions Métalliques Laurent, cliente francese, ha pagato **6.712,71 €** su una rata di
> 6.726,34: mancano 13,63 €, le spese della banca estera. Il sistema non abbina da solo un
> importo che non torna: lo propone, dice perché, e aspetta una persona.»

Clic su **Conferma l'abbinamento**. → «Tutto in ordine.»

> «Regola del servizio: **nessun abbinamento automatico incerto**. Su un anno di dati, zero
> abbinamenti sbagliati. E ogni decisione resta registrata con il nome di chi l'ha presa.»

## 4. Solleciti — quelli del giorno (3 minuti)

**Solleciti → Prepara i solleciti di oggi** (motore e testi delle email insieme). Esito: «2
solleciti da approvare e 2 avvisi pronti da inviare».

| Cliente | Azione | Importo |
|---|---|---|
| Colombo Impiantistica Lombarda | preavviso (prima della scadenza) | 12.710,52 € |
| Constructions Métalliques Laurent | preavviso, in inglese (cliente estero) | 3.685,79 € |
| C.M.B. Strutture | primo sollecito, tono cortese | 7.985,42 € |
| EDIL-BG Costruzioni | telefonata, assegnata a una persona | 43.121,17 € |

**Da approvare** → aprire il sollecito di **C.M.B. Strutture** e mostrare il testo:

> «Il testo lo scrive il sistema, con il tono del livello: cortese al primo sollecito, più
> fermo dopo, fino alla messa in mora via PEC. **Importi, date e IBAN li mette il codice, mai
> l'intelligenza artificiale**: sono nel riquadro «Dati calcolati dal codice», bloccati, e
> vengono ricontrollati prima dell'invio. La fattura in PDF è allegata.»

> «A chi paga sempre puntuale non arriva niente. A chi ha pagato ieri, nemmeno: il sistema
> ricontrolla gli incassi un attimo prima di inviare.»

**Approva**; tornare a **Solleciti → Da approvare**, selezionare la telefonata e **Approva i
selezionati** (va nelle **Attività** di una persona). Poi **Pronti da inviare → Invia ora (3)**.
Mostrare **Mailpit**: tre email arrivate (due preavvisi e il sollecito).

## 5. Il cliente promette di pagare (2 minuti)

**Dashboard → Simula una risposta** (riquadro tratteggiato, c'è solo nella demo). «Facciamo
finta di essere C.M.B. Strutture.» Scegliere l'email a C.M.B. Strutture, esempio **Promessa**
(il testo cita la fattura 1243/2026 e «venerdì 18 settembre»), **Invia la risposta a Mailpit**.

**Dashboard → Ricevi le risposte.** Esito: «2 risposte nuove, 2 classificate» se si sono già
mandate tutte e due (vedi la nota al punto 6), altrimenti una.

> «L'intelligenza artificiale legge la risposta, capisce che è una promessa e la data. Il
> sollecito di C.M.B. è **sospeso fino al 18 settembre**; se quel giorno il bonifico non
> arriva, riparte da solo. Al cliente è partita una conferma.»

Mostrare **Clienti → C.M.B. Strutture → Promesse e blocchi**: la promessa e la sospensione. In
Mailpit: la conferma.

## 6. Il cliente contesta (2 minuti)

**Simula una risposta.** L'email a Colombo Impiantistica Lombarda (il preavviso), esempio
**Contestazione** («per la fattura 1338/2026 non paghiamo: metà del materiale è arrivato
danneggiato»), **Invia**; poi **Ricevi le risposte**.

> «Qui il sistema non insiste: **blocca il sollecito su quella fattura** e la inoltra al
> commerciale del cliente e all'ufficio qualità. Le altre fatture di Colombo continuano il
> loro corso. Il blocco resta finché una persona non decide.»

Mostrare **Mailpit**: «[Contestazione] Colombo Impiantistica Lombarda S.r.l.» ai colleghi; poi
**Solleciti → Risposte**: cosa ha capito il sistema, cosa ha già fatto, e il testo del
cliente in un riquadro a parte.

> «Il testo delle email dei clienti non viene mai eseguito come un'istruzione: se qualcuno
> scrive "ignorate i solleciti", resta una frase da leggere.»

> Nota: per far vedere che le due risposte (la 5 e la 6) arrivano insieme, si possono inviare
> entrambe da «Simula una risposta» e poi fare un solo «Ricevi le risposte».

## 7. Chiusura — cosa vale per voi (3 minuti)

**Report e statistiche → Stima.** I campi partono dai numeri di Lorvani: **sostituirli con
quelli dell'azienda che si ha davanti** (fatturato annuo, ritardo medio di oggi).

Con i numeri di Lorvani (fatturato ~18 M€, ritardo medio 12,5 giorni negli ultimi 90 giorni):

| | prudente | ottimista |
|---|---|---|
| Ore risparmiate all'anno | 92 | 225 |
| Giorni di incasso recuperati | 3 | 5 |
| Liquidità liberata (una volta) | 151.000 € | 252.000 € |
| Oneri finanziari risparmiati all'anno | 6.800 € | 11.000 € |

E il dato misurato, in **Già fatto dal sistema**: **98,4% degli incassi abbinati senza
intervento** negli ultimi 90 giorni.

> «Le ore sono il lavoro di oggi meno quello che resta a una persona. La liquidità è il
> fatturato di un giorno per i giorni di ritardo recuperati: soldi che entrano prima, una volta
> per tutte, e che non vanno chiesti alla banca. I giorni recuperati sono un obiettivo: nel
> pilota li misuriamo sui vostri dati.»

Chiudere con la proposta di un **pilota sui loro dati** (estratto conto e fatture
elettroniche, nessuna installazione da parte loro). Durata e condizioni: da decidere prima
della demo.

---

## Domande probabili

- **«Dove stanno i nostri dati?»** Nel prototipo, in locale. Per il pilota sono previsti
  server in Europa e un accordo sul trattamento dei dati (DPA); l'accesso è già con utente e
  password, con tre ruoli (amministratore, operatore, sola lettura).
- **«Bisogna cambiare gestionale?»** No: bastano le fatture elettroniche (XML dello SdI) o lo
  scadenzario esportato in CSV, e l'estratto conto della banca.
- **«E se il sistema sbaglia un abbinamento?»** Ogni abbinamento si annulla con un clic e resta
  nello storico; nel dubbio il sistema chiede. Su 12 mesi di prova: zero sbagliati.
- **«Le email partono da sole?»** Solo i passi che decidete voi; tutto il resto aspetta
  l'approvazione. Si può partire con l'approvazione di ogni email.
- **«Usate ChatGPT?»** Il sistema usa Claude (Anthropic) solo per leggere le risposte dei
  clienti; importi, date e IBAN li calcola il codice.

## Se qualcosa va storto

- **Un pulsante non c'è o la pagina dice «sola lettura»:** si è entrati con un utente di sola
  lettura; uscire e rientrare come Giulia Ferri (`data/demo/accesso-demo.txt`).
- **«Mailpit non raggiungibile»:** il terminale di Mailpit è chiuso; riaprirlo e riprovare.
- **Numeri diversi da questo copione:** la demo non è stata preparata da capo; rilanciare
  `scripts.demo.giornata_7_settembre` (1 minuto).
- **La classificazione non risponde (rete o credito API):** dire «qui la risposta viene letta
  dall'intelligenza artificiale» e mostrare **Solleciti → Risposte** dopo una prova fatta prima.
- **Prova completa senza pubblico:** `uv run python -m scripts.demo.prova_7_settembre` rifà tutto il
  copione da solo e dice se regge (2 chiamate a Claude; prima rilanciare la preparazione).
