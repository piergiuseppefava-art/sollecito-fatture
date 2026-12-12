"""La giornata: un unico comando idempotente che fa lavorare ogni azienda.

    uv run python -m app.daily --tenant lorvani [--oggi AAAA-MM-GG]
    uv run python -m app.daily --tutte

Passi, nell'ordine (tutti idempotenti: rilanciata, la giornata non crea doppioni):
scadenzario, riconciliazione, esiti di consegna, risposte in attesa, motore dei solleciti,
testi, invio delle azioni approvate, conservazione dei messaggi. Ogni passo fa il suo commit;
se uno fallisce, quell'azienda si ferma lì (i passi dopo dipendono da quelli prima) e le
altre vanno avanti. Giorni d'invio, festivi e periodi di pausa li applicano motore e invio
dalla configurazione dell'azienda: qui si passa solo la data di Roma (`app.clock`).

La giornata NON importa file: fatture ed estratti conto arrivano dall'interfaccia o dai
comandi d'importazione (docs/DEPLOY.md). Se gli estratti non sono aggiornati, motore e invio
restano fermi e il riepilogo dice perché.

Una giornata per azienda alla volta (`app.locks`): se un'altra la sta già facendo, questa
rinuncia subito ("giornata già in corso"). Lo stesso blocco lo prende il pulsante «Invia».

Codici di uscita: 0 tutto fatto, 1 almeno un'azienda non è riuscita, 75 nessun errore ma
almeno un'azienda era già occupata (il servizio systemd lo considera riuscito).
"""

import argparse
import logging
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import clock, logs
from app.config import ConfigError, TenantConfig, load_tenant_config
from app.config.loader import CONFIG_DIR
from app.db import bind_tenant, get_session
from app.dunning.engine import run_day
from app.locks import tenant_lock
from app.messaging.cli import generate
from app.messaging.compose import Composer
from app.messaging.opening import opening_from_config
from app.models import Tenant
from app.privacy.retention import anonymize, plan
from app.receivables.apply import update_schedule
from app.reconciliation.engine import reconcile
from app.reconciliation.llm import proposer_from_config
from app.replies.actions import classifier_from_config, classify_pending
from app.sending.delivery import sync_delivery
from app.sending.dispatcher import Outbox
from app.sending.transport import Sender, sender_from_env

log = logging.getLogger(__name__)
ACTOR = "giornata"
EXIT_BUSY = 75  # EX_TEMPFAIL: riprovare più tardi


@dataclass
class Tools:
    """Da dove vengono trasporto e modelli: dalla configurazione, o finti nei test."""

    sender: Callable[[], Sender] = sender_from_env
    proposer: Callable = proposer_from_config
    classifier: Callable = classifier_from_config
    opening: Callable = opening_from_config


@dataclass
class StepResult:
    name: str
    counts: dict[str, int] = field(default_factory=dict)
    note: str | None = None
    error: str | None = None
    ms: int = 0


@dataclass
class TenantDay:
    slug: str
    day: date
    steps: list[StepResult] = field(default_factory=list)
    error: str | None = None  # l'azienda non è partita (configurazione, azienda assente)
    busy: bool = False  # un'altra giornata di questa azienda era in corso: niente fatto
    skipped: str | None = None  # configurata ma non ancora importata: non è un errore
    sending_stopped: str | None = None  # perché oggi non si invia (estratti, festivo, ...)

    @property
    def ok(self) -> bool:
        return self.error is None and not any(s.error for s in self.steps)

    def lines(self) -> list[str]:
        head = f"{self.slug} · giornata del {self.day:%d/%m/%Y}"
        if self.error:
            return [f"{head}: non eseguita ({self.error})"]
        if self.busy:
            return [f"{head}: giornata già in corso, niente fatto"]
        if self.skipped:
            return [f"{head}: saltata ({self.skipped})"]
        out = [head]
        for s in self.steps:
            counts = ", ".join(f"{k} {v}" for k, v in s.counts.items() if v)
            detail = "; ".join(x for x in (counts, s.note) if x) or "niente da fare"
            out.append(f"  {s.name}: " + (f"ERRORE: {s.error}" if s.error else detail))
        if self.sending_stopped:
            out.append(f"  Invio fermo: {self.sending_stopped}")
        return out


