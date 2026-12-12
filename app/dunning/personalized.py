"""Sollecito personalizzato: una persona sceglie cliente, fatture scadute, livello e canale.

Passa dagli stessi controlli del motore (cliente escluso o bloccato, fatture contestate,
promesse aperte, abbinamenti in attesa, movimenti in coda, estratti conto aggiornati) e non
cita fatture pagate. Entra nella pratica del cliente come un passo normale: il livello
successivo conta i giorni da qui. Si approva subito, da chi lo crea: rimasto in attesa, il
motore lo sostituirebbe al giro dopo con la sua proposta su tutte le rate scadute.

Un sollecito già in corso per il cliente (da approvare, da inviare, attività da fare) non
si duplica: si apre quello. I livelli offerti partono da quello già raggiunto nella pratica
(un livello più basso verrebbe superato prima dell'invio). Il testo usa le frasi fisse dei
modelli: nessuna chiamata a Claude.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import EscalationLevel, TenantConfig
from app.dunning.engine import (
    ACTOR,
    EFFECTIVE,
    RIBA,
    DunningEngine,
    DunningError,
    Step,
    approve,
    required,
)
from app.messaging.compose import Composer
from app.messaging.edit import edit_message
from app.models import Contact, Customer, DunningAction, Event, Tenant
from app.models.enums import ActionKind, ActionStatus, ActorType, MessageChannel
from app.receivables.aging import InstallmentLine
from app.reconciliation.bank_data import bank_data_problem

MANUAL_EVENT = "dunning_action_manual"
NOTE = "sollecito personalizzato"
ZERO = Decimal("0.00")


class ExistingAction(DunningError):
    """Per il cliente c'è già un sollecito in corso: si apre quello invece di duplicarlo."""

    def __init__(self, action: DunningAction):
        super().__init__(f"c'è già un sollecito in corso per questo cliente (azione {action.id})")
        self.action_id = action.id


@dataclass
class Options:
    customer: Customer
    lines: list[InstallmentLine]  # rate scadute che si possono sollecitare
    held: list[InstallmentLine]  # scadute su fatture contestate o bloccate: non si sollecitano
    levels: list[EscalationLevel]  # dal livello già raggiunto nella pratica in su
    channels: list[str]  # canali con un indirizzo del cliente (email, pec)
    suggested: str | None  # livello che proporrebbe il motore
    blocker: str | None = None  # motivo per non sollecitare oggi
    existing: DunningAction | None = None  # sollecito già in corso
    engine: DunningEngine | None = field(default=None, repr=False)

    @property
    def can_create(self) -> bool:
        return not self.blocker and self.existing is None and bool(self.lines and self.levels)


def options(session: Session, cfg: TenantConfig, tenant: Tenant, customer_id: int,
            on: date) -> Options:  # fmt: skip
    customer = session.get(Customer, customer_id)
    if customer is None or customer.tenant_id != tenant.id:
        raise DunningError("cliente non trovato")
    engine = DunningEngine(session, cfg, tenant, on)
    engine._load()
    st = engine._state(customer_id)
    dc = cfg.dunning
    overdue = [
        x for x in st.lines
        if x.days_overdue is not None and x.days_overdue > 0
        and x.residual >= dc.min_installment_residual
        and not (x.payment_method == RIBA and x.installment_id not in engine.riba_returned)
    ]  # fmt: skip
    lines = [x for x in overdue if x.invoice_id not in engine.invoice_holds]
    held = [x for x in overdue if x.invoice_id in engine.invoice_holds]

    case = engine.cases.get(customer_id)
    done = [a for a in engine.actions[case.id] if a.status in EFFECTIVE] if case else []
    start = engine.levels.get(done[-1].level, 0) if done else 0
    levels = list(dc.escalation[start:])
    suggested = levels[0].level if levels else None
    if case is not None and st.dunnable:
        step = engine._next_step(case, st)
        if isinstance(step, Step):
            suggested = step.level.level

    channels: list[str] = []
    has_email = session.scalar(
        select(Contact.id).where(Contact.tenant_id == tenant.id, Contact.customer_id == customer_id,
                                 Contact.active, Contact.email.is_not(None)).limit(1)
    )  # fmt: skip
    if has_email:
        channels.append(MessageChannel.EMAIL)
    if customer.pec:
        channels.append(MessageChannel.PEC)

    existing = session.scalars(
        select(DunningAction)
        .where(DunningAction.tenant_id == tenant.id, DunningAction.customer_id == customer_id,
               DunningAction.status.in_((ActionStatus.PENDING_APPROVAL, ActionStatus.APPROVED)),
               DunningAction.planned_on <= on)
        .order_by(DunningAction.id.desc())
        .limit(1)
    ).first()  # fmt: skip
    problem = bank_data_problem(session, cfg, tenant, on)
    blocker = engine._blocker(st)
    return Options(customer, lines, held, levels, channels, suggested,
                   blocker=problem or (blocker[1] if blocker else None), existing=existing,
                   engine=engine)  # fmt: skip


