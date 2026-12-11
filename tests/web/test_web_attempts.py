"""Limiti degli accessi sbagliati, nel database (`web/attempts.py`).

Condivisi da tutti i processi del server, senza attese dentro la richiesta: per IP un blocco
progressivo, per email solo un ritardo breve (chi conosce l'email di un utente non può
chiuderlo fuori), righe vecchie cancellate, chiavi salvate solo come impronta.
"""

from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.models import LoginAttempt
from tests.web.test_web import PASSWORD, cfg, client, login, tenant, user  # noqa: F401
from web import attempts, auth

EMAIL = "giulia.ferri@lorvani.example"


@pytest.fixture
def clock(monkeypatch):
    """Orologio fermo, che il test sposta avanti."""
    state = {"at": attempts.now()}
    monkeypatch.setattr(attempts, "now", lambda: state["at"])

    def forward(seconds: float) -> None:
        state["at"] += timedelta(seconds=seconds)

    return forward


def test_email_ritardo_breve_non_blocco(client, session, user, clock):  # noqa: F811
    """Qualcuno, da un altro indirizzo, sbaglia apposta la password di Giulia."""
    for _ in range(attempts.FREE):
        attempts.record_failure(session, ["ip:203.0.113.9", f"email:{EMAIL}"])
    r = login(client)  # anche con la password giusta, subito no
    assert "Riprova tra 5 secondi" in r.text and auth.COOKIE not in r.cookies
    clock(6)  # pochi secondi dopo il proprietario entra (prima: 15 minuti)
    r = login(client)
    assert r.status_code == 303 and auth.COOKIE in r.cookies


def test_email_il_ritardo_raddoppia_fino_a_un_minuto(session, clock):
    keys = [f"email:{EMAIL}"]
    for _ in range(attempts.FREE - 1):  # i primi errori: nessuna conseguenza
        attempts.record_failure(session, keys)
        assert attempts.wait_seconds(session, keys) == 0
    for pause in (5, 10, 20, 40, 60, 60):  # dal quinto: il doppio a ogni errore, fino a 60
        attempts.record_failure(session, keys)
        assert attempts.wait_seconds(session, keys) == pause
        clock(pause)


def test_ip_blocco_progressivo(client, user, clock):  # noqa: F811
    """Email diverse dallo stesso indirizzo: conta l'IP."""
    for i in range(attempts.FREE):
        login(client, email=f"prova{i}@altro.example", password="sbagliata-davvero")
    assert "Riprova tra 30 secondi" in login(client).text
    clock(31)
    login(client, email="altra@altro.example", password="sbagliata-davvero")
    assert "Riprova tra 60 secondi" in login(client).text


def test_righe_vecchie_cancellate_e_chiavi_solo_come_impronta(session, clock):
    attempts.record_failure(session, ["ip:10.0.0.1", "email:x@y.example"])
    hashes = set(session.scalars(select(LoginAttempt.key_hash)))
    assert len(hashes) == 2 and all(len(h) == 64 for h in hashes)
    assert not any("10.0.0.1" in h or "x@y" in h for h in hashes)
    clock(2 * 3600)
    attempts.record_failure(session, ["ip:10.0.0.2"])
    assert session.scalar(select(func.count(LoginAttempt.id))) == 1


def test_richieste_in_parallelo_si_vedono_a_vicenda(session, clock):
    """Ogni richiesta prenota il suo tentativo prima di contare quelli degli altri: sei
    richieste partite insieme, senza errori precedenti, non passano tutte il controllo
    (prima tutte e sei avrebbero provato la password)."""
    keys = ["ip:198.51.100.7", f"email:{EMAIL}"]
    together = [attempts.reserve(session, keys) for _ in range(attempts.FREE + 1)]
    assert all(attempts.wait_seconds(session, keys, exclude=mine) > 0 for mine in together)
    few = ["ip:198.51.100.8"]
    three = [attempts.reserve(session, few) for _ in range(3)]
    assert all(attempts.wait_seconds(session, few, exclude=mine) == 0 for mine in three)


def test_accesso_riuscito_non_lascia_errori(client, session, user):  # noqa: F811
    assert login(client).status_code == 303
    assert session.scalar(select(func.count(LoginAttempt.id))) == 0


def test_respinto_per_troppi_errori_non_allunga_l_attesa(client, session, user, clock):  # noqa: F811
    for _ in range(attempts.FREE):
        login(client, password="sbagliata-davvero")
    before = session.scalar(select(func.count(LoginAttempt.id)))
    assert "Riprova tra" in login(client).text
    assert session.scalar(select(func.count(LoginAttempt.id))) == before


def test_messaggio():
    assert attempts.message(1) == "Troppi tentativi sbagliati. Riprova tra 1 secondo."
    assert attempts.message(900) == "Troppi tentativi sbagliati. Riprova tra 15 minuti."
