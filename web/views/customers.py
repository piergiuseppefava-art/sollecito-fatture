"""Clienti: filtri dell'elenco, esportazione, scheda del cliente e le sue azioni.

I dati vengono da `app.reporting.customers`; le decisioni dalle funzioni dei comandi
(`customer_admin` per note e referenti, `dunning.manual` per promesse e blocchi).
"""

import csv
import io
import re
from collections import Counter
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

from app.models.enums import HoldReason
from app.reporting.customers import (
    STATUSES,
    CustomerRow,
    bucket_title,
    customer_detail,
    customer_rows,
)
from app.reporting.dunning import rows_for
from app.reporting.invoice_detail import CATEGORY_WORDS, _names, person
from app.reporting.invoices import HOLD_WORDS, invoice_rows
from web.context import Ctx
from web.views.invoices import PER_PAGE, cell, paginate

SORTS = {"nome": "Cliente", "insoluto": "Totale insoluto", "scaduto": "Scaduto",
         "aperte": "Fatture aperte", "pagamento": "Ultimo pagamento"}  # fmt: skip
SORT_KEYS = {
    "nome": lambda r: r.name.casefold(),
    "insoluto": lambda r: (r.outstanding, r.name.casefold()),
    "scaduto": lambda r: (r.overdue, r.name.casefold()),
    "aperte": lambda r: (r.open_invoices, r.name.casefold()),
    "pagamento": lambda r: (r.last_payment or date.min, r.name.casefold()),
}


@dataclass
class Filters:
    q: str = ""
    status: str = ""
    sort: str = "scaduto"
    desc: bool = True
    page: int = 1
    per_page: int = 25

    @classmethod
    def parse(cls, params) -> "Filters":
        f = cls(q=(params.get("q") or "").strip()[:100])
        if params.get("stato") in STATUSES:
            f.status = params["stato"]
        if params.get("ordina") in SORT_KEYS:
            f.sort = params["ordina"]
            f.desc = params.get("verso") != "asc"
        try:
            f.page = max(1, int(params.get("pagina") or 1))
        except ValueError:
            f.page = 1
        if (params.get("righe") or "").isdigit() and int(params["righe"]) in PER_PAGE:
            f.per_page = int(params["righe"])
        return f

    def params(self) -> list[tuple[str, str]]:
        out = []
        if self.q:
            out.append(("q", self.q))
        if self.status:
            out.append(("stato", self.status))
        if (self.sort, self.desc) != ("scaduto", True):
            out += [("ordina", self.sort), ("verso", "desc" if self.desc else "asc")]
        if self.per_page != 25:
            out.append(("righe", str(self.per_page)))
        if self.page > 1:
            out.append(("pagina", str(self.page)))
        return out

    def url(self, **change) -> str:
        p = replace(self, **change).params()
        return "/clienti" + ("?" + urlencode(p) if p else "")

    def export_url(self) -> str:
        p = replace(self, page=1).params()
        return "/clienti/esporta" + ("?" + urlencode(p) if p else "")

    def sort_url(self, key: str) -> str:
        if self.sort == key:
            return self.url(desc=not self.desc, page=1)
        return self.url(sort=key, desc=key != "nome", page=1)

    @property
    def active(self) -> bool:
        return bool(self.q or self.status)


def apply(rows: list[CustomerRow], f: Filters, with_status: bool = True) -> list[CustomerRow]:
    out = rows
    if f.q:
        q = f.q.casefold()
        out = [
            r
            for r in out
            if any(q in (x or "").casefold() for x in (r.name, r.vat, r.erp_code, r.email))
        ]
    if with_status and f.status:
        out = [r for r in out if r.status == f.status]
    return out


def ordered(rows: list[CustomerRow], f: Filters) -> list[CustomerRow]:
    """A pari merito decide l'id, nello stesso verso: l'ordine di una pagina è definito."""
    key = SORT_KEYS[f.sort]
    return sorted(rows, key=lambda r: (key(r), r.id), reverse=f.desc)


def list_context(c: Ctx, params) -> dict:
    f = Filters.parse(params)
    rows = customer_rows(c.db, c.cfg, c.tenant.id, c.day)
    base = apply(rows, f, with_status=False)
    chosen = ordered(apply(base, f), f)
    return {
        "f": f, "page": paginate(chosen, f), "counts": Counter(r.status for r in base),
        "statuses": STATUSES, "sorts": SORTS, "per_page_options": PER_PAGE,
        "total_outstanding": sum((r.outstanding for r in chosen), Decimal("0")),
        "total_overdue": sum((r.overdue for r in chosen), Decimal("0")),
    }  # fmt: skip


HEADER = ["Cliente", "Codice", "Partita IVA", "Email", "Telefono", "Fatture aperte",
          "Totale insoluto", "Scaduto", "Ritardo massimo", "Ultimo pagamento", "Stato"]  # fmt: skip


