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
2. Mailpit, in un terminale: `mailpit --webhook-url http://127.0.0.1:8000/webhooks/inbound/mailpit`
3. Preparazione (1 minuto, nessuna chiamata a Claude):
   `uv run python -m scripts.demo.giornata_7_settembre`
   Deve finire con «Controlli del giorno superati» e i numeri da dire.
4. Dashboard, in un altro terminale:
   `SOLLECITO_DB=demo SOLLECITO_OGGI=2026-09-07 uv run streamlit run dashboard/app.py`
5. Nel browser, due schede: la dashboard (http://localhost:8501) e Mailpit
   (http://127.0.0.1:8025), che nella demo è **la casella dei clienti e dei colleghi**.
6. Nella barra laterale della dashboard scrivere il proprio nome (senza nome i pulsanti sono
   spenti). Zoom del browser al 110-125% se si proietta.
7. Tenere a portata di mano la cartella `data/demo/estratti/` (i due estratti conto del giorno).

Costo: 2 chiamate a Claude a ogni demo (le due risposte dei clienti), pochi centesimi.
Per riprovare da capo: rilanciare il punto 3 (svuota anche Mailpit).

---

## 1. Oggi e Andamento — il problema (2 minuti)

**Pagina Oggi** (si apre da sola): le cose da fare in ordine, al mattino una sola, «Carica
l'estratto conto di oggi»; in fondo la situazione. Poi **Andamento** per i numeri.

> «Questa è la situazione di Lorvani stamattina. **743 mila euro scaduti**, presso 24 clienti.
> Circa un quinto è scaduto da più di due mesi. Il DSO è di **81 giorni**: tra la fattura e
> l'incasso passano quasi tre mesi. I clienti pagano in media **12 giorni dopo la scadenza**.»

- Indicare i primi clienti: «Coperture Bianchi & Figli da sola ha **165 mila euro scaduti**,
  più di un quinto del totale».
- Il grafico mostra, mese per mese, fatturato, incassato e scaduto a fine mese.

> «In un'azienda così, una persona dell'amministrazione passa **4-7 ore a settimana** ad
> abbinare bonifici e fare solleciti. E una telefonata di sollecito costa 25-40 minuti.»

## 2. Importazione — il lavoro che sparisce (2 minuti)

**Oggi → «Carica l'estratto conto di oggi».** Caricare i due file di `data/demo/estratti/`
(`..._orobica_2026-09-07.csv` e `..._padano_2026-09-07.csv`), poi **Importa e riconcilia**.

Esito atteso: 18 movimenti; **15 abbinati o collegati da soli**, 2 riconosciuti come non
pertinenti (bolletta, commissione), **1 proposto** da confermare.

> «Ogni mattina l'estratto conto della banca. Il sistema ha abbinato da solo quasi tutto, e
> non solo i casi facili:»

- **7 acconti parziali** (es. Coperture Bianchi & Figli: «Acconto fattura 2264/2025»): abbinati
  alla rata giusta, il resto rimane aperto.
- **Una RiBa tornata insoluta** di Rota & Valsecchi Macchine Agricole (8.436,43 €): il sistema
  riapre la rata e la rimette tra quelle da sollecitare.
- **Un insoluto recuperato**: Bertoli Coperture ha pagato con bonifico la RiBa insoluta di
  agosto (17.418,83 €).

## 3. Coda di riconciliazione — quando non è sicuro, chiede (1 minuto)

**Oggi → «Conferma un incasso» → Controlla.** Un solo movimento da verificare:

> «Constructions Métalliques Laurent, cliente francese, ha pagato **6.712,71 €** su una rata di
> 6.726,34: mancano 13,63 €, le spese della banca estera. Il sistema non abbina da solo un
> importo che non torna: lo propone e aspetta una persona.»

Clic su **✅ Conferma**. → «Tutto in ordine.» Poi **← Oggi**.

> «Regola del servizio: **nessun abbinamento automatico incerto**. Su un anno di dati, zero
> abbinamenti sbagliati.»

## 4. Approvazioni — i solleciti del giorno (3 minuti)

**Oggi → «Prepara i solleciti di oggi» → Prepara** (motore e testi delle email insieme).

Esito atteso: 4 azioni.

| Cliente | Azione | Importo |
|---|---|---|
| Colombo Impiantistica Lombarda | preavviso (prima della scadenza) | 12.710,52 € |
| Constructions Métalliques Laurent | preavviso, in inglese (cliente estero) | 3.685,79 € |
| C.M.B. Strutture | primo sollecito, tono cortese | 7.985,42 € |
| EDIL-BG Costruzioni | telefonata, assegnata a una persona | 43.121,17 € |

**Oggi → «Approva 2 solleciti» → Apri.** Una scheda alla volta: con **Salta →** arrivare al
sollecito di C.M.B. Strutture e mostrare il testo:

> «Il testo lo scrive il sistema, con il tono del livello: cortese al primo sollecito, più
> fermo dopo, fino alla messa in mora via PEC. **Importi, date e IBAN li mette il codice, mai
> l'intelligenza artificiale**, e vengono ricontrollati prima dell'invio. La fattura in PDF
> è allegata.»

> «A chi paga sempre puntuale non arriva niente. A chi ha pagato ieri, nemmeno: il sistema
> ricontrolla gli incassi un attimo prima di inviare.»

Approvare (**✅ Approva e passa al prossimo**), poi **← Oggi → «Invia le email» → Invia**.
Mostrare **Mailpit**: tre email arrivate (due preavvisi e il sollecito).

## 5. Il cliente promette di pagare (2 minuti)

**Pagina Simulatore (demo).** «Facciamo finta di essere C.M.B. Strutture.»
Scegliere il messaggio di C.M.B. Strutture, esempio **Promessa** (il testo cita la fattura
1243/2026 e «venerdì 18 settembre»), **Invia la risposta a Mailpit**.

**Oggi → «Ricevi le risposte dei clienti» → Ricevi.** Esito: «classificate 2… promessa».

> «L'intelligenza artificiale legge la risposta, capisce che è una promessa e la data. Il
> sollecito di C.M.B. è **sospeso fino al 18 settembre**; se quel giorno il bonifico non
> arriva, riparte da solo. Al cliente è partita una conferma.»

Mostrare **Clienti → C.M.B. Strutture**: la promessa e la sospensione. In Mailpit: la conferma.

## 6. Il cliente contesta (2 minuti)

**Simulatore.** Messaggio di Colombo Impiantistica Lombarda (il preavviso), esempio
**Contestazione** («per la fattura 1338/2026 non paghiamo: metà del materiale è arrivato
danneggiato»), **Invia**; poi **Oggi → Ricevi**.

> «Qui il sistema non insiste: **blocca il sollecito su quella fattura** e la inoltra al
> commerciale del cliente e all'ufficio qualità. Le altre fatture di Colombo continuano il
> loro corso. Il blocco resta finché una persona non decide.»

Mostrare **Mailpit**: «[Contestazione] Colombo Impiantistica Lombarda S.r.l.» ai colleghi.

> «Il testo delle email dei clienti non viene mai eseguito come un'istruzione: se qualcuno
> scrive "ignorate i solleciti", resta una frase da leggere.»

> Nota: per far vedere che le due risposte (la 5 e la 6) arrivano insieme, si possono inviare
> entrambe dal Simulatore e poi fare un solo «Ricevi».

## 7. Chiusura — cosa vale per voi (3 minuti)

**Pagina Stima.** I campi partono dai numeri di Lorvani: **sostituirli con quelli
dell'azienda che si ha davanti** (fatturato annuo, ritardo medio di oggi).

Con i numeri di Lorvani (fatturato ~18 M€, ritardo medio 12,5 giorni):

| | prudente | ottimista |
|---|---|---|
| Ore risparmiate all'anno | 92 | 225 |
| Giorni di incasso recuperati | 3 | 5 |
| Liquidità liberata (una volta) | 151.000 € | 252.000 € |
| Oneri finanziari risparmiati all'anno | 6.800 € | 11.300 € |

E il dato misurato: **98,4% degli incassi abbinati senza intervento** negli ultimi 90 giorni.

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
  server in Europa, accordo sul trattamento dei dati (DPA) e accesso con password.
- **«Bisogna cambiare gestionale?»** No: bastano le fatture elettroniche (XML dello SdI) o lo
  scadenzario esportato in CSV, e l'estratto conto della banca.
- **«E se il sistema sbaglia un abbinamento?»** Ogni abbinamento si annulla con un clic e resta
  nello storico; nel dubbio il sistema chiede. Su 12 mesi di prova: zero sbagliati.
- **«Le email partono da sole?»** Solo i passi che decidete voi; tutto il resto aspetta
  l'approvazione. Si può partire con l'approvazione di ogni email.
- **«Usate ChatGPT?»** Il sistema usa Claude (Anthropic) solo per leggere le risposte dei
  clienti; importi, date e IBAN li calcola il codice.

## Se qualcosa va storto

- **Un pulsante è grigio:** manca il nome nella barra laterale.
- **«Mailpit non raggiungibile»:** il terminale di Mailpit è chiuso; riaprirlo e riprovare.
- **Numeri diversi da questo copione:** la demo non è stata preparata da capo; rilanciare
  `scripts.demo.giornata_7_settembre` (1 minuto).
- **La classificazione non risponde (rete o credito API):** dire «qui la risposta viene letta
  dall'intelligenza artificiale» e mostrare la pagina Risposte dopo una prova fatta prima.
- **Prova completa senza pubblico:** `uv run python -m scripts.demo.prova_7_settembre` rifà tutto il
  copione da solo e dice se regge (2 chiamate a Claude; prima rilanciare la preparazione).
