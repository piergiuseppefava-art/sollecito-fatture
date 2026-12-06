"""Report: filtri (periodo, cliente), numeri del periodo, grafici e tabelle, esportazione.

I calcoli stanno in `app.reporting.report`; qui solo testi, formati e disegni.
"""

import csv
import io
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from urllib.parse import urlencode

from app.reporting.estimate import EstimateConfigError, estimate, load_assumptions, measured
from app.reporting.invoices import customer_names
from app.reporting.overview import overview
from app.reporting.report import Report, build, month_end
from app.reporting.schedule import bucket_name
from web import charts
from web.context import Ctx
from web.formats import MONTHS, MONTHS_SHORT, eur, num
from web.views.customers import parse_amount
from web.views.invoices import cell

PERIODS = {"3m": "Ultimi 3 mesi", "6m": "Ultimi 6 mesi", "12m": "Ultimi 12 mesi",
           "anno": "Anno in corso", "libero": "Date scelte"}  # fmt: skip
MONTHS_BACK = {"3m": 3, "6m": 6, "12m": 12}
TIPS = {
    "invoiced": "Fatture emesse nel periodo, al netto delle note di credito.",
    "collected": "Incassi della banca abbinati alle fatture, per data contabile.",
    "outstanding": "Residuo delle fatture all'ultimo giorno del periodo; tra parentesi la parte "
    "già scaduta.",
    "time": "Fatture saldate nel periodo: giorni dall'emissione all'ultimo pagamento. Sotto, il "
    "ritardo medio rispetto alla scadenza.",
    "recovery": "Fatture sollecitate nel periodo che a fine periodo sono pagate per intero.",
    "dunning": "In media, quanti solleciti del periodo ha ricevuto ogni fattura sollecitata. "
    "Sotto, le fatture pagate nel periodo senza nessun sollecito prima del pagamento.",
}


def _date(raw: str | None) -> date | None:
    try:
        return date.fromisoformat(raw) if raw else None
    except ValueError:
        return None


