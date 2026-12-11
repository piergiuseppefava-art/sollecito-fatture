"""Interfaccia web, passo 3: elenco fatture, filtri, esportazione, dettaglio, azioni, import."""

import io
import json
import re
import zipfile
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from starlette.datastructures import QueryParams

from app import pipeline
from app.api import main as api
from app.config import load_tenant_config, sync_tenant
from app.importers import archive
from app.models import Event, Hold, Invoice, User
from app.models.enums import HoldReason, UserRole
from app.reporting.invoice_detail import invoice_detail
from app.reporting.invoices import invoice_rows
from web import auth
from web import context as web_context
from web.views import invoices as view

DAY = date(2026, 5, 11)
PASSWORD = "una-password-lunga"
FIXTURE = Path(__file__).parents[1] / "fixtures" / "fattura.xml"


@pytest.fixture
def cfg():
    return load_tenant_config("lorvani")


@pytest.fixture
def tenant(session, cfg, make):
    t = sync_tenant(session, cfg)
    make.statements_up_to_date(cfg, t)
    return t


@pytest.fixture
def invoices(session, make, tenant):
    """Tre fatture di due clienti: scaduta (30/4), pagata, da saldare (31/7)."""
    rossi = make.customer(tenant, legal_name="Rossi Impianti S.r.l.")
    bianchi = make.customer(tenant, legal_name="=Bianchi S.p.A.")  # nome che sembra una formula
    late = make.invoice(rossi, "1000.00", number="91/2026", issue_date=date(2026, 3, 1))
    paid = make.invoice(rossi, "500.00", number="126/2026", issue_date=date(2026, 3, 20))
    make.allocation(paid.installments[0], "500.00",
                    bank_transaction_id=make.payment(tenant, "500.00").id)  # fmt: skip
    later = make.invoice(bianchi, "300.00", number="2005/2025", issue_date=date(2025, 12, 30))
    later.installments[0].due_date = date(2026, 7, 31)
    session.flush()
    return late, paid, later


def params(query: str = "") -> QueryParams:
    return QueryParams(query)


def toast(r) -> str:
    return json.loads(r.headers["HX-Trigger"])["toast"]["text"]


# --- filtri e ordine ---------------------------------------------------------------------------


def test_filtri_dall_indirizzo_e_ritorno():
    f = view.Filters.parse(params("q=rossi&stato=Scaduta&stato=Inventato&ordina=residuo&verso=asc"
                                  "&pagina=0&righe=7&dal=2026-13-01&al=2026-05-31"))  # fmt: skip
    assert (f.q, f.statuses, f.sort, f.desc) == ("rossi", ["Scaduta"], "residuo", False)
    assert (f.page, f.per_page, f.start, f.end) == (1, 25, None, date(2026, 5, 31))
    assert f.url() == ("/fatture?q=rossi&stato=Scaduta&campo=emissione&al=2026-05-31"
                       "&ordina=residuo&verso=asc")  # fmt: skip
    assert view.Filters().url() == "/fatture"
    assert "verso=asc" in view.Filters(sort="residuo").sort_url("residuo")
    assert view.Filters(statuses=["Scaduta"]).toggle_status("Scaduta") == "/fatture"


def test_numeri_in_ordine_di_anno_e_numero():
    numbers = ["126/2026", "2005/2025", "91/2026", "FT-3/2026"]
    assert sorted(numbers, key=view.number_key) == ["2005/2025", "FT-3/2026", "91/2026",
                                                    "126/2026"]  # fmt: skip


def test_ricerca_stato_cliente_periodo(session, cfg, tenant, invoices):
    late, paid, later = invoices
    rows = invoice_rows(session, cfg, tenant.id, DAY)

    def numbers(query):
        f = view.Filters.parse(params(query))
        return [r.number for r in view.ordered(view.apply(rows, f), f)]

    assert numbers("q=ROSSI&ordina=numero&verso=asc") == ["91/2026", "126/2026"]
    assert numbers("stato=Scaduta") == ["91/2026"]
    assert numbers("aperte=1&ordina=residuo") == ["91/2026", "2005/2025"]
    assert numbers(f"cliente={later.customer_id}") == ["2005/2025"]
    assert numbers("campo=scadenza&dal=2026-07-01") == ["2005/2025"]
    assert numbers("dal=2026-03-10&al=2026-03-31") == ["126/2026"]


def test_pagine():
    rows = list(range(120))
    page = view.paginate(rows, view.Filters(page=3, per_page=25))
    assert (page.first, page.last, page.pages, page.rows[0]) == (51, 75, 5, 50)
    assert page.window == [1, 2, 3, 4, 5]
    page = view.paginate(list(range(1000)), view.Filters(page=20, per_page=25))
    assert page.window == [1, None, 19, 20, 21, None, 40]
    assert view.paginate([], view.Filters()).first == 0


# --- esportazione --------------------------------------------------------------------------------


