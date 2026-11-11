"""Fatture e note di credito sintetiche, con numerazione annuale in ordine di data."""

from datetime import date, timedelta
from decimal import Decimal
from random import Random

from synthetic import names
from synthetic.model import Customer, Document, Installment, Line
from synthetic.params import Params
from synthetic.terms import parse_terms, schedule
from synthetic.util import add_business_days, add_months, business_days_in_month, q2

VAT_STANDARD = Decimal("22.00")
VAT_ZERO = Decimal("0.00")  # cessione intracomunitaria non imponibile (N3.2)

# Stagionalità indicativa del fatturato (agosto chiuso per ferie in parte).
SEASONALITY = {8: 0.65, 12: 0.85, 1: 0.9}


def build_invoices(rng: Random, params: Params, customers: list[Customer]) -> list[Document]:
    lo, hi = params.invoices_per_month
    expected_total = params.months * (lo + hi) / 2
    sel = [c.weight**0.6 for c in customers]
    sel_total = sum(sel)
    revenue = params.annual_revenue * params.months / 12
    for c, s in zip(customers, sel, strict=True):
        expected_count = expected_total * s / sel_total
        c.selection_weight = s
        c.avg_invoice = q2(revenue * Decimal(c.weight) / Decimal(expected_count))

    cum_weights = []
    acc = 0.0
    for s in sel:
        acc += s
        cum_weights.append(acc)

    documents: list[Document] = []
    for m in range(params.months):
        first = add_months(params.start, m)
        count = round(rng.randint(lo, hi) * SEASONALITY.get(first.month, 1.0))
        count = max(lo, min(hi, count))
        days = business_days_in_month(first.year, first.month)
        # Più fatture negli ultimi giorni del mese (chiusura delle consegne).
        day_weights = [3 if i >= len(days) - 3 else 1 for i in range(len(days))]
        for _ in range(count):
            issue = rng.choices(days, day_weights)[0]
            customer = rng.choices(customers, cum_weights=cum_weights)[0]
            documents.append(_invoice(rng, customer, issue))
    return documents


def _invoice(rng: Random, customer: Customer, issue: date) -> Document:
    target = customer.avg_invoice * Decimal(str(round(rng.lognormvariate(0, 0.5), 4)))
    target = max(target, Decimal("150"))
    n_lines = rng.choices([1, 2, 3, 4, 5, 6], [0.2, 0.25, 0.2, 0.15, 0.12, 0.08])[0]
    shares = [rng.random() + 0.2 for _ in range(n_lines)]
    share_total = sum(shares)
    lines = [_line(rng, target * Decimal(str(round(s / share_total, 4))), issue) for s in shares]

    foreign = customer.country != "IT"
    rate = VAT_ZERO if foreign else VAT_STANDARD
    taxable = sum((ln.total for ln in lines), Decimal("0.00"))
    vat = q2(taxable * rate / 100)
    total = taxable + vat
    installments = [
        Installment(seq=i + 1, due_date=d, amount=a)
        for i, (d, a) in enumerate(
            schedule(customer.rule or parse_terms(customer.terms), issue, total)
        )
    ]
    has_material = any(ln.unit == "KG" for ln in lines)
    ddt = ("", issue - timedelta(days=rng.randint(0, 6))) if has_material else None
    return Document(
        doc_type="TD01",
        issue_date=issue,
        customer=customer,
        lines=lines,
        vat_rate=rate,
        taxable=taxable,
        vat=vat,
        total=total,
        installments=installments,
        ddt=ddt,
    )


def _line(rng: Random, target: Decimal, issue: date) -> Line:
    template, unit, pmin, pmax = rng.choice(names.CATALOG)
    lo, hi = int(Decimal(pmin) * 100), int(Decimal(pmax) * 100)
    price = Decimal(rng.randint(lo, hi)) / 100
    description = template.format(
        size=rng.choice(["120", "160", "200", "240", "300"]),
        thick=rng.choice([8, 10, 12, 15, 20]),
        job=f"C{issue.year % 100}-{rng.randint(100, 480)}",
        ral=rng.choice(["7016", "9005", "6005", "5010", "9010"]),
    )
    raw_qty = target / price
    if unit == "ORE":
        qty = max(Decimal("1"), (raw_qty * 2).quantize(Decimal("1")) / 2)
    else:
        qty = max(Decimal("1"), raw_qty.quantize(Decimal("1")))
    qty = qty.quantize(Decimal("0.01"))
    return Line(description, qty, unit, price, q2(qty * price))


