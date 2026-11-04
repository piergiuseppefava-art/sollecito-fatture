"""Combinazioni di rate che spiegano un importo. Funzioni pure, importi in Decimal.

Regola di sicurezza: si conferma solo se la combinazione è unica. Due combinazioni sono
equivalenti (e non creano ambiguità) quando differiscono solo per rate dello stesso
importo della stessa fattura: allora si sceglie la più vecchia, come prevede l'art. 1193
c.c. (in mancanza di dichiarazione il pagamento va al debito scaduto, poi al più antico).

Perché non si cerca qualunque sottoinsieme delle rate di un cliente: con 30 rate aperte i
sottoinsiemi sono un miliardo, e un importo qualsiasi (per esempio un acconto) coincide al
centesimo con la somma di qualche sottoinsieme sbagliato con buona probabilità. Per un
cliente riconosciuto si provano quindi solo combinazioni plausibili (una rata, le rate con
la stessa scadenza, le più vecchie in ordine, le fatture di un mese citato nella causale);
la ricerca libera è limitata alle rate delle fatture citate o del mese citato.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

ZERO = Decimal("0.00")


@dataclass(frozen=True)
class OpenItem:
    """Rata aperta, con il residuo attuale."""

    installment_id: int
    invoice_id: int
    invoice_number: str
    issue_date: date
    customer_id: int
    seq: int
    due_date: date | None
    residual: Decimal

    @property
    def age_key(self) -> tuple:
        """Ordine "dalla più vecchia": scadenza (senza scadenza in fondo), fattura, rata."""
        return (
            self.due_date is None,
            self.due_date or date.max,
            self.issue_date,
            self.invoice_id,
            self.seq,
        )


Combination = tuple[OpenItem, ...]


def oldest_first(items: Iterable[OpenItem]) -> list[OpenItem]:
    return sorted(items, key=lambda i: i.age_key)


def signature(combo: Combination) -> tuple:
    return tuple(sorted((i.invoice_id, i.residual) for i in combo))


def pick_unique(combos: Iterable[Combination]) -> Combination | None:
    """La combinazione, se tutte quelle trovate sono equivalenti; altrimenti None."""
    distinct: dict[frozenset, Combination] = {}
    for combo in combos:
        distinct.setdefault(frozenset(i.installment_id for i in combo), combo)
    if not distinct:
        return None
    signatures = {signature(c) for c in distinct.values()}
    if len(signatures) > 1:
        return None
    best = min(distinct.values(), key=lambda c: sorted(i.age_key for i in c))
    return tuple(oldest_first(best))


def subsets_with_sum(items: list[OpenItem], amount: Decimal, limit: int = 20) -> list[Combination]:
    """Tutti i sottoinsiemi (non vuoti) con somma esatta, fino a `limit` risultati.

    Ricerca in profondità con potatura; usarla solo su pochi elementi.
    """
    ordered = sorted(items, key=lambda i: -i.residual)
    suffix = [ZERO] * (len(ordered) + 1)
    for k in range(len(ordered) - 1, -1, -1):
        suffix[k] = suffix[k + 1] + ordered[k].residual
    out: list[Combination] = []

    def walk(k: int, remaining: Decimal, chosen: list[OpenItem]) -> None:
        if len(out) >= limit:
            return
        if remaining == 0 and chosen:
            out.append(tuple(chosen))
            return
        if k == len(ordered) or remaining < 0 or suffix[k] < remaining:
            return
        item = ordered[k]
        if item.residual <= remaining:
            chosen.append(item)
            walk(k + 1, remaining - item.residual, chosen)
            chosen.pop()
        walk(k + 1, remaining, chosen)

    walk(0, amount, [])
    return out


def structured_combinations(items: list[OpenItem], amount: Decimal) -> dict[str, list[Combination]]:
    """Combinazioni plausibili per un cliente, per tipo:

    - "rata": una sola rata;
    - "stessa_scadenza": tutte le rate aperte con la stessa scadenza (chi paga insieme);
    - "piu_vecchie": le k rate più vecchie in ordine (k >= 2).
    """
    found: dict[str, list[Combination]] = {"rata": [], "stessa_scadenza": [], "piu_vecchie": []}
    for item in items:
        if item.residual == amount:
            found["rata"].append((item,))
    by_due: dict[date, list[OpenItem]] = {}
    for item in items:
        if item.due_date is not None:
            by_due.setdefault(item.due_date, []).append(item)
    for group in by_due.values():
        if len(group) >= 2 and sum((i.residual for i in group), ZERO) == amount:
            found["stessa_scadenza"].append(tuple(group))
    running = ZERO
    ordered = oldest_first(items)
    for k, item in enumerate(ordered):
        running += item.residual
        if running == amount and k >= 1:
            found["piu_vecchie"].append(tuple(ordered[: k + 1]))
        if running > amount:
            break
    return found


def allocate_in_order(items: list[OpenItem], amount: Decimal) -> list[tuple[OpenItem, Decimal]]:
    """Distribuisce un importo sulle rate nell'ordine dato (acconti, pagamenti parziali)."""
    out: list[tuple[OpenItem, Decimal]] = []
    remaining = amount
    for item in items:
        if remaining <= 0:
            break
        part = min(item.residual, remaining)
        out.append((item, part))
        remaining -= part
    if remaining != 0:
        raise ValueError(f"importo {amount} superiore al residuo delle rate")
    return out


def per_invoice_prefixes(
    items: list[OpenItem], amount: Decimal, limit: int = 20
) -> list[Combination]:
    """Combinazioni in cui ogni fattura contribuisce con le sue rate più vecchie, in ordine.

    Per i pagamenti che citano molte fatture: invece di tutti i sottoinsiemi (troppi, e con
    coincidenze casuali), per ogni fattura si prova la prima rata, le prime due, ... Ogni
    fattura citata deve contribuire con almeno una rata.
    """
    groups: dict[int, list[OpenItem]] = {}
    for item in oldest_first(items):
        groups.setdefault(item.invoice_id, []).append(item)
    options = [
        [(sum((i.residual for i in g[:k]), ZERO), tuple(g[:k])) for k in range(1, len(g) + 1)]
        for g in groups.values()
    ]
    max_rest = [ZERO] * (len(options) + 1)
    min_rest = [ZERO] * (len(options) + 1)
    for k in range(len(options) - 1, -1, -1):
        max_rest[k] = max_rest[k + 1] + options[k][-1][0]
        min_rest[k] = min_rest[k + 1] + options[k][0][0]
    out: list[Combination] = []

    def walk(k: int, remaining: Decimal, chosen: tuple[OpenItem, ...]) -> None:
        if len(out) >= limit:
            return
        if k == len(options):
            if remaining == 0:
                out.append(chosen)
            return
        if not min_rest[k] <= remaining <= max_rest[k]:
            return
        for total, prefix in options[k]:
            walk(k + 1, remaining - total, chosen + prefix)

    walk(0, amount, ())
    return out