def test_esportazione_csv_italiana_e_senza_formule(session, cfg, tenant, invoices):
    rows = invoice_rows(session, cfg, tenant.id, DAY)
    text = view.export_csv(rows).decode("utf-8")
    assert text.startswith("﻿Numero;Cliente;")
    assert (
        "91/2026;Rossi Impianti S.r.l.;01/03/2026;30/04/2026;1000,00;0,00;1000,00;11;Scaduta"
        in text
    )
    assert "'=Bianchi S.p.A." in text  # niente formule eseguite dal foglio di calcolo


# --- dettaglio e decisioni -----------------------------------------------------------------------


def test_dettaglio_e_cronologia(session, cfg, tenant, invoices):
    late, paid, _ = invoices
    d = invoice_detail(session, cfg, tenant.id, paid.id, DAY)
    kinds = [t.kind for t in d.timeline]
    assert kinds[0] == "saldo" and "incasso" in kinds and kinds[-1] == "emissione"
    assert d.row.status == "Pagata" and d.installments[0].residual == 0
    d = invoice_detail(session, cfg, tenant.id, late.id, DAY)
    assert any(t.kind == "scadenza" and t.text == "non pagata" for t in d.timeline)
    other = sync_tenant(session, load_tenant_config("valbruna"))
    assert invoice_detail(session, cfg, other.id, late.id, DAY) is None  # altra azienda


# --- pagine e azioni -----------------------------------------------------------------------------


@pytest.fixture
def client(session, monkeypatch, tmp_path):
    def test_db():
        yield session

    monkeypatch.setenv("SOLLECITO_OGGI", DAY.isoformat())
    monkeypatch.setattr(pipeline, "UPLOADS", tmp_path / "uploads")
    api.app.dependency_overrides[web_context.db] = test_db
    try:
        yield TestClient(api.app, follow_redirects=False)
    finally:
        api.app.dependency_overrides.clear()


def log_in(client, session, tenant, role="operator") -> dict:
    auth.add_user(session, tenant, "giulia@lorvani.example", "Giulia Ferri", role, PASSWORD)
    client.post("/accedi", data={"email": "giulia@lorvani.example", "password": PASSWORD})
    csrf = client.get("/").text.split('"X-CSRF-Token": "')[1].split('"')[0]
    return {"X-CSRF-Token": csrf, "HX-Request": "true"}


def test_elenco_e_pannello(client, session, tenant, invoices):
    late, *_ = invoices
    log_in(client, session, tenant)
    r = client.get("/fatture?stato=Scaduta")
    assert r.status_code == 200
    assert "91/2026" in r.text and "126/2026" not in r.text
    assert "Scaduta <span>1</span>" in r.text.replace("\n", "")
    r = client.get(f"/fatture/{late.id}", headers={"HX-Request": "true", "HX-Target": "drawer"})
    assert r.status_code == 200 and "drawer-head" in r.text and "<html" not in r.text
    r = client.get(f"/fatture/{late.id}")
    assert "<html" in r.text and "Cronologia" in r.text and "Rossi Impianti" in r.text
    # il codice CSRF sta sul <body>: vale anche per il pannello, che è fuori da #shell
    assert re.search(r"<body[^>]*X-CSRF-Token", r.text)
    assert client.get("/fatture/999999").status_code == 404
    r = client.get("/fatture", headers={"HX-Request": "true", "HX-Trigger": "invoice-filters"},
                   params={"q": "rossi", "cliente": "", "dal": ""})  # fmt: skip
    assert r.headers["HX-Push-Url"] == "/fatture?q=rossi"
    csv_ = client.get("/fatture/esporta", params=[("id", str(late.id))])
    assert csv_.headers["content-type"].startswith("text/csv")
    assert "91/2026" in csv_.text and "126/2026" not in csv_.text


def test_nota_contestazione_e_ritorno(client, session, tenant, invoices):
    late, *_ = invoices
    h = log_in(client, session, tenant)
    r = client.post(f"/fatture/{late.id}/nota", data={"testo": "  <b>chiesto DDT</b> "},
                    headers=h)  # fmt: skip
    assert r.status_code == 200 and "Nota aggiunta" in r.headers["HX-Trigger"]
    assert "&lt;b&gt;chiesto DDT&lt;/b&gt;" in r.text  # testo con escape
    note = session.scalar(select(Event).where(Event.event_type == "invoice_note"))
    assert (note.actor, note.entity_id, note.reason) == ("giulia@lorvani.example", late.id,
                                                         "<b>chiesto DDT</b>")  # fmt: skip

    assert client.post(f"/fatture/{late.id}/contesta", data={"testo": ""},
                       headers=h).headers["HX-Trigger"].count("err") == 1  # fmt: skip
    r = client.post(f"/fatture/{late.id}/contesta", data={"testo": "merce resa"}, headers=h)
    assert toast(r).startswith("Fattura contestata") and "In contestazione" in r.text
    assert r.headers["HX-Retarget"] == "#drawer" and "drawer-head" in r.text
    hold = session.scalars(select(Hold)).one()
    assert (hold.invoice_id, hold.reason) == (late.id, HoldReason.DISPUTE)
    client.post(f"/fatture/{late.id}/contesta", data={"testo": "ancora"}, headers=h)
    assert session.scalar(select(func.count()).select_from(Hold)) == 1  # niente doppioni
    r = client.post(f"/fatture/{late.id}/togli-contestazione", data={"vista": "pagina"},
                    headers=h)  # fmt: skip
    assert "riprendono" in toast(r) and hold.released_at is not None
    assert r.headers["HX-Retarget"] == "#shell" and "<html" in r.text


