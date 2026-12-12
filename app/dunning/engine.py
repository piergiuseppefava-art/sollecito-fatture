"""Motore di escalation: ogni giorno decide, per ogni cliente, se e quale azione proporre.

Lavora per cliente: una pratica aperta per cliente raggruppa tutte le sue rate
sollecitabili, cioè scadute da almeno i giorni del primo livello (dalla scadenza utile) e
non bloccate. Il motore non invia nulla: crea azioni (`dunning_actions`) che aspettano
l'approvazione o, se la configurazione lo permette, sono approvate subito.

La data di lavoro è un parametro (mai l'orologio), così la stessa logica serve al
lavoro quotidiano e alla simulazione giorno per giorno. Gli incassi si vedono con
`bank_data_lag_days` di ritardo (l'estratto conto di oggi arriva domani). Senza gli estratti
aggiornati, o con movimenti importati e non ancora riconciliati, il motore quel giorno non
lavora (`app/reconciliation/bank_data.py`, scenario T-04).

Le Ri.Ba. si sollecitano solo dopo l'insoluto visibile nell'estratto (scenario T-12): prima
dell'esito della banca restano fuori dal sollecito (esito `riba_in_attesa`).

Per ogni cliente con rate sollecitabili, in quest'ordine:
1. sotto la soglia minima -> niente; una pratica aperta si chiude (pagata o sotto soglia);
2. blocco del cliente, promessa non scaduta, abbinamento proposto in attesa, movimento in
   coda attribuito al cliente -> saltato; un'azione in attesa di approvazione è superata;
3. pratica: si apre se non c'è; un'azione in attesa resta tale se rate e importi non sono
   cambiati, altrimenti è superata e si ripropone con i nuovi residui;
4. prossimo livello: il primo alla soglia di ritardo; i successivi dopo i giorni dalla
   precedente azione approvata. Un pagamento parziale dall'ultima azione ripete il livello
   (una volta) invece di salire. Dopo l'ultimo livello non si propone più nulla;
5. calendario: periodi di pausa, giorni d'invio e festivi rimandano l'azione.
Poi i preavvisi, per i clienti senza pratica aperta.

Ogni decisione finisce in `events` (solo quando cambia rispetto al giorno prima, per non
riempire il registro di "in attesa"), con identificativi e importi, senza dati personali.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from app.config import DunningConfig, EscalationLevel, TenantConfig
from app.models import (
    BankTransaction,
    Contact,
    Customer,
    DunningAction,
    DunningActionItem,
    DunningCase,
    Event,
    Hold,
    Message,
    Promise,
    ReconciliationResult,
    Tenant,
)
from app.models.enums import (
    ActionIssue,
    ActionKind,
    ActionStatus,
    ActorType,
    CaseOutcome,
    CaseStatus,
    MessageStatus,
    PromiseStatus,
    ReconciliationOutcome,
)
from app.receivables.aging import InstallmentLine, installment_lines, unapplied_credits
from app.receivables.calendar import get_calendar
from app.reconciliation.bank_data import RIBA, bank_data_problem, riba_returned

ACTOR = "dunning"
ZERO = Decimal("0.00")
REMINDER_LEVEL = "preavviso"
EFFECTIVE = (ActionStatus.APPROVED, ActionStatus.DONE)
MAX_SAME_LEVEL = 2  # l'azione e al massimo una ripetizione per pagamento parziale


class DunningError(ValueError):
    pass


def required[T](value: T | None, what: str) -> T:
    """Un campo facoltativo nel database che in questo punto c'è sempre (lo garantisce il
    flusso): se manca è un errore del programma, non un dato da sostituire con un ripiego."""
    if value is None:
        raise RuntimeError(f"{what}: valore mancante")
    return value


EXCLUDED_REASON = "escluso dal sollecito automatico"


# Esiti della decisione per cliente (payload.esito degli eventi).
class Outcome:
    ACTION = "azione"
    WAITING = "attesa"
    PENDING_APPROVAL = "in_approvazione"
    BELOW_THRESHOLD = "sotto_soglia"
    HOLD = "blocco"
    EXCLUDED = "escluso"
    INVOICES_HELD = "fatture_bloccate"
    PROMISE = "promessa"
    PENDING_MATCH = "abbinamento_in_attesa"
    QUEUED_PAYMENT = "movimento_in_coda"
    RIBA_WAITING = "riba_in_attesa"
    QUIET_PERIOD = "pausa"
    NOT_SEND_DAY = "giorno_non_invio"
    DISCARDED = "scartata"
    LAST_LEVEL = "ultimo_livello"
    UNKNOWN_LEVEL = "livello_sconosciuto"


@dataclass
class DayResult:
    day: date
    opened: int = 0
    closed: Counter = field(default_factory=Counter)  # per esito
    actions: Counter = field(default_factory=Counter)  # per livello
    superseded: int = 0
    decisions: Counter = field(default_factory=Counter)  # per esito
    promises: Counter = field(default_factory=Counter)  # mantenute / non mantenute
    created: list[int] = field(default_factory=list)  # id delle azioni create
    blocked: str | None = None  # estratti non aggiornati: oggi il motore non ha lavorato


@dataclass(frozen=True)
class Step:
    """Prossima azione di una pratica: livello, se è una ripetizione, da quando."""

    level: EscalationLevel
    repeat: bool
    due: date


@dataclass
class CustomerState:
    customer_id: int
    lines: list[InstallmentLine]
    dunnable: list[InstallmentLine]  # sollecitabili e non bloccate
    held: list[InstallmentLine]  # sollecitabili ma su fatture bloccate
    amount: Decimal
    credit: Decimal  # note di credito non attribuite a rate
    riba_waiting: list[InstallmentLine] = field(default_factory=list)  # Ri.Ba. senza esito

    @property
    def net(self) -> Decimal:
        return self.amount - self.credit


class DunningEngine:
    def __init__(
        self,
        session: Session,
        cfg: TenantConfig,
        tenant: Tenant,
        today: date,
        approver: str | None = None,
    ):
        """`approver`: in simulazione, chi approva subito le azioni in attesa."""
        if approver == ACTOR:
            raise DunningError("l'approvatore non può essere il motore stesso")
        self.session, self.cfg, self.tenant = session, cfg, tenant
        self.dc: DunningConfig = cfg.dunning
        if not self.dc.enabled:
            raise DunningError(f"{cfg.slug}: nessun livello in dunning.escalation")
        self.today = today
        self.payments_as_of = today - timedelta(days=self.dc.bank_data_lag_days)
        self.approver = approver
        self.calendar = get_calendar("IT", cfg.scheduling.holidays_subdivision)
        self.levels = {lv.level: i for i, lv in enumerate(self.dc.escalation)}
        self.result = DayResult(today)
        self.now = datetime.now(UTC)

    # --- esecuzione ----------------------------------------------------------------------

    def run(self) -> DayResult:
        self._check_date()
        problem = bank_data_problem(self.session, self.cfg, self.tenant, self.today)
        if problem:
            self.result.blocked = problem
            self._event("dunning_run_blocked", None, None, reason=problem,
                        payload={"data": self.today.isoformat()})  # fmt: skip
            self.session.flush()
            return self.result
        self._load()
        customer_ids = set(self.by_customer) | set(self.cases) | set(self.promises)
        for cid in sorted(customer_ids):
            self._customer(self._state(cid))
        if self.dc.reminder.enabled:
            self._reminders()
        self._event(
            "dunning_run",
            None,
            None,
            payload={
                "data": self.today.isoformat(),
                "azioni": dict(self.result.actions),
                "aperte": self.result.opened,
                "chiuse": dict(self.result.closed),
            },
        )
        self.session.flush()
        return self.result

    def _check_date(self) -> None:
        last = self.session.scalar(
            select(func.max(Event.payload["data"].astext)).where(
                Event.tenant_id == self.tenant.id, Event.event_type == "dunning_run"
            )
        )
        if last and date.fromisoformat(last) > self.today:
            raise DunningError(f"il motore ha già lavorato il {last}: non si torna indietro")

    def _load(self) -> None:
        s, tid = self.session, self.tenant.id
        lines = installment_lines(
            s, self.cfg, tid, self.today, open_only=True, payments_as_of=self.payments_as_of
        )
        self.by_customer: dict[int, list[InstallmentLine]] = defaultdict(list)
        for line in lines:
            self.by_customer[line.customer_id].append(line)
        self.residual_now = {line.installment_id: line.residual for line in lines}
        self.credits = unapplied_credits(s, tid, self.today)

        holds = s.scalars(
            select(Hold).where(
                Hold.tenant_id == tid,
                Hold.starts_on <= self.today,
                (Hold.expires_on.is_(None)) | (Hold.expires_on >= self.today),
                Hold.released_at.is_(None),
            )
        ).all()
        self.customer_holds = {h.customer_id for h in holds if h.invoice_id is None}
        # Clienti esclusi in configurazione (per codice gestionale): id -> motivo.
        self.excluded: dict[int, str] = {}
        if self.dc.excluded_customers:
            for cid, code in s.execute(
                select(Customer.id, Customer.erp_code).where(
                    Customer.tenant_id == tid,
                    Customer.erp_code.in_(list(self.dc.excluded_customers)),
                )
            ):
                self.excluded[cid] = self.dc.excluded_customers[required(code, "codice ERP")]
        self.invoice_holds = {h.invoice_id for h in holds if h.invoice_id is not None}

        self.promises: dict[int, list[Promise]] = defaultdict(list)
        for p in s.scalars(
            select(Promise).where(Promise.tenant_id == tid, Promise.status == PromiseStatus.OPEN)
        ):
            self.promises[p.customer_id].append(p)

        self.riba_returned = riba_returned(s, tid, self.payments_as_of)
        self.queued_customers = set(
            s.scalars(
                select(ReconciliationResult.customer_id)
                .join(
                    BankTransaction,
                    (BankTransaction.tenant_id == ReconciliationResult.tenant_id)
                    & (BankTransaction.id == ReconciliationResult.bank_transaction_id),
                )
                .where(
                    ReconciliationResult.tenant_id == tid,
                    ReconciliationResult.outcome == ReconciliationOutcome.QUEUED,
                    ReconciliationResult.customer_id.is_not(None),
                    BankTransaction.booking_date <= self.payments_as_of,
                )
            )
        )

        self.cases = {
            c.customer_id: c
            for c in s.scalars(
                select(DunningCase).where(
                    DunningCase.tenant_id == tid, DunningCase.status == CaseStatus.OPEN
                )
            )
        }
        self.actions: dict[int, list[DunningAction]] = defaultdict(list)
        if self.cases:
            case_ids = [c.id for c in self.cases.values()]
            for a in s.scalars(
                select(DunningAction)
                .where(DunningAction.tenant_id == tid, DunningAction.dunning_case_id.in_(case_ids))
                .order_by(DunningAction.id)
            ):
                self.actions[required(a.dunning_case_id, "pratica dell'azione")].append(a)

        self.with_email = set(
            s.scalars(
                select(Contact.customer_id).where(
                    Contact.tenant_id == tid, Contact.active, Contact.email.is_not(None)
                )
            )
        )
        self.with_pec = set(
            s.scalars(
                select(Customer.id).where(Customer.tenant_id == tid, Customer.pec.is_not(None))
            )
        )
        self.last_decision = {
            cid: (esito, reason)
            for cid, esito, reason in s.execute(
                select(Event.customer_id, Event.payload["esito"].astext, Event.reason)
                .where(Event.tenant_id == tid, Event.event_type == "dunning_decision")
                .ext(distinct_on(Event.customer_id))
                .order_by(Event.customer_id, Event.id.desc())
            )
        }
        self.reminded = set(
            s.scalars(
                select(DunningActionItem.installment_id)
                .join(
                    DunningAction,
                    (DunningAction.tenant_id == DunningActionItem.tenant_id)
                    & (DunningAction.id == DunningActionItem.action_id),
                )
                .where(DunningAction.tenant_id == tid, DunningAction.kind == ActionKind.REMINDER)
            )
        )

    def _state(self, cid: int) -> CustomerState:
        lines = self.by_customer.get(cid, [])
        grace = self.dc.grace_days
        overdue = [
            x
            for x in lines
            if x.days_overdue is not None
            and x.days_overdue >= grace
            and x.residual >= self.dc.min_installment_residual
        ]
        waiting = [
            x
            for x in overdue
            if x.payment_method == RIBA and x.installment_id not in self.riba_returned
        ]
        overdue = [x for x in overdue if x not in waiting]
        dunnable = [x for x in overdue if x.invoice_id not in self.invoice_holds]
        held = [x for x in overdue if x.invoice_id in self.invoice_holds]
        amount = sum((x.residual for x in dunnable), ZERO)
        credit = self.credits.get(cid, ZERO)
        return CustomerState(cid, lines, dunnable, held, amount, credit, waiting)

    # --- un cliente ----------------------------------------------------------------------

    def _customer(self, st: CustomerState) -> None:  # noqa: C901  # da dividere quando si tocca
        cid = st.customer_id
        case = self.cases.get(cid)
        self._check_promises(st)

        if st.net < self.dc.min_amount or st.amount <= 0:
            if case is not None and st.held:
                self._supersede_pending(case, "rate rimaste solo su fatture bloccate")
                self._decide(cid, case, Outcome.INVOICES_HELD, "restano solo fatture bloccate")
            elif st.riba_waiting and (case is not None or st.amount <= 0):
                if case is not None:
                    self._supersede_pending(case, "restano solo Ri.Ba. senza esito")
                self._decide(
                    cid, case, Outcome.RIBA_WAITING, "Ri.Ba. in attesa dell'esito della banca"
                )
            elif case is not None:
                outcome: str = CaseOutcome.PAID if st.amount <= 0 else CaseOutcome.BELOW_THRESHOLD
                self._close(case, outcome)
            elif st.amount > 0:
                self._decide(
                    cid, None, Outcome.BELOW_THRESHOLD, f"scaduto sotto {self.dc.min_amount}"
                )
            return

        if case is not None and self._settled(case):
            # Pagate tutte le rate già sollecitate: le più recenti ripartono da capo.
            self._close(case, CaseOutcome.PAID)
            case = None

        blocker = self._blocker(st)
        if blocker:
            outcome, reason = blocker
            if case is not None:
                self._supersede_pending(case, reason)
            self._decide(cid, case, outcome, reason, st)
            return

        if case is None:
            case = self._open(cid)

        pending = next(
            (a for a in self.actions[case.id] if a.status == ActionStatus.PENDING_APPROVAL), None
        )
        if pending is not None:
            if self._same_content(pending, st):
                if self.approver:
                    self._approve(pending, self.approver)
                else:
                    self._decide(cid, case, Outcome.PENDING_APPROVAL, f"azione {pending.id}", st)
                return
            self._supersede(pending, "rate o importi cambiati")

        step = self._next_step(case, st)
        if not isinstance(step, Step):  # nessuna azione: (esito, motivo)
            self._decide(cid, case, *step, st)
            return
        level, repeat, due = step.level, step.repeat, step.due
        case.next_action, case.next_action_on = level.level, due
        if due > self.today:
            self._decide(cid, case, Outcome.WAITING, f"{level.level} dal {due}", st)
            return
        not_allowed = self._calendar_block(level.kind)
        if not_allowed:
            outcome, next_day = not_allowed
            case.next_action_on = next_day
            self._decide(cid, case, outcome, f"{level.level} rimandato al {next_day}", st)
            return
        action = self._create_action(st, case, level, repeat)
        self._decide(cid, case, Outcome.ACTION, f"{level.level} (azione {action.id})", st)

    def blocker_for(self, customer_id: int) -> tuple[str, str] | None:
        """Motivo per non sollecitare oggi il cliente (blocco, promessa, abbinamento in attesa,
        movimento in coda), con le stesse regole del motore. Usato prima dell'invio."""
        if not hasattr(self, "by_customer"):
            self._load()
        return self._blocker(self._state(customer_id))

    def held_invoices(self) -> set[int]:
        if not hasattr(self, "invoice_holds"):
            self._load()
        return set(self.invoice_holds)

    def _blocker(self, st: CustomerState) -> tuple[str, str] | None:
        cid = st.customer_id
        if cid in self.excluded:
            why = self.excluded[cid]
            return Outcome.EXCLUDED, EXCLUDED_REASON + (f": {why}" if why else "")
        if cid in self.customer_holds:
            return Outcome.HOLD, "blocco attivo sul cliente"
        lag = timedelta(days=self.dc.bank_data_lag_days)
        active = [p for p in self.promises.get(cid, []) if self.today <= p.promised_date + lag]
        if active:
            until = max(p.promised_date for p in active)
            return Outcome.PROMISE, f"promessa di pagamento al {until}"
        if any(x.pending > 0 for x in st.lines):
            return Outcome.PENDING_MATCH, "abbinamento proposto in attesa di conferma"
        if cid in self.queued_customers:
            return Outcome.QUEUED_PAYMENT, "movimento del cliente in coda manuale"
        return None

    def _check_promises(self, st: CustomerState) -> None:
        """Promessa scaduta (più il ritardo dell'estratto): mantenuta se lo scaduto è saldato."""
        lag = timedelta(days=self.dc.bank_data_lag_days)
        for p in self.promises.get(st.customer_id, []):
            if self.today <= p.promised_date + lag:
                continue
            kept = st.net < self.dc.min_amount or st.amount <= 0
            p.status = PromiseStatus.KEPT if kept else PromiseStatus.BROKEN
            self.result.promises[p.status] += 1
            self._event(
                f"promise_{p.status}",
                "promise",
                p.id,
                customer_id=st.customer_id,
                payload={"data": self.today.isoformat(), "scaduto": str(st.amount)},
            )
        self.promises[st.customer_id] = [
            p for p in self.promises.get(st.customer_id, []) if p.status == PromiseStatus.OPEN
        ]

    def _next_step(self, case: DunningCase, st: CustomerState) -> "Step | tuple[str, str]":
        levels = self.dc.escalation
        history = self.actions[case.id]
        latest = history[-1] if history else None
        if (
            latest is not None
            and latest.status == ActionStatus.DISCARDED
            and latest.retry_after
            and latest.retry_after > self.today
        ):
            reason = f"azione {latest.id} scartata, di nuovo dal {latest.retry_after}"
            return Outcome.DISCARDED, reason
        done = [a for a in history if a.status in EFFECTIVE]
        if not done:
            first_due = min(required(x.effective_due_date, "scadenza") for x in st.dunnable)
            days = required(levels[0].days_from_due, "giorni dalla scadenza del primo livello")
            return Step(levels[0], False, first_due + timedelta(days=days))
        last = done[-1]
        idx = self.levels.get(last.level)
        if idx is None:
            return Outcome.UNKNOWN_LEVEL, f"livello {last.level} non più in configurazione"
        if idx + 1 >= len(levels):
            return Outcome.LAST_LEVEL, f"ultimo livello ({last.level}) raggiunto"
        gap = required(levels[idx + 1].days_after_previous, "giorni dal livello precedente")
        due = required(last.decided_on, "data dell'azione eseguita") + timedelta(days=gap)
        same_level = 0
        for a in reversed(done):
            if a.level != last.level:
                break
            same_level += 1
        if (
            self.dc.partial_payment == "repeat_level"
            and same_level < MAX_SAME_LEVEL
            and self._paid_since(last)
        ):
            return Step(levels[idx], True, due)
        return Step(levels[idx + 1], False, due)

    def _items(self, action: DunningAction) -> list[DunningActionItem]:
        return list(
            self.session.scalars(
                select(DunningActionItem).where(
                    DunningActionItem.tenant_id == self.tenant.id,
                    DunningActionItem.action_id == action.id,
                )
            )
        )

    def _residuals(self, action: DunningAction) -> tuple[Decimal, Decimal]:
        """Residuo delle rate dell'azione: quando è stata proposta e oggi."""
        items = self._items(action)
        before = sum((i.residual for i in items), ZERO)
        now = sum((self.residual_now.get(i.installment_id, ZERO) for i in items), ZERO)
        return before, now

    def _paid_since(self, action: DunningAction) -> bool:
        """Pagamento parziale: qualcosa è stato pagato sulle rate dell'azione, non tutto."""
        before, now = self._residuals(action)
        return ZERO < now < before

    def _settled(self, case: DunningCase) -> bool:
        """Le rate dell'ultima azione eseguita sono tutte pagate."""
        done = [a for a in self.actions[case.id] if a.status in EFFECTIVE]
        return bool(done) and self._residuals(done[-1])[1] == ZERO

    def _calendar_block(self, kind: str) -> tuple[str, date] | None:
        d = self.today
        if not self._allowed(kind, d):
            reason = Outcome.QUIET_PERIOD if self.dc.in_quiet_period(d) else Outcome.NOT_SEND_DAY
            nxt = d + timedelta(days=1)
            while not self._allowed(kind, nxt):
                nxt += timedelta(days=1)
            return reason, nxt
        return None

    def _allowed(self, kind: str, d: date) -> bool:
        if self.dc.in_quiet_period(d):
            return False
        if self.dc.skip_holidays and not self.calendar.is_business_day(d):
            return False
        if kind == ActionKind.TASK:
            return d.weekday() < 5
        return d.weekday() in self.dc.send_days

    # --- azioni --------------------------------------------------------------------------

    def _same_content(self, action: DunningAction, st: CustomerState) -> bool:
        items = self._items(action)
        return {(i.installment_id, i.residual) for i in items} == {
            (x.installment_id, x.residual) for x in st.dunnable
        }

    def _issues(self, cid: int, channel: str | None, credit: Decimal) -> list[str]:
        issues: list[str] = []
        if channel == "email" and cid not in self.with_email:
            issues.append(ActionIssue.NO_EMAIL)
        if channel == "pec" and cid not in self.with_pec:
            issues.append(ActionIssue.NO_PEC)
        if credit > 0:
            issues.append(ActionIssue.UNAPPLIED_CREDIT)
        return issues

    def _new_action(
        self,
        cid: int,
        case: DunningCase | None,
        kind: str,
        level: str,
        lines: list[InstallmentLine],
        *,
        channel: str | None,
        template: str | None,
        assign_to: str | None,
        requires_approval: bool,
        credit: Decimal,
        repeat: bool = False,
        total: Decimal | None = None,
    ) -> DunningAction:
        issues = self._issues(cid, channel, credit)
        needs_person = requires_approval or bool(issues)
        action = DunningAction(
            tenant_id=self.tenant.id,
            customer_id=cid,
            dunning_case_id=case.id if case else None,
            kind=kind,
            level=level,
            repeat=repeat,
            channel=channel,
            template=template,
            assign_to=assign_to,
            planned_on=self.today,
            status=ActionStatus.PENDING_APPROVAL if needs_person else ActionStatus.APPROVED,
            requires_approval=needs_person,
            issues=issues,
            total=sum((x.residual for x in lines), ZERO) if total is None else total,
            decided_on=None if needs_person else self.today,
            decided_by=None if needs_person else ACTOR,
        )
        self.session.add(action)
        self.session.flush()
        for x in lines:
            self.session.add(
                DunningActionItem(
                    tenant_id=self.tenant.id,
                    action_id=action.id,
                    installment_id=x.installment_id,
                    due_date=x.due_date,
                    residual=x.residual,
                    days_overdue=(self.today - required(x.effective_due_date, "scadenza")).days,
                )
            )
        self.result.actions[level] += 1
        self.result.created.append(action.id)
        self._event(
            "dunning_action_proposed",
            "dunning_action",
            action.id,
            customer_id=cid,
            payload={
                "data": self.today.isoformat(),
                "livello": level,
                "ripetizione": repeat,
                "stato": action.status,
                "totale": str(action.total),
                "rate": [x.installment_id for x in lines],
                "problemi": issues,
            },
        )
        if case is not None:
            self.actions[case.id].append(action)
            if action.status == ActionStatus.APPROVED:
                case.current_level = level
        if self.approver and action.status == ActionStatus.PENDING_APPROVAL:
            self._approve(action, self.approver)
        return action

    def _create_action(
        self, st: CustomerState, case: DunningCase, level: EscalationLevel, repeat: bool
    ) -> DunningAction:
        return self._new_action(
            st.customer_id,
            case,
            level.kind,
            level.level,
            st.dunnable,
            channel=level.channel,
            template=level.template,
            assign_to=level.assign_to,
            requires_approval=level.requires_approval,
            credit=st.credit,
            repeat=repeat,
        )

    def _approve(self, action: DunningAction, who: str) -> None:
        approve(self.session, self.tenant, action, who, self.today, note="simulazione")

    def _supersede(self, action: DunningAction, reason: str) -> None:
        action.status = ActionStatus.SUPERSEDED
        action.decided_by, action.decided_on = ACTOR, self.today
        action.decision_note = reason
        discard_message(self.session, action)
        self.session.flush()
        self.result.superseded += 1
        self._event(
            "dunning_action_superseded",
            "dunning_action",
            action.id,
            customer_id=action.customer_id,
            reason=reason,
            payload={"data": self.today.isoformat(), "livello": action.level},
        )

    def _supersede_pending(self, case: DunningCase, reason: str) -> None:
        for a in self.actions[case.id]:
            if a.status == ActionStatus.PENDING_APPROVAL:
                self._supersede(a, reason)

    # --- preavvisi -----------------------------------------------------------------------

    def _reminders(self) -> None:
        rem = self.dc.reminder
        if not self._allowed(ActionKind.MESSAGE, self.today):
            return
        for cid, lines in sorted(self.by_customer.items()):
            if cid in self.cases or cid in self.customer_holds or self.promises.get(cid):
                continue
            if cid in self.excluded:
                continue
            due_soon = [
                x
                for x in lines
                if x.effective_due_date is not None
                and 1 <= (x.effective_due_date - self.today).days <= rem.days_before_due
                and x.invoice_id not in self.invoice_holds
                and x.installment_id not in self.reminded
                and x.residual >= self.dc.min_installment_residual
                and (not rem.methods or x.payment_method in rem.methods)
                and x.pending <= 0
            ]
            if not due_soon or sum(x.residual for x in due_soon) < self.dc.min_amount:
                continue
            self._new_action(
                cid,
                None,
                ActionKind.REMINDER,
                REMINDER_LEVEL,
                due_soon,
                channel=rem.channel,
                template=rem.template,
                assign_to=None,
                requires_approval=rem.requires_approval,
                credit=self.credits.get(cid, ZERO),
            )
            self.reminded.update(x.installment_id for x in due_soon)

    # --- pratiche ed eventi --------------------------------------------------------------

    def _open(self, cid: int) -> DunningCase:
        case = DunningCase(
            tenant_id=self.tenant.id, customer_id=cid, status=CaseStatus.OPEN, opened_on=self.today
        )
        self.session.add(case)
        self.session.flush()
        self.cases[cid] = case
        self.result.opened += 1
        self._event(
            "dunning_case_opened",
            "dunning_case",
            case.id,
            customer_id=cid,
            payload={"data": self.today.isoformat()},
        )
        return case

    def _close(self, case: DunningCase, outcome: str) -> None:
        self._supersede_pending(case, "pratica chiusa")
        case.status, case.outcome = CaseStatus.CLOSED, outcome
        case.closed_at, case.closed_on = self.now, self.today
        case.next_action = case.next_action_on = None
        del self.cases[case.customer_id]
        self.result.closed[outcome] += 1
        self._event(
            "dunning_case_closed",
            "dunning_case",
            case.id,
            customer_id=case.customer_id,
            reason=outcome,
            payload={"data": self.today.isoformat(), "esito": outcome},
        )
        self._decide(case.customer_id, None, "chiusa", outcome)
        if outcome == CaseOutcome.PAID:
            self._thank_you(case)

    def _thank_you(self, case: DunningCase) -> None:
        """Pratica chiusa pagata dopo almeno un sollecito inviato: grazie al cliente."""
        notice = self.dc.thank_you
        sent = [
            a
            for a in self.actions[case.id]
            if a.kind == ActionKind.MESSAGE and a.status in EFFECTIVE
        ]
        if not notice.enabled or not sent:
            return
        self._new_action(
            case.customer_id,
            case,
            ActionKind.NOTICE,
            notice.template,
            [],
            channel="email",
            template=notice.template,
            assign_to=None,
            requires_approval=notice.requires_approval,
            credit=ZERO,
            total=sent[-1].total,
        )

    def _decide(
        self,
        cid: int,
        case: DunningCase | None,
        outcome: str,
        reason: str,
        st: CustomerState | None = None,
    ) -> None:
        self.result.decisions[outcome] += 1
        if self.last_decision.get(cid) == (outcome, reason):
            return
        self.last_decision[cid] = (outcome, reason)
        payload: dict[str, Any] = {"data": self.today.isoformat(), "esito": outcome}
        if st is not None:
            payload |= {"scaduto": str(st.amount), "rate": len(st.dunnable)}
        if case is not None:
            payload["livello"] = case.current_level
        self._event(
            "dunning_decision",
            "dunning_case" if case else None,
            case.id if case else None,
            customer_id=cid,
            reason=reason,
            payload=payload,
        )

    def _event(
        self,
        event_type: str,
        entity_type: str | None,
        entity_id: int | None,
        *,
        customer_id: int | None = None,
        reason: str | None = None,
        payload: dict | None = None,
    ) -> None:
        self.session.add(
            Event(
                tenant_id=self.tenant.id,
                actor_type=ActorType.SYSTEM,
                actor=ACTOR,
                event_type=event_type,
                entity_type=entity_type,
                entity_id=entity_id,
                customer_id=customer_id,
                reason=reason,
                payload=payload or {},
            )
        )


