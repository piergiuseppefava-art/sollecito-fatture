"""Interfaccia web, passo 1: accesso, sessioni, CSRF, impaginazione, ricerca e notifiche."""

import io
import re
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api import main as api
from app.config import load_tenant_config, sync_tenant
from app.models import Event, ImportIssue, User, WebSession
from web import attempts, auth, cli
from web import context as web_context
from web import main as web

PASSWORD = "una-password-lunga"


@pytest.fixture
def cfg():
    return load_tenant_config("lorvani")


@pytest.fixture
def tenant(session, cfg, make):
    t = sync_tenant(session, cfg)
    make.statements_up_to_date(cfg, t)
    return t


@pytest.fixture
def user(session, tenant):
    return auth.add_user(session, tenant, "Giulia.Ferri@Lorvani.example", "Giulia Ferri",
                         "operator", PASSWORD)  # fmt: skip


@pytest.fixture
def client(session, monkeypatch):
    def test_db():
        yield session

    monkeypatch.setenv("SOLLECITO_OGGI", "2026-05-11")
    api.app.dependency_overrides[web_context.db] = test_db
    try:
        yield TestClient(api.app, follow_redirects=False)
    finally:
        api.app.dependency_overrides.clear()


def login(client, email="giulia.ferri@lorvani.example", password=PASSWORD):
    return client.post("/accedi", data={"email": email, "password": password, "dopo": "/"})


def csrf_of(session) -> str:
    return session.scalars(select(WebSession)).one().csrf_token


# --- password e sessioni --------------------------------------------------------------------


def test_password_impronta_e_controllo():
    stored = auth.hash_password(PASSWORD)
    assert stored.startswith("scrypt$") and PASSWORD not in stored
    assert auth.check_password(PASSWORD, stored)
    assert not auth.check_password(PASSWORD + "x", stored)
    assert not auth.check_password(PASSWORD, "rotto")
    with pytest.raises(ValueError, match="almeno"):
        auth.hash_password("corta")


def test_senza_accesso_si_va_alla_pagina_di_accesso(client):
    r = client.get("/fatture")
    assert r.status_code == 303 and r.headers["location"] == "/accedi?dopo=/fatture"
    r = client.get("/notifiche", headers={"HX-Request": "true"})
    assert r.status_code == 204 and r.headers["HX-Redirect"].startswith("/accedi")
    assert client.get("/accedi").status_code == 200


def test_accesso_riuscito(client, session, user):
    r = login(client, email="  GIULIA.FERRI@lorvani.example ")
    assert r.status_code == 303 and r.headers["location"] == "/"
    token = r.cookies.get(auth.COOKIE)
    ws = session.scalars(select(WebSession)).one()
    assert token and ws.token_hash != token and len(ws.token_hash) == 64  # solo l'impronta
    assert "httponly" in r.headers["set-cookie"].lower()
    assert "samesite=lax" in r.headers["set-cookie"].lower()
    page = client.get("/")
    assert page.status_code == 200
    assert "Giulia Ferri" in page.text and "Ufficio crediti" in page.text
    assert "Officine Metalliche Lorvani" in page.text
    for label in ("Dashboard", "Fatture", "Scadenzario", "Solleciti", "Clienti", "Incassi",
                  "Report e statistiche", "Automazioni", "Impostazioni"):  # fmt: skip
        assert label in page.text
    assert "11/05/2026" in page.text  # data di lavoro
    assert session.scalar(select(Event).where(Event.event_type == "accesso")) is not None


def test_accesso_rifiutato(client, session, user):
    r = login(client, password="sbagliata-davvero")
    assert r.status_code == 200 and "Email o password non corrette" in r.text
    assert auth.COOKIE not in r.cookies
    assert session.scalar(select(Event).where(Event.event_type == "accesso_rifiutato"))
    r = login(client, email="nessuno@lorvani.example")
    assert "Email o password non corrette" in r.text  # stesso messaggio: non dice chi esiste


