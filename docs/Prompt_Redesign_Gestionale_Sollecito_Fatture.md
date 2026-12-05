# Prompt per il redesign di un gestionale di sollecito fatture

Agisci come un **Senior Product Designer, UI/UX Designer e Frontend Developer specializzato nella realizzazione di applicazioni SaaS B2B premium**.

Devi riprogettare completamente l'interfaccia grafica di un sistema aziendale per la gestione delle fatture, il monitoraggio degli incassi e l'invio dei solleciti di pagamento ai clienti.

Il progetto dispone già di una prima versione dell'interfaccia, ma il risultato grafico attuale non è soddisfacente. Non limitarti a modificare colori, font o spaziature: voglio un vero redesign dell'esperienza visiva, con una nuova identità grafica, una struttura elegante, una navigazione intuitiva e un'esperienza utente di livello professionale.

L'obiettivo è ottenere un prodotto che sembri un software gestionale SaaS premium, pronto per essere presentato a un cliente aziendale: pulito, raffinato, coerente, moderno e concretamente utilizzabile.

**La qualità estetica è una priorità assoluta, ma non deve mai compromettere chiarezza, accessibilità e funzionalità.**

---

## 1. Direzione artistica e identità visiva

Adotta uno stile **Premium Fintech**: contemporaneo, minimale, luminoso e sofisticato. Prendi come riferimento qualitativo l'approccio progettuale di prodotti come Stripe, Linear, Ramp, Brex e Notion, senza copiarne direttamente l'interfaccia.

L'applicazione deve trasmettere:

- Professionalità e affidabilità.
- Solidità e precisione amministrativa.
- Controllo e chiarezza finanziaria.
- Efficienza operativa.
- Modernità tecnologica.

### Palette cromatica definitiva: tonalità di blu

L'intera identità visiva deve essere costruita attorno a una palette di blu. Il blu deve rappresentare la vera identità del prodotto, non essere semplicemente un colore applicato ai pulsanti.

| Ruolo | Colore | Utilizzo |
|---|---|---|
| Blu Navy | `#12264A` | Sidebar e aree principali scure |
| Blu Royal | `#2455C3` | Pulsanti primari, link e azioni principali |
| Blu Sapphire | `#4C7FF0` | Grafici, indicatori e accenti |
| Blu Ice | `#DCE8FF` | Selezioni, stati attivi e sfondi secondari |
| Blu Mist | `#F3F7FD` | Sfondo principale dell'applicazione |
| Bianco | `#FFFFFF` | Card, tabelle e superfici |
| Testo principale | `#1B2940` | Titoli e contenuti principali |
| Testo secondario | `#718096` | Etichette e informazioni secondarie |
| Bordi | `#E5EAF2` | Separazioni e contorni delicati |

La direzione visiva consigliata è:

- Sidebar blu navy profonda, con logo bianco e icone azzurro chiaro.
- Area di lavoro prevalentemente chiara, con sfondo blu mist e superfici bianche.
- Pulsanti principali blu royal.
- Grafici con diverse gradazioni di blu sapphire.
- Tabelle pulite, con selezioni in blu ice.
- Card bianche con ombre quasi impercettibili e bordi delicati.

Usa il verde, l'arancione e il rosso esclusivamente per comunicare gli stati operativi delle fatture: pagata/regolare, in scadenza/attenzione, scaduta/critica. Mantieni queste tinte sobrie e non lasciare che competano con il blu, che deve restare il colore dominante.

Evita gradienti eccessivi, colori elettrici, contrasti aggressivi e variazioni cromatiche casuali. Garantisci un contrasto sufficiente per la leggibilità.

### Linguaggio visivo

- Layout ordinato e ampio uso dello spazio bianco.
- Gerarchia visiva chiara e coerente.
- Tipografia moderna, leggibile e ben dimensionata.
- Icone sottili, coerenti e professionali, preferibilmente Lucide.
- Bordi leggeri e raggi di curvatura moderati.
- Ombre discrete, usate con parsimonia.
- Micro-interazioni fluide e non invadenti.
- Grafici moderni e tabelle facili da consultare.
- Badge di stato sobri e riconoscibili.

Non usare emoji come sostituti delle icone.

---

## 2. Struttura generale dell'applicazione

### Sidebar laterale

Crea una sidebar elegante, fissa e ben organizzata, preferibilmente in blu navy. Deve contenere:

