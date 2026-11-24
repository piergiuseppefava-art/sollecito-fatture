"""Azioni sulle risposte dei clienti (Fase 9), dopo la classificazione.

Per ogni risposta in entrata ancora da classificare (`received`):
- senza cliente collegato: coda manuale (si collega a mano), il modello non viene chiamato;
- classificazione incerta (modello senza risposta, "altro", confidenza sotto la soglia):
  coda manuale, nessuna azione; il sollecito si sospende per qualche giorno (al massimo una
  volta nella finestra), perché chi ha risposto non va sollecitato prima che lo si legga;
- altrimenti, per categoria:
  * gia_pagato: sospensione di N giorni lavorativi in attesa dell'incasso. Se il cliente
    l'ha già dichiarato di recente (oltre `paid_claims_max` nella finestra), decide una
    persona: niente sospensione automatica;
  * promessa con data: promessa registrata (con l'avviso di conferma, se configurato).
    Data vaga ("ad aprile"): promessa registrata ma senza avviso, da confermare. Senza data,
    data passata o troppo lontana, o promessa precedente non mantenuta: sospensione breve e
    una persona fissa la data;
  * contestazione: blocco delle fatture citate (o del cliente se non ne cita), inoltro al
    commerciale del cliente e agli indirizzi configurati, coda manuale. Una contestazione
    ferma ogni altra azione automatica;
  * richiesta_documenti (anche se secondaria): avviso con le copie delle fatture e la
    situazione aggiornata, ai referenti in anagrafica (mai all'indirizzo del mittente), in
    approvazione se configurato o se il mittente non è un referente noto. DDT e certificati
    li procura una persona;
  * contatto_errato: proposta del nuovo indirizzo, sempre da confermare (`contatto`);
  * dilazione: sospensione mentre una persona decide;
  * risposta_automatica: nessuna azione.
Ogni azione è registrata in `events` con l'attore `classificatore`; il risultato completo
in `messages.classification_data` (categorie, dati calcolati, azioni, cose da fare).
"""

from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import TenantConfig
from app.dunning.engine import ACTOR as ENGINE_ACTOR
from app.dunning.manual import create_hold, create_promise
from app.models import (
    Contact,
    Customer,
    DunningAction,
    DunningActionItem,
    Event,
    Hold,
    Invoice,
    Message,
    Promise,
    Tenant,
)
from app.models.enums import (
    CREDIT_NOTE_TYPES,
    ActionIssue,
    ActionKind,
    ActionStatus,
    ActorType,
    ContactRole,
    HoldReason,
    MessageDirection,
    MessageStatus,
    PromiseSource,
    PromiseStatus,
)
from app.receivables.aging import installment_lines
from app.receivables.calendar import get_calendar
from app.replies.classifier import PROMPT_VERSION, ClaudeClassifier, Decision, classify_text
from app.sending.transport import Sender, SendError

ACTOR = "classificatore"
LOCAL = ZoneInfo("Europe/Rome")
SENDABLE_DOCUMENTS = {"fatture", "estratto_conto"}


@dataclass
class ReplyResult:
    message_id: int
    category: str | None
    status: str
    actions: list[str] = field(default_factory=list)
    todo: list[str] = field(default_factory=list)


def classifier_from_config(cfg: TenantConfig) -> ClaudeClassifier | None:
    rc = cfg.replies
    return ClaudeClassifier(rc.model, rc.effort) if rc.enabled else None


def add_business_days(cfg: TenantConfig, start: date, days: int) -> date:
    cal = get_calendar("IT", cfg.scheduling.holidays_subdivision)
    d, left = start, days
    while left > 0:
        d += timedelta(days=1)
        if cal.is_business_day(d):
            left -= 1
    return d


def pending_replies(session: Session, tenant: Tenant, limit: int | None = None) -> list[Message]:
    query = (
        select(Message)
        .where(
            Message.tenant_id == tenant.id,
            Message.direction == MessageDirection.INBOUND,
            Message.status == MessageStatus.RECEIVED,
        )
        .order_by(Message.id)
    )
    return list(session.scalars(query.limit(limit) if limit else query))