def test_troppi_tentativi(client, user):
    for _ in range(attempts.FREE):
        login(client, password="sbagliata-davvero")
    r = login(client)  # anche con la password giusta, per un po' no
    assert "Troppi tentativi" in r.text and auth.COOKIE not in r.cookies


def test_sessione_attiva_resta_valida_e_si_aggiorna(client, session, user):
    login(client)
    ws = session.scalars(select(WebSession)).one()
    ws.last_seen_at = auth.now() - timedelta(minutes=29)
    session.flush()
    assert client.get("/").status_code == 200
    session.refresh(ws)
    assert auth.now() - ws.last_seen_at < timedelta(minutes=1)  # aggiornata ora


def test_dopo_l_aggiornamento_la_sessione_resta_caricata(client, session, user):
    """Dopo il commit dell'ultimo uso nulla resta da rileggere: il controllo CSRF, che è
    async, non deve fare query al database nel ciclo degli eventi. (Protezione: oggi la
    ricarica la lettura di ws.tenant_id subito dopo, in auth.current.)"""
    from sqlalchemy import inspect

    login(client)
    ws = session.scalars(select(WebSession)).one()
    ws.last_seen_at = auth.now() - timedelta(minutes=10)
    session.flush()
    token = client.cookies.get(auth.COOKIE)
    found = auth.current(session, token)
    assert found is not None and not inspect(found.session).expired_attributes
    assert found.session.csrf_token


def test_sessione_ferma_da_31_minuti_rifiutata(client, session, user):
    """Ferma da più di IDLE_MINUTES: non vale più, anche se mancano ore alla scadenza."""
    login(client)
    ws = session.scalars(select(WebSession)).one()
    assert ws.expires_at - auth.now() > timedelta(hours=11)
    ws.last_seen_at = auth.now() - timedelta(minutes=auth.IDLE_MINUTES + 1)
    session.flush()
    assert client.get("/").status_code == 303


def test_nessuna_scrittura_se_l_ultimo_aggiornamento_e_recente(client, session, user):
    from sqlalchemy import event

    login(client)
    ws = session.scalars(select(WebSession)).one()
    recent = auth.now() - timedelta(minutes=2)
    ws.last_seen_at = recent
    session.flush()
    updates = []

    def spy(conn, cursor, statement, *args):
        if statement.lstrip().upper().startswith("UPDATE WEB_SESSIONS"):
            updates.append(statement)

    event.listen(session.bind, "before_cursor_execute", spy)
    try:
        for _ in range(3):
            assert client.get("/").status_code == 200
    finally:
        event.remove(session.bind, "before_cursor_execute", spy)
    session.refresh(ws)
    assert updates == [] and ws.last_seen_at == recent


def test_utente_disattivato_o_sessione_scaduta(client, session, user):
    login(client)
    assert client.get("/").status_code == 200
    ws = session.scalars(select(WebSession)).one()
    ws.expires_at = auth.now() - timedelta(minutes=1)
    session.flush()
    assert client.get("/").status_code == 303
    ws.expires_at = auth.now() + timedelta(hours=1)
    user.active = False
    session.flush()
    assert client.get("/").status_code == 303
    client.cookies.clear()
    assert auth.COOKIE not in login(client).cookies


def test_uscita_richiede_il_codice_csrf(client, session, user):
    login(client)
    assert client.post("/esci").status_code == 403
    assert client.post("/esci", data={"csrf": "altro"}).status_code == 403
    r = client.post("/esci", data={"csrf": csrf_of(session)})
    assert r.status_code == 303 and r.headers["location"] == "/accedi"
    assert session.scalars(select(WebSession)).all() == []
    assert client.get("/").status_code == 303