- Logo aziendale e nome del software.
- Dashboard.
- Fatture.
- Scadenziario.
- Solleciti.
- Clienti.
- Incassi.
- Report e statistiche.
- Automazioni.
- Impostazioni.

La voce selezionata deve essere immediatamente riconoscibile tramite un indicatore grafico discreto ma evidente. Nella parte inferiore inserisci profilo utente, nome e ruolo, impostazioni account e controllo per comprimere/espandere la sidebar.

### Header superiore

Deve contenere:

- Titolo della pagina corrente ed eventuale breadcrumb.
- Campo di ricerca globale.
- Centro notifiche.
- Avatar dell'utente.
- Azioni contestuali, quando utili.

La navigazione deve essere semplice e immediata.

---

## 3. Dashboard principale

La dashboard è il centro di controllo del sistema. Deve essere d'impatto, ma soprattutto consentire di comprendere rapidamente la situazione finanziaria e amministrativa dell'azienda.

### KPI principali

Crea card statistiche moderne per visualizzare:

1. Totale fatture da incassare.
2. Fatture scadute.
3. Importo complessivo degli insoluti.
4. Solleciti inviati nel periodo.
5. Incassi ricevuti nel mese.
6. Percentuale di fatture recuperate.

Ogni card deve includere, quando disponibili:

- Numero o importo principale ben visibile.
- Etichetta descrittiva.
- Confronto con il periodo precedente.
- Indicatore positivo o negativo.
- Piccolo grafico sparkline, se utile.
- Icona coerente.

Evita card enormi e inutilmente decorative.

### Grafici

Inserisci grafici moderni e leggibili per rappresentare:

- Andamento degli incassi nel tempo.
- Evoluzione degli insoluti.
- Distribuzione delle fatture per stato.
- Andamento dei solleciti inviati e dei pagamenti recuperati.

Prevedi tooltip, legende semplici e colori coerenti con la palette blu.

### Sezione operativa

Nella parte inferiore della dashboard inserisci:

**Fatture che richiedono attenzione**, con cliente, numero fattura, data di scadenza, giorni di ritardo, importo, stato e prossima azione consigliata.

**Attività recenti**, con ultimi solleciti inviati, pagamenti registrati, fatture scadute, risposte ricevute dai clienti ed eventuali anomalie.

**Azioni rapide**, come registrare un pagamento, inviare un sollecito, inserire una fattura e aggiungere un cliente.

La dashboard deve rispondere immediatamente a tre domande:

1. Quanti soldi deve ancora incassare l'azienda?
2. Quali clienti richiedono attenzione?
3. Quali azioni devo eseguire oggi?

---

## 4. Sezione fatture

Consenti di consultare e gestire tutte le fatture tramite una tabella professionale, moderna e altamente leggibile.

### Colonne suggerite

- Checkbox di selezione.
- Numero fattura.
- Cliente.
- Data emissione.
- Data scadenza.
- Importo.
- Importo residuo.
- Giorni di ritardo.
- Stato fattura.
- Ultimo sollecito.
- Azioni.

### Funzionalità

Prevedi ricerca immediata, filtri avanzati, filtri per stato, periodo e cliente, ordinamento delle colonne, paginazione, selezione multipla, azioni massive ed esportazione.

Gli stati devono essere rappresentati con badge distintivi e sobri:

- Da saldare.
- In scadenza.
- Scaduta.
- Sollecito inviato.
- In contestazione.
- Parzialmente pagata.
- Pagata.

Aprendo una fattura, mostra una pagina di dettaglio oppure un pannello laterale moderno, senza far perdere all'utente il contesto della tabella.

---

## 5. Dettaglio fattura

Questa è una delle schermate più importanti. L'operatore deve comprendere immediatamente la situazione di una singola fattura.

### Informazioni generali

Mostra numero fattura, cliente, data di emissione, data di scadenza, importo totale, importo pagato, importo residuo e stato.

### Timeline delle attività

Realizza una timeline verticale elegante che riporti tutti gli eventi disponibili:

- Inserimento della fattura.
- Invio del primo sollecito.
- Invio del secondo sollecito.
- Eventuali comunicazioni.
- Promesse di pagamento.
- Registrazione degli incassi.
- Chiusura della posizione.

Ogni evento deve mostrare data, ora, descrizione e utente responsabile, quando disponibile.