def classify_pending(
    session: Session,
    cfg: TenantConfig,
    tenant: Tenant,
    classifier,
    on: date,
    sender: Sender | None = None,
) -> list[ReplyResult]:
    """Classifica le risposte in attesa e applica le azioni. Una transazione per risposta."""
    results = []
    for msg in pending_replies(session, tenant, cfg.replies.max_calls):
        with session.begin_nested():
            results.append(ReplyHandler(session, cfg, tenant, sender).handle(msg, classifier, on))
    session.flush()
    return results


class ReplyHandler:
    def __init__(self, session: Session, cfg: TenantConfig, tenant: Tenant,
                 sender: Sender | None = None):  # fmt: skip
        self.session, self.cfg, self.tenant, self.sender = session, cfg, tenant, sender
        self.rc = cfg.replies

    # --- ingresso ------------------------------------------------------------------------

    def handle(self, msg: Message, classifier, on: date) -> ReplyResult:
        if msg.customer_id is None:
            result = ReplyResult(msg.id, None, MessageStatus.TO_REVIEW,
                                 todo=["collegare la risposta a un cliente"])  # fmt: skip
            self._save(msg, None, result, {"motivo": "mittente non collegato a un cliente"})
            return result
        received = self.reference_date(msg, on)
        decision, answer, _ = classify_text(
            classifier, msg.subject, msg.body_text or "", received,
            threshold=self.rc.threshold, threshold_external=self.rc.threshold_external,
            max_promise_days=self.rc.max_promise_days,
        )  # fmt: skip
        result = ReplyResult(msg.id, decision.category, MessageStatus.CLASSIFIED)
        if decision.needs_review:
            result.todo.append("verificare la classificazione e decidere")
            self._suspend_once(msg, on, result, "risposta da leggere")
        else:
            self.apply(msg, decision, on, result)
        if result.todo:
            result.status = MessageStatus.TO_REVIEW
        extra = {"modello": answer.model, "versione_prompt": PROMPT_VERSION,
                 "data_riferimento": received.isoformat()}  # fmt: skip
        self._save(msg, decision, result, extra)
        return result

    @staticmethod
    def reference_date(msg: Message, on: date) -> date:
        """Le date del cliente ("venerdì") contano dal giorno di ricezione; in simulazione,
        se la ricezione è "nel futuro" della data di lavoro, dalla data di lavoro."""
        if msg.received_at is None:
            return on
        day = msg.received_at.astimezone(LOCAL).date()
        return day if day <= on else on

    # --- azioni --------------------------------------------------------------------------

    def apply(self, msg: Message, d: Decision, on: date, r: ReplyResult) -> None:
        cat = d.category
        if cat == "contestazione":
            self.dispute(msg, d, on, r)
            if "richiesta_documenti" in d.categories:
                r.todo.append(f"documenti richiesti: {', '.join(d.documents) or 'da leggere'}")
            return  # una contestazione ferma ogni altra azione automatica
        if cat == "gia_pagato":
            self.paid_claim(msg, on, r)
        elif cat == "promessa":
            self.promise(msg, d, on, r)
        elif cat == "dilazione":
            until = add_business_days(self.cfg, on, self.rc.extension_days)
            self._hold(msg, on, HoldReason.UNDER_REVIEW, "richiesta di dilazione", until, r)
            r.todo.append("decidere sulla richiesta di dilazione")
            if self.rc.forward_extensions_to:
                self._forward_internal(
                    msg,
                    r,
                    list(self.rc.forward_extensions_to),
                    "dilazione",
                    "chiede una dilazione di pagamento.\n"
                    "Il sollecito è sospeso per qualche giorno, in attesa di una decisione.",
                )
        elif cat == "contatto_errato":
            r.todo.append(
                f"confermare il nuovo contatto {d.new_contact}" if d.new_contact
                else "trovare il contatto giusto (nessun nuovo indirizzo indicato)"
            )  # fmt: skip
            self._suspend_once(msg, on, r, "contatto da aggiornare")
        if "richiesta_documenti" in d.categories:
            self.documents(msg, d, on, r)

    def paid_claim(self, msg: Message, on: date, r: ReplyResult) -> None:
        since = on - timedelta(days=self.rc.repeat_window_days)
        previous = self.session.scalar(
            select(func.count(Hold.id)).where(
                Hold.tenant_id == self.tenant.id,
                Hold.customer_id == msg.customer_id,
                Hold.reason == HoldReason.PAYMENT_CLAIMED,
                Hold.starts_on >= since,
            )
        )
        if previous >= self.rc.paid_claims_max:
            r.todo.append(f"pagamento già dichiarato {previous} volte in "
                          f"{self.rc.repeat_window_days} giorni: verificare l'incasso")  # fmt: skip
            return
        until = add_business_days(self.cfg, on, self.rc.paid_claim_days)
        self._hold(msg, on, HoldReason.PAYMENT_CLAIMED, "il cliente dichiara di aver pagato",
                   until, r)  # fmt: skip

    def promise(self, msg: Message, d: Decision, on: date, r: ReplyResult) -> None:
        since = on - timedelta(days=self.rc.repeat_window_days)
        broken = self.session.scalar(
            select(func.count(Promise.id)).where(
                Promise.tenant_id == self.tenant.id,
                Promise.customer_id == msg.customer_id,
                Promise.status == PromiseStatus.BROKEN,
                Promise.promised_date >= since,
            )
        )
        problem = d.date_problem
        if d.promised_date is not None and d.promised_date < on:
            problem = "data promessa già passata"
        if broken >= self.rc.paid_claims_max:
            problem = "promessa precedente non mantenuta"
        if problem or d.promised_date is None:
            until = add_business_days(self.cfg, on, self.rc.undated_promise_days)
            self._hold(msg, on, HoldReason.UNDER_REVIEW, problem or "promessa senza data",
                       until, r)  # fmt: skip
            r.todo.append(f"fissare la data della promessa ({problem or 'senza data'})")
            return
        customer = self.session.get(Customer, msg.customer_id)
        row = create_promise(
            self.session, self.tenant, customer, ACTOR, d.promised_date, on=on,
            amount=d.promised_amount, source=PromiseSource.EMAIL,
            cfg=None if d.date_vague else self.cfg, message_id=msg.id,
            actor_type=ActorType.SYSTEM,
        )  # fmt: skip
        r.actions.append(f"promessa {row.id} al {d.promised_date.isoformat()}")
        if d.date_vague:
            r.todo.append(f"confermare la data della promessa {row.id} (espressione vaga)")

    def dispute(self, msg: Message, d: Decision, on: date, r: ReplyResult) -> None:
        invoices = self.find_invoices(msg.customer_id, d.invoices)
        if invoices:
            for inv in invoices:
                self._hold(msg, on, HoldReason.DISPUTE, "contestazione del cliente", None, r,
                           invoice=inv)  # fmt: skip
        else:
            self._hold(msg, on, HoldReason.DISPUTE, "contestazione del cliente", None, r)
        missing = len(d.invoices) - len(invoices)
        if missing > 0:
            r.todo.append(f"{missing} fatture citate non trovate: verificare")
        self.forward_dispute(msg, r)
        r.todo.append("gestire la contestazione")

    def documents(self, msg: Message, d: Decision, on: date, r: ReplyResult) -> None:
        if d.confidence is None or d.confidence < self.rc.threshold_external:
            r.todo.append("richiesta di documenti incerta: verificare")
            return
        others = [x for x in d.documents if x not in SENDABLE_DOCUMENTS]
        if others:
            r.todo.append(f"procurare e inviare: {', '.join(others)}")
        if d.documents and not set(d.documents) & SENDABLE_DOCUMENTS:
            return
        invoices = self.find_invoices(msg.customer_id, d.invoices)
        wanted = {i.id for i in invoices}
        lines = [
            x for x in installment_lines(self.session, self.cfg, self.tenant.id, on,
                                         customer_id=msg.customer_id, open_only=True)
            if x.residual > 0 and x.effective_due_date is not None
            and x.document_type not in CREDIT_NOTE_TYPES
            and (not wanted or x.invoice_id in wanted)
        ]  # fmt: skip
        if not wanted and "estratto_conto" not in d.documents:
            # Nessuna fattura riconosciuta: quelle scadute (le stesse dei solleciti).
            lines = [x for x in lines if (on - x.effective_due_date).days > 0]
        if not lines:
            r.todo.append("documenti richiesti per fatture senza residuo: inviarli a mano")
            return
        known_sender = self.session.scalar(
            select(Contact.id).where(
                Contact.tenant_id == self.tenant.id,
                Contact.customer_id == msg.customer_id,
                Contact.email == (msg.from_address or "").lower(),
            )
        )
        has_email = self.session.scalar(
            select(Contact.id)
            .where(Contact.tenant_id == self.tenant.id, Contact.customer_id == msg.customer_id,
                   Contact.active, Contact.email.is_not(None))
            .limit(1)
        )  # fmt: skip
        issues = [] if has_email else [ActionIssue.NO_EMAIL]
        needs_person = self.rc.documents_requires_approval or not known_sender or bool(issues)
        template = self.rc.documents_template
        action = DunningAction(
            tenant_id=self.tenant.id,
            customer_id=msg.customer_id,
            # Fuori dalla pratica: il motore considera sue le azioni in attesa della pratica
            # (e ne ammette una sola), un avviso chiesto dal cliente non deve toccarle.
            dunning_case_id=None,
            kind=ActionKind.NOTICE,
            level=template,
            channel="email",
            template=template,
            planned_on=on,
            status=ActionStatus.PENDING_APPROVAL if needs_person else ActionStatus.APPROVED,
            requires_approval=needs_person,
            issues=issues,
            total=sum((x.residual for x in lines), Decimal("0.00")),
            decided_on=None if needs_person else on,
            decided_by=None if needs_person else ENGINE_ACTOR,
            decision_note=None if known_sender else "mittente non tra i referenti del cliente",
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
                    days_overdue=(on - x.effective_due_date).days,
                )
            )
        self._event("dunning_action_proposed", "dunning_action", action.id, msg.customer_id,
                    "richiesta di documenti", {"data": on.isoformat(), "livello": template,
                    "stato": action.status, "messaggio": msg.id})  # fmt: skip
        r.actions.append(f"invio documenti: azione {action.id} ({action.status})")

    # --- supporto ------------------------------------------------------------------------

    def find_invoices(self, customer_id: int, refs: list[str]) -> list[Invoice]:
        """Numeri citati -> fatture del cliente ("2349" senza anno: se è una sola)."""
        found: list[Invoice] = []
        for ref in refs:
            cond = Invoice.number == ref if "/" in ref else Invoice.number.like(f"{ref}/%")
            rows = self.session.scalars(
                select(Invoice).where(
                    Invoice.tenant_id == self.tenant.id,
                    Invoice.customer_id == customer_id,
                    Invoice.document_type.not_in(CREDIT_NOTE_TYPES),
                    cond,
                )
            ).all()
            if len(rows) == 1 and rows[0] not in found:
                found.append(rows[0])
        return found

    def _hold(self, msg, on, reason, note, until, r: ReplyResult, invoice: Invoice | None = None):
        hold = create_hold(
            self.session, self.tenant, msg.customer_id, ACTOR, f"{note} (risposta {msg.id})",
            on=on, reason=reason, invoice_id=invoice.id if invoice else None, until=until,
            actor_type=ActorType.SYSTEM,
        )  # fmt: skip
        what = f"fattura {invoice.number}" if invoice else "cliente"
        r.actions.append(f"blocco {hold.id} {reason} su {what}"
                         + (f" fino al {until.isoformat()}" if until else ""))  # fmt: skip
        return hold

    def _suspend_once(self, msg: Message, on: date, r: ReplyResult, note: str) -> None:
        """Sospensione breve per una risposta che aspetta una persona: una nella finestra."""
        since = on - timedelta(days=self.rc.repeat_window_days)
        already = self.session.scalar(
            select(func.count(Hold.id)).where(
                Hold.tenant_id == self.tenant.id,
                Hold.customer_id == msg.customer_id,
                Hold.reason == HoldReason.UNDER_REVIEW,
                Hold.created_by == ACTOR,
                Hold.starts_on >= since,
            )
        )
        if already:
            return
        until = add_business_days(self.cfg, on, self.rc.extension_days)
        self._hold(msg, on, HoldReason.UNDER_REVIEW, note, until, r)

    def forward_dispute(self, msg: Message, r: ReplyResult) -> None:
        sales = self.session.scalars(
            select(Contact.email).where(
                Contact.tenant_id == self.tenant.id,
                Contact.customer_id == msg.customer_id,
                Contact.role == ContactRole.SALES,
                Contact.active,
                Contact.email.is_not(None),
            )
        ).all()
        to = list(dict.fromkeys([*sales, *self.rc.forward_disputes_to]))
        if not to:
            r.todo.append("nessun commerciale a cui inoltrare la contestazione")
            return
        self._forward_internal(
            msg,
            r,
            to,
            "contestazione",
            "contesta una fornitura o una fattura.\n"
            "Il sollecito è bloccato finché la contestazione non viene risolta.",
        )

    def _forward_internal(
        self, msg: Message, r: ReplyResult, to: list[str], what: str, intro: str
    ) -> None:
        """Inoltra la risposta del cliente a persone dell'azienda (instradamento interno)."""
        if self.sender is None:
            r.todo.append(f"inoltrare la {what} a {', '.join(to)}")
            return
        customer = self.session.get(Customer, msg.customer_id)
        mc = self.cfg.messaging
        email = EmailMessage()
        email["From"] = formataddr((mc.from_name, mc.from_address))
        email["To"] = ", ".join(to)
        email["Subject"] = f"[{what.capitalize()}] {customer.legal_name}: {msg.subject or ''}"[:300]
        email["Message-ID"] = make_msgid(idstring=f"{what}-{msg.id}",
                                         domain=mc.from_address.rpartition("@")[2])  # fmt: skip
        email.set_content(
            f"Il cliente {customer.legal_name} {intro}\n"
            f"Risposta ricevuta da {msg.from_address}, riportata senza modifiche:\n\n"
            f"{'-' * 60}\n{msg.body_text or ''}"
        )
        try:
            self.sender.send(email)
        except SendError as exc:
            r.todo.append(f"inoltro della {what} non riuscito ({exc}): inoltrarla a mano")
            return
        r.actions.append(f"{what} inoltrata a {', '.join(to)}")

    def _event(self, event_type, entity_type, entity_id, customer_id, reason, payload) -> None:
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
                payload=payload,
            )
        )

    def _save(self, msg: Message, d: Decision | None, r: ReplyResult,
              extra: dict[str, Any]) -> None:  # fmt: skip
        data = (d.as_dict() if d else {}) | extra | {"azioni": r.actions, "da_fare": r.todo}
        msg.classification = d.category if d else None
        msg.classification_confidence = d.confidence if d else None
        msg.classification_data = data
        msg.status = r.status
        self.session.flush()
        self._event("reply_classified", "message", msg.id, msg.customer_id,
                    d.category if d and d.category else "non classificata",
                    {"stato": r.status, "azioni": r.actions, "da_fare": r.todo,
                     "confidenza": str(d.confidence) if d and d.confidence else None})  # fmt: skip


