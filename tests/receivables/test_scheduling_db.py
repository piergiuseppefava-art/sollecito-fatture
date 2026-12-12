"""Scadenzario sul database: completamento scadenze, note di credito, saldi a una data."""

import csv
import dataclasses
import hashlib
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session, aliased

from app.config import load_tenant_config, sync_tenant
from app.importers import cli, report
from app.models import Allocation, Event, ImportIssue, Installment, Invoice
from app.models.enums import AllocationMethod, DueDateSource, IssueSeverity
from app.receivables.aging import customer_balances, installment_lines
from app.receivables.apply import update_schedule

D = Decimal


@pytest.fixture
def cfg():
    return load_tenant_config("lorvani")


@pytest.fixture
def tenant(session: Session, cfg):
    return sync_tenant(session, cfg)


def _placeholder(session, make, customer, total="1220.00", issue=date(2026, 3, 15), code=None):
    """Fattura con una sola rata senza scadenza, come la crea l'importazione."""
    inv = make.invoice(customer, total, issue_date=issue)
    inst = inv.installments[0]
    inst.due_date, inst.due_date_source = None, None
    if code:
        session.add(
            ImportIssue(
                tenant_id=customer.tenant_id,
                severity=IssueSeverity.WARNING,
                code=code,
                message="prova",
                entity_type="invoice",
                entity_id=inv.id,
                fingerprint=hashlib.sha256(f"{code}{inv.id}".encode()).hexdigest(),
            )
        )
    session.flush()
    return inv


def _rows(session, invoice):
    session.expire_all()
    return [
        (i.seq, i.due_date, i.amount, i.due_date_source)
        for i in session.scalars(
            select(Installment)
            .where(Installment.invoice_id == invoice.id)
            .order_by(Installment.seq)
        )
    ]


# --- dataset sintetico -------------------------------------------------------------------


def test_scadenze_e_note_di_credito_come_nella_verita(session, cfg, tenant, small_dataset):
    cli.import_dataset(session, cfg, tenant, small_dataset)  # comprende l'aggiornamento
    with (small_dataset / "verita" / "rate_al_riferimento.csv").open(encoding="utf-8") as f:
        truth = {
            (r["fattura_numero"], int(r["rata"])): (
                date.fromisoformat(r["scadenza"]),
                D(r["importo"]),
            )
            for r in csv.DictReader(f)
        }
    db = {
        (inv.number, inst.seq): (inst.due_date, inst.amount)
        for inst, inv in session.execute(
            select(Installment, Invoice)
            .join(Invoice, Invoice.id == Installment.invoice_id)
            .where(Installment.tenant_id == tenant.id)
        )
    }
    assert db == truth

    with (small_dataset / "verita" / "allocazioni.csv").open(encoding="utf-8") as f:
        cn_truth = sorted(
            (r["nc_numero"], r["fattura_numero"], int(r["rata"]), D(r["importo"]))
            for r in csv.DictReader(f)
            if r["origine"] == "nota_credito"
        )
    note, inv = aliased(Invoice), aliased(Invoice)
    cn_db = sorted(
        (n.number, i.number, inst.seq, a.amount)
        for a, n, inst, i in session.execute(
            select(Allocation, note, Installment, inv)
            .join(note, note.id == Allocation.credit_note_id)
            .join(Installment, Installment.id == Allocation.installment_id)
            .join(inv, inv.id == Installment.invoice_id)
            .where(Allocation.tenant_id == tenant.id)
        )
    )
    assert cn_db == cn_truth

    # Rilanciato non cambia nulla; il report non segnala scadenze mancanti o diverse.
    assert not update_schedule(session, cfg, tenant).changed
    codes = {line.code for line in report.build_report(session, cfg, tenant)}
    assert not codes & {"rata_senza_scadenza", "scadenza_xml_diversa_dai_termini"}


# --- completamento delle scadenze ---------------------------------------------------------


def test_rata_unica_divisa_secondo_i_termini(session, make, cfg, tenant):
    customer = make.customer(tenant, erp_payment_code="BB60120FM")
    inv = _placeholder(session, make, customer, code="senza_dati_pagamento")
    result = update_schedule(session, cfg, tenant)
    assert result.installments_added == 1
    assert _rows(session, inv) == [
        (1, date(2026, 5, 31), D("610.00"), DueDateSource.TERMS),
        (2, date(2026, 7, 31), D("610.00"), DueDateSource.TERMS),
    ]
    event = session.scalar(
        select(Event).where(Event.entity_id == inv.id, Event.event_type == "due_dates_computed")
    )
    assert event.payload["termini"] == "60-120FM"
    events = session.scalar(select(func.count()).select_from(Event))
    assert not update_schedule(session, cfg, tenant).changed
    assert session.scalar(select(func.count()).select_from(Event)) == events