### Azioni disponibili

Prevedi pulsanti chiari per inviare un sollecito, registrare un pagamento, modificare la fattura, aggiungere una nota, visualizzare il documento, segnare la posizione come contestata e consultare lo storico delle comunicazioni.

Le azioni più importanti devono essere evidenti, senza sovraccaricare la pagina.

---

## 6. Sistema di sollecito

Questa è la funzionalità centrale dell'applicazione. La schermata deve essere particolarmente curata e intuitiva. Deve essere possibile gestire i solleciti manualmente e, se previsto dal sistema, in modo automatizzato.

### Elenco solleciti

Mostra una tabella con:

- Cliente.
- Numero fattura.
- Importo.
- Giorni di ritardo.
- Livello di sollecito.
- Data di invio.
- Canale utilizzato.
- Esito.
- Prossima azione.

Prevedi diversi livelli: primo sollecito, secondo sollecito, ultimo sollecito e sollecito personalizzato. Usa colori progressivi e discreti per distinguere i livelli di urgenza, mantenendo la palette blu come identità dominante.

### Invio sollecito

Crea un flusso di invio estremamente curato. L'operatore deve poter:

1. Selezionare il cliente e la fattura.
2. Selezionare il livello di sollecito.
3. Selezionare il canale di invio.
4. Verificare il destinatario.
5. Modificare il messaggio.
6. Visualizzare un'anteprima realistica.
7. Confermare l'invio.

Prevedi un editor per il testo dell'email con variabili dinamiche, ove supportate:

- Nome cliente.
- Numero fattura.
- Importo dovuto.
- Data di scadenza.
- Giorni di ritardo.
- Coordinate o riferimenti di pagamento.

L'anteprima deve sembrare una vera email professionale, con intestazione, corpo del messaggio e firma aziendale.

**Prima dell'invio deve essere sempre possibile verificare esattamente il contenuto della comunicazione.** Non simulare un invio reale se l'integrazione backend non è disponibile.

---

## 7. Sezione clienti

Realizza una rubrica clienti elegante, ordinata e funzionale.

### Tabella clienti

Mostra nome cliente, partita IVA, email, telefono, fatture aperte, totale insoluto, ultimo pagamento e stato del cliente.

### Dettaglio cliente

Includi:

- Informazioni anagrafiche.
- Riepilogo finanziario.
- Elenco fatture.
- Storico pagamenti.
- Storico solleciti.
- Note interne.
- Eventuali promesse di pagamento.
- Recapiti e referenti.

Dai particolare importanza alla visualizzazione della situazione economica del singolo cliente.

---

## 8. Sezione scadenziario

Crea una sezione dedicata alla pianificazione delle scadenze, con:

- Visualizzazione calendario.
- Visualizzazione lista.
- Filtri temporali.
- Scadenze imminenti.
- Scadenze già superate.
- Fatture in attesa di pagamento.

La rappresentazione deve essere chiara e immediata, senza rendere il calendario troppo complesso.

---

## 9. Sezione report

Realizza una sezione di analisi con indicatori e grafici per:

- Totale fatturato.
- Totale incassato.
- Totale insoluti.
- Tempo medio di incasso.
- Tasso di recupero crediti.
- Numero medio di solleciti per fattura.
- Clienti maggiormente insolventi.
- Evoluzione degli incassi.

I report devono poter essere filtrati per periodo e, quando applicabile, per cliente.

---

## 10. Componenti, micro-interazioni e stati dell'interfaccia

Non trascurare i dettagli. L'interfaccia deve dare la sensazione di essere un prodotto realmente sviluppato e rifinito.

Prevedi:

- Hover delicati sulle righe delle tabelle.
- Transizioni fluide tra schermate.
- Dropdown moderni.
- Modali eleganti.
- Toast di conferma ed errore.
- Skeleton loading.
- Stati vuoti ben progettati.
- Tooltip informativi.
- Feedback visivo dopo le azioni.
- Conferme per operazioni importanti.
- Menu contestuali ordinati.

Mantieni coerenza tra tutti i componenti e rispetta la palette cromatica definita.

---

## 11. Dati dimostrativi

Non lasciare schermate vuote o componenti senza contenuto. Utilizza dati realistici di esempio, in lingua italiana e coerenti con il contesto di un'azienda italiana:

