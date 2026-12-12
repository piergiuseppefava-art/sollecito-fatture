"""Avviso all'amministratore quando la giornata fallisce (OnFailure= del servizio systemd):
un'email con il trasporto esistente, destinatario in config/servizio.yaml."""

import io

import pytest

from app import alerts
from app.sending.transport import SendError, SendResult, SmtpSender

JOURNAL = "\n".join(
    [f'{{"livello": "INFO", "messaggio": "passo {i}"}}' for i in range(200)]
    + ['{"livello": "ERROR", "messaggio": "giornata: passo non riuscito", '
       '"eccezione": "RuntimeError: amm@rossi.example IT60X0542811101000000123456"}']
)  # fmt: skip


class FakeSender:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    def send(self, email):
        if self.fail:
            raise SendError("server SMTP spento")
        self.sent.append(email)
        return SendResult(email["Message-ID"])


@pytest.fixture
def service(tmp_path, monkeypatch):
    path = tmp_path / "servizio.yaml"
    path.write_text("avvisi:\n  destinatario: admin@sollecito.example\n"
                    "  via_azienda: lorvani\n")  # fmt: skip
    monkeypatch.setenv("SOLLECITO_SERVIZIO", str(path))
    return path


def test_email_all_amministratore_con_le_ultime_righe(service):
    email = alerts.failure_email("sollecito-giornata.service", JOURNAL, host="vm-1")
    assert email["To"] == "admin@sollecito.example"
    assert email["From"].endswith("<amministrazione@lorvani.example>")
    assert email["Subject"] == "Sollecito: sollecito-giornata.service non riuscito su vm-1"
    body = email.get_content()
    assert "giornata: passo non riuscito" in body and "passo 199" in body
    assert "passo 100" not in body  # solo le ultime righe
    assert "journalctl -u sollecito-giornata.service" in body


def test_niente_dati_personali_nell_avviso(service):
    body = alerts.failure_email("x.service", JOURNAL, host="vm-1").get_content()
    assert "rossi.example" not in body and "IT60X054" not in body
    assert "[email]" in body and "[iban]" in body


def test_trasporto_dell_azienda_in_sviluppo_mailpit(service, monkeypatch):
    monkeypatch.delenv("SOLLECITO_AMBIENTE", raising=False)
    assert isinstance(alerts.transport(alerts.settings()), SmtpSender)


def test_comando_invia_e_codici_d_uscita(service, monkeypatch):
    fake = FakeSender()
    monkeypatch.setattr(alerts, "transport", lambda s: fake)
    monkeypatch.setattr("sys.stdin", io.StringIO(JOURNAL))
    assert alerts.main(["--unita", "sollecito-giornata.service"]) == 0
    assert len(fake.sent) == 1
    monkeypatch.setattr(alerts, "transport", lambda s: FakeSender(fail=True))
    monkeypatch.setattr("sys.stdin", io.StringIO(JOURNAL))
    assert alerts.main(["--unita", "sollecito-giornata.service"]) == 1


@pytest.mark.parametrize(
    "content",
    ["", "avvisi: {}\n", "avvisi:\n  destinatario: non-un-indirizzo\n  via_azienda: lorvani\n",
     "avvisi:\n  destinatario: a@b.example\n  via_azienda: inesistente\n"],
)  # fmt: skip
def test_configurazione_mancante_o_sbagliata(tmp_path, monkeypatch, content):
    path = tmp_path / "servizio.yaml"
    path.write_text(content)
    monkeypatch.setenv("SOLLECITO_SERVIZIO", str(path))
    with pytest.raises(alerts.AlertError, match="servizio.yaml"):
        alerts.settings()


def test_file_del_servizio_nel_repository_valido(monkeypatch):
    monkeypatch.delenv("SOLLECITO_SERVIZIO", raising=False)
    s = alerts.settings()
    assert s.recipient.endswith(".example") and s.via.slug == "lorvani"
