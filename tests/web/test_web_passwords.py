"""Impronte delle password: costo OWASP (scrypt N=2^17), memoria sotto controllo, impronte
vecchie aggiornate al primo accesso riuscito.

Gli altri test usano un costo basso (`fast_passwords` in tests/conftest.py); qui si prova
anche quello vero, una volta.
"""

from app.config import load_tenant_config, sync_tenant
from web import auth

PASSWORD = "una-password-lunga"


def test_costo_vero_con_la_memoria_che_serve(monkeypatch):
    """Senza `maxmem` hashlib si ferma a 32 MB e N=2^17 (128 MB) darebbe errore."""
    monkeypatch.setitem(auth.SCRYPT, "n", 2**17)
    stored = auth.hash_password(PASSWORD)
    assert stored.startswith("scrypt$131072$8$1$")
    assert auth.check_password(PASSWORD, stored)
    assert not auth.check_password("un'altra-password", stored)


def test_impronta_vecchia_aggiornata_al_primo_accesso(session, monkeypatch):
    tenant = sync_tenant(session, load_tenant_config("lorvani"))
    monkeypatch.setitem(auth.SCRYPT, "n", 2**10)  # come prima del cambio di costo
    user = auth.add_user(session, tenant, "giulia@lorvani.example", "Giulia Ferri", "operator",
                         PASSWORD)  # fmt: skip
    old = user.password_hash
    monkeypatch.setitem(auth.SCRYPT, "n", 2**12)  # il costo di oggi
    assert auth.needs_rehash(old)
    assert auth.authenticate(session, "giulia@lorvani.example", "sbagliata-123") is None
    assert user.password_hash == old  # password sbagliata: nulla cambia
    assert auth.authenticate(session, "giulia@lorvani.example", PASSWORD) is user
    assert user.password_hash != old and not auth.needs_rehash(user.password_hash)
    assert auth.authenticate(session, "giulia@lorvani.example", PASSWORD) is user


def test_impronta_con_costo_eccessivo_rifiutata():
    """Un'impronta salvata con un costo enorme non si calcola (esaurirebbe la memoria)."""
    stored = auth.hash_password(PASSWORD).replace("scrypt$4096$", "scrypt$1048576$", 1)
    assert not auth.check_password(PASSWORD, stored)
