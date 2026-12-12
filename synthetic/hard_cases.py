"""Assegnazione deterministica dei casi difficili.

Ogni caso viene forzato su `hard_case_min` rate, documenti o clienti scelti tra quelli
compatibili. Una rata riceve al più un caso forzato. I pagamenti relativi li genera poi
`payments.py`, che registra anche gli scenari nella verità.
"""

from collections import defaultdict
from datetime import date, timedelta
from random import Random

from synthetic.customers import make_third_party
from synthetic.invoices import make_credit_note
from synthetic.model import Customer, Document, Installment, Scenario
from synthetic.params import Params
from synthetic.util import add_business_days

# Margine prima della data di riferimento: il pagamento forzato deve cadere nell'estratto conto.
MARGIN_DAYS = 35


class NotEnoughCandidates(RuntimeError):
    pass


def _pick(rng: Random, case: str, candidates: list, k: int) -> list:
    if len(candidates) < k:
        raise NotEnoughCandidates(
            f"caso {case}: {len(candidates)} candidati, ne servono {k}. "
            "Aumentare mesi, clienti o fatture dello scenario."
        )
    return rng.sample(candidates, k)


def assign_cases(  # noqa: C901  # generatore dei dati sintetici
    rng: Random, params: Params, customers: list[Customer], invoices: list[Document]
) -> tuple[list[Document], list[Scenario]]:
    """Segna rate/documenti/clienti con i casi forzati.

    Restituisce le note di credito create per il caso `nc_su_scaduta` e gli scenari dei
    casi che non dipendono dai pagamenti (documenti e anagrafica).
    """
    k = params.hard_case_min
    limit = params.reference_date - timedelta(days=MARGIN_DAYS)
    scenarios: list[Scenario] = []

    def free(inv: Document, method: str | None = "MP05", single: bool = True) -> list[Installment]:
        if single and len(inv.installments) != 1:
            return []
        if method and inv.customer.method != method:
            return []
        return [i for i in inv.installments if i.case is None and i.due_date <= limit]

    # 1. Bonifico cumulativo "saldo fatture <mese>": 4-6 fatture dello stesso mese.
    groups: dict[tuple[str, int, int], list[Installment]] = defaultdict(list)
    for inv in invoices:
        c = inv.customer
        if c.country == "IT" and c.profile != "problematico":
            for inst in free(inv):
                groups[(c.code, inv.issue_date.year, inv.issue_date.month)].append(inst)
    eligible = [key for key in sorted(groups) if len(groups[key]) >= 4]
    # Al più un gruppo per cliente, se possibile.
    by_customer: dict[str, list] = defaultdict(list)
    for key in eligible:
        by_customer[key[0]].append(key)
    pool = sorted(by_customer)
    first_round = _pick(rng, "cumulativo_mese", pool, min(k, len(pool)))
    chosen_keys = [rng.choice(by_customer[code]) for code in first_round]
    remaining = [key for key in eligible if key not in chosen_keys]
    if len(chosen_keys) < k:
        chosen_keys += _pick(rng, "cumulativo_mese", remaining, k - len(chosen_keys))
    for gid, key in enumerate(chosen_keys, start=1):
        members = groups[key]
        size = min(len(members), rng.randint(4, 6))
        for inst in rng.sample(members, size):
            inst.case, inst.group = "cumulativo_mese", gid

    # 2. Casi su singole rate pagate a bonifico.
    def single_candidates(pred=lambda inv: True) -> list[tuple[Document, Installment]]:
        return [(inv, i) for inv in invoices if pred(inv) for i in free(inv)]

    for case, pred in [
        ("parziale_senza_causale", lambda inv: True),
        ("numero_scritto_male", lambda inv: inv.customer.remittance_style != "scarna"),
        ("spese_trattenute", lambda inv: inv.customer.country == "IT"),
        ("pagamento_doppio", lambda inv: inv.customer.profile != "problematico"),
    ]:
        for _, inst in _pick(rng, case, single_candidates(pred), k):
            inst.case = case

    # 3. Pagatore del gruppo: uno o due clienti, società collegata con P.IVA e IBAN propri.
    cands = single_candidates(lambda inv: inv.customer.country == "IT")
    codes = sorted({inv.customer.code for inv, _ in cands})
    group_customers = _pick(rng, "pagatore_gruppo", codes, min(2, len(codes)))
    by_code = {c.code: c for c in customers}
    for code in group_customers:
        by_code[code].third_party = make_third_party(rng, by_code[code])
        by_code[code].tags.append("pagatore_gruppo")
    cands = [(inv, i) for inv, i in cands if inv.customer.code in group_customers]
    for _, inst in _pick(rng, "pagatore_gruppo", cands, k):
        inst.case = "pagatore_gruppo"

    # 4. RiBa insoluta (preferibilmente clienti problematici).
    riba = [
        (inv, i)
        for inv in invoices
        for i in free(inv, method="MP12", single=False)
        if i.due_date <= params.reference_date - timedelta(days=30)
    ]
    preferred = [p for p in riba if p[0].customer.profile == "problematico"]
    take = min(len(preferred), max(1, k // 2))
    chosen = _pick(rng, "riba_insoluta", preferred, take) if take else []
    rest = [p for p in riba if p not in chosen]
    chosen += _pick(rng, "riba_insoluta", rest, k - len(chosen))
    for _, inst in chosen:
        inst.case = "riba_insoluta"

    # 5. Nota di credito su fattura già scaduta e non pagata.
    credit_notes = []
    cands = [
        (inv, i)
        for inv, i in single_candidates()
        if i.credit_note is None and i.due_date <= params.reference_date - timedelta(days=80)
    ]
    for inv, inst in _pick(rng, "nc_su_scaduta", cands, k):
        inst.case = "nc_su_scaduta"
        issue = add_business_days(inst.due_date, rng.randint(10, 30))
        note = make_credit_note(rng, inv, issue)
        note.tags.append("nc_su_scaduta")
        credit_notes.append(note)

    # 6. Anomalie nell'XML (su fatture senza altri casi).
    untouched = [
        inv for inv in invoices if all(i.case is None for i in inv.installments) and not inv.tags
    ]
    picked: list[Document] = []

    def pick_docs(case: str, pred=lambda inv: True) -> list[Document]:
        cands = [inv for inv in untouched if pred(inv) and inv not in picked]
        docs = _pick(rng, case, cands, k)
        picked.extend(docs)
        for doc in docs:
            doc.tags.append(case)
        return docs

    for doc in pick_docs("senza_dati_pagamento"):
        doc.with_payment_data = False
        note = "DatiPagamento assente: scadenza dai termini del cliente"
        scenarios.append(Scenario("senza_dati_pagamento", doc.customer, [doc], [], note))
    for n, doc in enumerate(pick_docs("scadenza_non_plausibile")):
        inst = doc.installments[0]
        if n % 2 == 0:
            inst.xml_due_date = doc.issue_date - timedelta(days=rng.randint(5, 40))
            note = "scadenza XML precedente alla data fattura"
        else:
            due = inst.due_date
            inst.xml_due_date = date(due.year + 10, due.month, min(due.day, 28))
            note = "scadenza XML con anno sbagliato"
        scenarios.append(Scenario("scadenza_non_plausibile", doc.customer, [doc], [], note))
    for doc in pick_docs(
        "rate_non_quadrano", lambda inv: len(inv.installments) == 1 and inv.vat > 0
    ):
        doc.installments[0].xml_amount = doc.taxable
        note = "ImportoPagamento senza IVA (imponibile)"
        scenarios.append(Scenario("rate_non_quadrano", doc.customer, [doc], [], note))

    # 7. Clienti senza email amministrativa.
    italian = [c for c in customers if c.country == "IT" and "pagatore_gruppo" not in c.tags]
    for n, c in enumerate(_pick(rng, "senza_email_amministrativa", italian, k)):
        c.tags.append("senza_email_amministrativa")
        variant = n % 3
        if variant == 0:
            c.contacts[0].email = None  # referente con solo telefono
            note = "referente amministrativo senza email"
        elif variant == 1:
            c.contacts = [ct for ct in c.contacts if ct.role != "amministrazione"]
            note = "solo contatto commerciale"
        else:
            c.contacts = []
            note = "nessun contatto, solo PEC"
        scenarios.append(Scenario("senza_email_amministrativa", c, [], [], note))

    return credit_notes, scenarios