def months_back(day: date, n: int) -> date:
    m = day.month - 1 - (n - 1)
    return date(day.year + m // 12, m % 12 + 1, 1)


@dataclass
class Filters:
    period: str = "12m"
    start: date | None = None  # solo per «libero»
    end: date | None = None
    customer_id: int | None = None

    @classmethod
    def parse(cls, params, today: date) -> "Filters":
        f = cls()
        start, end = _date(params.get("dal")), _date(params.get("al"))
        if params.get("periodo") in PERIODS:
            f.period = params["periodo"]
        elif start or end:
            f.period = "libero"
        if f.period == "libero":
            f.start, f.end = start, end
        raw = params.get("cliente") or ""
        f.customer_id = int(raw) if raw.isdigit() else None
        return f

    def bounds(self, today: date) -> tuple[date, date]:
        """Inizio e fine del periodo; la fine mai oltre la data di lavoro."""
        if self.period in MONTHS_BACK:
            return months_back(today, MONTHS_BACK[self.period]), today
        if self.period == "anno":
            return date(today.year, 1, 1), today
        end = min(self.end or today, today)
        start = self.start or months_back(end, 12)
        if start > end:
            start, end = end, start
        return start, end

    def params(self) -> list[tuple[str, str]]:
        out = []
        if self.period == "libero":
            out.append(("periodo", "libero"))
            out += [(k, v.isoformat()) for k, v in (("dal", self.start), ("al", self.end)) if v]
        elif self.period != "12m":
            out.append(("periodo", self.period))
        if self.customer_id:
            out.append(("cliente", str(self.customer_id)))
        return out

    def url(self, path: str = "/report", **change) -> str:
        p = replace(self, **change).params()
        return path + ("?" + urlencode(p) if p else "")


def _month_title(m: date) -> str:
    return f"{MONTHS[m.month - 1]} {m.year}".capitalize()


def _points(r: Report, attr: str) -> list[charts.Point]:
    out = []
    for m in r.months:
        notes = []
        if r.start > m.month:
            notes.append(f"dal {r.start:%d/%m}")
        if r.end < month_end(m.month):
            notes.append(f"fino al {r.end:%d/%m}")
        value = getattr(m, attr)
        out.append(charts.Point(
            label=f"{MONTHS_SHORT[m.month.month - 1]} {m.month.year % 100:02d}", value=value,
            title=_month_title(m.month), shown=eur(value), note=" ".join(notes),
            muted=m.partial))  # fmt: skip
    return out


def _pct(part: int, whole: int) -> Decimal | None:
    if not whole:
        return None
    return (Decimal(part) * 100 / whole).quantize(Decimal("0.1"))


def page_context(c: Ctx, params) -> dict:
    f = Filters.parse(params, c.day)
    names = customer_names(c.db, c.tenant.id)
    if f.customer_id not in names:
        f.customer_id = None
    start, end = f.bounds(c.day)
    r = build(c.db, c.cfg, c.tenant.id, start, end, f.customer_id)
    invoiced, collected = _points(r, "invoiced"), _points(r, "collected")
    overdue = _points(r, "overdue_end")
    top = float(max([p.value for p in invoiced + collected] or [0]))
    buckets = [(bucket_name(label), value) for label, value in r.buckets]
    levels = [(lv, _pct(lv.paid, lv.done)) for lv in r.levels]
    return {
        "f": f, "r": r, "start": start, "end": end, "periods": PERIODS, "tips": TIPS,
        "customer_name": names.get(f.customer_id) if f.customer_id else None,
        "customers": sorted(names.items(), key=lambda x: x[1].casefold()),
        "charts": {
            "invoiced": (charts.responsive(charts.columns, invoiced, "Fatturato per mese",
                                           size="half", top=top), invoiced),
            "collected": (charts.responsive(charts.columns, collected, "Incassato per mese",
                                            size="half", top=top), collected),
            "overdue": (charts.responsive(charts.area, overdue, "Scaduto a fine mese",
                                          size="half"), overdue),
        },
        "buckets": buckets,
        "bucket_max": max((v for _, v in buckets), default=Decimal("0")) or 1,
        "levels": levels,
        "level_max": max((lv.done for lv in r.levels), default=0) or 1,
        "top_max": max((t.overdue for t in r.top), default=Decimal("0")) or 1,
        "collected_share": _pct(int(r.collected * 100), int(r.invoiced * 100))
        if r.invoiced > 0 else None,
    }  # fmt: skip


def export_csv(c: Ctx, params) -> str:
    f = Filters.parse(params, c.day)
    names = customer_names(c.db, c.tenant.id)
    if f.customer_id not in names:
        f.customer_id = None
    start, end = f.bounds(c.day)
    r = build(c.db, c.cfg, c.tenant.id, start, end, f.customer_id)
    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    w.writerow(["Periodo", f"{start:%d/%m/%Y} - {end:%d/%m/%Y}"])
    w.writerow(["Cliente", cell(names.get(f.customer_id, "Tutti")) if f.customer_id else "Tutti"])
    w.writerow([])
    w.writerow(["Mese", "Fatturato", "Incassato", "Scaduto a fine mese", "Mese parziale"])
    for m in r.months:
        w.writerow([f"{m.month:%m/%Y}", num(m.invoiced, 2), num(m.collected, 2),
                    num(m.overdue_end, 2), "sì" if m.partial else ""])  # fmt: skip
    w.writerow(["Totale", num(r.invoiced, 2), num(r.collected, 2), num(r.overdue, 2), ""])
    return out.getvalue()


# --- stima del valore (dalla pagina Stima della dashboard Streamlit) ----------------------------

ASSUMPTION_LABELS = {
    "ore_settimanali": ("Ore a settimana su incassi e solleciti", False),
    "quota_risparmiata": ("Parte di quelle ore che il sistema toglie", True),
    "giorni_recuperati": ("Giorni di ritardo recuperati (obiettivo)", False),
    "settimane_lavorative": ("Settimane lavorative all'anno", False),
    "costo_denaro": ("Costo del denaro", True),
    "ritardo_medio_settore": ("Ritardo medio del settore (giorni)", False),
    "minuti_telefonata": ("Minuti per una telefonata di sollecito (non nel calcolo)", False),
}
MAX_REVENUE = Decimal("10000000000")  # 10 miliardi: oltre è un errore di battitura
MAX_DELAY = Decimal("365")


def parse_delay(raw: str | None) -> Decimal | None:
    """«7,3» → 7.3; da 0 a 365 giorni, al più un decimale."""
    text = (raw or "").strip().replace(",", ".")
    try:
        value = Decimal(text)
    except ArithmeticError:
        return None
    if not value.is_finite() or value < 0 or value > MAX_DELAY or -value.as_tuple().exponent > 1:
        return None
    return value


def _range(values: tuple[Decimal, ...], pct: bool) -> str:
    if pct:
        return " – ".join(f"{num(v * 100, 1 if (v * 100) % 1 else 0)}%" for v in values)
    return " – ".join(num(v, 1 if v % 1 else 0) for v in values)


def estimate_context(c: Ctx, params) -> dict:
    try:
        a = load_assumptions()
    except EstimateConfigError as exc:
        return {"estimate_error": str(exc)}
    o = overview(c.db, c.cfg, c.tenant.id, c.day, months=1)
    revenue_default = (o.invoiced_window * Decimal(365) / Decimal(90) / 1000).quantize(
        Decimal(1)
    ) * 1000  # una stima non ha le unità: migliaia di euro
    delay_default = o.days_late if o.days_late is not None else a["ritardo_medio_settore"].values[0]
    problems = []
    revenue = revenue_default
    if params.get("fatturato"):
        try:
            revenue = parse_amount(params["fatturato"])
            if revenue > MAX_REVENUE:
                raise ValueError
        except ValueError:
            revenue = revenue_default
            problems.append("Il fatturato non è un importo valido: uso quello calcolato.")
    delay = delay_default
    if params.get("ritardo"):
        delay = parse_delay(params["ritardo"])
        if delay is None:
            delay = delay_default
            problems.append("Il ritardo va da 0 a 365 giorni: uso quello misurato.")
    sector = a["ritardo_medio_settore"]
    return {
        "scenarios": estimate(a, revenue, delay),
        "revenue": revenue, "delay": delay,
        "revenue_default": revenue_default, "delay_default": delay_default,
        "delay_measured": o.days_late is not None,
        "sector_delay": sector.values[0], "sector_source": sector.source,
        "problems": problems,
        "measured": measured(c.db, c.tenant.id, c.day),
        "assumptions": [(label, _range(a[key].values, pct), a[key].source)
                        for key, (label, pct) in ASSUMPTION_LABELS.items()],
    }  # fmt: skip