# --- decisioni di una persona (comandi e, poi, dashboard) --------------------------------


def approve(
    session: Session,
    tenant: Tenant,
    action: DunningAction,
    who: str,
    on: date,
    note: str | None = None,
) -> None:
    """Approva un'azione: da qui contano i giorni per il livello successivo."""
    if action.status != ActionStatus.PENDING_APPROVAL:
        raise DunningError(f"azione {action.id} non in attesa di approvazione ({action.status})")
    if who == ACTOR:
        raise DunningError("un'azione da approvare la approva una persona")
    action.status = ActionStatus.APPROVED
    action.decided_by, action.decided_on, action.decision_note = who, on, note
    if action.dunning_case_id is not None:
        case = session.get_one(DunningCase, action.dunning_case_id)  # chiave esterna
        case.current_level = action.level
    session.flush()
    _person_event(session, tenant, who, "dunning_action_approved", action, note, on)


def discard(
    session: Session, tenant: Tenant, cfg: TenantConfig, action: DunningAction, who: str,
    reason: str, on: date, retry_days: int | None = None,
) -> None:  # fmt: skip
    """Scarta un'azione: il livello non avanza e non si ripropone per qualche giorno
    (`discard_retry_days`, o `retry_days` per rimandarla di proposito)."""
    if action.status != ActionStatus.PENDING_APPROVAL:
        raise DunningError(f"azione {action.id} non in attesa di approvazione ({action.status})")
    if not reason.strip():
        raise DunningError("serve il motivo")
    action.status = ActionStatus.DISCARDED
    action.decided_by, action.decided_on, action.decision_note = who, on, reason
    if retry_days is not None and retry_days < 1:
        raise DunningError("si rimanda di almeno un giorno")
    action.retry_after = on + timedelta(days=retry_days or cfg.dunning.discard_retry_days)
    discard_message(session, action)
    session.flush()
    _person_event(session, tenant, who, "dunning_action_discarded", action, reason, on)


