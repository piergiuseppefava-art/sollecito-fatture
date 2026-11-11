"""Riconciliazione, parti pure: lettura delle causali, nomi, combinazioni, risposta LLM."""

from datetime import date
from decimal import Decimal

import pytest

from app.reconciliation.combos import (
    OpenItem,
    allocate_in_order,
    per_invoice_prefixes,
    pick_unique,
    structured_combinations,
    subsets_with_sum,
)
from app.reconciliation.customers import CustomerIndex
from app.reconciliation.llm import parse_answer
from app.reconciliation.text import (
    core_name,
    find_installment_seq,
    find_month,
    find_references,
    find_variant_numbers,
    normalize_name,
    parse_riba_effect,
)

D = Decimal
INV, NC = "{n}/{year}", "NC{n}/{year}"
RIBA = r"EFF\. N\. (?P<effect>\d+) SCAD\. (?P<due>\d{2}/\d{2}/\d{4})"


def refs(text):
    return find_references(text, INV, NC)


# --- numeri nella causale ------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, invoices",
    [
        ("Saldo fattura n. 2299/2025 del 30/12/2025", ("2299/2025",)),  # la data non è una fattura
        ("FATT. 2105/2025 2137/2025", ("2105/2025", "2137/2025")),
        ("FT2105/2025", ("2105/2025",)),
        ("PAGAMENTO FATTURE VS. N. 2155/2025 - 2176/2025", ("2155/2025", "2176/2025")),
        ("EFF. N. 000701 SCAD. 04/12/2025 RIF. FT 2008/2025", ("2008/2025",)),
        ("Ritiro rottami ferrosi 01/2026", ()),  # zero iniziale: non è il formato normale
        ("Saldo FT 2025/2295", ()),  # anno impossibile
        ("fattura 2109 2025", ()),
        ("Interessi trimestre 03/2026", ()),
    ],
)
def test_numeri_di_fattura_nel_formato_normale(text, invoices):
    assert refs(text).invoices == invoices


def test_la_nota_di_credito_non_diventa_una_fattura():
    r = refs("Saldo ft 2240/2025 al netto della nota di credito NC4/2026")
    assert r.invoices == ("2240/2025",)
    assert r.credit_notes == ("NC4/2026",)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("fattura 2109 2025", (2109, 2025)),
        ("Saldo FT 2025/2295", (2295, 2025)),  # anno e numero invertiti
        ("Saldo fattura 0387 2026", (387, 2026)),
        ("fatt. 741-26", (741, 2026)),
        ("Fattura nr 741 / 26", (741, 2026)),
        ("n.741 del 15/03", (741, None)),  # la data viene tolta
        ("FT741", (741, None)),
    ],
)
def test_numeri_scritti_in_altri_formati(text, expected):
    assert expected in find_variant_numbers(text)


def test_rata_mese_ed_effetto_riba():
    assert find_installment_seq("Saldo fattura n. 12/2026 del 03/01/2026 rata 2") == 2
    assert find_installment_seq("Saldo fattura n. 12/2026") is None
    assert find_month("Saldo ns. debito fatture mese di dicembre") == (12, None)
    assert find_month("SALDO FATTURE MARZO 2026") == (3, 2026)
    assert find_month("fatture marzo e aprile") is None  # due mesi: ambiguo
    effect = parse_riba_effect("EFF. N. 000746 SCAD. 31/01/2026 BERTOLI - INSOLUTO", RIBA)
    assert (effect.effect, effect.due_date) == (746, date(2026, 1, 31))
    assert parse_riba_effect("Bonifico", RIBA) is None


# --- nomi ------------------------------------------------------------------------------------


def test_normalizzazione_dei_nomi():
    assert (
        normalize_name("Allestimenti Ravasio & Figli S.n.c.") == "ALLESTIMENTI RAVASIO & FIGLI SNC"
    )
    assert normalize_name("Constructions Métalliques Laurent S.A.S.") == (
        "CONSTRUCTIONS METALLIQUES LAURENT SAS"
    )
    assert normalize_name("Rossi S R L") == "ROSSI SRL"
    assert core_name("Trasporti Sangalli & C. S.n.c.") == "TRASPORTI SANGALLI & C"


def _index():
    customers = {
        1: "Colombo Impiantistica Lombarda S.r.l.",
        2: "Milesi & Pesenti Macchine Agricole S.p.A.",
        3: "Rossi Impianti S.r.l.",
        4: "Rossi Impianti Nord S.r.l.",
    }
    return CustomerIndex(
        {k: normalize_name(v) for k, v in customers.items()},
        {k: core_name(v) for k, v in customers.items()},
    )


def test_riconoscimento_dal_nome():
    idx = _index()
    assert idx.by_name("COLOMBO IMPIANTISTICA LOMBARDA SRL") == (1, "nome")
    # Senza forma societaria: potrebbe essere troncato (es. la holding del gruppo).
    assert idx.by_name("COLOMBO IMPIANTISTICA LOMBARDA") == (1, "nome_parziale")
    assert idx.by_name("MILESI & PESENTI MACCHINE AGRI") == (2, "nome_troncato")
    # Forma societaria diversa: un'altra società, non si riconosce.
    assert idx.by_name("COLOMBO IMPIANTISTICA LOMBARDA SPA") == (None, None)
    # Prefisso comune a due clienti: ambiguo.
    assert idx.by_name("ROSSI IMPIANTI") == (3, "nome_parziale")
    assert idx.by_name("ROSSI IMPIANT") == (None, None)  # troppo corto per il troncamento


