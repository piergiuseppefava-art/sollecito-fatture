"""Accesso all'interfaccia web: password, sessioni, protezione dei moduli (CSRF).

- Password: impronta scrypt della libreria standard (`scrypt$n$r$p$sale$impronta`), con il
  costo raccomandato da OWASP (N=2^17: circa 128 MB e un quarto di secondo per impronta). Al
  massimo `SCRYPT_AT_ONCE` impronte insieme, per non esaurire la memoria di un server piccolo;
  un'impronta con un costo diverso da quello attuale si rifà al primo accesso riuscito.
- Sessione: codice casuale nel cookie (HttpOnly, SameSite=Lax, Secure in produzione); nel
  database solo la sua impronta SHA-256. Scade dopo `SESSION_HOURS` ore, o prima se resta
  ferma più di `IDLE_MINUTES` minuti. L'ultimo uso (`last_seen_at`) si scrive al massimo una
  volta ogni `SEEN_EVERY_MINUTES` per sessione, non a ogni richiesta: l'inattività si misura
  quindi con quella precisione (una sessione può chiudersi fino a 5 minuti prima).
- CSRF: ogni sessione ha un suo codice, da rimandare con ogni POST (campo `csrf` o
  intestazione `X-CSRF-Token`, che htmx aggiunge da solo).
"""

import base64
import hashlib
import hmac
import os
import secrets
import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.db import bind_tenant
from app.models import Event, Tenant, User, WebSession
from app.models.enums import ActorType, UserRole

COOKIE = "sollecito_sessione"
SESSION_HOURS = 12
IDLE_MINUTES = 30
SEEN_EVERY_MINUTES = 5
MIN_PASSWORD = 10
# Costo di scrypt (i test lo abbassano: tests/conftest.py). Memoria: 128 * n * r * p byte.
SCRYPT = {"n": 2**17, "r": 8, "p": 1}
MAX_N = 2**18  # un'impronta salvata con un costo più alto non si calcola (memoria)
SCRYPT_AT_ONCE = threading.BoundedSemaphore(2)

ROLE_LABELS = {
    UserRole.ADMIN: "Amministratore",
    UserRole.OPERATOR: "Ufficio crediti",
    UserRole.VIEWER: "Sola lettura",
}


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int, dklen: int) -> bytes:
    # maxmem: il limite predefinito (32 MB) non basta per N=2^17; il doppio del necessario.
    with SCRYPT_AT_ONCE:
        return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, dklen=dklen,
                              maxmem=2 * 128 * n * r * p)  # fmt: skip


def _hash(password: str) -> str:
    salt = secrets.token_bytes(16)
    n, r, p = SCRYPT["n"], SCRYPT["r"], SCRYPT["p"]
    digest = _scrypt(password, salt, n, r, p, 32)
    return f"scrypt${n}${r}${p}${_b64(salt)}${_b64(digest)}"


def hash_password(password: str) -> str:
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"la password deve avere almeno {MIN_PASSWORD} caratteri")
    return _hash(password)


def check_password(password: str, stored: str) -> bool:
    try:
        kind, n_text, r_text, p_text, salt, digest = stored.split("$")
        n, r, p = int(n_text), int(r_text), int(p_text)
    except ValueError:
        return False
    if kind != "scrypt" or n > MAX_N or r > 16 or p > 4:
        return False
    expected = base64.b64decode(digest)
    actual = _scrypt(password, base64.b64decode(salt), n, r, p, len(expected))
    return hmac.compare_digest(actual, expected)


def needs_rehash(stored: str) -> bool:
    """L'impronta è stata fatta con un costo diverso da quello attuale."""
    return stored.split("$")[1:4] != [str(SCRYPT[k]) for k in ("n", "r", "p")]


# Impronta di una password inesistente, con il costo attuale: chi prova un'email sconosciuta
# aspetta quanto chi sbaglia la password (non si scopre quali email esistono dal tempo).
_DUMMIES: dict[tuple[int, int, int], str] = {}


def _dummy() -> str:
    key = (SCRYPT["n"], SCRYPT["r"], SCRYPT["p"])
    if key not in _DUMMIES:
        _DUMMIES[key] = _hash("x" * MIN_PASSWORD)
    return _DUMMIES[key]


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def secure_cookies() -> bool:
    return os.environ.get("SOLLECITO_AMBIENTE") == "produzione"


def now() -> datetime:
    return datetime.now(UTC)


@dataclass
class Login:
    user: User
    tenant: Tenant
    session: WebSession

    @property
    def role_label(self) -> str:
        return ROLE_LABELS.get(UserRole(self.user.role), self.user.role)

    @property
    def can_act(self) -> bool:
        return self.user.role != UserRole.VIEWER

    @property
    def initials(self) -> str:
        parts = [p for p in self.user.full_name.split() if p]
        return "".join(p[0] for p in parts[:2]).upper() or "?"


