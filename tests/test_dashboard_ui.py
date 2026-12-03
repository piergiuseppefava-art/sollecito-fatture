"""Pezzi grafici della dashboard (dashboard/ui.py): formati compatti, escape, foglio di stile."""

from datetime import date, datetime
from decimal import Decimal

import pytest

from dashboard import ui
from dashboard.common import Pending
from dashboard.views.panoramica import bucket_start, old_share, todo_items

D = Decimal


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (D("820.40"), "820 €"),
        (D("8450"), "8.450 €"),
        (D("74446.79"), "74 mila €"),
        (D("743389.40"), "743 mila €"),
        (D("999600"), "1,00 mln €"),  # 1.000 mila diventa milioni
        (D("3320180.74"), "3,32 mln €"),
        (D("-15000"), "-15 mila €"),
    ],
)
def test_importi_compatti(value, text):
    assert ui.short_eur(value) == text


def test_importi_nei_riquadri_e_in_parole():
    assert ui.money(D("743389.40")) == ("743.389", "€")
    assert ui.money(D("3320180.74")) == ("3,32", "mln €")
    assert ui.short_eur(D("743389.40"), word=True) == "743 mila euro"
    assert ui.num(D("80.65"), 1) == "80,7"  # arrotondamento commerciale, mai float
    assert ui.num(1234567) == "1.234.567"


def test_date_e_saluto():
    assert ui.long_date(date(2026, 9, 7)) == "lunedì 7 settembre 2026"
    assert ui.greeting(datetime(2026, 9, 7, 9)) == "Buongiorno."
    assert ui.greeting(datetime(2026, 9, 7, 15)) == "Buon pomeriggio."


def test_testo_esterno_sempre_come_testo():
    """Nomi dei clienti e note vengono da file esterni: nel HTML restano testo."""
    evil = '<script>alert(1)</script> "Rossi" & Figli'
    html = ui.ranking_html([(evil, "<b>C1</b>", D("100"), 5)])
    assert "<script>" not in html and "<b>C1" not in html
    assert "&lt;script&gt;" in html and "&amp; Figli" in html
    card = ui.kpis_html([ui.Kpi("Scaduto", "1", help='a" onmouseover="x', note="<i>n</i>")])
    assert 'onmouseover="x' not in card and "<i>n" not in card
    assert "<img" not in ui.company_html("<img src=x>")
    assert "<u>" not in ui.header_html("<u>a</u>", "<u>b</u>", "<u>c</u>")


def test_barre_proporzionali():
    html = ui.bars_html([("1-30 giorni", D("200")), ("oltre 90 giorni", D("50"))])
    assert "width:100.0%" in html and "width:25.0%" in html
    assert ui.bars_html([("1-30 giorni", D("0"))]).count("width:0%") == 1


def test_foglio_di_stile_senza_segno_di_minore():
    """DOMPurify scarta un <style> che contiene «<» seguito da una lettera: niente stile."""
    assert "<" not in ui.STYLE.read_text(encoding="utf-8")


def test_quota_oltre_60_giorni():
    class Stub:
        overdue = D("1000")
        buckets = {"1-30": D("500"), "31-60": D("200"), "61-90": D("200"), "oltre_90": D("100"),
                   "senza_scadenza": D("0")}  # fmt: skip

    assert bucket_start("31-60") == 31 and bucket_start("oltre_90") == 91
    assert old_share(Stub) == D("0.3")
    Stub.buckets = {"1-45": D("600"), "oltre_45": D("400")}  # fasce senza il confine dei 60
    assert old_share(Stub) is None


def test_cose_da_fare():
    items = todo_items(Pending(statements=2, approvals=1, reconciliation=0, replies=3,
                               anomalies=9))  # fmt: skip
    assert [(t.strong, t.tone) for t in items] == [
        ("2 estratti conto", "warn"), ("Coda di riconciliazione vuota", "ok"),
        ("1 azione", "warn"), ("3 risposte", "warn"),
    ]  # fmt: skip