# --- decisioni di una persona ------------------------------------------------------------


class ReplyError(ValueError):
    pass


def _reply(session: Session, tenant: Tenant, message_id: int) -> Message:
    msg = session.scalar(
        select(Message).where(
            Message.tenant_id == tenant.id,
            Message.id == message_id,
            Message.direction == MessageDirection.INBOUND,
        )
    )
    if msg is None:
        raise ReplyError(f"risposta {message_id} non trovata")
    return msg


def _person_event(session, tenant, who, event_type, entity_type, entity_id, customer_id,
                  reason, payload) -> None:  # fmt: skip
    if not who or who in (ACTOR, ENGINE_ACTOR):
        raise ReplyError("serve il nome di chi decide")
    session.add(
        Event(tenant_id=tenant.id, actor_type=ActorType.USER, actor=who, event_type=event_type,
              entity_type=entity_type, entity_id=entity_id, customer_id=customer_id,
              reason=reason, payload=payload)
    )  # fmt: skip


def close_reply(session: Session, tenant: Tenant, message_id: int, who: str,
                note: str = "") -> Message:  # fmt: skip
    """Una persona ha gestito la risposta in coda: esce dalla coda."""
    msg = _reply(session, tenant, message_id)
    if msg.status not in (MessageStatus.TO_REVIEW, MessageStatus.CLASSIFIED):
        raise ReplyError(f"risposta {message_id} in stato {msg.status}")
    _person_event(session, tenant, who, "reply_reviewed", "message", msg.id, msg.customer_id,
                  note or None, {"stato_precedente": msg.status})  # fmt: skip
    msg.status = MessageStatus.REVIEWED
    session.flush()
    return msg


