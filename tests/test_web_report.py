"""Interfaccia web, passo 6a: report del periodo, per l'azienda o per un cliente."""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.api import main as api
from app.config import load_tenant_config, sync_tenant
from app.models import DunningAction, DunningActionItem, DunningCase
from app.models.enums import ActionStatus
from app.reporting.report import build
from web import auth
from web import context as web_context
from web import main as web
from web.views import report as view

DAY = date(2026, 5, 11)
PASSWORD = "una-password-lunga"
WHO = "giulia@lorvani.example"


@pytest.fixture
def cfg():
    return load_tenant_config("lorvani")


@pytest.fixture
def tenant(session, cfg):
    return sync_tenant(session, cfg)


def _invoice(make, customer, amount, number, issued, due):
    inv = make.invoice(customer, amount, number=number, issue_date=issued)
    inv.installments[0].due_date = due
    return inv


def _dunning(session, tenant, customer, invoices, level, on):
    case = DunningCase(tenant_id=tenant.id, customer_id=customer.id)
    session.add(case)
    session.flush()
    action = DunningAction(
        tenant_id=tenant.id, customer_id=customer.id, dunning_case_id=case.id, kind="message",
        level=level, channel="email", template="cortese", planned_on=on,
        status=ActionStatus.DONE, requires_approval=False,
        total=sum(i.total_amount for i in invoices), decided_by="test", decided_on=on)  # fmt: skip
    session.add(action)
    session.flush()
    for inv in invoices:
        inst = inv.installments[0]
        session.add(DunningActionItem(tenant_id=tenant.id, action_id=action.id,
                                      installment_id=inst.id, due_date=inst.due_date,
                                      residual=inst.amount, days_overdue=10))  # fmt: skip
    case.status, case.closed_at = "closed", datetime.now(UTC)  # una sola aperta per cliente
    session.flush()
    return action


@pytest.fixture
def scenario(session, make, tenant):
    """Rossi: 1000 (marzo, pagata in aprile dopo un sollecito) e 400 (aprile, scaduta e
    sollecitata, non pagata). Verdi: 600 (marzo, pagata in tempo), 200 (maggio, da scadere)."""
    rossi = make.customer(tenant, legal_name="Rossi Impianti S.r.l.")
    verdi = make.customer(tenant, legal_name="Verdi S.p.A.")
    a = _invoice(make, rossi, "1000.00", "1/2026", date(2026, 3, 2), date(2026, 3, 31))
    b = _invoice(make, rossi, "400.00", "2/2026", date(2026, 4, 1), date(2026, 4, 20))
    c = _invoice(make, verdi, "600.00", "3/2026", date(2026, 3, 10), date(2026, 4, 30))
    _invoice(make, verdi, "200.00", "4/2026", date(2026, 5, 4), date(2026, 6, 30))
    session.flush()
    make.allocation(a.installments[0], "1000.00", bank_transaction_id=make.payment(
        tenant, "1000.00", booking_date=date(2026, 4, 20)).id)  # fmt: skip
    make.allocation(c.installments[0], "600.00", bank_transaction_id=make.payment(
        tenant, "600.00", booking_date=date(2026, 4, 28)).id)  # fmt: skip
    _dunning(session, tenant, rossi, [a], "sollecito_1", date(2026, 4, 14))
    _dunning(session, tenant, rossi, [b], "sollecito_1", date(2026, 5, 4))
    return rossi, verdi


def test_numeri_del_periodo(session, cfg, tenant, scenario):
    r = build(session, cfg, tenant.id, date(2026, 3, 1), DAY)
    assert (r.invoiced, r.invoices_issued) == (Decimal("2200.00"), 4)
    assert r.collected == Decimal("1600.00")
    assert (r.outstanding, r.overdue) == (Decimal("600.00"), Decimal("400.00"))
    # 1/2026: 49 giorni, 20 di ritardo; 3/2026: 49 giorni, nessun ritardo
    assert (r.days_to_pay, r.days_late, r.paid_invoices) == (Decimal("49.0"), Decimal("10.0"), 2)
    assert (r.dunned_invoices, r.recovered_invoices, r.recovery_pct) == (2, 1, Decimal("50.0"))
    assert (r.dunning_done, r.dunning_per_invoice) == (2, Decimal("1.0"))
    assert (r.paid_without_dunning, r.without_dunning_pct) == (1, Decimal("50.0"))
    assert [(m.month.month, m.invoiced, m.collected) for m in r.months] == [
        (3, Decimal("1600.00"), Decimal("0")), (4, Decimal("400.00"), Decimal("1600.00")),
        (5, Decimal("200.00"), Decimal("0"))]  # fmt: skip
    assert r.months[-1].partial and not r.months[0].partial
    assert [(lv.level, lv.done, lv.paid) for lv in r.levels] == [("sollecito_1", 2, 1)]
    assert [(t.name, t.overdue, t.dunning) for t in r.top] == [
        ("Rossi Impianti S.r.l.", Decimal("400.00"), 2)]  # fmt: skip


