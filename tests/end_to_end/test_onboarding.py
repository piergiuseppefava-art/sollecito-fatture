"""Fase 11: ciò che cambia da un'azienda all'altra sta nel file YAML.

Chiavi sconosciute rifiutate, fonte dei dati, clienti esclusi, instradamento interno,
approvazione di tutto. La seconda azienda finta è provata in fondo al file.
"""

from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest
import yaml
from sqlalchemy import select, text

from app.config import CONFIG_DIR, ConfigError, load_tenant_config, sync_tenant
from app.config import check as config_check
from app.config.check import summary, warnings
from app.dunning import manual
from app.dunning.engine import run_day
from app.importers import cli as import_cli
from app.importers import report
from app.importers.cli import dataset_files
from app.messaging.cli import generate
from app.models import Contact, Customer, DunningAction, Event, Message
from app.models.enums import ActionKind, ActionStatus
from synthetic import generate as gen
from synthetic.evaluate_dunning import evaluate as evaluate_dunning
from synthetic.evaluate_reconciliation import evaluate as evaluate_reconciliation
from synthetic.params import Params
from synthetic.validate import validate_dataset

ROOT = Path(__file__).resolve().parents[2]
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


@pytest.mark.parametrize(
    ("mutate", "match"),
    [
        (
            lambda d: d["bank_accounts"][0].pop("iban"),
            r"^prova\.yaml: bank_accounts\[0\]\.iban mancante$",
        ),
        (lambda d: d["bank_accounts"][1].pop("key"), r"bank_accounts\[1\]\.key mancante"),
        (lambda d: d.update(bank_accounts=["solo testo"]), r"^prova\.yaml: valore non valido"),
        (lambda d: d["routing"].update(roles=["x"]), r"^prova\.yaml: valore non valido"),
    ],
)
def test_campo_mancante_o_di_tipo_sbagliato_e_un_errore_di_configurazione(tmp_path, mutate, match):
    """Non KeyError o TypeError: chi legge tutte le aziende (webhook) salta solo questo file."""
    with pytest.raises(ConfigError, match=match):
        load(tmp_path, mutate)


