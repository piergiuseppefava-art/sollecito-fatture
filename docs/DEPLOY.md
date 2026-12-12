# Messa in servizio su una VM

Una sola VM Linux con Docker e systemd: niente orchestratori. Database, migrazioni e server
web in Docker Compose (`deploy/compose.yaml`); giornata, backup e avvisi li lanciano i timer
di systemd (`deploy/systemd/`). Provato in locale con colima e nel job Docker della CI.

Prima dei dati reali restano: HTTPS (proxy sulla VM, sotto), record DNS dell'invio
(`docs/ONBOARDING.md`), copia fuori sede e cifrata dei backup, accordi sulla privacy
(`docs/GDPR.md`).

## Prova completa in locale

Sul Mac, con colima, dalla cartella del progetto: tutto il servizio da volumi vuoti fino al
ripristino verificato, in circa 5 minuti. Tutto resta in `data/deploy-prova/` (fuori da git):
segreti finti, configurazione, backup. Nessuna email parte (l'azienda di prova usa Mailpit,
che qui non c'è) e nessuna chiamata a Claude (nessuna risposta da classificare).

**Prima volta soltanto.** Docker, Compose e buildx con Homebrew:

```bash
brew install colima docker docker-compose docker-buildx
```

Homebrew chiede di aggiungere a `~/.docker/config.json` la riga
`"cliPluginsExtraDirs": ["/opt/homebrew/lib/docker/cli-plugins"]`.
Se va bene, `docker compose version` e `docker buildx version` stampano la versione.

Tutti i comandi seguenti vanno nello **stesso terminale**, nell'ordine: il passo a definisce
le variabili e il comando abbreviato `dc` che usano gli altri.

### a. Partire da volumi vuoti

```bash
colima start --cpu 2 --memory 4
export SOLLECITO_ETC=$PWD/data/deploy-prova/etc SOLLECITO_BACKUP=$PWD/data/deploy-prova/backup
dc() { docker compose -f deploy/compose.yaml "$@"; }
dc --profile attivita down -v
rm -rf data/deploy-prova && mkdir -p "$SOLLECITO_BACKUP" \
    "$SOLLECITO_ETC"/segreti/app "$SOLLECITO_ETC"/segreti/proprietario "$SOLLECITO_ETC"/config/tenants
```

Se va bene: colima scrive `done` (o che è già acceso); `down -v` scrive
`Volume sollecito_pgdata Removed` e `Volume sollecito_dati Removed` se c'erano, altrimenti
niente. Nessun errore.

Poi segreti finti (password nuove a ogni prova) e configurazione:

```bash
own=$SOLLECITO_ETC/segreti/proprietario app=$SOLLECITO_ETC/segreti/app
pw=$(openssl rand -hex 16) apw=$(openssl rand -hex 16)
printf '%s' "$pw" > $own/POSTGRES_PASSWORD
printf 'postgresql+psycopg://sollecito:%s@db:5432/sollecito' "$pw" > $own/DATABASE_URL
printf 'postgresql://sollecito:%s@db:5432/postgres' "$pw" > $own/PG_ADMIN_URL
printf 'postgresql+psycopg://sollecito_app:%s@db:5432/sollecito' "$apw" > $own/DATABASE_URL_APP
cp $own/DATABASE_URL_APP $app/
openssl rand -hex 32 > $app/WEBHOOK_TOKEN
cp config/tenants/lorvani.yaml $SOLLECITO_ETC/config/tenants/
cp config/servizio.yaml $SOLLECITO_ETC/config/
chmod -R a+rX $SOLLECITO_ETC && chmod 777 $SOLLECITO_BACKUP
ls $own $app
```

Se va bene: l'ultimo comando elenca `DATABASE_URL DATABASE_URL_APP PG_ADMIN_URL
POSTGRES_PASSWORD` e `DATABASE_URL_APP WEBHOOK_TOKEN`. Sulla VM i permessi sono più stretti
(sotto, «Preparare la VM»); qui servono solo perché i container (uid 10001) leggano i file.

### b. Avviare database, migrazioni e web

```bash
dc up -d --build --wait web
dc ps -a --format '{{.Service}}: {{.Status}}'
```

Se va bene: la costruzione dell'immagine (righe `#1 ... DONE`, un paio di minuti la prima
volta, pochi secondi dopo), poi `Container sollecito-db-1 Healthy`,
`Container sollecito-migrate-1 Exited`, `Container sollecito-web-1 Healthy`. Il secondo
comando:

```
db: Up ... (healthy)
migrate: Exited (0) ...
web: Up ... (healthy)
```

`migrate` deve essere uscito con **0**: se no, `dc logs migrate` dice perché.