def discard_message(session: Session, action: DunningAction) -> None:
    """Il messaggio in bozza di un'azione superata o scartata non va inviato."""
    if action.message_id is None:
        return
    msg = session.get(Message, action.message_id)
    if msg is not None and msg.status == MessageStatus.DRAFT:
        msg.status = MessageStatus.DISCARDED


def _person_event(session, tenant, who, event_type, action, reason, on) -> None:
    session.add(
        Event(
            tenant_id=tenant.id,
            actor_type=ActorType.SYSTEM if who == ACTOR else ActorType.USER,
            actor=who,
            event_type=event_type,
            entity_type="dunning_action",
            entity_id=action.id,
            customer_id=action.customer_id,
            reason=reason,
            payload={"data": on.isoformat(), "livello": action.level},
        )
    )


def run_day(
    session: Session, cfg: TenantConfig, tenant: Tenant, today: date, approver: str | None = None
) -> DayResult:
    return DunningEngine(session, cfg, tenant, today, approver=approver).run()


def simulate(
    session: Session,
    cfg: TenantConfig,
    tenant: Tenant,
    start: date,
    end: date,
    approver: str = "simulazione",
    progress=None,
) -> list[DayResult]:
    """Fa lavorare il motore giorno per giorno; un operatore simulato approva tutto subito."""
    if end < start:
        raise DunningError("la data finale precede quella iniziale")
    results, day = [], start
    while day <= end:
        results.append(run_day(session, cfg, tenant, day, approver=approver))
        if progress:
            progress(results[-1])
        day += timedelta(days=1)
    return results