def test_post_da_un_altro_sito_rifiutato(client, session, user):
    login(client)
    token = csrf_of(session)
    r = client.post("/componenti/prova", headers={"X-CSRF-Token": token,
                                                  "Origin": "https://altro.example"})  # fmt: skip
    assert r.status_code == 403
    r = client.post("/componenti/prova", headers={"X-CSRF-Token": token,
                                                  "Origin": "http://testserver"})  # fmt: skip
    assert r.status_code == 204 and "toast" in r.headers["HX-Trigger"]


def test_sola_lettura_non_cambia_nulla(client, session, tenant):
    """Ogni POST dell'interfaccia rifiuta il ruolo di sola lettura, anche quelli aggiunti dopo."""
    auth.add_user(session, tenant, "marco@lorvani.example", "Marco", "viewer", PASSWORD)
    login(client, "marco@lorvani.example")
    headers = {"X-CSRF-Token": csrf_of(session), "Origin": "http://testserver"}
    routes = list(api.app.routes)  # le pagine sono in router inclusi: si guardano anche quelli
    routes += [
        r
        for inc in api.app.routes
        if hasattr(inc, "original_router")
        for r in inc.original_router.routes
    ]
    posts = sorted(
        {
            re.sub(r"\{[^}]+\}", "1", r.path)
            for r in routes
            if "POST" in (getattr(r, "methods", None) or ()) and not r.path.startswith("/webhooks")
        }
    )
    open_paths = web.OPEN_TO_ALL | {"/accedi"}
    checked = [p for p in posts if p not in open_paths]
    assert len(checked) > 30  # l'elenco viene davvero dall'applicazione
    for path in checked:
        r = client.post(path, headers=headers, data={"csrf": headers["X-CSRF-Token"]})
        assert r.status_code == 403, path
    assert client.post("/componenti/prova", headers=headers).status_code == 204


@pytest.mark.parametrize("target", ["//altro.example", "https://altro.example", "/\\altro", ""])
def test_dopo_l_accesso_solo_pagine_di_questo_sito(target):
    assert web.safe_next(target) == "/"


def test_dopo_l_accesso_torna_alla_pagina_chiesta(client, user):
    r = client.post("/accedi", data={"email": user.email, "password": PASSWORD,
                                     "dopo": "/clienti"})  # fmt: skip
    assert r.headers["location"] == "/clienti"


# --- pagine e intestazione -------------------------------------------------------------------


def test_pagine_del_menu_e_sicurezza(client, user):
    login(client)
    paths = ["/", "/fatture", "/scadenzario", "/solleciti", "/clienti", "/incassi", "/report",
             "/automazioni", "/impostazioni", "/componenti"]  # fmt: skip
    for path in paths:
        r = client.get(path)
        assert r.status_code == 200, path
        assert 'aria-current="page"' in r.text or path == "/componenti"
    assert client.get("/sconosciuta").status_code == 404
    assert client.get("/fatture/12").status_code == 404  # fattura che non c'è
    assert client.get("/clienti/12").status_code == 404  # cliente che non c'è
    r = client.get("/fatture")
    assert "script-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY" and r.headers["cache-control"] == "no-store"
    assert client.get("/static/css/app.css").status_code == 200
    assert client.get("/health").json() == {"stato": "ok"}  # il server dei webhook c'è ancora


def test_componenti_non_in_produzione(client, user, monkeypatch, session):
    login(client)
    token = csrf_of(session)
    monkeypatch.setenv("SOLLECITO_AMBIENTE", "produzione")
    assert client.get("/componenti").status_code == 404
    assert client.get("/componenti/pannello").status_code == 404
    r = client.post(
        "/componenti/prova", headers={"X-CSRF-Token": token, "Origin": "http://testserver"}
    )
    assert r.status_code == 404


def test_hsts_solo_in_produzione(client, monkeypatch):
    assert "strict-transport-security" not in client.get("/accedi").headers
    monkeypatch.setenv("SOLLECITO_AMBIENTE", "produzione")
    assert client.get("/accedi").headers["strict-transport-security"] == "max-age=31536000"


