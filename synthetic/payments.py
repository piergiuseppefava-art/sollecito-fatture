"""Comportamento di pagamento dei clienti: movimenti bancari e verità degli abbinamenti.

Ogni movimento che paga rate genera nel file di verità un'allocazione per rata. I
movimenti con data contabile oltre la data di riferimento non vengono scritti: le rate
corrispondenti restano aperte.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from random import Random

from synthetic.formats import bank_wording
from synthetic.model import (
    BankTx,
    Customer,
    Document,
    Installment,
    Scenario,
    ThirdPartyPayer,
    TruthAllocation,
)
from synthetic.params import Params
from synthetic.util import (
    MONTH_NAMES,
    add_business_days,
    cents,
    it_date,
    next_business_day,
    q2,
)

RIBA_UNPAID_FEE = Decimal("8.50")
REMITTANCE_MAX = 140  # lunghezza massima della causale SEPA


@dataclass(eq=False)
class Entry:
    invoice: Document
    inst: Installment
    amount: Decimal


@dataclass(eq=False)
class Intent:
    """Un bonifico che il cliente (o un terzo) farà in una certa data."""

    customer: Customer
    entries: list[Entry]
    when: date
    kind: str = "normale"  # stile della causale (vedi remittance)
    payer: ThirdPartyPayer | None = None
    tags: list[str] = field(default_factory=list)
    scenario: Scenario | None = None
    allocate: bool = True  # False: pagamento doppio, non paga nessuna rata
    refund_after: bool = False  # l'azienda restituisce il doppio pagamento


class Ledger:
    def __init__(self, params: Params, tenant: dict) -> None:
        self.reference = params.reference_date
        self.start = params.start
        self.accounts = {a["key"]: a for a in tenant["bank_accounts"]}
        self.riba_account = next(a["key"] for a in tenant["bank_accounts"] if a.get("riba"))
        self.company_name = tenant["company"]["legal_name"]
        self.words = bank_wording(tenant)  # descrizioni delle operazioni, come le scrive la banca
        self.txs: list[BankTx] = []
        self.allocations: list[TruthAllocation] = []
        self.scenarios: list[Scenario] = []

    def add_tx(self, booking: date, **kwargs) -> BankTx | None:
        """Registra il movimento se cade entro la data di riferimento."""
        if booking > self.reference:
            return None
        tx = BankTx(booking_date=booking, value_date=kwargs.pop("value_date", booking), **kwargs)
        self.txs.append(tx)
        return tx


class PaymentSimulator:
    def __init__(self, rng: Random, params: Params, tenant: dict) -> None:
        self.rng = rng
        self.params = params
        self.led = Ledger(params, tenant)
        self.intents: list[Intent] = []
        self._shared_delay: dict[tuple[str, date], int] = {}

    # --- ritardi ---------------------------------------------------------------------

    def _profile_delay(self, profile: str) -> int:
        r = self.rng
        return {
            "puntuale": lambda: r.randint(-3, 5),
            "lieve": lambda: r.randint(10, 30),
            "cronico": lambda: r.randint(45, 90),
            "problematico": lambda: r.randint(30, 120),
        }[profile]()

    def _pay_date(self, c: Customer, inst: Installment) -> date:
        """Chi paga in modo cumulativo paga insieme tutte le rate con la stessa scadenza."""
        if c.pays_cumulatively:
            key = (c.code, inst.due_date)
            if key not in self._shared_delay:
                self._shared_delay[key] = self._profile_delay(c.profile)
            delay = self._shared_delay[key]
        else:
            delay = self._profile_delay(c.profile)
        return inst.due_date + timedelta(days=delay)

    def _forced_date(self, c: Customer, inst: Installment) -> date:
        """Data per i casi forzati: ritardo del profilo, ma entro 25 giorni."""
        return inst.due_date + timedelta(days=max(-3, min(self._profile_delay(c.profile), 25)))

    # --- simulazione -------------------------------------------------------------------

    def run(self, invoices: list[Document], credit_notes: list[Document]) -> Ledger:
        led, rng = self.led, self.rng
        for cn in sorted(credit_notes, key=lambda d: (d.issue_date, d.number)):
            inv = cn.related
            led.allocations.append(
                TruthAllocation(inv.installments[0], inv, cn.total, credit_note=cn, tags=["nc"])
            )

        groups: dict[int, list[Entry]] = defaultdict(list)
        for inv in sorted(invoices, key=lambda d: (d.issue_date, d.number)):
            c = inv.customer
            for inst in inv.installments:
                cn = inst.credit_note
                residual = inst.amount - (cn.total if cn else Decimal(0))
                if residual <= 0:
                    inst.tags.append("stornata")
                    continue
                not_before = add_business_days(cn.issue_date, rng.randint(3, 15)) if cn else None
                if inst.case == "cumulativo_mese":
                    groups[inst.group].append(Entry(inv, inst, residual))
                elif c.method == "MP12":
                    self._riba(inv, inst, residual)
                elif inst.case:
                    self._forced_transfer(inv, inst, residual, not_before)
                else:
                    self._normal_transfer(inv, inst, residual, not_before)

        for gid in sorted(groups):
            entries = groups[gid]
            c = entries[0].invoice.customer
            when = max(e.inst.due_date for e in entries) + timedelta(days=rng.randint(0, 6))
            sc = self._scenario(
                "cumulativo_mese",
                c,
                [e.invoice for e in entries],
                f"{len(entries)} fatture, causale senza numeri",
            )
            self.intents.append(
                Intent(c, entries, when, "mese", tags=["cumulativo_mese"], scenario=sc)
            )

        for intent in self._merge_cumulative(self.intents):
            self._book_transfer(intent)
        # Scenari i cui movimenti cadono tutti dopo la data di riferimento: non visibili.
        led.scenarios = [sc for sc in led.scenarios if sc.txs]
        return led

    def _scenario(self, case: str, c: Customer, docs: list[Document], note: str = "") -> Scenario:
        sc = Scenario(case, c, docs, [], note)
        self.led.scenarios.append(sc)
        return sc

    # --- RiBa --------------------------------------------------------------------------

    def _riba(self, inv: Document, inst: Installment, residual: Decimal) -> None:
        led, rng, c = self.led, self.rng, inv.customer
        if inst.case == "riba_insoluta":
            unpaid, note = True, "caso forzato"
        else:
            p = {"problematico": 0.15, "cronico": 0.03}.get(c.profile, 0.0)
            unpaid, note = rng.random() < p, "comportamento del profilo"
        credit_day = next_business_day(inst.due_date)
        eff = led.words["riba_effect"].format(effect=inst.effect_number, due=it_date(inst.due_date))
        tx = led.add_tx(
            credit_day,
            account=led.riba_account,
            amount=residual,
            description=led.words["riba_credit"],
            remittance=f"{eff} RIF. FT {inv.number}",
            counterparty=c.bank_name,
            counterparty_iban=None,
            category="riba",
            customer_code=c.code,
        )
        if tx is None:
            return
        alloc = TruthAllocation(inst, inv, residual, tx=tx)
        led.allocations.append(alloc)
        if not unpaid:
            return
        back = add_business_days(credit_day, rng.randint(5, 12))
        debit = led.add_tx(
            back,
            account=led.riba_account,
            amount=-residual,
            description=led.words["riba_return"],
            remittance=f"{eff} {c.bank_name} - INSOLUTO",
            counterparty=c.bank_name,
            counterparty_iban=None,
            category="riba_insoluto",
            customer_code=c.code,
            tags=["riba_insoluta"],
        )
        if debit is None:
            return  # l'insoluto arriva dopo la data di riferimento: per ora risulta pagata
        alloc.cancelled_by = debit
        alloc.tags.append("riba_insoluta")
        inst.tags.append("riba_insoluta")
        fee = led.add_tx(
            back,
            account=led.riba_account,
            amount=-RIBA_UNPAID_FEE,
            description=led.words["riba_return_fee"],
            remittance=eff,
            counterparty="",
            counterparty_iban=None,
            category="spese",
            customer_code=c.code,
        )
        sc = self._scenario("riba_insoluta", c, [inv], note)
        sc.txs += [tx, debit, fee]
        if rng.random() < 0.5:
            when = back + timedelta(days=rng.randint(15, 45))
            self.intents.append(
                Intent(
                    c,
                    [Entry(inv, inst, residual)],
                    when,
                    "recupero",
                    tags=["insoluto_recuperato"],
                    scenario=sc,
                )
            )

    # --- bonifici ----------------------------------------------------------------------

    def _normal_transfer(
        self, inv: Document, inst: Installment, residual: Decimal, not_before: date | None
    ) -> None:
        rng, c = self.rng, inv.customer
        when = self._pay_date(c, inst)
        if not_before:
            when = max(when, not_before)
        if c.country != "IT" and rng.random() < 0.5:
            # Cliente estero: la banca trattiene le spese (bonifico SHA).
            fee = cents(rng.randint(500, 1500))
            sc = self._scenario("spese_trattenute", c, [inv], f"spese estero {fee}")
            self.intents.append(
                Intent(
                    c,
                    [Entry(inv, inst, residual - fee)],
                    when,
                    tags=["spese_trattenute"],
                    scenario=sc,
                )
            )
            return
        if c.profile == "cronico" and rng.random() < 0.4:
            self._tranches(inv, inst, residual, when)
            return
        if c.profile == "problematico":
            r = rng.random()
            if r < 0.25:
                inst.tags.append("mancato_pagamento")
                return
            if r < 0.45:
                part = q2(residual * Decimal(rng.randint(30, 70)) / 100)
                self.intents.append(
                    Intent(c, [Entry(inv, inst, part)], when, "acconto", tags=["parziale"])
                )
                return
        self.intents.append(Intent(c, [Entry(inv, inst, residual)], when))

    def _tranches(self, inv: Document, inst: Installment, residual: Decimal, when: date) -> None:
        """Il cliente cronico paga una rata in 2-3 acconti."""
        rng, c = self.rng, inv.customer
        n = rng.randint(2, 3)
        remaining = residual
        for i in range(n):
            if i == n - 1:
                part = remaining
            else:
                part = q2(remaining * Decimal(rng.randint(30, 60)) / 100)
            remaining -= part
            self.intents.append(
                Intent(c, [Entry(inv, inst, part)], when, "acconto", tags=["acconti"])
            )
            when += timedelta(days=rng.randint(15, 30))

    def _forced_transfer(
        self, inv: Document, inst: Installment, residual: Decimal, not_before: date | None
    ) -> None:
        rng, c, case = self.rng, inv.customer, inst.case
        when = self._forced_date(c, inst)
        if not_before:
            when = max(when, not_before)
        docs = [inv] + ([inst.credit_note] if inst.credit_note else [])
        sc = self._scenario(case, c, docs, "caso forzato")
        tags = [case]
        if case == "parziale_senza_causale":
            part = q2(residual * Decimal(rng.randint(30, 70)) / 100)
            self.intents.append(
                Intent(c, [Entry(inv, inst, part)], when, "generica", tags=tags, scenario=sc)
            )
            if rng.random() < 0.5:
                later = when + timedelta(days=rng.randint(20, 50))
                self.intents.append(
                    Intent(c, [Entry(inv, inst, residual - part)], later, tags=tags, scenario=sc)
                )
        elif case == "numero_scritto_male":
            self.intents.append(
                Intent(c, [Entry(inv, inst, residual)], when, "typo", tags=tags, scenario=sc)
            )
        elif case == "spese_trattenute":
            fee = cents(rng.randint(150, 1500))
            sc.note = f"trattenuti {fee} EUR"
            self.intents.append(
                Intent(c, [Entry(inv, inst, residual - fee)], when, tags=tags, scenario=sc)
            )
        elif case == "pagamento_doppio":
            entries = [Entry(inv, inst, residual)]
            self.intents.append(Intent(c, entries, when, tags=tags, scenario=sc))
            again = when + timedelta(days=rng.randint(2, 10))
            self.intents.append(
                Intent(
                    c,
                    [Entry(inv, inst, residual)],
                    again,
                    tags=tags,
                    scenario=sc,
                    allocate=False,
                    refund_after=True,
                )
            )
        elif case == "pagatore_gruppo":
            kind = "per_conto" if rng.random() < 0.5 else "normale"
            sc.note = f"paga {c.third_party.legal_name}"
            self.intents.append(
                Intent(
                    c,
                    [Entry(inv, inst, residual)],
                    when,
                    kind,
                    payer=c.third_party,
                    tags=tags,
                    scenario=sc,
                )
            )
        elif case == "nc_su_scaduta":
            sc.note = f"NC {inst.credit_note.number} emessa dopo la scadenza"
            self.intents.append(
                Intent(c, [Entry(inv, inst, residual)], when, "netto_nc", tags=tags, scenario=sc)
            )
        else:
            raise ValueError(f"caso non gestito: {case}")

    def _merge_cumulative(self, intents: list[Intent]) -> list[Intent]:
        """Unisce i bonifici ordinari dello stesso cliente nello stesso giorno."""
        out: list[Intent] = []
        merged: dict[tuple[str, date], Intent] = {}
        for it in intents:
            mergeable = (
                it.customer.pays_cumulatively
                and it.kind == "normale"
                and it.payer is None
                and it.scenario is None
                and it.allocate
            )
            if not mergeable:
                out.append(it)
                continue
            key = (it.customer.code, next_business_day(it.when))
            if key in merged:
                target = merged[key]
                target.entries += it.entries
                if "cumulativo" not in target.tags:
                    target.tags.append("cumulativo")
            else:
                merged[key] = it
                out.append(it)
        return out

    def _book_transfer(self, it: Intent) -> None:
        led, rng, c = self.led, self.rng, it.customer
        payer_name = it.payer.bank_name if it.payer else c.bank_name
        payer_iban = it.payer.iban if it.payer else c.iban
        foreign = (it.payer.vat_country if it.payer else c.country) != "IT"
        booking = next_business_day(it.when)
        tx = led.add_tx(
            booking,
            account=c.company_account,
            amount=sum((e.amount for e in it.entries), Decimal("0.00")),
            description=led.words["transfer_in_foreign" if foreign else "transfer_in"],
            remittance=remittance(rng, it)[:REMITTANCE_MAX],
            counterparty=payer_name,
            counterparty_iban=payer_iban,
            category="incasso_cliente",
            customer_code=c.code,
            third_party=it.payer is not None,
            tags=list(it.tags),
        )
        if tx is None:
            return
        if it.scenario:
            it.scenario.txs.append(tx)
        if it.allocate:
            for e in it.entries:
                e.inst.tags.extend(t for t in it.tags if t not in e.inst.tags)
                led.allocations.append(
                    TruthAllocation(e.inst, e.invoice, e.amount, tx=tx, tags=list(it.tags))
                )
        if it.refund_after:
            numbers = " ".join(e.invoice.number for e in it.entries)
            refund = led.add_tx(
                add_business_days(booking, rng.randint(10, 20)),
                account=c.company_account,
                amount=-tx.amount,
                description=led.words["transfer_out"],
                remittance=f"Restituzione doppio pagamento ft {numbers}",
                counterparty=c.bank_name,
                counterparty_iban=c.iban,
                category="uscita",
                customer_code=c.code,
                tags=["rimborso_pagamento_doppio"],
            )
            if refund and it.scenario:
                it.scenario.txs.append(refund)


# --- causali ---------------------------------------------------------------------------


def misspelled_number(doc: Document, rng: Random) -> str:
    """Numero fattura scritto in un formato diverso da quello del gestionale: progressivo e
    anno ci sono, ma non come li scrive l'azienda (qualunque sia la sua numerazione)."""
    n, y, issue = str(doc.seq), str(doc.issue_date.year), doc.issue_date
    return rng.choice(
        [
            f"FT {y}/{n}",
            f"fatt. {n}-{y[2:]}",
            f"n.{n} del {issue:%d/%m}",
            f"FT{n}",
            f"fattura {int(n):04d} {y}",
            f"Fattura nr {n} / {y[2:]}",
        ]
    )


