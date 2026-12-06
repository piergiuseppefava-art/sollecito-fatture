# Video per LinkedIn (circa 75 secondi, quadrato, senza voce)

Versione corta della demo di `docs/DEMO.md`, per il feed di LinkedIn: si guarda senza audio,
quindi racconta tutto con scritte brevi. Formato 1080×1080: titolo in alto, registrazione dello
schermo al centro (1080×720), scritta della scena in basso. Il video lungo per i contatti
(3-4 minuti, con la voce) resta quello di `docs/video/VIDEO.md`.

**Nomi coperti.** Per il video si usa il dataset con i nomi coperti: stessi dati e stessi casi
della demo, ma i clienti si chiamano «Cliente Alfa S.r.l.», «Cliente Orione S.r.l.»… e i
fornitori «Fornitore Uno S.r.l.». L'azienda della demo (Officine Metalliche Lorvani) è inventata
e resta com'è.

## Preparazione

```
mailpit                                            # in un altro terminale
uv run python -m synthetic.generate --nomi-coperti # una volta: data/synthetic/seed-42-coperto
SOLLECITO_DEMO_DATI=seed-42-coperto uv run python -m scripts.demo.giornata_7_settembre
SOLLECITO_DB=demo SOLLECITO_OGGI=2026-09-07 uv run uvicorn app.api.main:app --port 8000
```

- Si entra come l'utente della demo (Giulia Ferri, ufficio crediti): email e password in
  `data/demo/accesso-demo.txt`, scritto dalla preparazione.
- Chi è chi nella giornata: **Cliente Atlante SAS** paga 13,63 € in meno (spese della sua
  banca); **Cliente Orione S.r.l.** riceve il sollecito e risponde con una promessa;
  **Cliente Uniform S.r.l.** contesta una fattura; **Cliente Zulu S.r.l.** va chiamato al
  telefono.
- Le risposte dei clienti si classificano con Claude: **2 chiamate, meno di 1 centesimo**.

## Scene

| # | Tempo | Cosa si registra | Scritta in basso |
|---|---|---|---|
| 0 | 0:00-0:04 | Cartello iniziale (nessuna registrazione) | «Incassi e solleciti di un'azienda manifatturiera. Dati sintetici.» |
| 1 | 0:04-0:11 | **Dashboard** al mattino: gli indicatori, poi «Da fare oggi» | «Ogni mattina: cosa fare, in ordine. E 743 mila € scaduti da incassare.» |
| 2 | 0:11-0:20 | «Carica l'estratto conto di oggi» → **Incassi → Estratti conto**: i due file del giorno, «Importa e riconcilia», il messaggio «15 incassi abbinati» | «Si carica l'estratto conto: i pagamenti si abbinano da soli alle fatture.» |
| 3 | 0:20-0:28 | **Da verificare**: il movimento di Cliente Atlante, «Perché chiede a te», «Conferma l'abbinamento» | «Quando non è sicuro, non indovina: chiede, e dice perché.» |
| 4 | 0:28-0:50 | **Solleciti → Prepara i solleciti di oggi**; il sollecito a Cliente Orione (anteprima e dati calcolati dal codice), «Approva»; poi **Pronti da inviare → Invia ora** | «Il sollecito giusto per ogni cliente. Importi, date e IBAN: li scrive il programma.» |
| 5 | 0:50-1:03 | (Fuori registrazione: due risposte simulate, una promessa di Cliente Orione e una contestazione di Cliente Uniform, poi «Ricevi le risposte».) **Solleciti → Risposte**: la contestazione; poi **Cliente Orione → Promesse e blocchi** | «Le risposte le legge l'AI: chi promette viene sospeso, chi contesta viene bloccato.» |
| 6 | 1:03-1:12 | **Report e statistiche → Stima**: i due scenari | «Fino a 225 ore all'anno restituite all'amministrazione.» |
| 7 | 1:12-1:16 | Cartello finale (nessuna registrazione) | «Cerco 2-3 aziende per un pilota. Scrivimi.» |

