"""Scadenzario: filtri, calendario del mese, lista a schede ed esportazione con le fasce."""

import csv
import io
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from urllib.parse import urlencode

from app.reporting.schedule import (
    LATER,
    OVERDUE,
    SOON,
    DueRow,
    bucket_name,
    due_rows,
    month_grid,
)
from web.context import Ctx
from web.views.customers import parse_amount
from web.views.invoices import PER_PAGE, cell, paginate

TABS = {"scadute": "Scadute", "imminenti": "Imminenti", "attesa": "In attesa di pagamento",
        "tutte": "Tutte"}  # fmt: skip
TAB_KINDS = {"scadute": {OVERDUE}, "imminenti": {SOON}, "attesa": {SOON, LATER}}
KIND_WORDS = {OVERDUE: "Scaduta", SOON: "In scadenza", LATER: "Da scadere",
              "senza_scadenza": "Senza scadenza"}  # fmt: skip
KIND_TONES = {OVERDUE: "crit", SOON: "warn", LATER: "blue", "senza_scadenza": ""}
# modalità di pagamento della FatturaPA più comuni; le altre restano col codice
METHODS = {"MP01": "contanti", "MP02": "assegno", "MP05": "bonifico", "MP08": "carta",
           "MP09": "RID", "MP12": "RiBa", "MP19": "SDD", "MP20": "SDD core", "MP21": "SDD B2B",
           "MP23": "PagoPA"}  # fmt: skip
SORT_KEYS = {
    "scadenza": lambda r: (r.due or date.max, r.customer_name.casefold()),
    "cliente": lambda r: (r.customer_name.casefold(), r.due or date.max),
    "residuo": lambda r: (r.line.residual, r.due or date.max),
}
MONTHS = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto",
          "settembre", "ottobre", "novembre", "dicembre"]  # fmt: skip


def _date(raw: str | None) -> date | None:
    try:
        return date.fromisoformat(raw) if raw else None
    except ValueError:
        return None


def _amount(raw: str | None) -> Decimal | None:
    try:
        return parse_amount(raw)
    except ValueError:
        return None