# --- i passi --------------------------------------------------------------------------------
# Ognuno riceve (session, cfg, tenant, day, tools, result) e scrive conteggi e note in
# `result`: niente dati personali (indirizzi, testi, IBAN), finiscono nei log.


def step_schedule(session, cfg, tenant, day, tools, r: StepResult, out: TenantDay) -> None:
    update_schedule(session, cfg, tenant)


def step_reconcile(session, cfg, tenant, day, tools, r: StepResult, out: TenantDay) -> None:
    run = reconcile(session, cfg, tenant, llm=tools.proposer(cfg))
    r.counts = {"movimenti esaminati": run.processed, "abbinamenti": run.allocations,
                "chiamate a Claude": run.llm_calls}  # fmt: skip


def step_delivery(session, cfg, tenant, day, tools, r: StepResult, out: TenantDay) -> None:
    result = sync_delivery(session, cfg, tenant, day)
    if result is None:
        r.note = "nessun servizio reale (Mailpit)"
        return
    r.counts = dict(result.counts) | {"rimbalzi": len(result.bounced),
                                      "segnalazioni di spam": len(result.complaints)}  # fmt: skip
    if result.alarms:
        r.note = f"{len(result.alarms)} allarmi dei rimbalzi: vedi la pagina Giornata"


def step_replies(session, cfg, tenant, day, tools, r: StepResult, out: TenantDay) -> None:
    classifier = tools.classifier(cfg)
    if classifier is None:
        r.note = "classificazione spenta"
        return
    results = classify_pending(session, cfg, tenant, classifier, day, tools.sender())
    r.counts = {"risposte classificate": len(results)}


def step_engine(session, cfg, tenant, day, tools, r: StepResult, out: TenantDay) -> None:
    result = run_day(session, cfg, tenant, day)
    if result.blocked:
        r.note = f"oggi non si sollecita: {result.blocked}"
        out.sending_stopped = out.sending_stopped or result.blocked
        return
    r.counts = {"azioni nuove": len(result.created), "pratiche aperte": result.opened}


def step_texts(session, cfg, tenant, day, tools, r: StepResult, out: TenantDay) -> None:
    composer = Composer(session, cfg, tenant, opening=tools.opening(cfg))
    done, errors = generate(session, cfg, tenant, composer)
    r.counts = {"testi": sum(done.values())}
    if errors:
        r.note = f"{len(errors)} testi non generati: vedi la pagina Solleciti"


def step_send(session, cfg, tenant, day, tools, r: StepResult, out: TenantDay) -> None:
    result = Outbox(session, cfg, tenant, tools.sender()).dispatch(day)
    r.counts = {"inviati": sum(result.sent.values()),
                "superati": sum(result.superseded.values()),
                "saltati": sum(result.skipped.values()),
                "tornati in approvazione": result.returned}  # fmt: skip
    if result.not_allowed:
        out.sending_stopped = result.not_allowed
    if result.unverified:
        r.note = f"{len(result.unverified)} invii interrotti da verificare"
    if result.error:
        raise RuntimeError(result.error)


def step_retention(session, cfg, tenant, day, tools, r: StepResult, out: TenantDay) -> None:
    if not cfg.privacy.messages_retention_months:
        r.note = "conservazione non impostata (docs/GDPR.md)"
        return
    if not plan(session, cfg, tenant, day).message_ids:
        return
    done = anonymize(session, cfg, tenant, day, ACTOR)
    r.counts = {"messaggi anonimizzati": len(done.message_ids)}


