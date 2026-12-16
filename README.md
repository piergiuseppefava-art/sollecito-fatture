# Sollecito: accounts-receivable automation for Italian manufacturers



https://github.com/user-attachments/assets/9eed236b-2e37-4880-afa3-8526ae68e37c









[![Tests](https://github.com/piergiuseppefava-art/sollecito-fatture/actions/workflows/test.yml/badge.svg)](https://github.com/piergiuseppefava-art/sollecito-fatture/actions/workflows/test.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![PostgreSQL 17](https://img.shields.io/badge/PostgreSQL-17-336791)

*Versione italiana: [README.it.md](README.it.md)*

A working prototype of a service that chases unpaid invoices for small and mid-sized Italian
manufacturers. Every morning it reads the invoices the company has issued and the bank
statements, works out who has paid and who has not, and prepares the right reminder for each
customer: a polite note first, then a firmer one, then a phone call, then a formal notice. It
also reads the customers' replies ("we already paid", "we'll pay on Friday", "the goods
arrived damaged") with Claude and acts on them. A person approves everything that leaves the
building.

> **Status:** end-to-end prototype, tested on **synthetic data only** (two fictional companies,
> one year of invoices, payments and replies). The interface and the emails are in Italian
> because the target users are Italian back offices.

![Dashboard](docs/img/dashboard.png)

## Why it is interesting

Payment reminders sound simple until money is involved. A reminder sent to a customer who paid
last week damages a relationship that took years to build. The whole design follows from one
rule: **when the system is not sure, it asks a person.**

- **Deterministic code for every number, LLM only for language.** Claude classifies customer
  replies and can optionally write a reminder's opening sentence or read a messy payment
  description. It never produces an amount, a date or an IBAN:
  those come from the database and are re-checked after generation. The text of customer
  emails is treated as untrusted data (prompt-injection safe by design).
- **No uncertain automatic match.** Bank payments are matched to invoice instalments by a tiered
  engine (exact references, amounts, combinations of instalments, fuzzy names with
  `rapidfuzz`, IBAN history). Anything ambiguous becomes a proposal or goes to a manual queue.
- **Paid status is derived, never stored.** What is left to pay on an instalment is always
  computed from the payment allocations, in `Decimal`, never `float`.
- **Re-checked right before sending.** The balance is verified again at send time, so a
  payment that arrived after approval stops the email. A message is claimed for sending with
  a single conditional `UPDATE`, so two sends started at the same moment cannot both deliver
  it.
- **Multi-tenant from day one.** Every table carries `tenant_id`; PostgreSQL row-level
  security isolates companies even if the application code has a bug. Everything
  company-specific (payment terms, escalation rules, templates, sending days, bank accounts)
  lives in YAML configuration, not in code.
- **Auditable.** Every action is written to an append-only `events` table that the database
  itself refuses to update or delete.

## Measured results (synthetic ground truth)

The synthetic data generator writes the "truth" next to the data (who really paid what, which
customers are chronic late payers, what each reply means), so every part is measured against
it, not eyeballed.

| Part | Result |
| --- | --- |
| Payment reconciliation | **0 wrong automatic matches** on 25 generated datasets; 98.5% of customer payments matched with no human input on the main dataset (1,700 of 1,726) |
| Dunning engine, 12 months simulated day by day | **0 unjustified reminders**, 0 reminders on holidays or non-sending days, 0 skipped escalation levels |
| Reply classification (Claude) | 100% on a held-out set of 60 replies, stable over 3 runs; 0 critical errors (a dispute is never read as a payment promise) |
| Test suite | 953 tests (pytest, real PostgreSQL), including concurrency tests with two connections, plus a slow test that replays a full year; CI also builds the Docker image and runs a day, a backup and a verified restore |

## Screenshots

| Reconciliation: asks a person when unsure | Reminder: amounts locked, computed by code |
| --- | --- |
| ![Reconciliation](docs/img/riconciliazione.png) | ![Reminder](docs/img/sollecito.png) |

| Customer reply classified by Claude, with the original shown as untrusted text |
| --- |
| ![Replies](docs/img/risposte.png) |

## Architecture

A chain of independent steps that only communicate through the database: if one step stops,
the next ones cannot produce a wrong reminder.

```
 ERP (FatturaPA XML or CSV)            Bank (CSV or ISO 20022 camt.053)
                │                                    │
                └──────────► app/importers ◄─────────┘   idempotent import
                                   │
                                   ▼
                     PostgreSQL  (app/models, migrations in alembic/)
                                   │
        app/receivables    due dates from payment terms, balances, ageing
                                   │
        app/reconciliation which payment settles which instalment (unsure: manual queue)
                                   │
        app/dunning        escalation engine: which action to propose today
                                   │
              human approval (web/, the interface)
                                   │
        app/messaging      text from templates, every amount and date re-checked
                                   │
        app/sending        balance re-checked just before sending, then email
                                   │
                               customers
                                   │ replies
                                   ▼
        app/replies        webhook or mailbox, classification with Claude,
                           holds, payment promises, manual queue
```

## Stack

Python 3.12 · FastAPI · Jinja2 + htmx (server-rendered UI, no SPA) · PostgreSQL 17 with
row-level security · SQLAlchemy 2 + Alembic · Claude API (structured JSON output) · lxml with
the official FatturaPA XSD schemas · rapidfuzz · reportlab · Amazon SES / Brevo for real
sending, Mailpit in development · pytest · uv · ruff · GitHub Actions.

Italian specifics handled: FatturaPA electronic invoices (including signed `.p7m` files),
Ri.Ba. bank receipts, ISO 20022 camt.053 statements, Italian bank holidays, end-of-month
payment terms ("60 gg fine mese"), certified email (PEC) export for formal notices.

## Security and privacy

Done in code: login with roles (admin, operator, read-only) enforced centrally, CSRF and
origin checks, login attempts limited in the database (shared by all server processes),
scrypt password hashes at the OWASP cost, request size limits, a separate database user for the app
without schema rights, row-level security per company, authenticated webhooks, unguessable
reply addresses, message retention and anonymisation (GDPR), dependency audit with
`pip-audit`. A security review with live attacks against the demo is documented in
[`docs/PROGRESSO.md`](docs/PROGRESSO.md). Still to do before real data: HTTPS hosting, DNS
records for sending, an encrypted off-site copy of the backups (today they are kept for 14 days
on the same VM), data processing agreements.

In production a customer reply has automatic effects (holds, payment promises) only if the
receiving mail service verified the sender with SPF, DKIM or DMARC: the `From` header alone can
be forged. **The demo does not apply this check**, because Mailpit verifies nothing; there the
sender only has to be a known contact of the customer.

## Known limitations

This is a prototype, and it is honest to say where it stops:

- **Synthetic data only.** It has never processed files from a real ERP or bank, which are
  usually messier than generated data.
- **Operations: set up, not yet in service.** The deployment is described in
  [`docs/DEPLOY.md`](docs/DEPLOY.md) and tested locally and in CI.
  - In place:
    - Docker Compose on one VM.
    - A systemd timer starts the daily run at 08:00 and 15:00, Rome time.
    - Each company has a lock, so two daily runs never overlap.
    - Emails leave only inside a sending window (08:00-18:00 by default).
    - JSON logs without email addresses, reply texts or IBANs.
    - `/health` checks the process; `/ready` checks the database.
    - A nightly backup, with a restore to an empty database that verifies the result.
    - An email to the administrator if the daily run or the backup fails.
  - Missing before real data:
    - HTTPS;
    - DNS records for sending;
    - an encrypted off-site copy of the backups;
    - a data processing agreement (DPA) with the company;
    - a sending account of the service for the alerts (today they go through a company's
      account).
  - Limits that remain: one VM, and no external monitoring beyond the alert email.
- **One machine.** Uploaded files and the archive live on local disk, emails are sent
  synchronously inside the HTTP request, and each company's configuration is a YAML file on
  the server.
- **Small volumes.** Invoice lists and the receivables ledger load every instalment and
  paginate in memory: fine for a pilot with a few companies, not for tens of thousands of
  invoices each.
- **Code.**
  - Type checking (mypy) runs in CI on part of the code only. It covers models, sending,
    locks and login in strict mode, and receivables, reconciliation and dunning in normal
    mode. The rest is planned for after the pilot.
  - 15 functions are above the complexity limit (ruff C901, 15). Each one is excluded by
    name with its reason, and new functions cannot exceed the limit. The two longest
    (invoice detail, configuration parsing) have been split, each protected by expected
    results on file.
  - Configuration validation is written by hand. Pydantic was considered and not adopted:
    error messages would no longer be in Italian, and values could be converted silently.
  - Comments, commit messages and command names are in Italian.
- **Demo vs production.** The demo does not verify the sender of customer replies (see above).
- **Invalid configuration and replies.** If a company's configuration file is invalid, the
  reply webhook answers 503 to emails no valid company claims, so the mail service retries
  later. The reply is saved only if the service keeps retrying until the file is fixed: past
  its retry window it is lost. There is no alert yet, only the log.
- **Review.** A technical review in December 2026 found a race that could send the same
  reminder twice and replies trusting a forgeable `From` header. Both are fixed, each with a
  test that reproduces the problem.
- **Authorship.** The code was written with an AI coding agent: see the next section.

## How it was built

Built by Piergiuseppe Fava with **Claude Code** as the coding agent (the commits say so). The
work followed a 12-phase plan ([`docs/GUIDA.md`](docs/GUIDA.md)) in which every phase has a
measurable "done when" criterion; I made the product and design decisions and checked each
phase against its criterion before moving on. The key design decisions, with their
trade-offs and measured results, are summarised in [`docs/DECISIONS.md`](docs/DECISIONS.md).

## Run it locally (macOS)

```bash
brew install uv postgresql@17 mailpit
brew services start postgresql@17
createuser -P sollecito
for db in sollecito sollecito_test sollecito_demo; do createdb -O sollecito $db; done

cp .env.example .env          # database URLs; ANTHROPIC_API_KEY only for the AI features
uv sync
uv run alembic upgrade head
uv run pytest                 # 953 tests, about 3 minutes
```

Demo day (7 September of the synthetic year, about one minute to prepare, no API calls):

```bash
mailpit                                                  # customers' inbox: http://127.0.0.1:8025
uv run python -m scripts.demo.giornata_7_settembre       # login written to data/demo/accesso-demo.txt
SOLLECITO_DB=demo SOLLECITO_OGGI=2026-09-07 uv run uvicorn app.api.main:app --port 8000
```

Then open http://127.0.0.1:8000. Full commands, folder structure and production notes are in
the [Italian README](README.it.md); the documentation index is [`docs/README.md`](docs/README.md).

## License

Copyright © 2026 Piergiuseppe Fava. All rights reserved: the code is published so that it can
be read and evaluated, not reused. See [LICENSE](LICENSE).
