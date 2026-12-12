"""Estratti conto aggiornati: senza, il sistema non sa chi ha pagato e non sollecita.

Scenario T-04 della specifica («import della banca fallito → zero invii»). Il motore lavora
con gli incassi fino a ieri (`dunning.bank_data_lag_days`): serve che ogni conto con
`statement_required` abbia l'estratto almeno fino all'ultimo giorno lavorativo di quella
data (il lunedì basta quello di venerdì). Fin dove arriva un estratto lo dice l'evento
`bank_statement_covered` registrato all'importazione, o in mancanza l'ultimo movimento.

Un movimento importato e non ancora elaborato dalla riconciliazione blocca allo stesso modo:
potrebbe pagare qualunque rata. Un movimento elaborato e rimasto in coda manuale invece no:
sospende solo il cliente a cui il motore della riconciliazione lo attribuisce (regola del
motore dei solleciti) e la pagina Giornata lo segnala.

Saldi (camt.053, CBI): un estratto che non quadra o non continua il precedente dello stesso
conto lascia un blocco (`bank_statement_broken`, scritto all'importazione) che ferma tutto come
un estratto mancante, finché una persona non lo sblocca con un motivo e una nota
(`release_block`).

Ri.Ba. (scenario T-12): la incassa la banca alla scadenza, quindi si sollecita solo dopo
l'insoluto visibile nell'estratto conto, mai alla scadenza teorica. Una Ri.Ba. scaduta che
resta senza esito oltre `dunning.riba_outcome_days` si segnala nella pagina Giornata.
"""

from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session, aliased

from app.config import TenantConfig
from app.models import (
    Allocation,
    BankTransaction,
    Customer,
    Event,
    ReconciliationResult,
    Tenant,
)
from app.models.enums import ReconciliationOutcome
from app.receivables.aging import InstallmentLine, installment_lines
from app.receivables.calendar import get_calendar


@dataclass
class BankDataStatus:
    required: date  # gli estratti devono arrivare almeno a questa data
    coverage: dict[str, date | None]  # conto -> aggiornato al
    unprocessed: int  # movimenti importati e non ancora riconciliati
    problems: list[str] = field(default_factory=list)

    @property
    def problem(self) -> str | None:
        return "; ".join(self.problems) or None


def required_until(cfg: TenantConfig, day: date) -> date:
    """Ultimo giorno lavorativo che il motore deve vedere lavorando a `day`."""
    cal = get_calendar("IT", cfg.scheduling.holidays_subdivision)
    d = day - timedelta(days=cfg.dunning.bank_data_lag_days)
    while not cal.is_business_day(d):
        d -= timedelta(days=1)
    return d


def coverage(session: Session, cfg: TenantConfig, tenant: Tenant) -> dict[str, date | None]:
    out: dict[str, date | None] = {}
    for a in cfg.bank_accounts:
        declared = session.scalar(
            select(func.max(Event.payload["fino_al"].astext)).where(
                Event.tenant_id == tenant.id,
                Event.event_type == "bank_statement_covered",
                Event.payload["iban"].astext == a.iban,
            )
        )
        booked = session.scalar(
            select(func.max(BankTransaction.booking_date)).where(
                BankTransaction.tenant_id == tenant.id, BankTransaction.account_iban == a.iban
            )
        )
        dates = [d for d in (declared and date.fromisoformat(declared), booked) if d]
        out[a.key] = max(dates) if dates else None
    return out


def unprocessed_count(session: Session, tenant: Tenant, day: date) -> int:
    """Movimenti degli estratti importati che la riconciliazione non ha ancora elaborato."""
    count = session.scalar(
        select(func.count(BankTransaction.id)).where(
            BankTransaction.tenant_id == tenant.id,
            BankTransaction.source_file_id.is_not(None),
            BankTransaction.booking_date <= day,
            ~select(ReconciliationResult.id)
            .where(
                ReconciliationResult.tenant_id == BankTransaction.tenant_id,
                ReconciliationResult.bank_transaction_id == BankTransaction.id,
            )
            .exists(),
        )
    )
    return count or 0  # un conteggio: mai None


def bank_data_status(session: Session, cfg: TenantConfig, tenant: Tenant, day: date
                     ) -> BankDataStatus:  # fmt: skip
    required = required_until(cfg, day)
    cov = coverage(session, cfg, tenant)
    status = BankDataStatus(required, cov, unprocessed_count(session, tenant, day))
    for a in cfg.bank_accounts:
        if not a.statement_required:
            continue
        until = cov[a.key]
        if until is None:
            status.problems.append(f"nessun estratto conto di {a.key}")
        elif until < required:
            status.problems.append(
                f"estratto conto di {a.key} fermo al {until:%d/%m/%Y} "
                f"(serve almeno il {required:%d/%m/%Y})"
            )
    for block in open_blocks(session, tenant):
        account = next((a for a in cfg.bank_accounts if a.iban == block.payload["iban"]), None)
        if account is not None and account.statement_required:
            status.problems.append(
                f"estratto conto di {account.key} non coerente ({block.reason}): "
                f"sblocco manuale (blocco {block.id})"
            )
    if status.unprocessed:
        status.problems.append(f"{status.unprocessed} movimenti importati non ancora riconciliati")
    return status


