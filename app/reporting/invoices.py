"""Le fatture alla data di lavoro: residuo, ritardo, stato, ultimo sollecito, prossima azione.

Lo stato è uno solo, scelto in quest'ordine (decisione dell'utente del 2026-12-05):
Pagata → In contestazione → Sollecito inviato → Scaduta → Parzialmente pagata → In scadenza →
Da saldare. Una fattura scaduta e pagata in parte è «Scaduta» (l'acconto si vede nel residuo).
«In scadenza»: la prima rata aperta scade entro `scheduling.due_soon_days` giorni.

Le date sono quelle di lavoro, non quelle dell'orologio: un sollecito conta dal giorno in cui
il motore lo ha previsto (`planned_on`) se è stato eseguito; così la stessa funzione serve al
lavoro quotidiano e alla demo su una data simulata. Le note di credito non sono fatture da
incassare: restano fuori.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import TenantConfig
from app.models import (
    Customer,
    DunningAction,
    DunningActionItem,
    DunningCase,
    Hold,
    Installment,
    Promise,
)
from app.models.enums import (
    CREDIT_NOTE_TYPES,
    ActionKind,
    ActionStatus,
    CaseStatus,
    HoldReason,
    PromiseStatus,
)
from app.receivables.aging import InstallmentLine, installment_lines

ZERO = Decimal("0.00")

PAID = "Pagata"
DISPUTED = "In contestazione"
DUNNED = "Sollecito inviato"
OVERDUE = "Scaduta"
PARTIAL = "Parzialmente pagata"
DUE_SOON = "In scadenza"
OPEN = "Da saldare"
STATUSES = [OPEN, DUE_SOON, OVERDUE, DUNNED, DISPUTED, PARTIAL, PAID]  # ordine per i filtri
OPEN_STATUSES = [s for s in STATUSES if s != PAID]

HOLD_WORDS = {
    HoldReason.DISPUTE: "contestazione",
    HoldReason.AGREEMENT: "accordo",
    HoldReason.EXCLUDED: "cliente escluso",
    HoldReason.OTHER: "sospeso",
    HoldReason.PAYMENT_CLAIMED: "dice di aver pagato",
    HoldReason.UNDER_REVIEW: "risposta da valutare",
    HoldReason.SPAM_COMPLAINT: "segnalato come spam",
}


def level_name(level: str) -> str:
    """«sollecito_1» → «Sollecito 1», «messa_in_mora» → «Messa in mora» (livelli dal file)."""
    return level.replace("_", " ").capitalize()


def customer_names(session: Session, tenant_id: int) -> dict[int, str]:
    rows = session.execute(
        select(Customer.id, Customer.legal_name).where(Customer.tenant_id == tenant_id)
    )
    return {cid: name for cid, name in rows}


@dataclass
class InvoiceRow:
    invoice_id: int
    customer_id: int
    customer_name: str
    number: str
    issue_date: date
    due_date: date | None  # prima rata aperta, o ultima scadenza se pagata
    total: Decimal
    paid: Decimal
    residual: Decimal
    days_overdue: int  # ritardo massimo tra le rate aperte (0 se nessuna è scaduta)
    status: str
    last_dunning_on: date | None
    last_dunning_level: str | None
    next_action: str

    @property
    def is_open(self) -> bool:
        return self.residual > 0


def _last_dunning(session: Session, tenant_id: int, day: date) -> dict[int, tuple[date, str]]:
    """Per fattura: data e livello dell'ultimo sollecito eseguito (email o PEC) entro il giorno."""
    rows = session.execute(
        select(Installment.invoice_id, DunningAction.planned_on, DunningAction.level)
        .join(DunningActionItem, (DunningActionItem.tenant_id == DunningAction.tenant_id)
              & (DunningActionItem.action_id == DunningAction.id))
        .join(Installment, (Installment.tenant_id == DunningActionItem.tenant_id)
              & (Installment.id == DunningActionItem.installment_id))
        .where(DunningAction.tenant_id == tenant_id, DunningAction.kind == ActionKind.MESSAGE,
               DunningAction.status == ActionStatus.DONE, DunningAction.planned_on <= day)
    ).all()  # fmt: skip
    out: dict[int, tuple[date, str]] = {}
    for invoice_id, on, level in rows:
        if invoice_id not in out or on > out[invoice_id][0]:
            out[invoice_id] = (on, level)
    return out


def _pending_approvals(session: Session, tenant_id: int) -> dict[int, str]:
    """Per fattura: il livello di un'azione in attesa di approvazione che la comprende."""
    rows = session.execute(
        select(Installment.invoice_id, DunningAction.level)
        .join(DunningActionItem, (DunningActionItem.tenant_id == DunningAction.tenant_id)
              & (DunningActionItem.action_id == DunningAction.id))
        .join(Installment, (Installment.tenant_id == DunningActionItem.tenant_id)
              & (Installment.id == DunningActionItem.installment_id))
        .where(DunningAction.tenant_id == tenant_id,
               DunningAction.status == ActionStatus.PENDING_APPROVAL)
    ).all()  # fmt: skip
    return {invoice_id: level for invoice_id, level in rows}


