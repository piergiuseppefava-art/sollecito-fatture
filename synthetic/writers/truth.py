"""File di verità: cosa paga cosa, profili dei clienti, casi difficili, rate al riferimento.

Formato tecnico (non quello di una banca): separatore ',', date ISO, decimali con il punto.
I documenti si identificano con tipo + numero + data, i movimenti con conto + riferimento.
"""

import csv
from collections import defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path

from synthetic.model import Customer, Document, Scenario, TruthAllocation
from synthetic.payments import Ledger


def _writer(path: Path, header: list[str]):
    f = path.open("w", newline="", encoding="utf-8")
    w = csv.writer(f, lineterminator="\n")
    w.writerow(header)
    return f, w


def _tags(tags: list[str]) -> str:
    return "|".join(dict.fromkeys(tags))


def write_truth(
    out_dir: Path,
    led: Ledger,
    customers: list[Customer],
    invoices: list[Document],
    reference: date,
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)

    # Movimenti: categoria e cliente reale.
    f, w = _writer(
        out_dir / "movimenti.csv",
        [
            "conto",
            "riferimento",
            "data_contabile",
            "importo",
            "categoria",
            "codice_cliente",
            "pagatore_terzo",
            "casi",
        ],
    )
    with f:
        for tx in led.txs:
            w.writerow(
                [
                    tx.account,
                    tx.ref,
                    tx.booking_date.isoformat(),
                    f"{tx.amount:.2f}",
                    tx.category,
                    tx.customer_code or "",
                    int(tx.third_party),
                    _tags(tx.tags),
                ]
            )

    # Allocazioni: quale movimento (o nota di credito) paga quale rata.
    f, w = _writer(
        out_dir / "allocazioni.csv",
        [
            "origine",
            "conto",
            "riferimento",
            "nc_numero",
            "nc_data",
            "codice_cliente",
            "fattura_numero",
            "fattura_data",
            "rata",
            "importo",
            "stato",
            "annullata_da",
            "casi",
        ],
    )
    with f:
        for a in _sorted_allocations(led.allocations):
            tx, cn = a.tx, a.credit_note
            w.writerow(
                [
                    "movimento" if tx else "nota_credito",
                    tx.account if tx else "",
                    tx.ref if tx else "",
                    cn.number if cn else "",
                    cn.issue_date.isoformat() if cn else "",
                    a.invoice.customer.code,
                    a.invoice.number,
                    a.invoice.issue_date.isoformat(),
                    a.installment.seq,
                    f"{a.amount:.2f}",
                    "confermata" if a.confirmed else "annullata",
                    a.cancelled_by.ref if a.cancelled_by else "",
                    _tags(a.tags),
                ]
            )

    # Rate alla data di riferimento.
    paid: dict[int, Decimal] = defaultdict(Decimal)
    credited: dict[int, Decimal] = defaultdict(Decimal)
    for a in led.allocations:
        if not a.confirmed:
            continue
        target = credited if a.credit_note else paid
        target[id(a.installment)] += a.amount
    f, w = _writer(
        out_dir / "rate_al_riferimento.csv",
        [
            "codice_cliente",
            "fattura_numero",
            "fattura_data",
            "rata",
            "scadenza",
            "scadenza_xml",
            "importo",
            "importo_xml",
            "note_credito",
            "incassato",
            "residuo",
            "stato",
            "scaduta",
            "casi",
        ],
    )
    with f:
        for inv in sorted(invoices, key=lambda d: (d.issue_date, d.number)):
            for inst in inv.installments:
                nc, inc = credited[id(inst)], paid[id(inst)]
                residual = inst.amount - nc - inc
                state = "pagata" if residual == 0 else ("aperta" if nc + inc == 0 else "parziale")
                w.writerow(
                    [
                        inv.customer.code,
                        inv.number,
                        inv.issue_date.isoformat(),
                        inst.seq,
                        inst.due_date.isoformat(),
                        inst.xml_due_date.isoformat() if inv.with_payment_data else "",
                        f"{inst.amount:.2f}",
                        f"{inst.xml_amount:.2f}" if inv.with_payment_data else "",
                        f"{nc:.2f}",
                        f"{inc:.2f}",
                        f"{residual:.2f}",
                        state,
                        int(inst.due_date < reference and residual > 0),
                        _tags(inv.tags + inst.tags),
                    ]
                )

    # Profili dei clienti.
    f, w = _writer(
        out_dir / "profili_clienti.csv",
        [
            "codice_cliente",
            "ragione_sociale",
            "profilo",
            "termini",
            "modalita",
            "paga_cumulativo",
            "pagatore_terzo",
            "pagatore_terzo_piva",
            "pagatore_terzo_iban",
            "casi",
        ],
    )
    with f:
        for c in customers:
            tp = c.third_party
            w.writerow(
                [
                    c.code,
                    c.legal_name,
                    c.profile,
                    c.terms,
                    c.method,
                    int(c.pays_cumulatively),
                    tp.legal_name if tp else "",
                    tp.vat_number if tp else "",
                    tp.iban if tp else "",
                    _tags(c.tags),
                ]
            )

    # Scenari dei casi difficili.
    f, w = _writer(
        out_dir / "scenari.csv", ["caso", "codice_cliente", "documenti", "movimenti", "nota"]
    )
    with f:
        for s in _sorted_scenarios(led.scenarios):
            docs = " ".join(f"{d.doc_type}:{d.number}" for d in s.documents)
            txs = " ".join(f"{t.account}:{t.ref}" for t in s.txs)
            w.writerow([s.case, s.customer.code, docs, txs, s.note])


def _sorted_allocations(allocs: list[TruthAllocation]) -> list[TruthAllocation]:
    def key(a: TruthAllocation):
        when = a.tx.booking_date if a.tx else a.credit_note.issue_date
        return (
            when,
            a.tx.ref if a.tx else a.credit_note.number,
            a.invoice.number,
            a.installment.seq,
        )

    return sorted(allocs, key=key)


def _sorted_scenarios(scenarios: list[Scenario]) -> list[Scenario]:
    return sorted(
        scenarios,
        key=lambda s: (s.case, s.customer.code, [d.number for d in s.documents]),
    )
