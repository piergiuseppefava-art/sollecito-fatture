# SPEC — «Sollecito Fatture», video di lancio (45 s)

Fonte: prompt dell'utente del 2026-12-06 (storyboard e tempi suoi). Correzioni concordate: niente
voce; musica minimal + effetti sincronizzati; nomi inventati della demo (non coperti); etichette
vere dell'app («Già pagato», «Promessa», «Contestazione»); invio come ambiente dimostrativo;
numeri delle prove non usati; GitHub fuori finché il repository non esiste (variabile vuota).

```text
GOAL:    un titolare o un responsabile amministrativo di una PMI capisce cosa fa il prodotto,
         che le decisioni restano a una persona, e si ricorda il nome (niente richiesta di
         azienda pilota: tolta il 2026-12-10).
OUTPUT:  HyperFrames, 1920 x 1080, 30 fps (poi adattamento 9:16 a parte)
TIME:    45 s x 30 = 1350 fotogrammi; musica: letto lento, tempo dal brano scelto
LOOK:    fondo avorio caldo #F5F2EC (piano), seconda superficie sabbia #ECE6DC;
         inchiostro antracite #1D1F23, secondario #5F5A52, spento #A8A196;
         accento rosso #B4322B (lo stesso «crit» dell'app) SOLO su ciò che è scaduto o va
         guardato, nient'altro;
         il prodotto resta com'è: superfici bianche #FFFFFF, bordo #E5EAF2, blu #2455C3,
         ok #1E7D55/#E6F4ED, warn #A4610B/#FDF1DF, crit #B4322B/#FBE9E7, testo #1B2940;
         carattere unico Onest (quello dell'app): titoli 700, 84 px, tracking -2,5%;
         testo 500, 34 px; dati dell'interfaccia 26-32 px (mai sotto 28 px se da leggere);
         profondità: ombra 0 18px 40px rgba(29,31,35,0.10) + 0 2px 6px rgba(29,31,35,0.06),
         raggio 16 px sulle schede, bordo 1,5 px; niente grana, niente vignettatura.
OBJECTS: fattura di carta (scheda bianca: «FATTURA 869/2026», cliente, scadenza, importo,
         timbro «Scaduta da 38 giorni»); estratto conto (striscia con righe data, ordinante,
         importo); schermate vere (dashboard del mattino e della sera, screenshot 2x);
         pezzi dell'app ricostruiti con i suoi colori e testi veri (carica estratto, righe
         movimento/rata con l'esito, sollecito con «Dati calcolati dal codice», decisione
         con «Approva», risposta del cliente con la categoria); cursore grande (56 px).
         Marchio: documento con angolo piegato, antracite, con un segno di spunta blu
         #2455C3 al posto dell'ultima riga; scritta «Sollecito» 700 + «Fatture» 400.
MOTION:  arrivi expo.out / power4.out (0,5-0,8 s); camera power2.inOut (0,6-0,9 s);
         uscite power3.in, 40-50% più corte; titoli per parola grigio→inchiostro, 0,08 s
         tra le parole, nessuno spostamento; poi fermi finché escono;
         stagger righe 0,35 s; numeri che contano 1,2-1,6 s poi fermi.
SHOTS:
  S1 00:00-06:00 IL PROBLEMA. Fotogramma 0 già pieno: a destra 5 fatture di carta e un
     estratto conto sovrapposti (rotazioni ±4°), a sinistra il titolo in due righe.
     Camera: una spinta lenta 1,00→1,06 (power2.inOut, 6 s). 0,6/1,2/1,8 s: si stampano tre
     timbri rossi «Scaduta da …» (pop). Titolo «Quante ore perdi a inseguire i pagamenti?»
     parola per parola da 0,4 s. Uscita 5,2-6,0: carte sfocate via, la fattura 1243/2026 resta
     e cresce oltre il quadro (oggetto che diventa il mondo) → bianco.
  S2 06:00-11:00 IL PRODOTTO. Dal bianco la dashboard vera (mattino) si posa a destra,
     uscendo dal bordo; a sinistra marchio (spunta che si disegna) e «Sollecito Fatture»,
     poi «Il controllo degli incassi, in un unico posto.» e «Demo con dati sintetici».
     8,6 s: camera verso «Da fare oggi»; cursore entra, 10,3 s clic su «Carica l'estratto
     conto di oggi»; iride dal punto del clic → S3.
  S3 11:00-19:00 IMPORTA, RICONCILIA, AGGIORNA. Riga di titolo in alto che si accende parola
     per parola: «Importa.» (11,3) «Riconcilia.» (13,5) «Aggiorna gli incassi.» (16,4),
     le precedenti restano spente. Scheda «Carica estratto conto»: i due file del giorno
     entrano nell'area, clic su «Importa e riconcilia» (12,6). La scheda si allarga in due
     colonne: 5 movimenti veri a sinistra, le rate a destra; linee che si disegnano, esito
     «Abbinato» per 4 righe (certe), la quinta (Laurent, 13,63 € in meno) tratteggiata con
     «Da confermare» e il motivo vero. Rata 1243/2026 di C.M.B. senza pagamento, «Scaduta».
     16,4-19: i residui scendono a 0,00 € → «Pagato»; avviso vero «2 estratti importati,
     15 incassi abbinati».
  S4 19:00-27:00 IL SOLLECITO GIUSTO. La riga 1243/2026 si stacca e diventa l'intestazione
     del sollecito vero: «Sollecito 1 · C.M.B. Strutture S.r.l.», «Da approvare», cliente,
     canale, destinatario, importo 7.985,42 €, ritardo 11 giorni (rosso). A destra «Dati
     calcolati dal codice» (lucchetto): fattura, scadenza 27/08/2026, residuo, IBAN, che
     entrano come tessere bloccate. Sotto, i passi configurati per l'azienda (sollecito 1
     cortese → sollecito 2 fermo → telefonata → messa in mora PEC → recupero legale) con i
     giorni veri; la luce resta sul primo e scorre sugli altri come illustrazione.
     Titolo «Il sollecito giusto. Al momento giusto.»
  S5 27:00-35:00 CONTROLLO UMANO E AI. Anteprima vera del testo + scheda «Decisione»;
     cursore, clic su «Approva» (28,5): «Da approvare» → «Approvato, da inviare» e «deciso
     da Giulia Ferri»; nota «Invio di prova: ambiente dimostrativo». 30,0: arriva la risposta
     di C.M.B. (testo vero, «dato non fidato»), si legge, categoria «Promessa · sicura al
     95%» → «Solleciti sospesi fino al 18/09/2026». 32,4: risposta di Colombo «Contestazione
     · sicura al 97%» → «Sollecito bloccato sulla fattura 1338/2026» + «Da fare: gestire la
     contestazione» (decide una persona). Titolo «L'intelligenza artificiale aiuta. Tu
     mantieni il controllo.»
  S6 35:00-40:00 IL QUADRO. Ritorno alla dashboard vera (sera) come in S2; due indicatori
     ricostruiti sopra contano dai valori del mattino a quelli della sera, veri: Insoluti
     743.389 € → 669.417 €, Incassato nel mese 240.178 € → 322.587 €. Titolo «Meno attività
     manuali. Più controllo sugli incassi.»; «Dati dimostrativi» resta visibile.
  S7 40:00-45:00 CHIUSURA (rifatta il 2026-12-10, senza la richiesta di un'azienda pilota).
     Avorio. Risponde alla domanda di S1: «Smetti di inseguire / i pagamenti.» parola per
     parola, sopra la scritta «Sollecito Fatture»; «Li segue il sistema. Le decisioni restano
     tue.»; sotto, firma discreta (Piergiuseppe Fava, email, LinkedIn; GitHub solo quando il
     repository sarà pubblico). A destra il marchio in grande si disegna; 0,55 s il timbro
     rosso «Scaduta» di S1 si stampa sul foglio (pop), 1,35 se ne va e 1,55 al suo posto si
     disegna la spunta blu (chime). Fermo fino a 44,5, poi dissolvenza pulita.
SOUND:   letto minimal (ambient elettronico, piano o synth morbido, basso caldo, pulsazione
         leggera), più presente sul finale; effetti: clic sui 3 clic del cursore, pop leggero
         sui timbri e sugli esiti, tono di conferma sugli abbinamenti, notifica all'arrivo
         delle risposte, fruscio di carta in S1, whoosh (2-3 versioni) sui passaggi di scena.
BANNED:  vuoto scuro con piccoli oggetti al centro; bagliori, particelle, gradienti viola/blu,
         schede di vetro; serif, corsivi, etichette monospace maiuscole, numerazioni «01/02»;
         tutto centrato; tutto che sfuma e sale; titoli che si muovono dopo essersi posati;
         angoli e cornici decorative; tre schede in fila; titolo sopra uno screenshot
         scurito; logo in un angolo; interfaccia inclinata in 3D; schermate inventate;
         numeri non presi dalla demo; persone sorridenti; rosso su ciò che non è scaduto.
QA:      t=0 (miniatura piena e leggibile), 3,0 (titolo S1 intero), 7,5 (marchio + dashboard),
         10,3 (clic), 15,5 (linee e «Da confermare»), 18,5 (residui a zero + avviso),
         23,5 (dati bloccati), 26,0 (passi), 28,7 (approvato), 31,6 (promessa sospesa),
         34,0 (contestazione), 38,5 (indicatori della sera), 43,5 (chiusura e firma leggibili).
```