def test_file_che_non_e_una_mappa(tmp_path):
    (tmp_path / "prova.yaml").write_text("- solo\n- una lista\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="prova.yaml"):
        load_tenant_config("prova", tmp_path)


def test_valida_mostra_un_errore_leggibile(tmp_path, capsys):
    data = yaml.safe_load((CONFIG_DIR / "lorvani.yaml").read_text(encoding="utf-8"))
    data["bank_accounts"][0].pop("iban")
    (tmp_path / "prova.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(SystemExit) as exit_:
        config_check.main(["valida", "prova", "--dir", str(tmp_path)])
    out = capsys.readouterr()
    assert exit_.value.code == 1
    assert out.out.strip() == "ERRORE prova: prova.yaml: bank_accounts[0].iban mancante"
    assert "Traceback" not in out.out + out.err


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
def tenant(session, cfg, make):
    t = sync_tenant(session, cfg)
    make.statements_up_to_date(cfg, t)
    return t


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


# --- seconda azienda: solo configurazione ------------------------------------------------------


@pytest.fixture(scope="session")
def valbruna_dataset(tmp_path_factory) -> Path:
    """Scenario ridotto di Tessitura Valbruna, nei formati del suo gestionale e della sua banca."""
    out = tmp_path_factory.mktemp("valbruna") / "seed-12"
    raw = gen.load_tenant("valbruna")
    gen.generate(12, Params.for_tenant("valbruna", raw, small=True), out)
    return out


def test_valbruna_dataset_nei_formati_dell_azienda(valbruna_dataset):
    assert validate_dataset(valbruna_dataset) == []
    names = {p.name for p in valbruna_dataset.iterdir()}
    assert names == {"Clienti.csv", "Partite.csv", "Movimenti_CC.csv", "verita", "manifest.json"}
    statement = (valbruna_dataset / "Movimenti_CC.csv").read_text(encoding="utf-8").splitlines()
    assert statement[0] == (
        "Data,Valuta,Importo,Tipo movimento,Descrizione,Controparte,IBAN,ID movimento"
    )
    assert any(",-" in line for line in statement)  # addebiti con il segno, una colonna sola
    schedule = (valbruna_dataset / "Partite.csv").read_text(encoding="cp1252").splitlines()
    assert schedule[0].startswith("TIPO;NUMERO;DATA;CLIENTE;")
    assert schedule[1].split(";")[1].startswith("FV")  # numerazione dell'azienda


def test_valbruna_dall_importazione_ai_messaggi(session, valbruna_dataset):
    cfg = load_tenant_config("valbruna")
    tenant = sync_tenant(session, cfg)
    results = import_cli.import_dataset(session, cfg, tenant, valbruna_dataset)
    assert [r.status for r in results] == ["importato"] * 3  # anagrafica, scadenzario, estratto
    session.execute(text("ANALYZE"))

    # Scadenze: il calcolo dai termini (mesi commerciali, agosto e dicembre esclusi) coincide
    # con quello del gestionale per tutte le fatture.
    codes = {line.code for line in report.build_report(session, cfg, tenant)}
    assert "scadenza_xml_diversa_dai_termini" not in codes
    assert "rata_senza_scadenza" not in codes

    rec = evaluate_reconciliation(session, cfg, tenant, valbruna_dataset)
    assert rec.auto_wrong == 0, rec.errors[:5]
    assert rec.pct("auto_corretto", "auto_equivalente") >= 90
    assert rec.iban_errors == []

    ev = evaluate_dunning(session, cfg, tenant, valbruna_dataset, date(2025, 11, 1),
                          date(2026, 4, 30))  # fmt: skip
    assert ev.unjustified == [] and ev.calendar_errors == [] and ev.sequence_errors == []
    assert ev.punctual_without_cases == []
    assert set(ev.actions) == {"promemoria", "sollecito", "telefonata"}  # la sua scala

    all_actions = actions(session, tenant)
    excluded = session.scalar(
        select(Customer.id).where(Customer.tenant_id == tenant.id, Customer.erp_code == "C0005")
    )
    assert excluded and all(a.customer_id != excluded for a in all_actions)
    assert session.scalar(
        select(Event.id).where(
            Event.customer_id == excluded, Event.payload["esito"].astext == "escluso"
        ).limit(1)
    )  # fmt: skip
    # Il primo passo parte da solo (salvo problemi di contatto); il secondo aspetta una persona.
    first = [a for a in all_actions if a.level == "promemoria" and not a.issues]
    assert first and not any(a.requires_approval for a in first)
    assert all(a.requires_approval for a in all_actions if a.level == "sollecito")
    assert {a.assign_to for a in all_actions if a.kind == ActionKind.TASK} == {"crediti"}

    done, errors = generate(session, cfg, tenant)
    assert errors == [] and sum(done.values()) > 0
    message = session.scalars(
        select(Message).where(
            Message.tenant_id == tenant.id, Message.body_text.like("Buongiorno,%")
        )
    ).first()
    assert message is not None  # modelli sostituiti dall'azienda: saluto e firma suoi
    assert "Ufficio crediti — Tessitura Valbruna S.p.A." in message.body_text
    assert cfg.bank_accounts[0].iban in message.body_text


# --- verifica del file e modello --------------------------------------------------------------


def test_modello_commentato_valido():
    cfg = load_tenant_config("modello", ROOT / "config" / "esempi")
    assert cfg.import_sources == ("fatturapa",) and len(cfg.dunning.escalation) == 3
    assert "DA GUARDARE" not in summary(cfg)


def test_riepilogo_leggibile():
    text_ = summary(load_tenant_config("valbruna"))
    assert (
        "+  8 giorni dalla scadenza: promemoria (email, modello cortese) — parte da solo" in text_
    )
    assert "+ 22 giorni dalla scadenza: sollecito" in text_
    assert "fattura del 31/01/2026 -> 28/02/2026, 31/03/2026, 30/04/2026" in text_
    assert "escluso: C0005 (cliente seguito direttamente dalla direzione)" in text_
    assert "partono senza approvazione: promemoria" in text_


def test_modelli_mancanti_segnalati(tmp_path):
    cfg = load(tmp_path, lambda d: d["dunning"]["escalation"][0].update(template="gentile"))
    assert "modelli mancanti nella lingua it: gentile" in warnings(cfg)


def test_comando_valida(tmp_path, capsys):
    with pytest.raises(SystemExit) as ok:
        config_check.main(["valida", "lorvani", "valbruna"])
    assert ok.value.code == 0
    out = capsys.readouterr().out
    assert "Officine Metalliche Lorvani" in out and "Tessitura Valbruna" in out

    data = yaml.safe_load((CONFIG_DIR / "lorvani.yaml").read_text(encoding="utf-8"))
    data["dunning"]["send_day"] = ["mon"]
    (tmp_path / "errata.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(SystemExit) as ko:
        config_check.main(["valida", "errata", "--dir", str(tmp_path)])
    assert ko.value.code == 1
    assert "dunning.send_day (forse send_days?)" in capsys.readouterr().out
