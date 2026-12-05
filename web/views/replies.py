"""Risposte dei clienti da guardare (scheda «Risposte» dei Solleciti, dalla pagina Streamlit).

Il testo del cliente e quello che il modello ne ha capito sono dati non fidati: arrivano al
modello HTML come testo (Jinja li scappa), mai come HTML, link o istruzioni.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from sqlalchemy import select

from app.models import Customer, Message
from app.replies.manual import review_queue
from web.context import Ctx

CATEGORY_LABELS = {
    "gia_pagato": "Già pagato", "promessa": "Promessa", "contestazione": "Contestazione",
    "richiesta_documenti": "Richiesta documenti", "contatto_errato": "Contatto sbagliato",
    "dilazione": "Dilazione", "risposta_automatica": "Risposta automatica", "altro": "Altro",
}  # fmt: skip
CATEGORY_TONES = {"contestazione": "warn", "dilazione": "warn", "promessa": "blue",
                  "gia_pagato": "ok", "contatto_errato": "violet"}  # fmt: skip
ORDER = {"contestazione": 0, "dilazione": 1, "promessa": 2, "contatto_errato": 3}
ROLES = {"other": "solo riconosciuto (non riceve i solleciti)",
         "administration": "amministrazione (riceve anche i solleciti)"}  # fmt: skip


def italian_date(value) -> str:
    try:
        return f"{date.fromisoformat(str(value)):%d/%m/%Y}"
    except ValueError:
        return str(value)


@dataclass
class ReplyCard:
    msg: Message
    customer: Customer | None
    category: str
    tone: str
    others: list[str]
    confidence: Decimal | None  # percentuale
    received: str  # «11/09/2026 10:42» o vuoto
    summary: str
    facts: list[tuple[str, str]] = field(default_factory=list)  # (tono, testo)
    new_contact: str | None = None
    can_add_sender: bool = False


def card(c: Ctx, msg: Message) -> ReplyCard:
    data = msg.classification_data or {}
    customer = c.db.get(Customer, msg.customer_id) if msg.customer_id else None
    kind = msg.classification or ""
    facts = []
    for key, label in (("data_promessa", "Data promessa"), ("importo_promesso", "Importo"),
                       ("nuovo_contatto", "Nuovo contatto")):  # fmt: skip
        if data.get(key):
            facts.append(("", f"{label}: {italian_date(data[key])}"))
    if data.get("fatture"):
        facts.append(("", "Fatture citate: " + ", ".join(map(str, data["fatture"]))))
    facts += [("ok", f"Già fatto dal sistema: {a}") for a in data.get("azioni") or []]
    facts += [("warn", f"Da fare: {t}") for t in data.get("da_fare") or []]
    facts += [("muted", f"Nota del sistema: {m}") for m in data.get("motivi") or []]
    when = msg.received_at.astimezone() if msg.received_at else None
    conf = msg.classification_confidence
    return ReplyCard(
        msg=msg, customer=customer,
        category=CATEGORY_LABELS.get(kind, "Non classificata"),
        tone=CATEGORY_TONES.get(kind, ""),
        others=[CATEGORY_LABELS.get(k, k) for k in data.get("altre_categorie") or []],
        confidence=(Decimal(str(conf)) * 100).quantize(Decimal(1)) if conf is not None else None,
        # con una data di lavoro nel passato (demo) l'orologio vero darebbe date future
        received=f"{when:%d/%m/%Y %H:%M}" if when and when.date() <= c.day else "",
        summary=str(data.get("riassunto") or ""), facts=facts,
        new_contact=str(data["nuovo_contatto"]) if data.get("nuovo_contatto")
        and kind == "contatto_errato" else None,
        can_add_sender=bool(msg.customer_id and msg.contact_id is None and msg.from_address),
    )  # fmt: skip


def queue(c: Ctx) -> list[ReplyCard]:
    msgs = review_queue(c.db, c.tenant)
    msgs.sort(key=lambda m: (ORDER.get(m.classification or "", 9), m.id))
    return [card(c, m) for m in msgs]


def customers(c: Ctx) -> list[tuple[int, str]]:
    return list(c.db.execute(select(Customer.id, Customer.legal_name)
                             .where(Customer.tenant_id == c.tenant.id)
                             .order_by(Customer.legal_name)).tuples())  # fmt: skip
