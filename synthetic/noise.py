"""Movimenti bancari non legati alle fatture dei clienti: stipendi, F24, fornitori, spese,
giroconti e qualche accredito da terzi (che la riconciliazione non deve abbinare)."""

from collections import Counter
from datetime import date
from decimal import Decimal
from random import Random

from synthetic import ids, names
from synthetic.params import Params
from synthetic.payments import Ledger
from synthetic.util import add_months, business_days_in_month, end_of_month, next_business_day


def _amount(rng: Random, lo: int, hi: int) -> Decimal:
    return Decimal(rng.randint(lo * 100, hi * 100)) / 100


def add_noise(rng: Random, params: Params, led: Ledger) -> None:
    # Con un solo conto (che riceve anche le RiBa) non ci sono giroconti.
    riba = led.riba_account
    main = next((k for k, a in led.accounts.items() if not a.get("riba")), riba)
    words = led.words
    supplier_ibans = {
        s: ids.random_iban_it(rng, "0" + str(rng.randint(1000, 9999))) for s in names.SUPPLIERS
    }
    effects_per_month = Counter(
        (tx.booking_date.year, tx.booking_date.month) for tx in led.txs if tx.category == "riba"
    )

    def out(
        day: date,
        account: str,
        amount: Decimal,
        desc: str,
        rem: str,
        cp: str = "",
        iban: str | None = None,
        category: str = "uscita",
    ) -> None:
        led.add_tx(
            next_business_day(day),
            account=account,
            amount=amount,
            description=desc,
            remittance=rem,
            counterparty=cp,
            counterparty_iban=iban,
            category=category,
        )

    for m in range(params.months):
        first = add_months(params.start, m)
        y, mo = first.year, first.month
        days = business_days_in_month(y, mo)
        label = f"{mo:02d}/{y}"

        out(
            date(y, mo, 27),
            main,
            -_amount(rng, 105_000, 135_000),
            words["payroll"],
            f"Stipendi {label}",
            "DIPENDENTI VARI",
        )
        out(
            date(y, mo, 16),
            main,
            -_amount(rng, 55_000, 95_000),
            words["taxes"],
            f"F24 scadenza 16/{label}",
        )
        out(
            date(y, mo, 5),
            main,
            -_amount(rng, 7_000, 16_000),
            words["direct_debit"],
            f"Fornitura energia elettrica {label}",
            "ENERGIA OROBICA SPA",
        )

        for _ in range(rng.randint(12, 20)):
            supplier = rng.choice(names.SUPPLIERS)
            account = main if rng.random() < 0.7 else riba
            out(
                rng.choice(days),
                account,
                -_amount(rng, 4_000, 85_000),
                words["transfer_out"],
                f"Pagamento ft. {rng.randint(100, 3999)}/{y} {supplier.split()[0]}",
                supplier.upper().replace(".", ""),
                supplier_ibans[supplier],
            )

        # Giroconto dal conto RiBa al conto principale: un accredito che non è un incasso.
        if main != riba:
            giro = _amount(rng, 80_000, 300_000)
            day = rng.choice(days[5:])
            company = led.company_name.upper().replace(".", "")
            out(
                day,
                riba,
                -giro,
                words["internal_transfer"],
                "Giroconto a conto principale",
                company,
                led.accounts[main]["iban"],
            )
            out(
                day,
                main,
                giro,
                words["internal_transfer"],
                "Giroconto da conto incassi",
                company,
                led.accounts[riba]["iban"],
                category="giroconto",
            )

        n_effects = effects_per_month.get((y, mo), 0)
        if n_effects:
            out(
                end_of_month(first),
                riba,
                -(Decimal("1.90") * n_effects),
                words["riba_fees"],
                f"Commissioni su {n_effects} effetti {label}",
                category="spese",
            )

        if rng.random() < 0.6:
            out(
                rng.choice(days),
                main,
                _amount(rng, 1_500, 9_000),
                words["transfer_in"],
                f"Ritiro rottami ferrosi {label}",
                "RECUPERI METALLI BASSA SRL",
                ids.random_iban_it(rng, "08453"),
                category="altro_incasso",
            )

        if mo in (3, 6, 9, 12):
            for account in dict.fromkeys((main, riba)):
                out(
                    end_of_month(first),
                    account,
                    -_amount(rng, 80, 420),
                    words["closing_fees"],
                    f"Competenze e spese trimestre {label}",
                    category="spese",
                )
            out(
                end_of_month(first),
                main,
                _amount(rng, 15, 180),
                words["interest"],
                f"Interessi trimestre {label}",
                category="altro_incasso",
            )
        if mo == 5:
            out(
                rng.choice(days),
                main,
                _amount(rng, 3_000, 12_000),
                words["transfer_in"],
                "Liquidazione sinistro 2026/0457 danni magazzino",
                "ASSICURAZIONI PADANE SPA",
                ids.random_iban_it(rng, "03440"),
                category="altro_incasso",
            )
