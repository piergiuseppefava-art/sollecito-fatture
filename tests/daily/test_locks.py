"""Blocco esclusivo per azienda (pg_try_advisory_lock): due giornate insieme, una sola lavora."""

import threading
from dataclasses import replace
from datetime import date

import pytest
from sqlalchemy import delete, text
from sqlalchemy.orm import Session

from app import daily, locks
from app.config import load_tenant_config
from app.models import Tenant

DAY = date(2026, 5, 11)


def held(engine, tenant_id: int) -> int:
    """Blocchi della giornata ancora presi su questa azienda, da qualunque connessione."""
    with engine.connect() as conn:
        return conn.scalar(text(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' "
            "AND classid = :ns AND objid = :id AND granted"),
            {"ns": locks.NAMESPACE, "id": tenant_id})  # fmt: skip


def test_preso_una_volta_sola_e_liberato_anche_col_pool(engine):
    with locks.tenant_lock(engine, 101) as first:
        assert first is True
        with locks.tenant_lock(engine, 101) as second:
            assert second is False
        with locks.tenant_lock(engine, 102) as other:
            assert other is True  # un'altra azienda lavora
        assert held(engine, 101) == 1
    # La connessione torna nel pool senza chiudersi: il blocco di sessione resterebbe se
    # non lo liberasse pg_advisory_unlock.
    assert held(engine, 101) == 0
    with locks.tenant_lock(engine, 101) as again:
        assert again is True


def test_liberato_anche_se_il_lavoro_fallisce(engine):
    with pytest.raises(RuntimeError), locks.tenant_lock(engine, 103):
        raise RuntimeError("passo rotto")
    assert held(engine, 103) == 0


@pytest.fixture
def tenants(engine):
    """Due aziende salvate davvero: le giornate in parallelo usano connessioni loro."""
    base = load_tenant_config("lorvani")
    with Session(engine) as s:
        rows = [Tenant(slug=f"blocco-{n}", legal_name=f"Blocco {n}", vat_number=f"9900000000{n}")
                for n in (1, 2)]  # fmt: skip
        s.add_all(rows)
        s.commit()
        cfgs = [replace(base, slug=t.slug) for t in rows]
    try:
        yield cfgs
    finally:
        with Session(engine) as s:
            s.execute(delete(Tenant).where(Tenant.slug.in_([c.slug for c in cfgs])))
            s.commit()


def test_due_giornate_lanciate_insieme_una_sola_lavora(engine, tenants):
    cfg = tenants[0]
    start = threading.Barrier(2)
    inside = threading.Event()
    release = threading.Event()
    results: list[daily.TenantDay] = []

    def slow(*args):
        inside.set()
        assert release.wait(20)

    def launch():
        start.wait()
        results.extend(daily.run([cfg], DAY, session_factory=lambda: Session(engine),
                                 steps=[("Lento", slow)], lock_bind=engine))  # fmt: skip
        if results[-1].busy:
            release.set()  # l'altra può finire: questa ha già rinunciato

    threads = [threading.Thread(target=launch) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert inside.is_set()
    busy = [r for r in results if r.busy]
    done = [r for r in results if not r.busy]
    assert len(busy) == 1 and len(done) == 1
    assert done[0].ok and [s.name for s in done[0].steps] == ["Lento"]
    assert busy[0].steps == [] and busy[0].ok
    assert "giornata già in corso" in "\n".join(busy[0].lines())


def test_aziende_diverse_lavorano_insieme(engine, tenants):
    inside = threading.Event()
    release = threading.Event()

    def slow(*args):
        inside.set()
        assert release.wait(20)

    first: list[daily.TenantDay] = []
    t = threading.Thread(target=lambda: first.extend(daily.run(
        [tenants[0]], DAY, session_factory=lambda: Session(engine), steps=[("Lento", slow)],
        lock_bind=engine)))  # fmt: skip
    t.start()
    assert inside.wait(20)
    try:
        (other,) = daily.run([tenants[1]], DAY, session_factory=lambda: Session(engine),
                             steps=[("Veloce", lambda *a: None)], lock_bind=engine)  # fmt: skip
        assert not other.busy and [s.name for s in other.steps] == ["Veloce"]
        (same,) = daily.run([tenants[0]], DAY, session_factory=lambda: Session(engine),
                            steps=[("Veloce", lambda *a: None)], lock_bind=engine)  # fmt: skip
        assert same.busy
    finally:
        release.set()
        t.join(30)
    assert not first[0].busy and first[0].ok


def test_giornata_occupata_esce_con_75(monkeypatch):
    busy = daily.TenantDay("a", DAY, busy=True)
    failed = daily.TenantDay("b", DAY, error="rotta")
    monkeypatch.setattr(daily, "run", lambda slugs, day, tools=None: [busy])
    assert daily.main(["--tenant", "a"]) == daily.EXIT_BUSY == 75
    monkeypatch.setattr(daily, "run", lambda slugs, day, tools=None: [busy, failed])
    assert daily.main(["--tenant", "a", "--tenant", "b"]) == 1  # l'errore conta di più
