# Video per LinkedIn (circa 75 secondi, quadrato, senza voce)

Versione corta della demo di `docs/DEMO.md`, per il feed di LinkedIn: si guarda senza audio,
quindi racconta tutto con scritte brevi. Formato 1080×1080: titolo in alto, registrazione dello
schermo al centro (1080×720), scritta della scena in basso. Il video lungo per i contatti
(3-4 minuti, con la voce) resta quello di `docs/VIDEO.md`.

**Nomi coperti.** Per il video si usa il dataset con i nomi coperti: stessi dati e stessi casi
della demo, ma i clienti si chiamano «Cliente Alfa S.r.l.», «Cliente Orione S.r.l.»… e i
fornitori «Fornitore Uno S.r.l.». L'azienda della demo (Officine Metalliche Lorvani) è inventata
e resta com'è.

## Preparazione

```
mailpit                                            # in un altro terminale
uv run python -m synthetic.generate --nomi-coperti # una volta: data/synthetic/seed-42-coperto
SOLLECITO_DEMO_DATI=seed-42-coperto uv run python -m scripts.demo.giornata_7_settembre
SOLLECITO_DB=demo SOLLECITO_OGGI=2026-09-07 uv run streamlit run dashboard/app.py
```

- Nella barra laterale scrivere un nome (es. «Amministrazione») prima di registrare: senza nome i
  bottoni sono spenti.
- Finestra di Chrome con la pagina larga 1200 e alta 800 (proporzione 3:2, diventa 1080×720),
  zoom 100%, barra dei preferiti nascosta, Non disturbare acceso.
- Registrazione: `Cmd+Shift+5` → «Registra porzione» → solo l'area della pagina. Una clip per
  scena, così si rifà solo quella venuta male.
- Chi è chi nella giornata: **Cliente Atlante SAS** paga 13,63 € in meno (spese della sua
  banca); **Cliente Orione S.r.l.** riceve il sollecito e risponde con una promessa;
  **Cliente Uniform S.r.l.** contesta una fattura; **Cliente Zulu S.r.l.** va chiamato al
  telefono.
- La scena 5 classifica due risposte con Claude: **2 chiamate, meno di 1 centesimo**.

## Scene

| # | Tempo | Cosa si registra | Scritta in basso |
|---|---|---|---|
| 0 | 0:00-0:04 | Cartello iniziale (nessuna registrazione) | «Incassi e solleciti di un'azienda manifatturiera. Dati sintetici.» |
| 1 | 0:04-0:14 | **Oggi** al mattino: la lista con una sola cosa da fare, poi scorrere piano fino a «La situazione» | «Ogni mattina la lista di cosa fare, in ordine. E 743 mila € da incassare.» |
| 2 | 0:14-0:27 | **Oggi**, riga «Carica l'estratto conto di oggi»: i due estratti del giorno (`data/demo/estratti/`), «Importa e riconcilia», poi la lista che si aggiorna | «Si carica l'estratto conto: i pagamenti si abbinano da soli alle fatture.» |
| 3 | 0:27-0:36 | **Oggi → Controlla**: la scheda di Cliente Atlante, «Perché chiede a te», clic su «✅ Conferma» | «Quando non è sicuro, non indovina: chiede.» |
| 4 | 0:36-0:52 | **Oggi → Prepara**; poi **Apri**: le schede una alla volta, «Salta →» fino all'email a Cliente Orione, «✅ Approva»; poi **Oggi → Invia** | «Il sollecito giusto per ogni cliente, uno alla volta. Importi e date: il programma.» |
| 5 | 0:52-1:06 | (Fuori registrazione: Simulatore, una «Promessa» a Cliente Orione e una «Contestazione» a Cliente Uniform; poi Oggi «Ricevi».) Si registra **Oggi → Leggi**: la scheda, «Cosa ha capito il sistema»; poi Clienti | «Le risposte le legge l'AI: chi promette viene sospeso, chi contesta viene bloccato.» |
| 6 | 1:06-1:14 | **Stima**: i due scenari | «Fino a 225 ore all'anno restituite all'amministrazione.» |
| 7 | 1:14-1:18 | Cartello finale (nessuna registrazione) | «Cerco 2-3 aziende per un pilota. Scrivimi.» |

Titolo fisso in alto per tutto il video: **«Sollecito — il recupero crediti che lavora da solo»**
(o il nome definitivo, quando c'è). In basso a destra, piccola e sempre visibile: «Dati
sintetici».

## Registrazione e montaggio automatici

Il video lo fa il programma, senza registrare a mano (2026-12-03):

```
SOLLECITO_DEMO_DATI=seed-42-coperto uv run python -m scripts.demo.giornata_7_settembre
SOLLECITO_DB=demo SOLLECITO_OGGI=2026-09-07 uv run streamlit run dashboard/app.py   # e mailpit
uv run --with playwright python -m scripts.video.registra CARTELLA    # 2 chiamate a Claude
uv run python -m scripts.video.monta CARTELLA data/video/sollecito_linkedin.mp4
```

- `registra` guida la dashboard con Playwright nel Chrome installato (finestra invisibile
  1200×800), con un cursore visibile, e salva i fotogrammi che Chrome manda e i tratti da tenere
  per ogni scena. Le attese e le azioni fuori scena (risposte dal Simulatore,
  classificazione) restano fuori. Playwright non è una dipendenza del progetto: lo porta
  `--with` solo per questo comando. `PARTE=1` / `PARTE=2` registrano scene 1-4 e 5-6 in due
  volte (per rifare una parte senza richiamare Claude); `SALTA_RISPOSTE=1` per le prove.
- `monta` fa fondo, titolo e scritte con Pillow (carattere Onest): l'`ffmpeg` di Homebrew non
  ha `drawtext`. Video 1080×1080, 30 fotogrammi al secondo, dissolvenze di 0,35 s tra le scene.
- Le scritte sono in `scripts/video/monta.py` (`CAPTIONS`, `CARDS`, `TITLE`).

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