def test_nome_senza_forma_societaria_che_puo_essere_troncato_di_un_altro_cliente():
    idx = _index()
    idx.names[5] = normalize_name("Colombo Impiantistica Lombarda Nord S.r.l.")
    idx.cores[5] = core_name("Colombo Impiantistica Lombarda Nord S.r.l.")
    assert idx.by_name("COLOMBO IMPIANTISTICA LOMBARDA") == (None, None)
    assert idx.by_name("COLOMBO IMPIANTISTICA LOMBARDA SRL") == (1, "nome")


def test_iban_di_piu_clienti_non_basta():
    idx = _index()
    idx.learn("IT60X0542811101000000123456", 1, "confirmed")
    assert idx.by_iban("IT60X0542811101000000123456") == (1, None)
    idx.learn("IT60X0542811101000000123456", 2, "suggested")
    assert idx.by_iban("IT60X0542811101000000123456")[0] is None
    ident = idx.identify("COLOMBO IMPIANTISTICA LOMBARDA SRL", "IT60X0542811101000000123456")
    assert (ident.customer_id, ident.how) == (1, "nome")


def test_iban_e_nome_in_conflitto():
    idx = _index()
    idx.learn("IT60X0542811101000000123456", 2, "confirmed")
    ident = idx.identify("COLOMBO IMPIANTISTICA LOMBARDA SRL", "IT60X0542811101000000123456")
    assert ident.customer_id is None and ident.conflict


# --- combinazioni ----------------------------------------------------------------------------


def item(iid, inv, residual, due, seq=1, issue=date(2026, 1, 10)):
    return OpenItem(iid, inv, f"{inv}/2026", issue, 1, seq, due, D(residual))


def test_rate_uguali_della_stessa_fattura_sono_equivalenti():
    a = item(1, 10, "500.00", date(2026, 3, 31), 1)
    b = item(2, 10, "500.00", date(2026, 4, 30), 2)
    assert pick_unique([(b,), (a,)]) == (a,)  # la più vecchia (art. 1193 c.c.)


def test_resto_dell_arrotondamento_non_crea_ambiguita():
    """Due fatture in tre rate (333,33 / 333,33 / 333,34 e 100,00 / 100,00 / 99,99): 433,33 è
    la rata 1 dell'una più la rata 1 dell'altra, ma anche 333,34 + 99,99. Stesse fatture,
    una rata ciascuna, un centesimo di differenza: vale la più vecchia."""
    a = [item(n, 10, amount, date(2026, n, 28), n)
         for n, amount in ((1, "333.33"), (2, "333.33"), (3, "333.34"))]  # fmt: skip
    b = [item(10 + n, 11, amount, date(2026, n, 28), n)
         for n, amount in ((1, "100.00"), (2, "100.00"), (3, "99.99"))]  # fmt: skip
    combos = subsets_with_sum(a + b, D("433.33"))
    assert len(combos) == 5  # 2 x 2 con le rate 1 e 2, più le due rate 3
    assert pick_unique(combos) is None  # senza fatture citate resta un'ambiguità
    chosen = pick_unique(combos, tolerate_rounding=True)
    assert {i.installment_id for i in chosen} == {1, 11}
    # Una rata in più o una differenza vera non sono resto dell'arrotondamento.
    c = item(21, 12, "433.33", date(2026, 1, 28))
    assert pick_unique([*combos, (c,)], tolerate_rounding=True) is None
    far = item(4, 10, "333.83", date(2026, 4, 28), 4)
    near = item(14, 11, "99.50", date(2026, 4, 28), 4)
    assert pick_unique([(a[0], b[0]), (far, near)], tolerate_rounding=True) is None


def test_rate_uguali_di_fatture_diverse_sono_ambigue():
    a = item(1, 10, "500.00", date(2026, 3, 31))
    b = item(2, 11, "500.00", date(2026, 3, 31))
    assert pick_unique([(a,), (b,)]) is None


def test_combinazioni_strutturate_e_ambiguita():
    a = item(1, 10, "100.00", date(2026, 1, 31))
    b = item(2, 11, "200.00", date(2026, 2, 28))
    c = item(3, 12, "300.00", date(2026, 3, 31))
    found = structured_combinations([a, b, c], D("300.00"))
    assert found["rata"] == [(c,)]
    assert found["piu_vecchie"] == [(a, b)]
    # La rata da 300 e le due più vecchie danno lo stesso importo: non si sceglie.
    assert pick_unique(found["rata"] + found["piu_vecchie"]) is None


def test_somme_esatte_e_rate_piu_vecchie_per_fattura():
    items = [
        item(1, 10, "100.00", date(2026, 1, 31), 1),
        item(2, 10, "100.00", date(2026, 2, 28), 2),
        item(3, 11, "250.00", date(2026, 1, 31), 1),
    ]
    assert len(subsets_with_sum(items, D("350.00"))) == 2  # rata 1 o rata 2 della 10
    combos = per_invoice_prefixes(items, D("350.00"))
    assert [sorted(i.installment_id for i in c) for c in combos] == [[1, 3]]


def test_acconto_distribuito_dalla_piu_vecchia():
    a = item(1, 10, "100.00", date(2026, 1, 31))
    b = item(2, 10, "100.00", date(2026, 2, 28), 2)
    assert allocate_in_order([a, b], D("150.00")) == [(a, D("100.00")), (b, D("50.00"))]
    with pytest.raises(ValueError):
        allocate_in_order([a], D("150.00"))


# --- risposta LLM ----------------------------------------------------------------------------


def test_risposta_llm():
    assert parse_answer('{"rate": [3, 4], "confidenza": 0.8, "motivo": "ok"}') == (
        [3, 4],
        D("0.8"),
        "ok",
    )
    assert parse_answer('{"rate": [], "confidenza": 0.8, "motivo": "non so"}') is None
    assert parse_answer('{"rate": [1], "confidenza": 7, "motivo": "x"}') is None
    assert parse_answer("non è JSON") is None