def test_contestazione_in_blocco(client, session, tenant, invoices):
    late, paid, later = invoices
    h = log_in(client, session, tenant)
    body = f"id={late.id}&id={paid.id}&id={later.id}&nota=prezzi+errati"
    r = client.post("/fatture/contestazione", content=body,
                    headers=h | {"Content-Type": "application/x-www-form-urlencoded"})  # fmt: skip
    assert r.status_code == 204 and "Contestate: 2" in r.headers["HX-Trigger"]
    assert "invoices-changed" in r.headers["HX-Trigger"]
    disputed = {x.invoice_id for x in session.scalars(select(Hold))}
    assert disputed == {late.id, later.id}  # la pagata si salta


def test_sola_lettura_e_csrf(client, session, tenant, invoices):
    late, *_ = invoices
    h = log_in(client, session, tenant, role="viewer")
    assert client.get(f"/fatture/{late.id}").status_code == 200
    assert "Importa fatture" not in client.get("/fatture").text
    for url in (f"/fatture/{late.id}/nota", f"/fatture/{late.id}/contesta",
                "/fatture/contestazione", "/fatture/importa"):  # fmt: skip
        assert client.post(url, data={"testo": "x"}, headers=h).status_code == 403
        assert client.post(url, data={"testo": "x"}).status_code == 403  # senza CSRF
    assert session.scalar(select(func.count()).select_from(Hold)) == 0


# --- importazione --------------------------------------------------------------------------------


def test_file_letti_solo_dopo_il_controllo(client, session, tenant, monkeypatch):
    """La dipendenza che legge i file caricati viene dopo CSRF e ruolo: chi non può agire
    non fa leggere al server nemmeno un byte dei file."""
    from starlette.requests import Request

    read, original = [], Request.form
    monkeypatch.setattr(Request, "form", lambda self, **kw: read.append(1) or original(self, **kw))
    files = [("file", ("fattura.xml", b"<x/>", "application/xml"))]
    h = log_in(client, session, tenant, "viewer")
    read.clear()  # l'accesso stesso legge il suo modulo
    assert client.post("/fatture/importa", files=files, headers=h).status_code == 403
    assert client.post("/fatture/importa", files=files).status_code == 403  # senza CSRF
    assert read == []
    user = session.scalar(select(User).where(User.email == "giulia@lorvani.example"))
    user.role = UserRole.OPERATOR
    session.flush()
    assert client.post("/fatture/importa", files=files, headers=h).status_code == 200
    assert read == [1]


def test_zip_aperto_con_prudenza():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("../../etc/fattura.xml", b"<x/>")
        z.writestr("note.txt", b"ignorato")
        z.writestr("cartella/", b"")
    files = view.unpack([("lotto.zip", buf.getvalue())])
    assert [n for n, _ in files] == ["../../etc/fattura.xml"]
    assert view.safe_name("../../etc/fattura.xml") == "fattura.xml"
    with pytest.raises(view.UploadError, match="solo XML"):
        view.unpack([("virus.exe", b"MZ")])
    with pytest.raises(view.UploadError, match="zip non leggibile"):
        view.unpack([("rotto.zip", b"no")])


def test_importa_e_scarica_l_originale(client, session, cfg, tenant):
    h = log_in(client, session, tenant)
    data = FIXTURE.read_bytes()
    files = [("file", ("fattura.xml", data, "application/xml"))]
    r = client.post("/fatture/importa", files=files, headers=h)
    assert r.status_code == 200 and "1 file importato" in r.headers["HX-Trigger"]
    invoice = session.scalar(select(Invoice).where(Invoice.number == "2003/2025"))
    assert invoice is not None
    r = client.post("/fatture/importa", files=files, headers=h)  # di nuovo: nessun doppione
    assert toast(r) == "1 già presente"
    assert session.scalar(select(func.count()).select_from(Invoice)) == 1
    doc = client.get(f"/fatture/{invoice.id}/documento")
    assert doc.status_code == 200 and doc.content == data
    assert doc.headers["content-type"] == "application/octet-stream"
    assert "attachment" in doc.headers["content-disposition"]
    assert archive.find(cfg.slug, "0" * 64) is None and archive.find(cfg.slug, "../x") is None