def reset_reply(session: Session, tenant: Tenant, message_id: int, who: str) -> Message:
    """Rimette la risposta da classificare (es. dopo averla collegata a un cliente).
    Blocchi e promesse già creati restano: si revocano con i comandi dei solleciti."""
    msg = _reply(session, tenant, message_id)
    _person_event(session, tenant, who, "reply_reset", "message", msg.id, msg.customer_id,
                  None, {"stato_precedente": msg.status})  # fmt: skip
    msg.status = MessageStatus.RECEIVED
    session.flush()
    return msg


def link_reply(session: Session, tenant: Tenant, message_id: int, customer: Customer,
               who: str) -> Message:  # fmt: skip
    """Collega a un cliente una risposta arrivata da un mittente sconosciuto."""
    msg = _reply(session, tenant, message_id)
    if msg.customer_id is not None:
        raise ReplyError(f"risposta {message_id} già collegata al cliente {msg.customer_id}")
    msg.customer_id = customer.id
    _person_event(session, tenant, who, "reply_linked", "message", msg.id, customer.id, None,
                  {})  # fmt: skip
    msg.status = MessageStatus.RECEIVED
    session.flush()
    return msg


def confirm_contact(session: Session, tenant: Tenant, message_id: int, who: str,
                    deactivate_sender: bool = True) -> Contact:  # fmt: skip
    """Conferma il nuovo indirizzo proposto: nuovo referente amministrativo principale; il
    referente che ha risposto (se è del cliente) viene disattivato."""
    msg = _reply(session, tenant, message_id)
    proposal = (msg.classification_data or {}).get("nuovo_contatto")
    if msg.customer_id is None or not proposal:
        raise ReplyError(f"risposta {message_id}: nessun nuovo contatto proposto")
    contact = session.scalar(
        select(Contact).where(
            Contact.tenant_id == tenant.id,
            Contact.customer_id == msg.customer_id,
            Contact.role == ContactRole.ADMINISTRATION,
            Contact.email == proposal,
        )
    )
    if contact is None:
        contact = Contact(tenant_id=tenant.id, customer_id=msg.customer_id, email=proposal,
                          role=ContactRole.ADMINISTRATION)  # fmt: skip
        session.add(contact)
    contact.active, contact.is_primary = True, True
    others = session.scalars(
        select(Contact).where(
            Contact.tenant_id == tenant.id,
            Contact.customer_id == msg.customer_id,
            Contact.role == ContactRole.ADMINISTRATION,
            Contact.email != proposal,
        )
    ).all()
    for c in others:
        c.is_primary = False
        if deactivate_sender and c.email == (msg.from_address or "").lower():
            c.active = False
    session.flush()
    _person_event(session, tenant, who, "contact_confirmed", "contact", contact.id,
                  msg.customer_id, None, {"messaggio": msg.id,
                  "disattivato": msg.from_address if deactivate_sender else None})  # fmt: skip
    msg.status = MessageStatus.REVIEWED
    session.flush()
    return contact