def test_periodo_e_cliente(session, cfg, tenant, scenario):
    rossi, verdi = scenario
    april = build(session, cfg, tenant.id, date(2026, 4, 1), date(2026, 4, 30))
    assert (april.invoiced, april.collected) == (Decimal("400.00"), Decimal("1600.00"))
    # al 30/4 la 2/2026 è scaduta (20/4) e la 4/2026 non è ancora emessa
    assert (april.outstanding, april.overdue) == (Decimal("400.00"), Decimal("400.00"))
    assert april.dunning_done == 1 and april.recovery_pct == Decimal("100.0")
    only = build(session, cfg, tenant.id, date(2026, 3, 1), DAY, verdi.id)
    assert (only.invoiced, only.collected, only.overdue) == (
        Decimal("800.00"), Decimal("600.00"), Decimal("0"))  # fmt: skip
    assert only.dunning_done == 0 and only.recovery_pct is None and only.top == []


def test_filtri():
    f = view.Filters.parse({}, DAY)
    assert (f.period, f.bounds(DAY), f.url()) == ("12m", (date(2025, 6, 1), DAY), "/report")
    assert view.Filters.parse({"periodo": "anno"}, DAY).bounds(DAY) == (date(2026, 1, 1), DAY)
    assert view.Filters.parse({"periodo": "3m"}, DAY).bounds(DAY) == (date(2026, 3, 1), DAY)
    free = view.Filters.parse({"dal": "2026-04-30", "al": "2027-01-01", "cliente": "7"}, DAY)
    assert free.period == "libero" and free.bounds(DAY) == (date(2026, 4, 30), DAY)
    assert free.url() == "/report?periodo=libero&dal=2026-04-30&al=2027-01-01&cliente=7"
    swapped = view.Filters.parse({"dal": "2026-05-01", "al": "2026-03-01"}, DAY)
    assert swapped.bounds(DAY) == (date(2026, 3, 1), date(2026, 5, 1))
    # un periodo scelto dal menu vince sulle date rimaste nel modulo
    assert view.Filters.parse({"periodo": "6m", "dal": "2026-01-01"}, DAY).period == "6m"
    assert view.Filters.parse({"dal": "boh", "cliente": "x"}, DAY).customer_id is None


@pytest.fixture
def client(session, monkeypatch):
    def test_db():
        yield session

    monkeypatch.setenv("SOLLECITO_OGGI", DAY.isoformat())
    web.FAILS.clear()
    api.app.dependency_overrides[web_context.db] = test_db
    try:
        yield TestClient(api.app, follow_redirects=False)
    finally:
        api.app.dependency_overrides.clear()


def test_pagina_ed_esportazione(client, session, tenant, scenario):
    rossi, _ = scenario
    auth.add_user(session, tenant, WHO, "Giulia Ferri", "viewer", PASSWORD)
    client.post("/accedi", data={"email": WHO, "password": PASSWORD})
    page = client.get("/report?periodo=libero&dal=2026-03-01")
    assert page.status_code == 200
    html = page.text
    assert "Dal 01/03/2026 al 11/05/2026" in html and "Clienti con più scaduto" in html
    assert "2.200 €" in html and "50,0" in html and "Rossi Impianti S.r.l." in html
    one = client.get(f"/report?periodo=libero&dal=2026-03-01&cliente={rossi.id}").text
    assert "solo" in one and "Clienti con più scaduto" not in one
    assert client.get("/report?cliente=99999").status_code == 200  # cliente sconosciuto: tutti
    csv = client.get("/report/esporta?periodo=libero&dal=2026-03-01")
    assert csv.headers["content-type"].startswith("text/csv")
    lines = csv.text.splitlines()
    assert lines[0] == "Periodo;01/03/2026 - 11/05/2026" and lines[1] == "Cliente;Tutti"
    assert "04/2026;400,00;1.600,00;400,00;" in lines
    assert lines[-1] == "Totale;2.200,00;1.600,00;400,00;"
    rossi.legal_name = '=HYPERLINK("http://x.example")'  # un nome che sembra una formula
    session.flush()
    one = client.get(f"/report/esporta?periodo=libero&dal=2026-03-01&cliente={rossi.id}")
    assert "'=HYPERLINK" in one.text.splitlines()[1]  # resta testo, non formula


def test_ritardo_della_stima():
    assert view.parse_delay("7,3") == Decimal("7.3")
    assert view.parse_delay("0") == Decimal("0")
    for bad in ("abc", "-1", "400", "7,35", "nan", "inf", ""):
        assert view.parse_delay(bad) is None


def test_scheda_stima(client, session, tenant, scenario):
    auth.add_user(session, tenant, WHO, "Giulia Ferri", "viewer", PASSWORD)
    client.post("/accedi", data={"email": WHO, "password": PASSWORD})
    page = client.get("/report?scheda=stima")
    assert page.status_code == 200
    assert "Scenario prudente" in page.text and "Ipotesi e fonti" in page.text
    assert "Esporta CSV" not in page.text  # solo nella scheda Andamento
    # 8 milioni, 4 giorni: ottimista recupera 4 giorni (non 5, il ritardo di oggi è 4)
    changed = client.get("/report?scheda=stima&fatturato=8.000.000&ritardo=4").text
    assert 'value="8.000.000"' in changed and "88 mila €" in changed
    assert "Torna ai numeri dell" in changed
    wrong = client.get("/report?scheda=stima&fatturato=boh&ritardo=999").text
    assert "Il fatturato non è un importo valido" in wrong and "da 0 a 365 giorni" in wrong
