# Messa in servizio su una VM

Una sola VM Linux con Docker e systemd: niente orchestratori. Database, migrazioni e server
web in Docker Compose (`deploy/compose.yaml`); giornata, backup e avvisi li lanciano i timer
di systemd (`deploy/systemd/`). Provato in locale con colima e nel job Docker della CI.

Prima dei dati reali restano: HTTPS (proxy sulla VM, sotto), record DNS dell'invio
(`docs/ONBOARDING.md`), copia fuori sede e cifrata dei backup, accordi sulla privacy
(`docs/GDPR.md`).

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

## Prova in locale (colima)

```bash
brew install colima docker docker-compose docker-buildx && colima start --cpu 2 --memory 4
export SOLLECITO_ETC=$PWD/data/deploy-prova/etc SOLLECITO_BACKUP=$PWD/data/deploy-prova/backup
# segreti finti e configurazione in data/deploy-prova/etc (fuori da git), poi come sopra
```

- Compose e buildx sono plugin di Docker: Homebrew chiede di aggiungere a
  `~/.docker/config.json` la riga `"cliPluginsExtraDirs": ["/opt/homebrew/lib/docker/cli-plugins"]`.
  Controllo: `docker buildx version` e `docker compose version`.
- Con buildx l'immagine si costruisce con BuildKit, come in CI e sulla VM. Senza, Docker
  ripiega sul vecchio builder con un avviso: il 12/12/2026 i due hanno dato la stessa
  immagine (configurazione, utente 10001, `TZ=Europe/Rome`, file e librerie con le stesse
  impronte, nessun segreto nella storia), ma il riferimento è BuildKit.
- colima monta solo la cartella di casa: le cartelle di prova vanno sotto il progetto.