def test_richieste_troppo_grandi(client, user):
    """Sicurezza, punto 8: niente corpi enormi, nemmeno senza accesso (memoria del server)."""
    big = "email=a&password=" + "x" * (2 * 1024 * 1024)
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    assert client.post("/accedi", content=big, headers=headers).status_code == 413

    def chunks():  # senza Content-Length: si ferma mentre arriva
        for _ in range(3):
            yield b"x" * (512 * 1024)

    assert client.post("/accedi", content=chunks(), headers=headers).status_code == 413
    assert login(client).status_code == 303  # le richieste normali passano
    # Dove si caricano file il limite è più alto: arriva al controllo dei file.
    r = client.post("/fatture/importa", files={"file": ("a.xml", b"<x/>" * 400_000)})
    assert r.status_code != 413
    assert client.post("/fatture/importa", headers={"Content-Length": "abc"}).status_code == 413


def test_ricerca_solo_nella_propria_azienda(client, session, user, tenant, make):
    other = make.tenant()
    make.customer(other, legal_name="Rossi Altrove S.r.l.")
    mine = make.customer(tenant, legal_name="Rossi <b>Impianti</b> S.r.l.", city="Brescia")
    make.invoice(mine, "1000.00", "220.00", number="77/2026")
    make.customer(tenant, legal_name="Sconto 100% S.r.l.")
    login(client)
    r = client.get("/cerca", params={"q": "rossi"})
    assert "Rossi &lt;b&gt;Impianti&lt;/b&gt; S.r.l." in r.text and "<b>Impianti</b>" not in r.text
    assert "Altrove" not in r.text and f"/clienti/{mine.id}" in r.text
    assert "Fattura 77/2026" in client.get("/cerca", params={"q": "77/20"}).text
    # % è un carattere da cercare, non «qualsiasi cosa»
    assert "Sconto 100%" in client.get("/cerca", params={"q": "0%"}).text
    assert "Rossi" not in client.get("/cerca", params={"q": "%"}).text
    assert "Nessun cliente" in client.get("/cerca", params={"q": "zzz"}).text


def test_notifiche(client, session, user, tenant):
    session.add(ImportIssue(tenant_id=tenant.id, severity="warning", code="x",
                            message="dato strano", fingerprint="f" * 64))  # fmt: skip
    session.flush()
    login(client)
    page = client.get("/")
    count = re.search(r'aria-label="Notifiche: (\d+)"', page.text)
    assert count and int(count.group(1)) >= 1
    r = client.get("/notifiche")
    assert "Anomalie nei file importati" in r.text and "Prepara i solleciti di oggi" in r.text


# --- comando degli utenti ---------------------------------------------------------------------


def test_comando_utenti(session, tenant, monkeypatch, capsys):
    monkeypatch.setattr(cli, "get_session", lambda: session)
    monkeypatch.setattr(session, "close", lambda: None)  # la sessione resta al test
    monkeypatch.setattr("sys.stdin", io.StringIO(PASSWORD + "\n"))
    cli.main(["aggiungi", "--tenant", tenant.slug, "--email", "Marco@Lorvani.example",
              "--nome", "Marco Bianchi", "--ruolo", "viewer"])  # fmt: skip
    user = session.scalar(select(User).where(User.email == "marco@lorvani.example"))
    assert user.role == "viewer" and auth.check_password(PASSWORD, user.password_hash)
    with pytest.raises(SystemExit, match="esiste già"):
        monkeypatch.setattr("sys.stdin", io.StringIO(PASSWORD + "\n"))
        cli.main(["aggiungi", "--tenant", tenant.slug, "--email", "marco@lorvani.example",
                  "--nome", "Marco", "--ruolo", "viewer"])  # fmt: skip
    cli.main(["disattiva", "marco@lorvani.example"])
    session.refresh(user)
    assert not user.active
    cli.main(["elenco", "--tenant", tenant.slug])
    assert "disattivato" in capsys.readouterr().out