### c. Controllare /health e /ready

```bash
curl -s http://127.0.0.1:8000/health; echo
curl -s http://127.0.0.1:8000/ready; echo
dc logs web | tail -3
```

Se va bene: `{"stato":"ok"}` (il processo risponde), `{"stato":"pronto"}` (il database
risponde), e le ultime righe del registro del web in JSON
(`{"ora": "...", "livello": "INFO", ...}`), senza indirizzi né parametri delle richieste.

### d. Caricare il dataset ridotto

```bash
dc run --rm -T backup python -m synthetic.generate --small --seed 11
dc run --rm -T backup python -m app.importers.cli dataset --tenant lorvani /app/data/synthetic/seed-11
```

Si usa il servizio `backup` perché ha le credenziali del proprietario; la giornata e il web
no. Se va bene: il primo comando finisce con il conteggio delle allocazioni e
`casi difficili: ...`; il secondo con le anomalie trovate e
`Report completo: /app/data/reports/anomalie_lorvani_....csv`. Le righe `[warning]` sono i
casi difficili messi apposta nel dataset (fattura senza dati di pagamento e simili), non
errori. Possono comparire anche righe JSON del registro.

### e. Lanciare una giornata a mano e leggere il riepilogo

```bash
dc --profile attivita run --rm -T giornata; echo "uscita $?"
```

Se va bene, qualunque sia il giorno o l'ora della prova:

```
lorvani · giornata del <oggi>
  Scadenzario: ...
  Riconciliazione: movimenti esaminati ...
  Esiti di consegna: nessun servizio reale (Mailpit)
  Risposte: niente da fare
  Motore dei solleciti: oggi non si sollecita: estratto conto di orobica fermo al 30/04/2026 (serve almeno il <giorno lavorativo precedente>); ...
  Testi: niente da fare
  Invio: niente da fare
  Conservazione: niente da fare
  Invio fermo: estratti conto non aggiornati: estratto conto di orobica fermo al 30/04/2026 (serve almeno il <giorno lavorativo precedente>); ...
uscita 0
```

«Invio fermo» è il risultato atteso: i movimenti del dataset finiscono ad aprile e la
giornata non importa file, quindi non sollecita né invia. `uscita 1` vuol dire che un passo
non è riuscito (la riga del passo dice quale); `uscita 75` che un'altra giornata era in
corso. Rilanciando lo stesso comando, stesso riepilogo e `uscita 0`: niente doppioni.

### f. Fare un backup

```bash
dc --profile attivita run --rm -T backup
ls data/deploy-prova/backup
```

Se va bene: `Backup in /backup/AAAA-MM-GG-HHMMSS (0.4 MB); tolti 0 backup vecchi`, e la
cartella con lo stesso nome nell'elenco. Dentro: `database.dump`, `file.tar.gz`,
`manifest.json`.

### g. Ripristinare su un database nuovo e leggere la verifica

```bash
dc exec -T db psql -U sollecito -d postgres -c 'CREATE DATABASE sollecito_ripristino'
name=$(ls data/deploy-prova/backup | head -1)
dc --profile attivita run --rm -T backup sh -c "PGPASSWORD=\$(cat /run/secrets/POSTGRES_PASSWORD) \
    python -m scripts.ops.ripristina /backup/$name \
    --verso postgresql+psycopg://sollecito@db/sollecito_ripristino --file /backup/ripristino-file"
echo "uscita $?"
```

Se va bene: `CREATE DATABASE`, poi
`Ripristino verificato: database e file come nel backup; file in /backup/ripristino-file` e
`uscita 0`. Se qualcosa non torna esce con 1 e scrive le differenze (righe per tabella e
per azienda diverse da quelle del backup, revisione delle migrazioni, row level security,
permessi dell'utente dell'app, file diversi o mancanti). Su un database non vuoto si rifiuta
di partire. Se `sollecito_ripristino` c'è già (passo g ripetuto senza ripartire dal passo a),
`CREATE DATABASE` dà errore: ripartire dal passo a.

### h. Fermare tutto e spegnere colima

```bash
dc --profile attivita down -v
colima stop
```

Se va bene: `Container ... Removed`, `Volume sollecito_pgdata Removed`,
`Volume sollecito_dati Removed`, `Network sollecito_default Removed`; poi colima scrive
`done`. Senza `-v` database e dati restano per la prossima prova; `data/deploy-prova/` resta
comunque (il passo a la ricrea).

Note:

- Con buildx l'immagine si costruisce con BuildKit, come in CI e sulla VM. Senza, Docker
  ripiega sul vecchio builder con un avviso: il 12/12/2026 i due hanno dato la stessa
  immagine (configurazione, utente 10001, `TZ=Europe/Rome`, file e librerie con le stesse
  impronte, nessun segreto nella storia), ma il riferimento è BuildKit.
- colima monta solo la cartella di casa: le cartelle di prova vanno sotto il progetto.
- La stessa sequenza gira nel job `docker` della CI (`.github/workflows/test.yml`).

## Cosa gira

| Cosa | Come | Quando |
| --- | --- | --- |
| `db` | `postgres:17`, volume `pgdata`, nessuna porta verso l'esterno | sempre |
| `migrate` | utente dell'app (`scripts.db.ruolo_app`) e `alembic upgrade head`, come proprietario | a ogni `up`, prima del web |
| `web` | uvicorn, utente dell'app, `127.0.0.1:8000` | sempre (`restart: unless-stopped`) |
| `giornata` | `python -m app.daily --tutte`, utente dell'app | timer: 8:00 e 15:00 ora di Roma |
| `backup` | `python -m scripts.ops.backup`, proprietario | timer: 3:30 ora di Roma |
| `avviso` | `python -m app.alerts`: email all'amministratore | quando giornata o backup falliscono |

## La giornata

`python -m app.daily --tutte`, per ogni azienda: scadenzario, riconciliazione, esiti di
consegna, risposte in attesa, motore dei solleciti, testi, invio delle azioni approvate,
conservazione dei messaggi. Rilanciata non crea doppioni.

- **La giornata non importa file.** Fatture ed estratti conto arrivano dall'interfaccia
  (Fatture, Incassi) o dai comandi d'importazione. Se gli estratti non sono aggiornati,
  motore e invio restano fermi e il riepilogo lo dice («Invio fermo: estratti conto non
  aggiornati: ...»): è il segnale per chi deve caricarli.
- **Alle 8** il motore prepara i solleciti e partono quelli già approvati; **alle 15** partono
  quelli approvati in mattinata. Giorni d'invio, festivi e periodi di pausa li decide il file
  dell'azienda (`dunning.send_days`, `skip_holidays`, `quiet_periods`).
- **Finestra d'invio** (`messaging.send_window`, predefinita 08:00-18:00): se la VM era spenta
  alle 8, il timer (`Persistent=true`) fa partire la giornata all'accensione; fuori dalla
  finestra prepara ma non invia. Vale anche per il pulsante «Invia».
- **Una giornata per azienda alla volta**: `pg_try_advisory_lock` su una connessione
  dedicata, preso anche dal pulsante «Invia». Chi lo trova preso rinuncia subito (uscita 75,
  che il servizio systemd considera riuscita). Il blocco è di sessione: **niente pgbouncer in
  modalità transazione** davanti al database, lo perderebbe.
- Un'azienda configurata ma non ancora importata si salta, senza errore.
- Uscita 1 se un passo di un'azienda non riesce: parte l'email all'amministratore.

## Preparare la VM