@dataclass
class Filters:
    view: str = "calendario"
    tab: str = "tutte"
    month: date | None = None  # primo giorno del mese mostrato
    day: date | None = None  # giorno scelto nel calendario
    start: date | None = None
    end: date | None = None
    customer_id: int | None = None
    low: Decimal | None = None
    high: Decimal | None = None
    sort: str = "scadenza"
    desc: bool = False
    page: int = 1
    per_page: int = 25

    @classmethod
    def parse(cls, params, today: date) -> "Filters":
        f = cls()
        if params.get("vista") == "lista":
            f.view = "lista"
        if params.get("scheda") in TABS:
            f.tab = params["scheda"]
        month = _date((params.get("mese") or "") + "-01")
        f.month = month or today.replace(day=1)
        f.day = _date(params.get("giorno"))
        f.start, f.end = _date(params.get("dal")), _date(params.get("al"))
        raw = params.get("cliente") or ""
        f.customer_id = int(raw) if raw.isdigit() else None
        f.low, f.high = _amount(params.get("min")), _amount(params.get("max"))
        if params.get("ordina") in SORT_KEYS:
            f.sort = params["ordina"]
            f.desc = params.get("verso") == "desc"
        try:
            f.page = max(1, int(params.get("pagina") or 1))
        except ValueError:
            f.page = 1
        if (params.get("righe") or "").isdigit() and int(params["righe"]) in PER_PAGE:
            f.per_page = int(params["righe"])
        return f

    def params(self, today: date | None = None) -> list[tuple[str, str]]:
        out = []
        if self.view == "lista":
            out.append(("vista", "lista"))
            if self.tab != "tutte":
                out.append(("scheda", self.tab))
        elif self.month and (today is None or self.month != today.replace(day=1)):
            out.append(("mese", self.month.strftime("%Y-%m")))
        if self.view != "lista" and self.day:
            out.append(("giorno", self.day.isoformat()))
        for key, value in (("dal", self.start), ("al", self.end)):
            if value and self.view == "lista":
                out.append((key, value.isoformat()))
        if self.customer_id:
            out.append(("cliente", str(self.customer_id)))
        for key, value in (("min", self.low), ("max", self.high)):
            if value is not None:
                out.append((key, str(value)))
        if self.view == "lista":
            if (self.sort, self.desc) != ("scadenza", False):
                out += [("ordina", self.sort), ("verso", "desc" if self.desc else "asc")]
            if self.per_page != 25:
                out.append(("righe", str(self.per_page)))
            if self.page > 1:
                out.append(("pagina", str(self.page)))
        return out

    def url(self, path: str = "/scadenzario", **change) -> str:
        p = replace(self, **change).params()
        return path + ("?" + urlencode(p) if p else "")

    def sort_url(self, key: str) -> str:
        if self.sort == key:
            return self.url(desc=not self.desc, page=1)
        return self.url(sort=key, desc=key == "residuo", page=1)

    def month_url(self, step: int) -> str:
        m = self.month.month - 1 + step
        first = date(self.month.year + m // 12, m % 12 + 1, 1)
        return self.url(month=first, day=None)

    @property
    def active(self) -> bool:
        listing = self.view == "lista" and bool(self.start or self.end)
        return bool(listing or self.customer_id or self.low is not None or self.high is not None)


def apply(rows: list[DueRow], f: Filters, *, with_tab: bool = True,
          with_period: bool = True) -> list[DueRow]:  # fmt: skip
    out = rows
    if f.customer_id:
        out = [r for r in out if r.line.customer_id == f.customer_id]
    if f.low is not None:
        out = [r for r in out if r.line.residual >= f.low]
    if f.high is not None:
        out = [r for r in out if r.line.residual <= f.high]
    if with_period and f.start:
        out = [r for r in out if r.due and r.due >= f.start]
    if with_period and f.end:
        out = [r for r in out if r.due and r.due <= f.end]
    if with_tab and f.tab in TAB_KINDS:
        out = [r for r in out if r.kind in TAB_KINDS[f.tab]]
    return out


def ordered(rows: list[DueRow], f: Filters) -> list[DueRow]:
    """A pari merito decide l'id della rata, nello stesso verso: ordine definito."""
    key = SORT_KEYS[f.sort]
    return sorted(rows, key=lambda r: (key(r), r.line.installment_id), reverse=f.desc)


def _sum(rows: list[DueRow]) -> Decimal:
    return sum((r.line.residual for r in rows), Decimal("0"))


def page_context(c: Ctx, params) -> dict:
    f = Filters.parse(params, c.day)
    rows = due_rows(c.db, c.cfg, c.tenant.id, c.day)
    base = apply(rows, f, with_tab=False, with_period=False)
    soon_days = c.cfg.scheduling.due_soon_days
    summary = {k: [r for r in base if r.kind in kinds] for k, kinds in TAB_KINDS.items()}
    data = {
        "f": f, "tabs": TABS, "kind_words": KIND_WORDS, "kind_tones": KIND_TONES,
        "soon_days": soon_days, "methods": METHODS, "per_page_options": PER_PAGE,
        "month_names": MONTHS,
        "summary": {k: (len(v), _sum(v)) for k, v in summary.items()},
        "open_total": _sum(base), "open_count": len(base),
        "customers": sorted({(r.line.customer_id, r.customer_name) for r in rows},
                            key=lambda x: x[1].casefold()),
    }  # fmt: skip
    if f.view == "lista":
        listed = apply(base, f, with_tab=False)
        chosen = ordered(apply(listed, f), f)
        counts = {k: len([r for r in listed if r.kind in kinds]) for k, kinds in TAB_KINDS.items()}
        counts["tutte"] = len(listed)
        data |= {"page": paginate(chosen, f), "tab_counts": counts, "listed_total": _sum(chosen)}
    else:
        weeks = month_grid(base, f.month.year, f.month.month, c.day)
        in_month = [x for w in weeks for x in w if x.in_month]
        undated = [r for r in base if r.due is None]
        data |= {
            "weeks": weeks, "month_total": sum((x.total for x in in_month), Decimal("0")),
            "month_count": sum(x.count for x in in_month), "undated": len(undated),
            "day_rows": [r for r in base if r.due == f.day] if f.day else [],
            "soon_rows": [r for r in base if r.kind == SOON],
            "cell_max": max((x.total for x in in_month), default=Decimal("0")),
        }  # fmt: skip
    return data


HEADER = ["Cliente", "Fattura", "Rata", "Emissione", "Scadenza", "Scadenza effettiva",
          "Pagamento", "Importo rata", "Pagato", "Residuo", "In attesa di conferma",
          "Giorni di ritardo", "Fascia", "Stato"]  # fmt: skip


def export_csv(c: Ctx, params) -> bytes:
    f = Filters.parse(params, c.day)
    rows = ordered(apply(due_rows(c.db, c.cfg, c.tenant.id, c.day), f), f)
    out = io.StringIO()
    w = csv.writer(out, delimiter=";", lineterminator="\r\n")
    w.writerow(HEADER)
    for r in rows:
        x = r.line
        w.writerow([cell(v) for v in (
            r.customer_name, x.number, x.seq, x.issue_date, x.due_date, x.effective_due_date,
            METHODS.get(x.payment_method or "", x.payment_method), x.amount, x.allocated,
            x.residual, x.pending or None,
            x.days_overdue or 0, bucket_name(x.bucket), KIND_WORDS[r.kind])])  # fmt: skip
    return ("﻿" + out.getvalue()).encode("utf-8")
