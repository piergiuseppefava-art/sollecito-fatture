"""Anonimizzazione dei messaggi più vecchi del periodo di conservazione dell'azienda.

Il periodo è `privacy.messages_retention_months` nel file dell'azienda. Un messaggio (in
uscita o in entrata) più vecchio di così perde i dati che possono riguardare persone: oggetto
e testo (sostituiti da una nota), versione HTML, la parte prima della @ degli indirizzi, i nomi
dei file allegati ricevuti e, della classificazione, riassunto, nuovo contatto e motivi. Restano
ciò che serve a ricostruire il credito: date, direzione, stato, cliente, pratica, categoria,
fatture, date e importi promessi, l'indirizzo di risposta (generato da noi) e gli identificativi
di posta. I messaggi di una pratica ancora aperta restano interi finché la pratica non si chiude.
Ogni passata lascia un evento nel registro, senza dati personali.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import TenantConfig
from app.models import DunningCase, Event, Message, Tenant
from app.models.enums import ActorType, CaseStatus

LOCAL = ZoneInfo("Europe/Rome")
# Della classificazione restano solo dati sul credito, non su persone.
KEEP_CLASSIFICATION = ("categoria", "confidenza", "altre_categorie", "data_promessa",
                       "data_vaga", "importo_promesso", "fatture", "documenti_richiesti",
                       "da_rivedere")  # fmt: skip


@dataclass(frozen=True)
class Plan:
    before: date  # anonimizzati i messaggi di prima di questa data
    message_ids: list[int]
    kept_open_cases: int  # messaggi vecchi lasciati interi perché la pratica è aperta


def months_before(day: date, months: int) -> date:
    y, m = divmod(day.year * 12 + day.month - 1 - months, 12)
    m += 1
    last = [31, 29 if y % 4 == 0 and (y % 100 or y % 400 == 0) else 28, 31, 30, 31, 30,
            31, 31, 30, 31, 30, 31][m - 1]  # fmt: skip
    return date(y, m, min(day.day, last))


def plan(session: Session, cfg: TenantConfig, tenant: Tenant, on: date) -> Plan:
    months = cfg.privacy.messages_retention_months
    if not months:
        raise ValueError(f"{cfg.slug}: privacy.messages_retention_months non impostato nel file "
                         "dell'azienda (si decide con l'azienda, vedi docs/GDPR.md)")  # fmt: skip
    before = months_before(on, months)
    limit = datetime.combine(before, time.min, LOCAL)
    when = func.coalesce(Message.received_at, Message.sent_at, Message.created_at)
    open_case = (
        select(DunningCase.id)
        .where(
            DunningCase.tenant_id == tenant.id,
            DunningCase.id == Message.dunning_case_id,
            DunningCase.status == CaseStatus.OPEN,
        )  # fmt: skip
        .exists()
    )
    old = select(Message.id).where(
        Message.tenant_id == tenant.id, Message.anonymized_at.is_(None), when < limit
    )
    ids = list(session.scalars(old.where(~open_case).order_by(Message.id)))
    kept = len(session.scalars(old.where(open_case)).all())
    return Plan(before, ids, kept)


def _domain_only(address: str | None) -> str | None:
    if not address or "@" not in address:
        return address
    return "…@" + address.rpartition("@")[2]


def anonymize(session: Session, cfg: TenantConfig, tenant: Tenant, on: date,
              actor: str) -> Plan:  # fmt: skip
    """Anonimizza i messaggi del piano e registra l'evento; il commit lo fa chi chiama."""
    p = plan(session, cfg, tenant, on)
    now = datetime.now(UTC)
    note = f"[testo cancellato il {on:%d/%m/%Y}: conservazione dei dati personali]"
    for msg in session.scalars(select(Message).where(Message.id.in_(p.message_ids))):
        msg.subject = "[oggetto cancellato]" if msg.subject else msg.subject
        msg.body_text = note if msg.body_text else msg.body_text
        msg.body_html = None
        msg.from_address = _domain_only(msg.from_address)
        msg.to_addresses = [_domain_only(a) for a in msg.to_addresses or []]
        msg.cc_addresses = [_domain_only(a) for a in msg.cc_addresses or []]
        if msg.direction == "inbound":  # file mandati dal cliente: resta solo quanti erano
            msg.attachments = [{"file": "[nome cancellato]"} for _ in msg.attachments or []]
        if msg.classification_data:
            msg.classification_data = {k: v for k, v in msg.classification_data.items()
                                       if k in KEEP_CLASSIFICATION}  # fmt: skip
        msg.anonymized_at = now
    if p.message_ids:
        months = cfg.privacy.messages_retention_months
        session.add(Event(
            tenant_id=tenant.id, actor_type=ActorType.USER if actor else ActorType.SYSTEM,
            actor=actor or "privacy", event_type="messages_anonymized", entity_type="tenant",
            entity_id=tenant.id, reason=f"conservazione {months} mesi",
            payload={"messaggi": len(p.message_ids), "prima_del": p.before.isoformat()},
        ))  # fmt: skip
    session.flush()
    return p


__all__ = ["Plan", "anonymize", "months_before", "plan"]