def export_csv(c: Ctx, params) -> bytes:
    f = Filters.parse(params)
    rows = ordered(apply(customer_rows(c.db, c.cfg, c.tenant.id, c.day), f), f)
    out = io.StringIO()
    w = csv.writer(out, delimiter=";", lineterminator="\r\n")
    w.writerow(HEADER)
    for r in rows:
        status = f"{r.status} ({r.status_note})" if r.status_note else r.status
        w.writerow([cell(v) for v in (
            r.name, r.erp_code, r.vat, r.email, r.phone, r.open_invoices, r.outstanding,
            r.overdue, r.max_days, r.last_payment, status)])  # fmt: skip
    return ("﻿" + out.getvalue()).encode("utf-8")


# --- scheda --------------------------------------------------------------------------------------

PROMISE_WORDS = {"open": "in attesa", "kept": "mantenuta", "broken": "non mantenuta",
                 "cancelled": "annullata"}  # fmt: skip
SOURCE_WORDS = {"phone": "al telefono", "email": "per email", "manual": "a mano"}
BLOCK_REASONS = {  # motivi offerti per un blocco su tutto il cliente
    HoldReason.AGREEMENT: "Accordo con il cliente",
    HoldReason.PAYMENT_CLAIMED: "Dice di aver pagato",
    HoldReason.UNDER_REVIEW: "Situazione da valutare",
    HoldReason.OTHER: "Altro",
}
MESSAGE_WORDS = {
    "draft": "bozza", "pending_approval": "da approvare", "approved": "da inviare",
    "sending": "invio da verificare", "sent": "inviata", "delivered": "consegnata",
    "bounced": "rimbalzata", "failed": "non partita", "received": "da classificare",
    "classified": "gestita in automatico", "to_review": "da rivedere", "reviewed": "gestita",
    "discarded": "scartata",
}  # fmt: skip
TABS = {"fatture": "Fatture", "pagamenti": "Pagamenti", "solleciti": "Solleciti e messaggi",
        "promesse": "Promesse e blocchi", "note": "Note", "referenti": "Referenti"}  # fmt: skip


def detail_context(c: Ctx, customer_id: int, tab: str | None) -> dict | None:
    d = customer_detail(c.db, c.cfg, c.tenant.id, customer_id, c.day)
    if d is None:
        return None
    invoices = [r for r in invoice_rows(c.db, c.cfg, c.tenant.id, c.day)
                if r.customer_id == customer_id]  # fmt: skip
    all_invoices = len(invoices)
    invoices = sorted((r for r in invoices if r.is_open), key=lambda r: r.due_date or date.max)
    dunning = rows_for(c.db, c.cfg, c.tenant.id, c.day, d.actions) if d.actions else []
    top = max((v for _, v in d.buckets), default=Decimal("0"))
    names = _names(c.db, c.tenant.id)
    return {
        "d": d, "tab": tab if tab in TABS else "fatture", "tabs": TABS, "invoices": invoices,
        "all_invoices": all_invoices,
        "person": lambda who: person(who, names),
        "dunning": dunning, "bucket_max": max(top, d.not_due), "bucket_title": bucket_title,
        "promise_words": PROMISE_WORDS, "source_words": SOURCE_WORDS, "hold_words": HOLD_WORDS,
        "block_reasons": BLOCK_REASONS, "category_words": CATEGORY_WORDS,
        "message_words": MESSAGE_WORDS,
        "roles": {"administration": "Amministrazione", "sales": "Commerciale", "other": "Altro"},
        "counts": {"fatture": len(invoices),
                   "pagamenti": len(d.payments), "solleciti": len(dunning) + len(d.messages),
                   "promesse": sum(1 for p in d.promises if p.status == "open")
                   + sum(1 for _, _, active in d.holds if active),
                   "note": len(d.notes), "referenti": sum(1 for x in d.contacts if x.active)},
    }  # fmt: skip


THOUSANDS = re.compile(r"\d{1,3}(\.\d{3})+")


def parse_amount(raw: str | None) -> Decimal | None:
    """«1.234,50», «8.000.000» o «1234.50» → Decimal; vuoto → None. Mai float.

    Senza virgola, i punti che separano gruppi di tre cifre sono migliaia («1.500» = 1500)."""
    text = (raw or "").strip().replace("€", "").replace(" ", "")
    if not text:
        return None
    if "," in text or THOUSANDS.fullmatch(text):
        text = text.replace(".", "").replace(",", ".")
    try:
        value = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"importo non valido: {raw}") from exc
    if value <= 0 or value != value.quantize(Decimal("0.01")):
        raise ValueError(f"importo non valido: {raw}")
    return value


def parse_date(raw: str | None) -> date | None:
    try:
        return date.fromisoformat(raw) if raw else None
    except ValueError as exc:
        raise ValueError(f"data non valida: {raw}") from exc