def _holds(session: Session, tenant_id: int, day: date) -> tuple[dict, dict]:
    holds = session.scalars(
        select(Hold).where(
            Hold.tenant_id == tenant_id,
            Hold.starts_on <= day,
            (Hold.expires_on.is_(None)) | (Hold.expires_on >= day),
            Hold.released_at.is_(None),
        )
    ).all()
    by_customer = {h.customer_id: h for h in holds if h.invoice_id is None}
    by_invoice = {h.invoice_id: h for h in holds if h.invoice_id is not None}
    return by_customer, by_invoice


def invoice_rows(session: Session, cfg: TenantConfig, tenant_id: int, day: date,
                 customer_id: int | None = None) -> list[InvoiceRow]:  # fmt: skip
    """Tutte le fatture emesse entro il giorno (senza note di credito), con il loro stato."""
    lines = installment_lines(session, cfg, tenant_id, day, customer_id=customer_id)
    by_invoice: dict[int, list[InstallmentLine]] = defaultdict(list)
    for line in lines:
        if line.document_type not in CREDIT_NOTE_TYPES:
            by_invoice[line.invoice_id].append(line)
    if not by_invoice:
        return []
    names = customer_names(session, tenant_id)
    dunned = _last_dunning(session, tenant_id, day)
    approvals = _pending_approvals(session, tenant_id)
    customer_holds, invoice_holds = _holds(session, tenant_id, day)
    promises: dict[int, Promise] = {}
    for p in session.scalars(select(Promise).where(
            Promise.tenant_id == tenant_id, Promise.status == PromiseStatus.OPEN)
            .order_by(Promise.promised_date)):  # fmt: skip
        promises.setdefault(p.customer_id, p)
    cases = {c.customer_id: c for c in session.scalars(select(DunningCase).where(
        DunningCase.tenant_id == tenant_id, DunningCase.status == CaseStatus.OPEN))}  # fmt: skip
    soon = cfg.scheduling.due_soon_days

    rows = []
    for invoice_id, inst in by_invoice.items():
        first = inst[0]
        total = sum((x.amount for x in inst), ZERO)
        residual = sum((x.residual for x in inst if x.residual > 0), ZERO)
        paid = total - residual
        open_lines = [x for x in inst if x.residual > 0]
        late = max((x.days_overdue or 0 for x in open_lines), default=0)
        dues = [x.effective_due_date for x in open_lines if x.effective_due_date]
        if not open_lines:
            dues = [x.effective_due_date for x in inst if x.effective_due_date][-1:]
        due = min(dues) if dues else None
        hold = invoice_holds.get(invoice_id) or customer_holds.get(first.customer_id)
        last = dunned.get(invoice_id)

        if residual <= 0:
            status = PAID
        elif hold is not None and hold.reason == HoldReason.DISPUTE:
            status = DISPUTED
        elif late > 0 and last is not None:
            status = DUNNED
        elif late > 0:
            status = OVERDUE
        elif paid > 0:
            status = PARTIAL
        elif due is not None and (due - day).days <= soon:
            status = DUE_SOON
        else:
            status = OPEN

        rows.append(InvoiceRow(
            invoice_id=invoice_id, customer_id=first.customer_id,
            customer_name=names.get(first.customer_id, "?"), number=first.number,
            issue_date=first.issue_date, due_date=due, total=total, paid=paid,
            residual=residual, days_overdue=late, status=status,
            last_dunning_on=last[0] if last else None,
            last_dunning_level=last[1] if last else None,
            next_action=_next_action(status, late, hold, approvals.get(invoice_id),
                                     promises.get(first.customer_id),
                                     cases.get(first.customer_id), due, day),
        ))  # fmt: skip
    return rows


def _next_action(status, late, hold, approval, promise, case, due, day) -> str:
    """La prossima cosa che succede a questa fattura, in parole."""
    if status == PAID:
        return "Nessuna: pagata"
    if approval:
        return f"Approva: {level_name(approval).lower()}"
    if hold is not None:
        until = f" fino al {hold.expires_on:%d/%m}" if hold.expires_on else ""
        return f"Ferma: {HOLD_WORDS.get(hold.reason, hold.reason)}{until}"
    if promise is not None:
        return f"Promessa di pagamento al {promise.promised_date:%d/%m}"
    if late > 0 and case is not None and case.next_action and case.next_action_on:
        name = level_name(case.next_action)
        if case.next_action_on < day:
            return f"{name}: in attesa dal {case.next_action_on:%d/%m}"
        when = "oggi" if case.next_action_on == day else f"dal {case.next_action_on:%d/%m}"
        return f"{name} {when}"
    if late > 0:
        return "Sollecito alla prossima esecuzione"
    if due is not None:
        return f"Nessuna: scade il {due:%d/%m}"
    return "Nessuna: senza scadenza"
