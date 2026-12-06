# Confronto con `scheletro.md` (2026-11-24)

Confronto voce per voce tra la specifica di riferimento (`docs/storico/scheletro.md`) e il prototipo al commit
`ac53688`. Per ogni voce: **Presente**, **Parziale** o **Assente**, dove si trova e cosa manca.
Verificato sul codice e sulle misure di `docs/PROGRESSO.md`. Nessun codice modificato.

## In sintesi

| Gruppo | Presente | Parziale | Assente | Altro |
| --- | --- | --- | --- | --- |
| Requisiti funzionali (20) | 10 | 8 | 2 | |
| Requisiti non funzionali (10) | 2 | 4 | 3 | 1 non misurato |
| Scenari di test (18) | 10 | 3 | 5 | |
| Checklist (16) | 7 | 9 | 0 | |

Il nucleo che decide **chi sollecitare e per quanto** è completo e misurato: importazione,
rate, riconciliazione, motore, testi, risposte e approvazioni. Su 25 dataset non c'è nessun
abbinamento automatico sbagliato e su 15 nessun sollecito ingiustificato.
Le lacune sono quasi tutte nel contorno che serve per **far girare il servizio da solo presso un
cliente**: pipeline programmata con blocchi e allarmi, login e ruoli, provider email reale
(rimbalzi), PEC con ricevute, interessi di mora, segmenti di clienti e KPI di efficacia.

## Lacune ordinate per impatto

Prima ciò che può causare un sollecito sbagliato a un cliente. Effort: S = meno di un giorno,
M = qualche giorno, L = una settimana o più.