- Clienti italiani.
- Numeri fattura plausibili.
- Importi in euro.
- Date nel formato `DD/MM/YYYY`.
- Partite IVA esclusivamente dimostrative.
- Fatture con diversi stati.
- Solleciti con date ed esiti differenti.

I dati devono essere coerenti tra le varie sezioni: una fattura presente nella dashboard deve essere ritrovabile anche nell'elenco fatture e nella scheda cliente.

I dati di esempio devono essere chiaramente distinguibili da quelli reali e non devono essere presentati come dati aziendali autentici.

---

## 12. Responsive design

L'applicazione deve funzionare correttamente su desktop, laptop, tablet e smartphone.

La versione desktop è il riferimento principale, ma quella mobile non deve essere una semplice riduzione della versione desktop. Adatta navigazione, tabelle, card e azioni alle dimensioni dello schermo, mantenendo leggibilità e facilità d'uso.

---

## 13. Requisiti tecnici e implementazione

Prima di intervenire:

1. Analizza il progetto esistente.
2. Identifica framework, librerie, struttura delle cartelle e componenti già presenti.
3. Comprendi quali funzionalità sono già operative.
4. Individua gli elementi grafici che rendono l'attuale interfaccia poco professionale.
5. Mantieni le funzionalità esistenti, salvo incompatibilità motivate.

Non modificare inutilmente backend, API, database o logica applicativa. Mantieni la compatibilità con l'architettura esistente. Riutilizza correttamente componenti, librerie e sistemi di autenticazione già presenti.

Crea componenti riutilizzabili e mantieni il codice organizzato. Se una funzionalità backend non è disponibile, realizza una simulazione frontend funzionante e chiaramente separata dalla logica reale. Non inventare integrazioni o operazioni che sembrino realmente eseguite.

---

## 14. Regole fondamentali di qualità

- Non creare una dashboard generica.
- Non utilizzare layout preconfezionati senza personalizzazione.
- Non riempire ogni spazio disponibile con card.
- Non abusare di gradienti, bordi, ombre e colori.
- Non utilizzare font troppo piccoli.
- Non rendere le tabelle visivamente pesanti.
- Non inserire elementi decorativi privi di utilità.
- Non sacrificare la leggibilità per ottenere un design appariscente.
- Non cambiare arbitrariamente la palette tra una sezione e l'altra.
- Non lasciare pulsanti o controlli che sembrino funzionanti ma non eseguano alcuna azione.

Ogni componente deve avere una motivazione funzionale e una precisa coerenza estetica.

---

## 15. Controllo finale e rifinitura estetica

Non fermarti alla prima versione. Dopo aver realizzato il redesign:

1. Rivedi tutte le schermate.
2. Verifica la coerenza dei componenti.
3. Controlla allineamenti, spaziature, dimensioni e tipografia.
4. Verifica che non esistano schermate incomplete.
5. Controlla che tutti i pulsanti e i controlli principali funzionino.
6. Correggi eventuali problemi responsive.
7. Effettua un ultimo passaggio di rifinitura estetica.

Poi comportati come un **Creative Director specializzato in prodotti SaaS premium** e valuta criticamente il risultato. Non chiederti soltanto se funziona: chiediti se è davvero bello, moderno, distintivo e all'altezza di un prodotto professionale.

Individua autonomamente tutti gli elementi che sembrano generici, poco eleganti, disallineati, troppo standard o visivamente poco convincenti. Migliora gerarchia visiva, composizione delle schermate, spaziature, tipografia, tabelle, card, sidebar, grafici, badge, modali, pannelli laterali e micro-interazioni.

Apporta direttamente al codice tutte le modifiche necessarie. Non limitarti a descrivere ciò che faresti.

---

## 16. Risultato finale atteso

Voglio un prodotto che, appena aperto, trasmetta la sensazione di utilizzare un software gestionale moderno, affidabile e di fascia alta.

La dashboard deve essere esteticamente memorabile, le tabelle estremamente curate, la navigazione naturale e l'intero sistema caratterizzato da una forte coerenza visiva.

**Priorità assoluta: realizzare un'interfaccia bellissima da vedere, professionale, moderna, basata su una palette di blu e realmente utilizzabile. Non voglio un semplice gestionale con qualche card colorata: voglio un prodotto con una vera identità visiva.**

Procedi direttamente all'implementazione nel progetto esistente e non limitarti a fornire una descrizione o un mockup statico.