def test_rata_esplicita_non_si_divide(session, make, cfg, tenant):
    """Una rata unica con importo scritto nell'XML (solo la data scartata) non si divide:
    con termini a due rate l'abbinamento data-rata è incerto, resta senza scadenza."""
    customer = make.customer(tenant, erp_payment_code="BB60120FM")
    inv = _placeholder(session, make, customer, code="scadenza_non_plausibile")
    result = update_schedule(session, cfg, tenant)
    assert result.unresolved == [f"TD01:{inv.number}"]
    assert _rows(session, inv) == [(1, None, D("1220.00"), None)]
    lines = report.build_report(session, cfg, tenant)
    assert [line.document for line in lines if line.code == "rata_senza_scadenza"] == [
        f"TD01:{inv.number}"
    ]


def test_priorita_dei_termini(session, make, cfg, tenant):
    unknown = make.customer(tenant, erp_code="X1", erp_payment_code="ZZ99")
    overridden = make.customer(tenant, erp_code="X2", erp_payment_code="BB30DF")
    a = _placeholder(session, make, unknown)
    b = _placeholder(session, make, overridden)
    cfg2 = dataclasses.replace(cfg, payment_terms_overrides={"X2": {"terms": "90FM"}})
    result = update_schedule(session, cfg2, tenant)
    assert result.unresolved == [f"TD01:{a.number}"]
    assert _rows(session, b)[0][1] == date(2026, 6, 30)  # 90FM, non 30DF

    cfg3 = dataclasses.replace(
        cfg, scheduling=dataclasses.replace(cfg.scheduling, default_terms="30DF")
    )
    update_schedule(session, cfg3, tenant)
    assert _rows(session, a)[0][1] == date(2026, 4, 14)


def test_mesi_esclusi_da_configurazione(session, make, cfg, tenant):
    customer = make.customer(tenant, erp_payment_code="BB60FM")
    inv = _placeholder(session, make, customer, issue=date(2026, 6, 15))
    terms = dict(cfg.payment_terms) | {"BB60FM": {"terms": "60FM", "excluded_months": [8]}}
    update_schedule(session, dataclasses.replace(cfg, payment_terms=terms), tenant)
    assert _rows(session, inv)[0][1] == date(2026, 9, 10)


# --- note di credito ----------------------------------------------------------------------


def test_nota_di_credito_dalla_rata_piu_vecchia_e_credito_residuo(session, make, cfg, tenant):
    customer = make.customer(tenant)
    inv = make.invoice(customer, "610.00", "610.00")
    inv.installments[1].due_date = date(2026, 5, 31)
    tx = make.payment(tenant, "400.00")
    make.allocation(inv.installments[0], "400.00", bank_transaction_id=tx.id)
    note = make.credit_note(customer, "900.00", related_invoice_id=inv.id)
    result = update_schedule(session, cfg, tenant)
    applied = session.execute(
        select(Installment.seq, Allocation.amount)
        .join(Installment, Installment.id == Allocation.installment_id)
        .where(
            Allocation.credit_note_id == note.id, Allocation.method == AllocationMethod.CREDIT_NOTE
        )
        .order_by(Installment.seq)
    ).all()
    assert applied == [(1, D("210.00")), (2, D("610.00"))]
    assert result.credit_note_amount == D("820.00")
    (balance,) = customer_balances(session, cfg, tenant.id, date(2026, 6, 30))
    assert (
        balance.gross == 0 and balance.unapplied_credit == D("80.00") and balance.net == D("-80.00")
    )
    assert not update_schedule(session, cfg, tenant).changed


def test_nota_di_credito_non_collegata_resta_credito_del_cliente(session, make, cfg, tenant):
    customer = make.customer(tenant)
    make.invoice(customer, "1000.00")
    make.credit_note(customer, "100.00")
    assert not update_schedule(session, cfg, tenant).credit_note_allocations
    (balance,) = customer_balances(session, cfg, tenant.id, date(2026, 6, 30))
    assert balance.overdue == D("1000.00") and balance.unapplied_credit == D("100.00")
    assert balance.net == D("900.00")


# --- residui e saldi a una data ----------------------------------------------------------