| # | Lacuna | Rischio | Rif. | Effort |
| --- | --- | --- | --- | --- |
| 1 | ~~**Nessun blocco se l'estratto conto del giorno manca.**~~ **Fatta il 2026-11-24** (`app/reconciliation/bank_data.py`). Il motore presume che l'estratto di ieri sia stato importato (`bank_data_lag_days`). Se l'importazione salta, chi ha pagato ieri viene sollecitato lo stesso, e il ricontrollo prima dell'invio non lo vede. | Sollecito a chi ha pagato | T-04, RNF-01, regola 2 | S |
| 2 | ~~**Nessuna chiave di idempotenza sull'invio.**~~ **Fatta il 2026-11-24** (stato «in invio» salvato prima della consegna; indice unico pratica + livello + giorno). Se il processo cade tra la consegna SMTP e il salvataggio, al giro dopo il messaggio riparte. | Messaggio doppio | RNF-02 | S |
| 3 | ~~**Nessun limite di sicurezza sul volume né un interruttore generale**~~ **Fatta il 2026-11-24** (`messaging.volume_guard`, interruttore per azienda e generale). («3× la media dei 30 giorni» e kill switch). Un import sbagliato produce un batch enorme di azioni. Oggi le ferma solo l'approvazione manuale di Lorvani; con `requires_approval: false` (come il primo passo di Valbruna) partirebbero. | Molti solleciti sbagliati | T-17, sez. 11 | S |
| 4 | ~~**Mittenti sconosciuti possono fermare i solleciti**~~ **Fatta il 2026-11-24** (coda manuale senza effetti; soglia 0,85). Resta il codice casuale nell'indirizzo di risposta (punto 3 della sicurezza). (punto 3 della lista di sicurezza): una «contestazione» o un «già pagato» da un indirizzo non tra i referenti agisce lo stesso. In più la soglia automatica è 0,80 contro lo 0,85 della specifica. | Solleciti fermati a torto | RF-13, sez. 7 | S |
| 5 | ~~**Ri.Ba. sollecitate senza aspettare l'esito della banca:**~~ **Fatta il 2026-11-24** (insoluto visibile prima del sollecito; avviso in Giornata oltre `riba_outcome_days`). dopo +10 giorni una Ri.Ba. senza accredito né insoluto verrebbe sollecitata. Nei dati sintetici l'esito arriva sempre prima. | Sollecito prematuro | T-12 | S |
| 6 | **Login, ruoli, MFA, row level security assenti** (punti 2 e 4 della lista di sicurezza). | Accessi e azioni non autorizzati | RF-19, RNF-07, T-16, sez. 9 | L |
| 7 | **Rimbalzi e consegna non tracciati** (gli stati `delivered` e `bounced` esistono ma nessuno li alimenta). Serve il provider reale. | Solleciti che non arrivano, senza saperlo | RF-08, T-14, RNF-05 | M |
| 8 | **Nessuna pipeline programmata né allarmi:** la giornata la avvia una persona dalla pagina Giornata. Mancano orari, catena «se fallisce, i passi dopo non partono», avvisi su job falliti e coda troppo lunga. | Giorni saltati senza accorgersene | sez. 11 | M |
| 9 | **Promessa mancata:** la pratica riprende con i tempi normali, non sale subito di livello. La tolleranza è di 1 giorno (ritardo dell'estratto) invece di 3 lavorativi. | Recupero più lento | T-09, regola 5 | S |
| 10 | **Segmenti di clienti assenti** (strategico, standard, rischio): c'è solo l'esclusione del cliente. | Strategici sollecitati come gli altri | RF-06, T-13 | M |
| 11 | **Interessi di mora e indennizzo di 40 €** non calcolati (`late_interest` si registra soltanto). Servono la tabella dei tassi e la validazione di un legale. | Leva negoziale mancante | RF-14, T-18 | M |
| 12 | **PEC:** la messa in mora si esporta in PDF e la invia una persona, ma le ricevute di accettazione e consegna non si conservano. | Prova legale fuori dal sistema | RF-09 | M |
| 13 | **KPI di efficacia mancanti:** recupero per livello, promesse onorate, falsi solleciti, Best Possible DSO, tempo operatore; niente storico notturno né baseline di 3 mesi. | Prova di valore debole al pilota | RF-17, sez. 9 | M |
| 14 | **Fascicolo per il legale:** c'è la scheda del recupero legale e il PDF della messa in mora, non un'esportazione unica (partite, messaggi, ricevute). | Lavoro manuale | RF-18 | S–M |
| 15 | **Lista di chiamata:** la telefonata è un'attività con una scheda (contatti, fatture, storico), ma mancano la lista giornaliera, lo script per livello e gli esiti obbligatori. | Lavoro manuale | RF-16 | S–M |
| 16 | **Template non versionati nel sistema:** la versione è quella in git. Ogni messaggio salva però il testo completo e le rate citate. | Prova di cosa era il modello | RF-07, sez. 7 | S–M |
| 17 | **Macchina a stati esplicita assente:** la pratica è solo aperta o chiusa; promessa, contestazione e sospensione si ricavano da promesse e blocchi, e il livello sta in `current_level`. Nessuna funzione `transition` con transizioni vietate. | Stati difficili da leggere | sez. 5 | M |
| 18 | **Esercizio:** hosting UE, backup con prova di ripristino, SPF/DKIM/DMARC, conservazione e cancellazione configurabili, DPA (punti 5–7 della lista di sicurezza). | Non vendibile senza | RNF-03/05/08/09, sez. 10 | M–L |
| 19 | **Finestra oraria d'invio** (9–12, 14:30–17) e **chiusure dei debitori:** ci sono i giorni d'invio, i festivi e le pause dell'azienda. | Minore | sez. 6 | S |
| 20 | **INI-PEC**, lettera raccomandata, open banking, scrittura verso l'ERP. | Minore | sez. 7–8 | M ciascuno |
| 21 | **Portale del debitore.** | Differibile (C) | RF-20 | L |

## Requisiti funzionali

| ID | Stato | Dove | Note |
| --- | --- | --- | --- |
| RF-01 | Presente | `app/importers/` | FatturaPA XML (anche `.p7m`), scadenzario CSV, anagrafica, estratti conto; reimport identico non crea nulla (verificato con impronta md5) |
| RF-02 | Presente | `installments`, `app/receivables/` | Rate dall'XML o dai termini; il motore sollecita per rata |
| RF-03 | Presente | `app/receivables/apply.py` | Allocazione `credit_note` dalla rata più vecchia |
| RF-04 | Presente | `app/receivables/aging.py` | Calcolato a qualunque data (`as_of`), non salvato |
| RF-05 | Presente | `dunning_cases`, `app/messaging/compose.py` | Una pratica aperta per cliente (indice unico), un messaggio con la tabella delle partite |
| RF-06 | Parziale | `dunning.escalation` nel YAML | Per azienda sì; per segmento no |
| RF-07 | Parziale | `config/templates/`, `messages.generation` | Variabili presenti (mancano interessi e link al portale); versioni solo in git |
| RF-08 | Parziale | `app/sending/dispatcher.py`, `inbound.py` | Invio e risposte sì; consegna, rimbalzo e apertura no (solo Mailpit) |
| RF-09 | Parziale | `esporta-pec`, `segna-inviata` | Invio PEC manuale, ricevute non conservate |
| RF-10 | Presente | `app/reconciliation/engine.py`, `app/sending/dispatcher.py` | Estratti e insoluti Ri.Ba. dall'estratto conto (non dal flusso CBI esiti); residuo ricontrollato prima dell'invio |
| RF-11 | Presente | `holds`, `promises`, `excluded_customers` | Blocco per cliente o per fattura; piano di rientro solo come blocco `agreement`, senza rate del piano |
| RF-12 | Presente | `engine._check_promises` | Mantenuta / non mantenuta alla data |
| RF-13 | Presente | `app/replies/` | 8 categorie (più di quelle della specifica), 100% sull'insieme di verifica |
| RF-14 | Assente | | Vedi lacuna 11 |
| RF-15 | Presente | Approvazioni (dashboard), `approval_mode` | In Lorvani tutti i livelli passano da una persona |
| RF-16 | Parziale | `task_sheet` | Vedi lacuna 15 |
| RF-17 | Parziale | `app/reporting/overview.py` | Scaduto, anzianità, DSO, ritardo medio, giorni di incasso, Stima; vedi lacuna 13 |
| RF-18 | Parziale | `task_sheet`, `esporta-pec` | Vedi lacuna 14 |
| RF-19 | Parziale | `tenant_id` + FK composte | Collegamenti tra aziende rifiutati dal database (test); niente RLS né utenti |
| RF-20 | Assente | | Priorità C |

## Requisiti non funzionali

| ID | Stato | Note |
| --- | --- | --- |
| RNF-01 | Presente | Zero solleciti ingiustificati in tutte le simulazioni, ricontrollo prima dell'invio; senza estratti aggiornati o con movimenti non riconciliati motore e invio fermi (`app/reconciliation/bank_data.py`) |
| RNF-02 | Presente | Una pratica aperta e un'azione in attesa per pratica; una sola azione di sollecito valida per pratica, livello e giorno (indice unico); messaggio «in invio» salvato prima della consegna, mai rimandato da solo (`tests/messaging/test_send_once.py`) |
| RNF-03 | Assente | Solo locale |
| RNF-04 | Non misurato | Anno intero simulato (~2.500 rate) in meno di 1 minuto; mai provato con 20.000 partite |
| RNF-05 | Assente | Solo Mailpit |
| RNF-06 | Presente | `events` in sola aggiunta con trigger, autore e ora; testo esatto del messaggio e rate citate salvati. Niente `before/after` generico: il payload ha identificativi e importi (scelta GDPR) |
| RNF-07 | Assente | `.env` fuori da git; niente TLS, login, MFA |
| RNF-08 | Parziale | Minimizzazione nel registro e nel prompt; conservazione e cancellazione non configurabili, DPA da fare |
| RNF-09 | Parziale | Ogni comando è ripetibile senza effetti; niente backup né obiettivi di ripristino |
| RNF-10 | Presente | Seconda azienda creata toccando solo `config/` (Fase 11) |

## Scenari di test

| # | Stato | Dove / note |
| --- | --- | --- |
| T-01 | Presente | `tests/dunning/test_dunning.py`; giorni da configurazione (Lorvani: +10, vedi sotto) |
| T-02 | Presente | Motore rieseguito lo stesso giorno: nessun cambiamento |
| T-03 | Presente | Livello 1 della riconciliazione; demo Fase 8: 2 solleciti fermati il giorno del pagamento |
| T-04 | Presente | `tests/reconciliation/test_bank_data.py` (allarme solo in dashboard e registro: l'email con la pipeline programmata) |
| T-05 | Presente | Rate sollecitabili per scadenza |
| T-06 | Presente | La pratica si chiude come `paid` (non c'è un motivo `credit_note` separato) |
| T-07 | Presente | Pagamento parziale: stesso livello con il nuovo residuo, una volta |
| T-08 | Presente | Bonifici cumulativi (`combos.py`); conferma solo se la combinazione è unica |
| T-09 | Parziale | Lacuna 9 |
| T-10 | Presente | Blocco sulla fattura; le altre continuano (per fattura, non per rata) |
| T-11 | Presente | Messa in mora sempre da approvare e inviata da una persona |
| T-12 | Presente | `tests/reconciliation/test_riba.py` |
| T-13 | Assente | Lacuna 10 |
| T-14 | Assente | Lacuna 7 (c'è `manca_email` per i referenti senza indirizzo) |
| T-15 | Presente | Pause 8–25 agosto e 23/12–6/1, festivi, giorni d'invio |
| T-16 | Parziale | Il database rifiuta i collegamenti tra aziende (`test_collegamento_tra_aziende_rifiutato`); niente utenti, quindi niente 404 |
| T-17 | Presente | `tests/messaging/test_send_guard.py` |
| T-18 | Assente | Lacuna 11 |

Simulazione dell'anno come test di integrazione: `uv run pytest -m lento`. La specifica la chiede
in un container; qui gira sul database di test locale.

## Checklist

| Domanda | Stato | Note |
| --- | --- | --- |
| Importi interi, rate separate | Presente | `NUMERIC(14,2)` + `Decimal` invece di centesimi interi: equivalente (CLAUDE.md ammette entrambi) |
| Allocazione parziale pagamento→rata | Presente | Con stato proposta / confermata / annullata e trigger sui limiti |
| Reimport senza duplicati | Presente | |
| Riconciliazione che blocca gli invii se fallisce | Parziale | Blocca il cliente con proposte o movimenti in coda; nessun blocco generale |
| Motore separato dall'invio | Presente | `engine.py` scrive `dunning_actions`, `app/sending/dispatcher.py` invia |
| Regole di precedenza complete | Parziale | Mancano segmenti, «riconciliazione non eseguita», salto dopo promessa mancata |
| Macchina a stati esplicita | Parziale | Lacuna 17 |
| Chiave di idempotenza per invio | Presente | Indice unico pratica + livello + giorno; stato «in invio» |
| Residuo ricontrollato prima dell'invio | Presente | Con blocchi, promesse e abbinamenti in attesa; azioni approvate da più di 3 giorni superate |
| Template versionati e snapshot | Parziale | Snapshot sì (`dunning_action_items`, testo salvato); versioni solo in git |
| Risposte lette e collegate | Presente | Per indirizzo della pratica, In-Reply-To, mittente |
| Livelli formali in approvazione | Presente | |
| Isolamento nel database | Parziale | FK composte sì, RLS no |
| Segreti, MFA, audit append-only | Parziale | Segreti e audit sì; login e MFA no |
| Dry-run, kill switch, allarmi | Parziale | `simula` e `approval_mode: all` fanno da dry-run; interruttore per azienda e generale; allarmi solo in dashboard |
| DSO e tempo operatore prima/dopo | Parziale | DSO e pagina Stima con ipotesi; nessuna misura reale né baseline |

## Dove il prototipo è diverso per scelta (da tenere)

Scelte misurate o confermate nelle fasi; cambiarle per seguire la specifica peggiorerebbe il sistema.

- **Nessuna ricerca libera su sottoinsiemi** (specifica: 10 rate, ± 0,05 €, automatico a 0,90).
  Con 30 rate aperte un importo qualsiasi coincide con un sottoinsieme sbagliato con buona
  probabilità; il prototipo cerca solo combinazioni plausibili e conferma solo se uniche (Fase 5).
- **Nessun abbuono** (specifica: ≤ 5 €). Il residuo resta nello scadenzario e sotto 25 € non si
  sollecita (Fase 6, decisione C).
- **Documento già importato e diverso:** anomalia, nessuna nuova versione (un documento emesso
  non si modifica; si rettifica con una nota di credito).
- **Primo sollecito a +10 giorni** (specifica: +3). Con +3 o +7 si incrociano i bonifici dei
  puntuali (weekend, festivi, estratto visibile il giorno dopo); la specifica stessa, nella
  regola «data di competenza», va nella stessa direzione. Resta configurabile.
- **Residuo calcolato, mai salvato** (specifica: `open_cents` ricalcolato in transazione): stesso
  principio, più forte (vista sulle allocazioni confermate, regola di CLAUDE.md).
- **Stati della pratica ricavati**, non salvati: stessa logica del residuo. Se serve leggibilità,
  meglio una vista con lo stato calcolato che una seconda fonte di verità (lacuna 17).
- **Sotto soglia nessun sollecito** (specifica: solo L1).
- **L'LLM non scrive i testi:** scrive solo la frase d'apertura, ricevendo categorie e mai dati;
  la messa in mora non passa mai dall'LLM. È più prudente della specifica («bozza in
  approvazione»).
- **Soglie del classificatore 0,80 / 0,90** invece di 0,85: da rivedere insieme alla lacuna 4.

## Cosa fa il prototipo e la specifica non prevede

- Dataset sintetico con la verità e misure riproducibili (`synthetic/evaluate_*`), prove a
  mutazioni, simulazione dell'anno come test.
- FatturaPA firmata `.p7m`, validazione XSD, report delle anomalie d'importazione.
- IBAN dei clienti imparati con stato (confermato / suggerito / rifiutato); Ri.Ba. insolute che
  annullano l'allocazione; restituzioni collegate all'incasso.
- Ringraziamento al saldo e conferma scritta della promessa al cliente.
- Controllo dei dati nel testo: ogni importo, data, fattura e IBAN del messaggio deve tornare con
  quelli calcolati, anche dopo una modifica a mano.
- Copia di cortesia in PDF ricostruita dall'XML originale.
- Testi in italiano e inglese secondo il paese del cliente.
- Categorie di risposta in più (`contatto_errato`, `dilazione`), inoltro delle contestazioni a
  qualità e commerciale, difese contro le istruzioni nascoste nelle email.
- Validatore della configurazione con suggerimenti, generatore di aziende finte dal YAML,
  questionario di onboarding.
- Pagina Stima (ore e liquidità), Simulatore delle risposte, demo preparabile in un minuto.

## Proposta di ordine (priorità attuale: prima la demo)

Nessuna lacuna tocca la demo: lì la giornata la guida una persona e Mailpit fa da casella.

1. **Dopo la demo, insieme ai 7 punti di sicurezza:** lacune 1–5. Sono tutte S e sono quelle che
   possono mandare un sollecito sbagliato o fermarne uno giusto.
2. **Prima del pilota:** 6 (login e RLS, già nella lista di sicurezza), 7 e 18 (provider reale,
   hosting, backup), 8 (pipeline programmata con allarmi, o almeno un controllo all'avvio della
   giornata).
3. **Durante il pilota, se l'azienda li chiede:** 9–16.
4. **Dopo:** 17, 19–21.

Decisioni tue prima di toccare il codice: promessa mancata con salto immediato o no (lacuna 9);
soglia del classificatore a 0,85 (lacuna 4); segmenti sì o no per il pilota (lacuna 10).