class BankDataError(ValueError):
    pass


RELEASE_REASONS = {
    "nessun_movimento": "nessun movimento nel giorno mancante",
    "reimportato": "estratto reimportato",
}


def open_blocks(session: Session, tenant: Tenant) -> list[Event]:
    """Blocchi dei saldi (quadratura, continuità) non ancora sbloccati da una persona."""
    released = {
        e.payload.get("blocco")
        for e in session.scalars(
            select(Event).where(
                Event.tenant_id == tenant.id,
                Event.event_type == "bank_statement_block_released",
            )
        )
    }
    return [
        e
        for e in session.scalars(
            select(Event)
            .where(Event.tenant_id == tenant.id, Event.event_type == "bank_statement_broken")
            .order_by(Event.id)
        )
        if e.id not in released
    ]


def release_block(session: Session, tenant: Tenant, block_id: int, who: str, reason: str,
                  note: str, on: date) -> Event:  # fmt: skip
    """Sblocco manuale di un estratto che non quadra o non continua il precedente: motivo
    (`nessun_movimento` o `reimportato`) e nota obbligatori, registrati con il nome."""
    if not (who or "").strip():
        raise BankDataError("serve il nome di chi sblocca")
    if reason not in RELEASE_REASONS:
        raise BankDataError(f"motivo: {' oppure '.join(RELEASE_REASONS)}")
    if not (note or "").strip():
        raise BankDataError("serve una nota che spieghi lo sblocco")
    block = next((b for b in open_blocks(session, tenant) if b.id == block_id), None)
    if block is None:
        raise BankDataError(f"blocco {block_id} inesistente o già sbloccato")
    event = Event(
        tenant_id=tenant.id,
        actor_type="user",
        actor=who.strip(),
        event_type="bank_statement_block_released",
        reason=f"{RELEASE_REASONS[reason]}: {note.strip()}",
        payload={"blocco": block.id, "motivo": reason, "conto": block.payload["conto"],
                 "iban": block.payload["iban"], "data": on.isoformat()},
    )  # fmt: skip
    session.add(event)
    session.flush()
    return event


def bank_data_problem(session: Session, cfg: TenantConfig, tenant: Tenant, day: date
                      ) -> str | None:  # fmt: skip
    """Motivo per cui oggi non si sollecita e non si invia nulla, o None."""
    return bank_data_status(session, cfg, tenant, day).problem


def queued_payments(session: Session, tenant: Tenant, until: date
                    ) -> list[tuple[BankTransaction, Customer | None]]:  # fmt: skip
    """Movimenti elaborati e rimasti in coda manuale, con il cliente ipotizzato se c'è (quel
    cliente è sospeso). Non bloccano la giornata: la pagina Giornata li segnala tutti."""
    rows = session.execute(
        select(BankTransaction, Customer)
        .join(
            ReconciliationResult,
            (ReconciliationResult.tenant_id == BankTransaction.tenant_id)
            & (ReconciliationResult.bank_transaction_id == BankTransaction.id),
        )
        .outerjoin(
            Customer,
            (Customer.tenant_id == ReconciliationResult.tenant_id)
            & (Customer.id == ReconciliationResult.customer_id),
        )
        .where(
            BankTransaction.tenant_id == tenant.id,
            ReconciliationResult.outcome == ReconciliationOutcome.QUEUED,
            BankTransaction.booking_date <= until,
        )
        .order_by(BankTransaction.booking_date, BankTransaction.id)
    ).all()
    return [(tx, customer) for tx, customer in rows]


# --- Ri.Ba.: esito della banca -----------------------------------------------------------

RIBA = "MP12"


def riba_returned(session: Session, tenant_id: int, as_of: date) -> set[int]:
    """Rate pagate con una Ri.Ba. tornata insoluta, con l'addebito visibile entro `as_of`."""
    back = aliased(BankTransaction)
    return set(
        session.scalars(
            select(Allocation.installment_id)
            .join(
                ReconciliationResult,
                (ReconciliationResult.tenant_id == Allocation.tenant_id)
                & (ReconciliationResult.bank_transaction_id == Allocation.bank_transaction_id),
            )
            .join(
                back,
                (back.tenant_id == ReconciliationResult.tenant_id)
                & (back.id == ReconciliationResult.related_transaction_id),
            )
            .where(
                Allocation.tenant_id == tenant_id,
                ReconciliationResult.outcome == ReconciliationOutcome.REVERSED,
                back.booking_date <= as_of,
            )
        )
    )


def riba_awaiting_outcome(session: Session, cfg: TenantConfig, tenant: Tenant, day: date
                          ) -> list[InstallmentLine]:  # fmt: skip
    """Ri.Ba. ancora aperte, scadute da più di `riba_outcome_days`, senza esito della banca."""
    seen = day - timedelta(days=cfg.dunning.bank_data_lag_days)
    returned = riba_returned(session, tenant.id, seen)
    return [
        x
        for x in installment_lines(
            session, cfg, tenant.id, day, open_only=True, payments_as_of=seen
        )
        if x.payment_method == RIBA
        and x.installment_id not in returned
        and x.days_overdue is not None
        and x.days_overdue > cfg.dunning.riba_outcome_days
    ]