Titolo fisso in alto per tutto il video: **«Sollecito — il recupero crediti che lavora da solo»**
(o il nome definitivo, quando c'è). In alto a destra, piccola e sempre visibile: «Dati
sintetici · nomi coperti».

## Registrazione e montaggio automatici

Il video lo fa il programma, senza registrare a mano (rifatto sull'interfaccia nuova il
2026-12-05: `data/video/sollecito_linkedin_2026-12-05.mp4`, circa 86 secondi):

```
SOLLECITO_DEMO_DATI=seed-42-coperto uv run python -m scripts.demo.giornata_7_settembre
SOLLECITO_DB=demo SOLLECITO_OGGI=2026-09-07 uv run uvicorn app.api.main:app --port 8000  # e mailpit
uv run --with playwright python -m scripts.video.registra CARTELLA    # 2 chiamate a Claude
uv run python -m scripts.video.monta CARTELLA data/video/sollecito_linkedin.mp4
```

- `registra` entra come l'utente della demo e guida l'interfaccia con Playwright nel Chrome
  installato (finestra invisibile 1200×800), con un cursore visibile, e salva i fotogrammi che
  Chrome manda e i tratti da tenere per ogni scena. Le attese e le azioni fuori scena (accesso,
  approvazione della telefonata, risposte simulate e classificazione, con lo stesso percorso
  della prova a vuoto) restano fuori. Playwright non è una dipendenza del progetto: lo porta
  `--with` solo per questo comando. `PARTE=1` / `PARTE=2` registrano scene 1-4 e 5-6 in due
  volte (per rifare una parte senza richiamare Claude); `SALTA_RISPOSTE=1` per le prove;
  `SOLLECITO_URL` per un server su un'altra porta.
- `monta` fa fondo, titolo e scritte con Pillow (carattere Onest e blu dell'interfaccia):
  l'`ffmpeg` di Homebrew non ha `drawtext`. Video 1080×1080, 30 fotogrammi al secondo,
  dissolvenze di 0,35 s tra le scene.
- Le scritte sono in `scripts/video/monta.py` (`CAPTIONS`, `CARDS`, `TITLE`).
- Registrare dopo una preparazione appena fatta: la registrazione carica gli estratti, approva
  e invia, quindi una seconda volta serve rifare la preparazione.

## Testo del post

> Negli ultimi mesi ho costruito un prototipo per un problema che conosce chiunque lavori
> nell'amministrazione di una PMI: le fatture scadute da rincorrere.
>
> Ogni mattina il sistema legge l'estratto conto e abbina da solo i pagamenti alle fatture,
> anche acconti, Ri.Ba. insolute e bonifici con le spese trattenute. Quando non è sicuro, non
> indovina: chiede a una persona.
>
> Poi prepara i solleciti del giorno, nel tono giusto per ogni cliente: un promemoria prima
> della scadenza, un sollecito cortese, una telefonata per i casi più seri. Importi, date e IBAN
> li calcola il programma, non l'intelligenza artificiale. Niente parte senza approvazione.
>
> Quando i clienti rispondono, l'AI legge le risposte: chi promette di pagare viene sospeso fino
> alla data promessa, chi contesta una fattura viene bloccato e la contestazione arriva a chi se
> ne occupa.
>
> Cerco 2-3 aziende manifatturiere disposte a provarlo in un pilota sui propri dati.
> Se vi interessa, scrivetemi.
>
> ⚠️ Nel video tutti i dati sono sintetici: aziende, persone, fatture e importi sono inventati,
> e i nomi dei clienti sono coperti.
>
> #PMI #CreditManagement #Amministrazione #IntelligenzaArtificiale

## Prima di pubblicare

- Rivedere il video senza audio, dall'inizio alla fine: ogni scritta si legge in tempo?
- Controllare fotogramma per fotogramma le scene con email e indirizzi: solo nomi coperti
  (`Cliente …`, `Referente …`, `cliente-….example`).
- La pubblicazione la fa l'utente dal suo profilo.