def _event(db: Session, user: User, kind: str, reason: str | None = None) -> None:
    bind_tenant(db, user.tenant_id)
    db.add(Event(tenant_id=user.tenant_id, actor_type=ActorType.USER, actor=user.full_name,
                 event_type=kind, entity_type="user", entity_id=user.id,
                 reason=reason))  # fmt: skip


def authenticate(db: Session, email: str, password: str) -> User | None:
    user = db.scalar(select(User).where(User.email == email.strip().lower()))
    if user is None or not user.active:
        check_password(password, _dummy())
        return None
    if not check_password(password, user.password_hash):
        _event(db, user, "accesso_rifiutato", "password sbagliata")
        return None
    if needs_rehash(user.password_hash):  # costo cambiato: nuova impronta, stessa password
        user.password_hash = _hash(password)
    return user


def open_session(db: Session, user: User) -> str:
    """Apre una sessione e restituisce il codice da mettere nel cookie."""
    token = secrets.token_urlsafe(32)
    db.add(WebSession(tenant_id=user.tenant_id, user_id=user.id, token_hash=_token_hash(token),
                      csrf_token=secrets.token_urlsafe(32),
                      expires_at=now() + timedelta(hours=SESSION_HOURS),
                      last_seen_at=now()))  # fmt: skip
    user.last_login_at = now()
    # Le sessioni scadute dello stesso utente non servono più.
    db.execute(delete(WebSession).where(WebSession.user_id == user.id,
                                        WebSession.expires_at < now()))  # fmt: skip
    _event(db, user, "accesso")
    return token


def current(db: Session, token: str | None) -> Login | None:
    """La sessione del cookie, se valida e l'utente è ancora attivo."""
    if not token:
        return None
    ws = db.scalar(select(WebSession).where(WebSession.token_hash == _token_hash(token)))
    at = now()
    if ws is None or ws.expires_at < at or ws.last_seen_at < at - timedelta(minutes=IDLE_MINUTES):
        return None
    if ws.last_seen_at < at - timedelta(minutes=SEEN_EVERY_MINUTES):
        _seen(db, ws.id, at)  # dopo il commit, ws.tenant_id qui sotto la ricarica (nel thread)
    user = db.scalar(select(User).where(User.tenant_id == ws.tenant_id, User.id == ws.user_id))
    if user is None or not user.active:
        return None
    tenant = db.get_one(Tenant, ws.tenant_id)  # c'è sempre: chiave esterna
    bind_tenant(db, tenant.id)  # da qui la richiesta vede solo i dati della sua azienda
    return Login(user, tenant, ws)


def _seen(db: Session, session_id: int, at: datetime) -> None:
    """Segna l'uso della sessione e lo salva subito (le pagine in sola lettura non fanno
    commit). La condizione nell'UPDATE fa scrivere una richiesta sola anche se ne arrivano
    più insieme."""
    stale = at - timedelta(minutes=SEEN_EVERY_MINUTES)
    db.execute(update(WebSession).where(WebSession.id == session_id,
                                        WebSession.last_seen_at < stale)
               .values(last_seen_at=at).execution_options(synchronize_session="fetch"))  # fmt: skip
    db.commit()


def close_session(db: Session, token: str | None) -> None:
    if not token:
        return
    ws = db.scalar(select(WebSession).where(WebSession.token_hash == _token_hash(token)))
    if ws is not None:
        user = db.get(User, ws.user_id)
        db.delete(ws)
        if user is not None:
            _event(db, user, "uscita")


def csrf_ok(login: Login, sent: str | None) -> bool:
    if not sent:
        return False
    return hmac.compare_digest(sent, login.session.csrf_token)


class WrongPassword(ValueError):
    """La password attuale non è quella giusta (conta tra i tentativi sbagliati)."""


def change_password(db: Session, login: Login, current_password: str, new: str,
                    repeat: str) -> None:  # fmt: skip
    """Dall'interfaccia: serve la password attuale; le altre sessioni dell'utente si chiudono."""
    user = login.user
    if not check_password(current_password, user.password_hash):
        _event(db, user, "password_rifiutata", "password attuale sbagliata")
        raise WrongPassword("la password attuale non è giusta")
    if new != repeat:
        raise ValueError("le due password nuove non coincidono")
    if new == current_password:
        raise ValueError("la password nuova è uguale a quella attuale")
    user.password_hash = hash_password(new)  # controlla la lunghezza minima
    db.execute(delete(WebSession).where(WebSession.user_id == user.id,
                                        WebSession.id != login.session.id))  # fmt: skip
    _event(db, user, "password_cambiata")


def add_user(db: Session, tenant: Tenant, email: str, full_name: str, role: str,
             password: str) -> User:  # fmt: skip
    email = email.strip().lower()
    if db.scalar(select(User).where(User.email == email)):
        raise ValueError(f"esiste già un utente {email}")
    user = User(tenant_id=tenant.id, email=email, full_name=full_name.strip(),
                role=UserRole(role), password_hash=hash_password(password))  # fmt: skip
    db.add(user)
    db.flush()
    _event(db, user, "utente_creato", f"ruolo {role}")
    return user