def make_credit_note(
    rng: Random, invoice: Document, issue: date, fraction: Decimal | None = None
) -> Document:
    """Nota di credito (TD04) collegata alla fattura. fraction=None: storno parziale casuale."""
    if fraction is None:
        fraction = Decimal(rng.randint(5, 35)) / 100
    reason = rng.choice(names.CREDIT_NOTE_REASONS)
    if fraction >= 1:
        taxable, vat = invoice.taxable, invoice.vat
        reason = "Storno totale fattura"
    else:
        taxable = q2(invoice.taxable * fraction)
        vat = q2(taxable * invoice.vat_rate / 100)
    line = Line(
        description=f"{reason} - rif. fattura del {invoice.issue_date:%d/%m/%Y}",
        quantity=Decimal("1.00"),
        unit="NR",
        unit_price=taxable,
        total=taxable,
    )
    note = Document(
        doc_type="TD04",
        issue_date=issue,
        customer=invoice.customer,
        lines=[line],
        vat_rate=invoice.vat_rate,
        taxable=taxable,
        vat=vat,
        total=taxable + vat,
        related=invoice,
        reason=reason,
    )
    invoice.installments[0].credit_note = note
    return note


def add_random_credit_notes(
    rng: Random, params: Params, invoices: list[Document]
) -> list[Document]:
    """Note di credito ordinarie, emesse prima del pagamento (riducono quanto il cliente paga)."""
    candidates = [
        inv
        for inv in invoices
        if len(inv.installments) == 1
        and inv.installments[0].case is None
        and inv.installments[0].credit_note is None
        and not inv.tags
    ]
    k = round(len(invoices) * params.credit_note_share)
    notes = []
    for inv in rng.sample(candidates, min(k, len(candidates))):
        issue = add_business_days(inv.issue_date, rng.randint(5, 25))
        if issue > params.reference_date:
            continue
        fraction = Decimal(1) if rng.random() < 0.1 else None
        note = make_credit_note(rng, inv, issue, fraction)
        note.tags.append("nota_credito")
        notes.append(note)
    return notes


def assign_numbers(documents: list[Document], tenant: dict, params: Params) -> None:
    """Numeri annuali per tipo documento, ProgressivoInvio, DDT ed effetti RiBa.

    L'ordine è per data (requisito di legge della numerazione) e, a parità di data,
    per ordine di creazione: il risultato è deterministico. Se il periodo non inizia il
    1° gennaio, la numerazione dell'anno di partenza prosegue da dove sarebbe arrivata
    l'azienda (es. a novembre circa 1.900 fatture già emesse).
    """
    fmt = tenant["numbering"]
    lo, hi = params.invoices_per_month
    year_fraction = (params.start.timetuple().tm_yday - 1) / 365
    before = round(year_fraction * 12 * (lo + hi) / 2)  # fatture già emesse nell'anno
    opening = {
        "TD01": before,
        "TD04": round(before * params.credit_note_share),
        "ddt": round(before * 1.1),
        "riba": round(before * params.riba_share),
    }

    def start_at(kind: str, year: int) -> int:
        return opening[kind] if year == params.start.year else 0

    ordered = sorted(enumerate(documents), key=lambda p: (p[1].issue_date, p[1].doc_type, p[0]))
    counters: dict[tuple[str, int], int] = {}
    progressive = opening["TD01"] + opening["TD04"]
    for _, doc in ordered:
        year = doc.issue_date.year
        key = (doc.doc_type, year)
        counters[key] = counters.get(key, start_at(doc.doc_type, year)) + 1
        pattern = fmt["credit_note"] if doc.is_credit_note else fmt["invoice"]
        doc.seq = counters[key]
        doc.number = pattern.format(n=doc.seq, year=year)
        progressive += 1
        doc.transmission_id = _base36(progressive).rjust(5, "0")

    ddt_counters: dict[int, int] = {}
    for doc in sorted(
        (d for d in documents if d.ddt), key=lambda d: (d.ddt[1], d.issue_date, d.number)
    ):
        year = doc.ddt[1].year
        ddt_counters[year] = ddt_counters.get(year, start_at("ddt", year)) + 1
        doc.ddt = (f"{ddt_counters[year]}/{year % 100:02d}", doc.ddt[1])

    riba = [
        (inst.due_date, doc.issue_date, doc.number, inst.seq, inst)
        for doc in documents
        if doc.customer.method == "MP12" and not doc.is_credit_note
        for inst in doc.installments
    ]
    riba.sort(key=lambda r: r[:4])
    effect = opening["riba"]
    for *_, inst in riba:
        effect += 1
        inst.effect_number = effect


def _base36(n: int) -> str:
    digits = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    out = ""
    while n:
        n, r = divmod(n, 36)
        out = digits[r] + out
    return out or "0"