def reject_contact(session: Session, tenant: Tenant, message_id: int, who: str) -> Message:
    msg = _reply(session, tenant, message_id)
    if not (msg.classification_data or {}).get("nuovo_contatto"):
        raise ReplyError(f"risposta {message_id}: nessun nuovo contatto proposto")
    _person_event(session, tenant, who, "contact_rejected", "message", msg.id, msg.customer_id,
                  None, {"proposto": msg.classification_data["nuovo_contatto"]})  # fmt: skip
    msg.status = MessageStatus.REVIEWED
    session.flush()
    return msg


def review_queue(session: Session, tenant: Tenant) -> list[Message]:
    return list(
        session.scalars(
            select(Message)
            .where(
                Message.tenant_id == tenant.id,
                Message.direction == MessageDirection.INBOUND,
                Message.status == MessageStatus.TO_REVIEW,
            )
            .order_by(Message.id)
        )
    )


def summary(results: list[ReplyResult]) -> Counter:
    return Counter((r.category or "non classificata", r.status) for r in results)


def classify_all(session: Session, on: date, sender: Sender | None = None,
                 classifier_for=classifier_from_config) -> list[ReplyResult]:  # fmt: skip
    """Classifica le risposte in attesa di tutte le aziende con la classificazione attiva
    (dopo il webhook e dopo `ricevi`). Una chiamata per risposta, con un limite per azienda."""
    from app.messaging.inbound import _configs

    results: list[ReplyResult] = []
    for cfg in _configs():
        classifier = classifier_for(cfg)
        if classifier is None:
            continue
        tenant = session.scalar(select(Tenant).where(Tenant.slug == cfg.slug))
        if tenant is not None:
            results += classify_pending(session, cfg, tenant, classifier, on, sender)
    return results
