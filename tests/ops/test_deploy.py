"""File di messa in servizio (blocco 3, passo 9): Dockerfile, Compose, unità systemd, journald.
Il loro funzionamento vero lo prova il job Docker della CI; qui le regole che non devono
cambiare per sbaglio."""

import re
from collections import defaultdict
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy"
SYSTEMD = DEPLOY / "systemd"


def unit(name: str) -> dict[str, list[str]]:
    """Le voci di un'unità systemd (`Sezione.Chiave` -> valori, anche ripetuti)."""
    out: dict[str, list[str]] = defaultdict(list)
    section = ""
    for raw in (SYSTEMD / name).read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("["):
            section = line.strip("[]")
            continue
        key, _, value = line.partition("=")
        out[f"{section}.{key.strip()}"].append(value.strip())
    return out


def compose() -> dict:
    return yaml.safe_load((DEPLOY / "compose.yaml").read_text())


# --- immagine --------------------------------------------------------------------------------


def test_immagine_senza_segreti_utente_non_root_e_controllo_di_salute():
    text = (ROOT / "Dockerfile").read_text()
    assert re.search(r"^USER sollecito$", text, re.M)
    assert "HEALTHCHECK" in text and "/health" in text
    assert "tzdata" in text and "postgresql-client-17" in text
    assert "SOLLECITO_LOG=json" in text
    assert ".env" not in text
    for line in re.findall(r"^ENV .+$", text, re.M):
        assert not re.search(r"KEY|PASSWORD|TOKEN|SECRET|DATABASE_URL", line), line


# --- compose ---------------------------------------------------------------------------------


def mounts(service: dict) -> list[str]:
    return [v if isinstance(v, str) else f"{v['source']}:{v['target']}"
            for v in service.get("volumes", [])]  # fmt: skip


def test_il_server_web_non_riceve_i_segreti_del_proprietario():
    s = compose()["services"]
    owner, app = "segreti/proprietario", "segreti/app"
    assert not any(owner in m for m in mounts(s["web"]))
    assert any(app in m and m.endswith(":/run/secrets:ro") for m in mounts(s["web"]))
    assert not any(owner in m for m in mounts(s["giornata"]))  # la giornata è l'utente dell'app
    for name in ("migrate", "backup"):
        assert any(owner in m and m.endswith(":/run/secrets:ro") for m in mounts(s[name])), name


def test_servizi_log_porte_e_ordine_di_avvio():
    c = compose()
    s = c["services"]
    assert {"db", "migrate", "web", "giornata", "backup", "avviso"} <= set(s)
    assert "ports" not in s["db"]  # il database non si vede da fuori
    assert s["web"]["ports"] == ["127.0.0.1:8000:8000"]  # davanti c'è il proxy HTTPS
    assert s["web"]["depends_on"]["migrate"]["condition"] == "service_completed_successfully"
    assert s["migrate"]["depends_on"]["db"]["condition"] == "service_healthy"
    for name in ("db", "web"):
        assert s[name]["restart"] == "unless-stopped"
    for name in ("giornata", "backup", "avviso"):
        assert s[name]["profiles"] == ["attivita"]  # solo dai timer, mai con `up`
    for name, service in s.items():
        logging = service.get("logging") or c["x-log"]
        assert logging["driver"] == "journald", name
    assert any(m.endswith(":/app/config/tenants:ro") for m in mounts(s["web"]))


# --- systemd ---------------------------------------------------------------------------------


def test_giornata_alle_8_e_alle_15_ora_di_roma():
    t = unit("sollecito-giornata.timer")
    assert t["Timer.OnCalendar"] == ["*-*-* 08:00:00 Europe/Rome", "*-*-* 15:00:00 Europe/Rome"]
    assert t["Timer.Persistent"] == ["true"]
    s = unit("sollecito-giornata.service")
    assert s["Service.Type"] == ["oneshot"]
    assert s["Service.SuccessExitStatus"] == ["75"]  # già in corso: non è un errore
    assert s["Unit.OnFailure"] == ["sollecito-avviso@%n.service"]
    assert "run --rm -T giornata" in s["Service.ExecStart"][0]


def test_nessun_timer_nell_ora_del_cambio_dell_ora():
    """Tra le 2 e le 3 di Roma: a marzo quell'ora non esiste (systemd salta al giorno dopo),
    a ottobre c'è due volte."""
    for name in ("sollecito-giornata.timer", "sollecito-backup.timer"):
        for spec in unit(name)["Timer.OnCalendar"]:
            assert not re.search(r" 02:\d\d:\d\d ", spec), (name, spec)


def test_backup_alle_3_30_con_avviso():
    t = unit("sollecito-backup.timer")
    assert t["Timer.OnCalendar"] == ["*-*-* 03:30:00 Europe/Rome"]
    assert t["Timer.Persistent"] == ["true"]
    s = unit("sollecito-backup.service")
    assert s["Unit.OnFailure"] == ["sollecito-avviso@%n.service"]
    assert "run --rm -T backup" in s["Service.ExecStart"][0]


def test_avviso_con_le_ultime_righe_del_servizio_fallito():
    s = unit("sollecito-avviso@.service")
    command = s["Service.ExecStart"][0]
    assert "journalctl -u %i" in command and "-o cat" in command
    assert "run --rm -T avviso" in command and "--unita %i" in command
    assert "Unit.OnFailure" not in s  # un avviso fallito non ne lancia un altro


def test_registro_tenuto_30_giorni():
    conf = (DEPLOY / "journald" / "sollecito.conf").read_text()
    assert "MaxRetentionSec=30day" in conf


def test_guida_alla_messa_in_servizio():
    text = (ROOT / "docs" / "DEPLOY.md").read_text()
    for needed in ("non importa file", "pg_try_advisory_lock", "pgbouncer", "/ready",
                   "ripristina", "journalctl", "uid 10001", "send_window"):  # fmt: skip
        assert needed in text, needed
