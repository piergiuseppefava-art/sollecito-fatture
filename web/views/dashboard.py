"""Dashboard: dai numeri di `app.reporting.dashboard` a ciò che serve al modello HTML.

Qui solo formati e disegni (testi, grafici SVG); i calcoli stanno in `app/reporting`.
Le due azioni rapide che cambiano dati (prepara i solleciti, ricevi le risposte) fanno ciò
che faceva la pagina Oggi della dashboard Streamlit.
"""

from dataclasses import dataclass
from decimal import Decimal

from markupsafe import Markup
from sqlalchemy import select

from app import pipeline
from app.models import DunningAction
from app.models.enums import ActionStatus
from app.reporting.dashboard import Kpi, MonthBar, dashboard
from app.reporting.invoices import PAID
from app.sending.transport import sender_from_env
from web import charts
from web.context import Ctx
from web.formats import MONTHS, eur, num, plural

TIPS = {
    "open": "Residuo di tutte le fatture: scadute, da scadere e senza scadenza.",
    "late_count": "Fatture con almeno una rata scaduta e non pagata.",
    "overdue": "Importo scaduto e non ancora incassato.",
    "sent": "Email e PEC di sollecito inviate negli ultimi 30 giorni.",
    "collected": "Incassi abbinati alle fatture dal primo del mese a oggi.",
    "recovered": "Delle fatture sollecitate negli ultimi 90 giorni, quante sono state poi "
    "pagate per intero.",
}
ACTIVITY_ICONS = {"sollecito": "send", "incasso": "landmark", "scadenza": "calendar-clock",
                  "risposta": "inbox"}  # fmt: skip


@dataclass
class KpiView:
    key: str
    label: str
    value: str
    unit: str
    delta: str
    tone: str
    direction: str  # up · down · flat
    note: str
    spark: Markup
    tip: str


def kpi_view(k: Kpi) -> KpiView:
    if k.value is None:
        value, unit = "–", ""
    elif k.unit == "eur":
        v = Decimal(k.value)
        value, unit = (num(v / 1_000_000, 2), "mln €") if abs(v) >= 1_000_000 else (num(v), "€")
    elif k.unit == "pct":
        value, unit = num(k.value, 1), "%"
    else:
        value, unit = num(k.value), ""
    d = k.delta
    if d is None:
        delta = ""
    elif k.unit == "pct":
        delta = f"{'+' if d > 0 else ''}{num(d, 1)} punti"
    elif k.unit == "count":
        delta = f"{'+' if d > 0 else ''}{num(d)}"
    else:
        pct = k.delta_pct
        delta = f"{'+' if d > 0 else ''}{num(pct, 1)}%" if pct is not None else ""
    direction = "flat" if not d else ("up" if d > 0 else "down")
    note = k.note or (f"rispetto a {k.compared_to}" if delta else "")
    if k.note and delta:
        note = f"{k.note}, rispetto ai {k.compared_to}"
    return KpiView(k.key, k.label, value, unit, delta, k.tone, direction, note,
                   charts.sparkline(k.spark, label=k.spark_label), TIPS[k.key])  # fmt: skip


def _points(bars: list[MonthBar], shown, day) -> list[charts.Point]:
    return [
        charts.Point(
            label=b.label, value=b.value,
            title=f"{MONTHS[b.month.month - 1]} {b.month.year}".capitalize(),
            shown=shown(b.value),
            note=f"fino al {day:%d/%m}" if b.partial else "", muted=b.partial,
        )
        for b in bars
    ]  # fmt: skip


def context(c: Ctx) -> dict:
    d = dashboard(c.db, c.cfg, c.tenant.id, c.day)
    count = lambda v: plural(int(v), "sollecito", "solleciti")  # noqa: E731
    collected = _points(d.collected, eur, c.day)
    overdue = _points(d.overdue_trend, eur, c.day)
    sent = _points(d.dunning_sent, count, c.day)
    recovered = _points(d.recovered_amount, eur, c.day)
    return {
        "d": d,
        "kpis": [kpi_view(k) for k in d.kpis],
        "charts": {
            "collected": (charts.responsive(charts.columns, collected, "Incassato per mese"),
                          collected),
            "overdue": (charts.responsive(charts.area, overdue, "Scaduto a fine mese",
                                          size="half"), overdue),
            "sent": (charts.responsive(charts.columns, sent, "Solleciti inviati per mese",
                                       charts.axis_int, size="half"), sent),
            "recovered": (charts.responsive(charts.columns, recovered,
                                            "Incassato dopo un sollecito, per mese",
                                            size="half"), recovered),
        },
        "collected_year": sum((b.value for b in d.collected), Decimal("0.00")),
        "status_max": max((s.count for s in d.statuses), default=0) or 1,
        "open_residual": sum((s.residual for s in d.statuses if s.status != PAID),
                             Decimal("0.00")),
        "activity_icons": ACTIVITY_ICONS,
    }  # fmt: skip


# --- azioni rapide ----------------------------------------------------------------------------


def prepare(c: Ctx) -> str:
    """Motore del giorno e testi delle azioni nuove (gli errori dei testi non fermano il motore)."""
    r = pipeline.run_engine(c.db, c.cfg, c.tenant, c.day)
    if r.blocked:
        return f"Oggi non si sollecita: {r.blocked}"
    _, errors = pipeline.compose_messages(c.db, c.cfg, c.tenant)
    statuses = c.db.scalars(
        select(DunningAction.status).where(DunningAction.id.in_(r.created))
    ).all() if r.created else []  # fmt: skip
    to_approve = sum(s == ActionStatus.PENDING_APPROVAL for s in statuses)
    if not statuses:
        text = "Nessun sollecito nuovo per oggi"
    else:
        parts = []
        if to_approve:
            parts.append(plural(to_approve, "sollecito da approvare", "solleciti da approvare"))
        if auto := len(statuses) - to_approve:
            parts.append(plural(auto, "avviso pronto da inviare", "avvisi pronti da inviare"))
        text = "Pronti: " + " e ".join(parts)
    return text + (f". Testi non generati: {'; '.join(errors)}" if errors else "")


def receive(c: Ctx) -> str:
    """Esiti di consegna e risposte nuove dalla casella; le risposte nuove passano dal
    classificatore (una chiamata a Claude ciascuna, come il comando `ricevi`)."""
    try:
        pipeline.delivery_outcomes(c.db, c.cfg, c.tenant, c.day)
        received, results = pipeline.receive_replies(c.db, c.day, sender_from_env())
    except OSError as exc:
        raise ValueError(f"casella di posta non raggiungibile ({exc})") from exc
    return received_text(received, len(results))


def received_text(received: dict, classified: int) -> str:
    saved = sum(n for (outcome, _), n in received.items() if outcome == "salvata")
    if not saved and not classified:
        return "Nessuna risposta nuova"
    text = plural(saved, "risposta nuova", "risposte nuove") if saved else "Nessuna risposta nuova"
    return text + (f", {plural(classified, 'classificata', 'classificate')}" if classified else "")