STEPS: list[tuple[str, Callable]] = [
    ("Scadenzario", step_schedule),
    ("Riconciliazione", step_reconcile),
    ("Esiti di consegna", step_delivery),
    ("Risposte", step_replies),
    ("Motore dei solleciti", step_engine),
    ("Testi", step_texts),
    ("Invio", step_send),
    ("Conservazione", step_retention),
]


def run_tenant(session: Session, cfg: TenantConfig, day: date, tools: Tools | None = None,
               steps: list[tuple[str, Callable]] | None = None) -> TenantDay:  # fmt: skip
    """La giornata di un'azienda, un passo e un commit alla volta."""
    tools = tools or Tools()
    out = TenantDay(cfg.slug, day)
    tenant = session.scalar(select(Tenant).where(Tenant.slug == cfg.slug))
    if tenant is None:
        out.error = "azienda non presente: importare prima i dati"
        return out
    bind_tenant(session, tenant.id)
    for name, step in STEPS if steps is None else steps:
        r = StepResult(name)
        out.steps.append(r)
        start = time.monotonic()
        try:
            step(session, cfg, tenant, day, tools, r, out)
            session.commit()
        except Exception as exc:
            session.rollback()
            r.error = f"{type(exc).__name__}: {exc}"
            log.exception("giornata: passo non riuscito", extra={"azienda": cfg.slug,
                                                                 "passo": name})  # fmt: skip
            break
        finally:
            r.ms = round((time.monotonic() - start) * 1000)
        log.info("giornata: passo fatto", extra={"azienda": cfg.slug, "passo": name,
                                                 "conteggi": r.counts, "ms": r.ms})  # fmt: skip
    return out


def tenant_slugs() -> list[str]:
    return sorted(p.stem for p in CONFIG_DIR.glob("*.yaml"))


def run(tenants: list[str | TenantConfig], day: date, tools: Tools | None = None,
        session_factory: Callable[[], Session] = get_session,
        steps: list[tuple[str, Callable]] | None = None,
        lock_bind=None) -> list[TenantDay]:  # fmt: skip
    """La giornata di più aziende (slug o configurazioni): una sessione e un blocco per
    azienda, un errore non ferma le altre."""
    days = []
    for item in tenants:
        try:
            cfg = load_tenant_config(item) if isinstance(item, str) else item
        except ConfigError as exc:
            days.append(TenantDay(str(item), day, error=f"configurazione non valida: {exc}"))
            continue
        session = session_factory()
        try:
            tenant_id = session.scalar(select(Tenant.id).where(Tenant.slug == cfg.slug))
            if tenant_id is None:  # file nuovo, prima importazione non ancora fatta
                log.warning("azienda non ancora importata", extra={"azienda": cfg.slug})
                days.append(TenantDay(cfg.slug, day, skipped="azienda non ancora importata"))
                continue
            session.rollback()  # la giornata parte da una transazione nuova, dopo il blocco
            with tenant_lock(lock_bind or session.get_bind(), tenant_id) as free:
                if not free:
                    log.warning("giornata già in corso", extra={"azienda": cfg.slug})
                    days.append(TenantDay(cfg.slug, day, busy=True))
                    continue
                days.append(run_tenant(session, cfg, day, tools, steps))
        finally:
            session.close()
    return days


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="La giornata: tutti i passi, per ogni azienda")
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--tenant", action="append", help="azienda (anche più volte)")
    which.add_argument("--tutte", action="store_true", help="tutte le aziende configurate")
    parser.add_argument("--oggi", type=date.fromisoformat, default=None)
    args = parser.parse_args(argv)
    logs.setup()
    day = args.oggi or clock.working_day()
    days = run(tenant_slugs() if args.tutte else args.tenant, day)
    for d in days:
        print("\n".join(d.lines()))
    if not all(d.ok for d in days):
        return 1
    return EXIT_BUSY if any(d.busy for d in days) else 0


if __name__ == "__main__":
    sys.exit(main())
