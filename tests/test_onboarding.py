"""Fase 11: ciò che cambia da un'azienda all'altra sta nel file YAML.

Chiavi sconosciute rifiutate, fonte dei dati, clienti esclusi, instradamento interno,
approvazione di tutto. La seconda azienda finta è provata in fondo al file.
"""

from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest
import yaml
from sqlalchemy import select

from app.config import CONFIG_DIR, ConfigError, load_tenant_config, sync_tenant
from app.dunning import manual
from app.dunning.engine import run_day
from app.importers.cli import dataset_files
from app.models import Contact, DunningAction, Event
from app.models.enums import ActionKind, ActionStatus

FIRST_DAY = date(2026, 5, 11)  # primo sollecito della fattura di prova (vedi test_dunning)


def load(tmp_path: Path, mutate):
    data = yaml.safe_load((CONFIG_DIR / "lorvani.yaml").read_text(encoding="utf-8"))
    mutate(data)
    (tmp_path / "prova.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    return load_tenant_config("prova", tmp_path)


# --- chiavi e valori -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mutate", "match"),
    [
        (lambda d: d["dunning"].update(quiet_period=["08-01/08-31"]), r"forse quiet_periods\?"),
        (lambda d: d.update(solleciti={}), "chiavi non previste: solleciti"),
        (lambda d: d["dunning"]["escalation"][0].update(giorni=3), r"escalation\[0\]\.giorni"),
        (
            lambda d: d["imports"]["bank_statement_csv"]["columns"].update(importo="Importo"),
            "columns.importo",
        ),
        (lambda d: d["imports"].update(source="excel"), "imports.source"),
        (lambda d: d["imports"].update(frequency="ogni tanto"), "imports.frequency"),
        (lambda d: d["imports"]["customers_csv"].update(file="../x.csv"), "senza cartelle"),
        (lambda d: d["dunning"].update(approval_mode="mai"), "approval_mode"),
        (lambda d: d["dunning"].update(excluded_customers="C0001"), "excluded_customers"),
        (lambda d: d["dunning"]["escalation"][2].update(assign_to="legale"), "routing.roles"),
        (lambda d: d["routing"].update(disputes=["nessuno"]), "non è un ruolo"),
        (lambda d: d["routing"]["roles"]["qualita"].update(email="qualita"), "email non valida"),
    ],
)
def test_configurazione_rifiutata(tmp_path, mutate, match):
    with pytest.raises(ConfigError, match=match):
        load(tmp_path, mutate)


def test_fonte_senza_sezione_csv(tmp_path):
    def mutate(d):
        d["imports"].pop("invoices_csv")
        d["imports"]["source"] = "invoices_csv"

    with pytest.raises(ConfigError, match="richiede la sezione"):
        load(tmp_path, mutate)


def test_lorvani_resta_com_era():
    cfg = load_tenant_config("lorvani")
    assert cfg.import_sources == ("fatturapa", "invoices_csv") and cfg.import_frequency == "daily"
    assert cfg.dunning.approval_mode == "per_level" and not cfg.dunning.excluded_customers
    assert cfg.replies.forward_disputes_to == ("qualita@lorvani.example",)
    assert not cfg.replies.forward_extensions_to
    assert cfg.routing.assignee("amministrazione").startswith("amministrazione (Ufficio")
    assert cfg.routing.assignee("altro") == "altro"


def test_approvazione_di_tutto(tmp_path):
    def mutate(d):
        d["dunning"]["approval_mode"] = "all"
        d["replies"]["documents"]["requires_approval"] = False

    cfg = load(tmp_path, mutate)
    dc = cfg.dunning
    assert all(lv.requires_approval for lv in dc.escalation)
    assert dc.reminder.requires_approval and dc.thank_you.requires_approval
    assert dc.promise_confirmation.requires_approval and cfg.replies.documents_requires_approval


def test_file_della_cartella_dati(tmp_path):
    def mutate(d):
        d["imports"]["source"] = "invoices_csv"
        d["imports"]["customers_csv"]["file"] = "Clienti.csv"
        d["imports"]["invoices_csv"]["file"] = "Partite.csv"
        d["imports"]["bank_statement_csv"]["accounts"] = {"Movimenti*.csv": "orobica"}

    cfg = load(tmp_path, mutate)
    folder = tmp_path / "dati"
    (folder / "fatture").mkdir(parents=True)
    for name in ("Clienti.csv", "Partite.csv", "Movimenti_2026.csv", "estratto_conto_x.csv"):
        (folder / name).write_text("", encoding="utf-8")
    files = dataset_files(cfg, folder)
    assert [p.name for p in files["anagrafica"]] == ["Clienti.csv"]
    assert [p.name for p in files["fatture"]] == ["Partite.csv"]  # gli XML non sono la fonte
    assert [p.name for p in files["estratti"]] == ["Movimenti_2026.csv"]


# --- clienti esclusi -------------------------------------------------------------------------


@pytest.fixture
def cfg():
    return load_tenant_config("lorvani")


@pytest.fixture
def tenant(session, cfg):
    return sync_tenant(session, cfg)


@pytest.fixture
def customer(session, make, tenant):
    c = make.customer(tenant, erp_code="C9001", pec="cliente@pec.example")
    session.add(Contact(tenant_id=tenant.id, customer_id=c.id, email="amm@cliente.example",
                        is_primary=True))  # fmt: skip
    session.flush()
    return c


def actions(session, tenant):
    return session.scalars(
        select(DunningAction).where(DunningAction.tenant_id == tenant.id).order_by(DunningAction.id)
    ).all()


def test_cliente_escluso_mai_sollecitato(session, cfg, tenant, make, customer):
    make.invoice(customer, "1000.00")
    other = make.customer(tenant, erp_code="C9002")
    session.add(Contact(tenant_id=tenant.id, customer_id=other.id, email="amm@altro.example"))
    make.invoice(other, "800.00")
    excluded = replace(cfg.dunning, excluded_customers={"C9001": "accordo con la direzione"})
    cfg = replace(cfg, dunning=excluded)

    # Preavviso (5 giorni prima della scadenza del 30/4) e primo sollecito: solo all'altro.
    for day in (date(2026, 4, 27), FIRST_DAY):
        run_day(session, cfg, tenant, day)
    assert {a.customer_id for a in actions(session, tenant)} == {other.id}
    decision = session.scalars(
        select(Event)
        .where(Event.customer_id == customer.id, Event.event_type == "dunning_decision")
        .order_by(Event.id.desc())
    ).first()
    assert decision.payload["esito"] == "escluso"
    assert decision.reason == "escluso dal sollecito automatico: accordo con la direzione"


# --- instradamento e approvazione ---------------------------------------------------------------


def test_conferma_della_promessa_da_approvare_resta_fuori_dalla_pratica(
    session, cfg, tenant, make, customer
):
    make.invoice(customer, "1000.00")
    run_day(session, cfg, tenant, FIRST_DAY)  # pratica aperta, primo sollecito in attesa
    dc = cfg.dunning
    cfg = replace(
        cfg,
        dunning=replace(dc, promise_confirmation=replace(dc.promise_confirmation,
                                                         requires_approval=True)),
    )  # fmt: skip
    manual.promise(session, tenant, customer, "mario", date(2026, 5, 20), on=FIRST_DAY, cfg=cfg)
    run_day(session, cfg, tenant, date(2026, 5, 12))
    [notice] = [a for a in actions(session, tenant) if a.kind == ActionKind.NOTICE]
    assert notice.dunning_case_id is None
    assert notice.status == ActionStatus.PENDING_APPROVAL  # il motore non l'ha superata
