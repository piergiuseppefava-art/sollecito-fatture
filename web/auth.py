"""Accesso all'interfaccia web: password, sessioni, protezione dei moduli (CSRF).

- Password: impronta scrypt della libreria standard (`scrypt$n$r$p$sale$impronta`).
- Sessione: codice casuale nel cookie (HttpOnly, SameSite=Lax, Secure in produzione); nel
  database solo la sua impronta SHA-256. Scade dopo `SESSION_HOURS` ore.
- CSRF: ogni sessione ha un suo codice, da rimandare con ogni POST (campo `csrf` o
  intestazione `X-CSRF-Token`, che htmx aggiunge da solo).
"""

import base64
import hashlib
import hmac
import os
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.db import bind_tenant
from app.models import Event, Tenant, User, WebSession
from app.models.enums import ActorType, UserRole

COOKIE = "sollecito_sessione"
SESSION_HOURS = 12
MIN_PASSWORD = 10
SCRYPT = {"n": 2**14, "r": 8, "p": 1}

ROLE_LABELS = {
    UserRole.ADMIN: "Amministratore",
    UserRole.OPERATOR: "Ufficio crediti",
    UserRole.VIEWER: "Sola lettura",
}


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def hash_password(password: str) -> str:
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"la password deve avere almeno {MIN_PASSWORD} caratteri")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, dklen=32, **SCRYPT)
    return f"scrypt${SCRYPT['n']}${SCRYPT['r']}${SCRYPT['p']}${_b64(salt)}${_b64(digest)}"


def check_password(password: str, stored: str) -> bool:
    try:
        kind, n, r, p, salt, digest = stored.split("$")
    except ValueError:
        return False
    if kind != "scrypt":
        return False
    expected = base64.b64decode(digest)
    actual = hashlib.scrypt(
        password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
        dklen=len(expected),
    )  # fmt: skip
    return hmac.compare_digest(actual, expected)


# Impronta di una password inesistente: chi prova un'email sconosciuta aspetta quanto chi
# sbaglia la password (non si scopre quali email esistono dal tempo di risposta).
_DUMMY = hash_password("x" * MIN_PASSWORD)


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
        check_password(password, _DUMMY)
        return None
    if not check_password(password, user.password_hash):
        _event(db, user, "accesso_rifiutato", "password sbagliata")
        return None
    return user


def open_session(db: Session, user: User) -> str:
    """Apre una sessione e restituisce il codice da mettere nel cookie."""
    token = secrets.token_urlsafe(32)
    db.add(WebSession(tenant_id=user.tenant_id, user_id=user.id, token_hash=_token_hash(token),
                      csrf_token=secrets.token_urlsafe(32),
                      expires_at=now() + timedelta(hours=SESSION_HOURS)))  # fmt: skip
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
    if ws is None or ws.expires_at < now():
        return None
    user = db.scalar(select(User).where(User.tenant_id == ws.tenant_id, User.id == ws.user_id))
    if user is None or not user.active:
        return None
    tenant = db.get(Tenant, ws.tenant_id)
    bind_tenant(db, tenant.id)  # da qui la richiesta vede solo i dati della sua azienda
    return Login(user, tenant, ws)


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
    return bool(sent) and hmac.compare_digest(sent, login.session.csrf_token)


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