def create(session: Session, cfg: TenantConfig, tenant: Tenant, customer_id: int,
           installment_ids: set[int], level: str, channel: str | None, who: str, on: date, *,
           subject: str | None = None, body: str | None = None,
           approve_now: bool = True) -> DunningAction:  # fmt: skip
    """Crea il sollecito, ne compone il testo (con le modifiche, se ci sono) e lo approva a
    nome di `who`. Con `approve_now=False` resta da approvare: solo per l'anteprima, dentro
    una transazione che poi si annulla."""
    if not who or who == ACTOR:
        raise DunningError("serve il nome di chi crea il sollecito")
    opts = options(session, cfg, tenant, customer_id, on)
    if opts.blocker:
        raise DunningError(f"oggi non si sollecita questo cliente: {opts.blocker}")
    if opts.existing is not None:
        raise ExistingAction(opts.existing)
    chosen = [x for x in opts.lines if x.installment_id in installment_ids]
    if not chosen or len(chosen) != len(installment_ids):
        raise DunningError("scegli una o più fatture scadute del cliente, non pagate né bloccate")
    lv = next((x for x in opts.levels if x.level == level), None)
    if lv is None:
        raise DunningError(f"livello {level!r} non disponibile per questo cliente")
    if lv.kind == ActionKind.TASK:
        channel = None
    elif channel not in opts.channels:
        raise DunningError("il cliente non ha un indirizzo per questo canale"
                           if channel in (MessageChannel.EMAIL, MessageChannel.PEC)
                           else "scegli il canale")  # fmt: skip

    engine = required(opts.engine, "motore delle opzioni")
    st = engine._state(customer_id)
    case = engine.cases.get(customer_id) or engine._open(customer_id)
    repeat = any(a.level == lv.level and a.status in EFFECTIVE for a in engine.actions[case.id])
    action = engine._new_action(
        customer_id, case, lv.kind, lv.level, chosen, channel=channel, template=lv.template,
        assign_to=lv.assign_to, requires_approval=True, credit=st.credit, repeat=repeat,
    )  # fmt: skip
    # la prossima azione la ricalcola il motore da questo passo
    case.next_action, case.next_action_on = None, None
    session.add(Event(
        tenant_id=tenant.id, actor_type=ActorType.USER, actor=who, event_type=MANUAL_EVENT,
        entity_type="dunning_action", entity_id=action.id, customer_id=customer_id,
        reason=NOTE,
        payload={"data": on.isoformat(), "livello": lv.level, "canale": channel,
                 "rate": sorted(installment_ids), "totale": str(action.total)},
    ))  # fmt: skip
    session.flush()
    if lv.kind != ActionKind.TASK:
        Composer(session, cfg, tenant).compose(action)
        if subject is not None and body is not None:
            edit_message(session, cfg, tenant, action, subject, body, who)
    if approve_now:
        approve(session, tenant, action, who, on, note=NOTE)
    return action