1. Docker con il plugin compose; l'utente di sistema che amministra nel gruppo `docker`.
2. Il codice in `/opt/sollecito` (clone del repository, o solo `Dockerfile`, `deploy/` e il
   codice: l'immagine si costruisce lì).
3. Cartelle e file (tutto fuori dall'immagine):

   ```
   /etc/sollecito/segreti/app/           DATABASE_URL_APP, WEBHOOK_TOKEN, ANTHROPIC_API_KEY,
                                         credenziali dell'invio (BREVO_<AZIENDA>_..., SES_<AZIENDA>_...)
   /etc/sollecito/segreti/proprietario/  POSTGRES_PASSWORD, DATABASE_URL, PG_ADMIN_URL, DATABASE_URL_APP
   /etc/sollecito/config/tenants/        un file per azienda (docs/ONBOARDING.md)
   /etc/sollecito/config/servizio.yaml   destinatario degli avvisi (config/servizio.yaml)
   /etc/sollecito/ambiente.env           impostazioni non segrete: MAIL_TRANSPORT=ses, ...
   /var/backups/sollecito/               backup
   ```

   - **Un file per segreto**, col nome della variabile e il valore dentro
     (`app/secret_files.py`). I container li vedono in `/run/secrets`, montati in sola
     lettura: mai nell'immagine, mai in `docker inspect` (per questo niente `env_file` per i
     segreti).
   - I container girano come **uid 10001**: segreti, configurazione e backup devono essere
     leggibili da lui e da nessun altro, per esempio
     `chown -R 10001:10001 /etc/sollecito/segreti /var/backups/sollecito` e
     `chmod -R go-rwx /etc/sollecito/segreti`.
   - Il server web riceve solo `segreti/app`: le credenziali del proprietario del database le
     vedono solo migrazioni e backup.
   - URL nei segreti (`db` è il nome del servizio del database):
     `DATABASE_URL=postgresql+psycopg://sollecito:PASSWORD@db:5432/sollecito`,
     `PG_ADMIN_URL=postgresql://sollecito:PASSWORD@db:5432/postgres`,
     `DATABASE_URL_APP=postgresql+psycopg://sollecito_app:ALTRA_PASSWORD@db:5432/sollecito`.
     Password a caso: `python3 -c 'import secrets; print(secrets.token_urlsafe(24))'`.
4. Registro: `deploy/journald/sollecito.conf` in `/etc/systemd/journald.conf.d/`, poi
   `systemctl restart systemd-journald`. I log (JSON, senza dati personali: `docs/GDPR.md`)
   si tengono 30 giorni.
5. Avvio:

   ```bash
   cd /opt/sollecito
   docker compose -f deploy/compose.yaml build
   docker compose -f deploy/compose.yaml up -d --wait web
   curl -s http://127.0.0.1:8000/ready        # {"stato":"pronto"}
   ```

6. Timer:

   ```bash
   cp deploy/systemd/* /etc/systemd/system/
   systemctl daemon-reload
   systemctl enable --now sollecito-giornata.timer sollecito-backup.timer
   systemctl list-timers 'sollecito-*'        # prossime partenze, in ora locale
   ```

7. HTTPS: un proxy sulla VM (Caddy o nginx) verso `127.0.0.1:8000`, solo HTTPS, con i limiti
   di dimensione del README («In produzione»). Il container accetta le intestazioni del
   proxy perché la porta è pubblicata solo su `127.0.0.1`.

## Controlli

- **`/health`**: il processo risponde (non tocca il database). È il controllo di salute di
  Docker.
- **`/ready`**: il database risponde entro 2 secondi; altrimenti 503. Lo usano il rilascio
  (`up --wait`, poi `curl /ready`) e un eventuale controllo esterno.
- Registro: `journalctl -u sollecito-giornata.service`, `journalctl -u sollecito-backup.service`,
  `docker compose -f deploy/compose.yaml logs web`.
- Se giornata o backup non riescono, `OnFailure=` lancia `sollecito-avviso@.service`: le
  ultime 80 righe del registro per email al destinatario di `servizio.yaml`, con il trasporto
  dell'azienda indicata lì. Se quell'azienda invia ancora a Mailpit, l'avviso non parte e
  resta solo nel registro (`journalctl -u 'sollecito-avviso@*'`).

## Aggiornare

```bash
cd /opt/sollecito && git pull
docker compose -f deploy/compose.yaml build
docker compose -f deploy/compose.yaml up -d --wait web   # migrate gira prima del web
```

Le migrazioni vanno solo in avanti: mai `alembic downgrade` sul database vero. Prima di un
aggiornamento con migrazioni, un backup a mano:
`systemctl start sollecito-backup.service`.

## Backup e ripristino

Ogni notte alle 3:30 (non tra le 2 e le 3, che col cambio dell'ora mancano o si ripetono):
`pg_dump` di tutto il database e i file fuori dal database (copie dei file importati,
caricamenti, configurazione delle aziende), con un manifest di righe e impronte; tenuti 14
giorni (`SOLLECITO_BACKUP_GIORNI` in `ambiente.env`).

Ripristino, sempre su un database **vuoto** (non sovrascrive mai), con verifica del risultato:

```bash
docker compose -f deploy/compose.yaml exec -T db \
    psql -U sollecito -d postgres -c 'CREATE DATABASE sollecito_ripristino'
docker compose -f deploy/compose.yaml --profile attivita run --rm -T backup \
    sh -c 'PGPASSWORD=$(cat /run/secrets/POSTGRES_PASSWORD) python -m scripts.ops.ripristina \
           /backup/AAAA-MM-GG-HHMMSS --verso postgresql+psycopg://sollecito@db/sollecito_ripristino \
           --file /backup/ripristino-file'
```

La verifica controlla revisione delle migrazioni, righe per tabella e per azienda, row level
security, permessi dell'utente dell'app, `sollecito_analyze()` e file; se qualcosa non torna
esce con 1 e l'elenco delle differenze. Per tornare in servizio dal database ripristinato:
fermare `web`, cambiare il nome del database negli URL dei segreti (o rinominare i database),
rimettere i file nel volume `dati`, `up -d --wait web`.

Provato: in CI (job Docker) e in locale con colima, backup del dataset ridotto e ripristino
verificato su un database nuovo.