def remittance(rng: Random, it: Intent) -> str:
    c = it.customer
    entries = it.entries
    numbers = list(dict.fromkeys(e.invoice.number for e in entries))
    first = entries[0]
    num = first.invoice.number
    if it.kind == "mese":
        d = first.invoice.issue_date
        month = MONTH_NAMES[d.month - 1]
        return rng.choice(
            [
                f"saldo fatture {month}",
                f"SALDO FATTURE {month.upper()} {d.year}",
                f"Saldo ns. debito fatture mese di {month}",
            ]
        )
    if it.kind == "generica":
        return rng.choice(["", "BONIFICO", "Pagamento", "Vs. competenze"])
    if it.kind == "typo":
        prefix = rng.choice(["", "Saldo ", "Pagamento "])
        return prefix + misspelled_number(first.invoice, rng)
    if it.kind == "acconto":
        return rng.choice(
            [f"Acconto fattura {num}", f"Acconto su ft. {num}", f"Pagamento parziale fatt. {num}"]
        )
    if it.kind == "netto_nc":
        cn = first.inst.credit_note
        return f"Saldo ft {num} al netto della nota di credito {cn.number}"
    if it.kind == "recupero":
        return f"Pagamento effetto insoluto ft {num}"
    if it.kind == "per_conto":
        return f"Pagamento per conto di {c.legal_name} - fatt. {num}"

    style = c.remittance_style
    multi_inst = len(first.invoice.installments) > 1 and len(entries) == 1
    if style == "completa":
        if len(numbers) == 1:
            text = f"Saldo fattura n. {num} del {it_date(first.invoice.issue_date)}"
            return text + (f" rata {first.inst.seq}" if multi_inst else "")
        return "Saldo fatture n. " + ", ".join(numbers)
    if style == "breve":
        return rng.choice(["FT ", "FATT. ", "Ft. "]) + " ".join(numbers)
    if style == "gestionale":
        return "PAGAMENTO FATTURE VS. N. " + " - ".join(numbers)
    return rng.choice(
        ["Pagamento fornitura", "Saldo vs. fatture", "Pagamento materiale", "Bonifico fornitore"]
    )