def test_residuo_a_una_data(session, make, cfg, tenant):
    customer = make.customer(tenant)
    inv = make.invoice(customer, "1000.00")  # emessa 15/03, scade 30/04
    tx = make.payment(tenant, "400.00")  # data contabile 04/05
    make.allocation(inv.installments[0], "400.00", bank_transaction_id=tx.id)
    make.invoice(customer, "500.00", issue_date=date(2026, 6, 1))

    def line(as_of):
        return {(x.number, x.seq): x for x in installment_lines(session, cfg, tenant.id, as_of)}

    before = line(date(2026, 5, 1))
    assert len(before) == 1  # la fattura di giugno non esiste ancora
    (x,) = before.values()
    assert (x.residual, x.days_overdue, x.bucket) == (D("1000.00"), 1, "1-30")
    (x,) = [v for k, v in line(date(2026, 5, 10)).items() if k[0] == inv.number]
    assert (x.allocated, x.residual, x.days_overdue) == (D("400.00"), D("600.00"), 10)


def test_scadenza_di_sabato_non_e_in_ritardo_il_lunedi(session, make, cfg, tenant):
    customer = make.customer(tenant)
    inv = make.invoice(customer, "100.00", issue_date=date(2026, 7, 1))
    inv.installments[0].due_date = date(2026, 8, 15)  # Ferragosto, sabato
    session.flush()
    (x,) = installment_lines(session, cfg, tenant.id, date(2026, 8, 17))
    assert (x.effective_due_date, x.days_overdue, x.bucket) == (date(2026, 8, 17), 0, "non_scaduto")
    (x,) = installment_lines(session, cfg, tenant.id, date(2026, 8, 18))
    assert (x.days_overdue, x.bucket) == (1, "1-30")


def test_saldo_per_cliente(session, make, cfg, tenant):
    customer = make.customer(tenant)
    old = make.invoice(customer, "300.00", issue_date=date(2026, 1, 10))
    old.installments[0].due_date = date(2026, 2, 27)  # venerdì
    make.invoice(customer, "200.00")  # scade 30/04
    future = make.invoice(customer, "100.00")
    future.installments[0].due_date = date(2026, 7, 31)
    proposed_tx = make.payment(tenant, "50.00")
    make.allocation(
        future.installments[0], "50.00", confirmed=False, bank_transaction_id=proposed_tx.id
    )
    session.flush()
    (b,) = customer_balances(session, cfg, tenant.id, date(2026, 6, 1))
    assert (b.overdue, b.not_due) == (D("500.00"), D("100.00"))
    assert b.buckets["31-60"] == D("200.00") and b.buckets["oltre_90"] == D("300.00")
    assert (b.oldest_overdue_due, b.max_days_overdue) == (date(2026, 2, 27), 94)
    assert b.has_pending_match


def test_nota_di_credito_parziale_riduce_prima_la_rata_piu_vecchia(session, make, cfg, tenant):
    customer = make.customer(tenant)
    inv = make.invoice(customer, "610.00", "610.00")
    inv.installments[0].due_date = date(2026, 6, 30)  # la rata 1 scade dopo la rata 2
    inv.installments[1].due_date = date(2026, 5, 31)
    note = make.credit_note(customer, "300.00", related_invoice_id=inv.id)
    update_schedule(session, cfg, tenant)
    applied = session.execute(
        select(Installment.seq, Allocation.amount)
        .join(Installment, Installment.id == Allocation.installment_id)
        .where(Allocation.credit_note_id == note.id)
    ).all()
    assert applied == [(2, D("300.00"))]


# --- lettura delle rate (blocco 2 della terza revisione, strada a) ----------------------------


def test_rate_lette_come_tuple_e_aperte_filtrate_dal_database(session, cfg, tenant,
                                                              small_dataset):  # fmt: skip
    """Con 22.480 fatture metà del tempo andava a costruire oggetti ORM; e `open_only` li
    leggeva tutti per scartare in Python le rate pagate (due su tre)."""
    from sqlalchemy import event

    cli.import_dataset(session, cfg, tenant, small_dataset)
    day = date(2026, 4, 30)
    every = installment_lines(session, cfg, tenant.id, day)
    fetched, built = [], []

    def count(conn, cursor, statement, *args):
        if "FROM installments" in statement:
            fetched.append(cursor.rowcount)

    def load(target, context):
        built.append(target)

    event.listen(session.bind, "after_cursor_execute", count)
    event.listen(Installment, "load", load)
    event.listen(Invoice, "load", load)
    try:
        session.expunge_all()  # oggetti già in sessione non si ricostruirebbero
        open_lines = installment_lines(session, cfg, tenant.id, day, open_only=True)
    finally:
        event.remove(session.bind, "after_cursor_execute", count)
        event.remove(Installment, "load", load)
        event.remove(Invoice, "load", load)
    assert built == []  # nessun oggetto ORM costruito
    assert open_lines == [x for x in every if x.residual > 0]  # stesse righe, stesso ordine
    assert 0 < len(open_lines) < len(every)
    assert fetched == [len(open_lines)]  # dal database solo le aperte
