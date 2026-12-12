"""Motore della riconciliazione: decide quale movimento paga quale rata.

I movimenti si elaborano in ordine di data contabile, così i residui sono quelli che
c'erano quel giorno (un secondo bonifico per la stessa fattura trova la fattura già
pagata). Si considerano solo le fatture emesse entro la data del movimento.

Livelli (dal più sicuro):
0. regole sul tipo di movimento: giroconti, spese, interessi, uscite ignorati; RiBa
   insoluta -> annulla l'allocazione dell'accredito con lo stesso numero effetto;
   restituzione di un incasso -> collegata all'incasso in coda.
1. numeri di fattura nella causale (formato normale):
   - importo = residuo di una sola combinazione di rate delle fatture citate -> confermato;
   - una sola fattura, importo minore del residuo, ordinante riconosciuto come il cliente
     della fattura -> acconto confermato, dalla rata più vecchia (o dalla rata dichiarata).
2. nessun numero, cliente riconosciuto con certezza, importo = una sola combinazione
   plausibile delle sue rate aperte -> confermato.
3. abbinamenti incerti -> proposti: numero scritto in altro formato, nome simile,
   differenza entro la tolleranza, acconto con ordinante non riconosciuto.
4. LLM (se attivo) -> proposto; gli importi li calcola sempre il codice.
5. tutto il resto -> coda manuale, con il motivo.

Idempotente: si elaborano i movimenti senza esito e quelli in coda (che possono essere
risolti da dati arrivati dopo); se l'esito non cambia non si scrive nulla.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import TenantConfig
from app.models import (
    Allocation,
    BankTransaction,
    CustomerBankAccount,
    Event,
    Invoice,
    ReconciliationResult,
    Tenant,
)
from app.models.enums import (
    CREDIT_NOTE_TYPES,
    ActorType,
    AllocationMethod,
    AllocationStatus,
    BankAccountStatus,
    ReconciliationOutcome,
    TransactionCategory,
)
from app.models.views import installment_balance as ib
from app.reconciliation.combos import (
    ZERO,
    Combination,
    OpenItem,
    allocate_in_order,
    incomplete,
    oldest_first,
    per_invoice_prefixes,
    pick_unique,
    signature,
    structured_combinations,
    subsets_with_sum,
    unique_subset,
)
from app.reconciliation.customers import CustomerIndex, Identification
from app.reconciliation.text import (
    find_installment_seq,
    find_month,
    find_references,
    find_variant_numbers,
    number_parts,
    parse_riba_effect,
)

ACTOR = "reconciler"
Cat, Out = TransactionCategory, ReconciliationOutcome
LEVEL_METHOD = {
    1: AllocationMethod.EXACT,
    2: AllocationMethod.CUSTOMER_AMOUNT,
    3: AllocationMethod.FUZZY,
    4: AllocationMethod.LLM,
}
CONFIDENCE = {1: Decimal("1"), 2: Decimal("1"), 3: Decimal("0.6")}
MAX_PASSES = 3
SEPA_REMITTANCE_MAX = 140  # caratteri della causale di un bonifico SEPA
IGNORED_CATEGORIES = {Cat.INTERNAL_TRANSFER, Cat.BANK_FEE, Cat.OTHER_INCOME}


def _eur(value: Decimal) -> str:
    """Importo all'italiana per i motivi letti da una persona: 13,63 €."""
    return f"{value:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".") + " €"


@dataclass
class Decision:
    """Esito calcolato per un movimento, prima di scriverlo."""

    category: str
    outcome: str
    level: int
    rule: str
    reason: str | None = None
    customer_id: int | None = None
    customer_match: str | None = None
    related_transaction_id: int | None = None
    allocations: list[tuple[OpenItem, Decimal]] = field(default_factory=list)
    confidence: Decimal | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def key(self) -> tuple:
        return (
            self.category,
            self.outcome,
            self.level,
            self.rule,
            self.reason,
            self.customer_id,
            self.related_transaction_id,
        )


@dataclass
class RunResult:
    processed: int = 0  # movimenti esaminati (nuovi o in coda)
    unchanged: int = 0
    by_outcome: dict[str, int] = field(default_factory=dict)
    by_rule: dict[str, int] = field(default_factory=dict)
    allocations: int = 0
    cancelled: int = 0
    ibans_learned: int = 0
    ibans_suggested: int = 0
    llm_calls: int = 0

    def count(self, d: Decision) -> None:
        self.by_outcome[d.outcome] = self.by_outcome.get(d.outcome, 0) + 1
        self.by_rule[d.rule] = self.by_rule.get(d.rule, 0) + 1


# Proponente LLM: riceve la richiesta e restituisce (rate scelte, confidenza, motivo)
# oppure None. Vedi app/reconciliation/llm.py.
LlmProposer = Callable[[dict[str, Any]], tuple[list[int], Decimal, str] | None]


class Reconciler:
    def __init__(
        self,
        session: Session,
        cfg: TenantConfig,
        tenant: Tenant,
        llm: LlmProposer | None = None,
        now: datetime | None = None,
    ):
        self.session, self.cfg, self.tenant = session, cfg, tenant
        self.rc = cfg.reconciliation
        self.llm = llm if self.rc.llm.enabled else None
        self.now = now or datetime.now(UTC)
        self.own_ibans = {a.iban for a in cfg.bank_accounts}
        self.index = CustomerIndex.load(session, cfg, tenant.id)
        self.result = RunResult()

    # --- elaborazione ------------------------------------------------------------------

    def run(self) -> RunResult:
        results = {
            r.bank_transaction_id: r
            for r in self.session.scalars(
                select(ReconciliationResult).where(ReconciliationResult.tenant_id == self.tenant.id)
            )
        }
        pending = [
            tx
            for tx in self.session.scalars(
                select(BankTransaction).where(BankTransaction.tenant_id == self.tenant.id)
            )
            if tx.id not in results or self.retryable(results[tx.id])
        ]
        # Stesso giorno: prima gli insoluti (riaprono le rate), poi gli incassi, poi le uscite.
        pending.sort(key=lambda t: (t.booking_date, self._priority(t), t.id))
        self.result.processed = len(pending)
        for tx in pending:
            results[tx.id] = self.apply(tx, self.decide(tx), results.get(tx.id))
        # I movimenti rimasti in coda si riprovano finché qualcosa cambia (un abbinamento
        # successivo può aver tolto l'ambiguità). Così una nuova esecuzione non cambia nulla.
        for _ in range(MAX_PASSES):
            changed = False
            for tx in pending:
                if not self.retryable(results[tx.id]):
                    continue
                decision = self.decide(tx)
                if decision.key() != self._key(results[tx.id]):
                    results[tx.id] = self.apply(tx, decision, results[tx.id])
                    changed = True
            if not changed:
                break
        self.session.flush()
        return self.result

    @staticmethod
    def retryable(r: ReconciliationResult) -> bool:
        """In coda per decisione del sistema: si riprova. Le decisioni di una persona no."""
        return r.outcome == Out.QUEUED and r.decided_by == ACTOR

    @staticmethod
    def _key(r: ReconciliationResult) -> tuple:
        return (r.category, r.outcome, r.level, r.rule, r.reason, r.customer_id,
                r.related_transaction_id)  # fmt: skip

    def _priority(self, tx: BankTransaction) -> int:
        cat = self.classify(tx)
        return 0 if cat == Cat.RIBA_RETURN else (1 if tx.amount > 0 else 2)

    def classify(self, tx: BankTransaction) -> str:
        if tx.payer_iban and tx.payer_iban in self.own_ibans:
            return Cat.INTERNAL_TRANSFER
        operation = (tx.operation or "").upper()
        for rule in self.rc.operation_categories:
            if rule.match.upper() in operation:
                return rule.category
        return Cat.CUSTOMER_PAYMENT if tx.amount > 0 else Cat.OUTGOING

    def decide(self, tx: BankTransaction) -> Decision:
        category = self.classify(tx)
        if category in IGNORED_CATEGORIES:
            return Decision(category, Out.IGNORED, 0, "tipo_operazione")
        if category == Cat.RIBA_RETURN:
            return self.decide_riba_return(tx)
        if tx.amount < 0:
            return self.decide_outgoing(tx, category)
        return self.decide_payment(tx, category)

    # --- livello 0: insoluti e restituzioni ------------------------------------------

    def decide_riba_return(self, tx: BankTransaction) -> Decision:
        cat = Cat.RIBA_RETURN
        effect = parse_riba_effect(tx.description, self.rc.riba_effect_pattern)
        if tx.amount > 0:
            return Decision(cat, Out.QUEUED, 5, "insoluto_non_addebito", "insoluto con segno +")
        if effect is None:
            return Decision(
                cat,
                Out.QUEUED,
                5,
                "insoluto_senza_effetto",
                "numero effetto non trovato nella causale",
            )
        candidates = []
        for credit in self.session.scalars(
            select(BankTransaction).where(
                BankTransaction.tenant_id == self.tenant.id,
                BankTransaction.account_iban == tx.account_iban,
                BankTransaction.amount == -tx.amount,
                BankTransaction.booking_date <= tx.booking_date,
            )
        ):
            other = parse_riba_effect(credit.description, self.rc.riba_effect_pattern)
            if (
                other
                and other.effect == effect.effect
                and (effect.due_date is None or other.due_date == effect.due_date)
                and self.classify(credit) == Cat.RIBA_CREDIT
            ):
                candidates.append(credit)
        if len(candidates) != 1:
            return Decision(
                cat,
                Out.QUEUED,
                5,
                "insoluto_accredito_non_trovato",
                f"accrediti con effetto {effect.effect}: {len(candidates)}",
            )
        credit = candidates[0]
        customer_id = self.session.scalar(
            select(ReconciliationResult.customer_id).where(
                ReconciliationResult.tenant_id == self.tenant.id,
                ReconciliationResult.bank_transaction_id == credit.id,
            )
        )
        return Decision(
            cat,
            Out.LINKED,
            0,
            "riba_insoluta",
            f"effetto {effect.effect}",
            customer_id=customer_id,
            related_transaction_id=credit.id,
        )

    def decide_outgoing(self, tx: BankTransaction, category: str) -> Decision:
        if tx.payer_iban:
            since = tx.booking_date - timedelta(days=self.rc.refund_max_days)
            rows = self.session.execute(
                select(BankTransaction.id, ReconciliationResult.customer_id)
                .join(
                    ReconciliationResult,
                    (ReconciliationResult.tenant_id == BankTransaction.tenant_id)
                    & (ReconciliationResult.bank_transaction_id == BankTransaction.id),
                )
                .where(
                    BankTransaction.tenant_id == self.tenant.id,
                    BankTransaction.payer_iban == tx.payer_iban,
                    BankTransaction.amount == -tx.amount,
                    BankTransaction.booking_date.between(since, tx.booking_date),
                    ReconciliationResult.outcome == Out.QUEUED,
                    ReconciliationResult.category == Cat.CUSTOMER_PAYMENT,
                )
            ).all()
            if len(rows) == 1:
                ((credit_id, customer_id),) = rows
                return Decision(
                    Cat.REFUND,
                    Out.LINKED,
                    0,
                    "restituzione",
                    "restituzione di un incasso in coda (stesso IBAN e importo)",
                    customer_id=customer_id,
                    related_transaction_id=credit_id,
                )
        return Decision(category, Out.IGNORED, 0, "uscita")

    # --- incassi -------------------------------------------------------------------------

    def decide_payment(self, tx: BankTransaction, category: str) -> Decision:
        amount, text = tx.amount, tx.description or ""
        ident = self.index.identify(tx.payer_name, tx.payer_iban)
        refs = find_references(text, self.cfg.invoice_numbering, self.cfg.credit_note_numbering)
        seq_hint = find_installment_seq(text)
        effect = parse_riba_effect(text, self.rc.riba_effect_pattern)
        due_hint = effect.due_date if effect else None
        base: dict[str, Any] = {"customer_id": ident.customer_id, "customer_match": ident.how}
        notes: list[str] = []
        if ident.conflict:
            notes.append(ident.conflict)

        # Livello 1: numeri di fattura nel formato normale.
        if refs.invoices:
            invoices, missing = self.invoices_by_number(refs.invoices, tx.booking_date)
            if missing:
                notes.append("fatture citate non trovate: " + ", ".join(missing))
            elif invoices:
                d = self.level1(tx, category, ident, invoices, amount, seq_hint, due_hint, notes)
                if d is not None:
                    return d

        # Livello 2: cliente riconosciuto, nessun numero di fattura.
        if ident.customer_id and not refs.invoices:
            items = self.open_items(tx.booking_date, customer_id=ident.customer_id)
            combo, kind, why = self.level2_combination(items, amount, text)
            other = self.cited_elsewhere(text, items, combo) if combo is not None else None
            if other and combo is not None:  # other c'è solo con combo
                notes.append(f"la causale sembra citare la fattura {other}, diversa")
                return Decision(
                    category,
                    Out.PROPOSED,
                    3,
                    "cliente_importo_numero_diverso",
                    "; ".join(notes),
                    **base,
                    allocations=[(i, i.residual) for i in combo],
                    confidence=CONFIDENCE[3],
                )
            if combo is not None:
                return Decision(
                    category,
                    Out.MATCHED,
                    2,
                    f"cliente_{kind}",
                    **base,
                    allocations=[(i, i.residual) for i in combo],
                    confidence=CONFIDENCE[2],
                )
            if why:
                notes.append(why)

        # Livello 3: proposte.
        d = self.level3(tx, category, ident, refs.invoices, amount, text, notes)
        if d is not None:
            return d

        # Livello 4: LLM.
        d = self.level4(tx, category, ident, refs.invoices, amount, notes)
        if d is not None:
            return d

        # Livello 5: coda manuale.
        if not ident.customer_id and not ident.similar:
            notes.append("ordinante non riconosciuto")
        if len(text) >= SEPA_REMITTANCE_MAX and refs.invoices:
            notes.append(
                f"causale di {len(text)} caratteri (limite SEPA {SEPA_REMITTANCE_MAX}): "
                "l'elenco delle fatture è probabilmente incompleto"
            )
        return Decision(
            category, Out.QUEUED, 5, self.queue_rule(notes), "; ".join(notes) or None, **base
        )

    @staticmethod
    def queue_rule(notes: list[str]) -> str:
        text = " ".join(notes)
        if "non riconosciuto" in text:
            return "coda_cliente_sconosciuto"
        if "limite SEPA" in text:
            return "coda_causale_troncata"
        if "già pagat" in text or "supera il residuo" in text:
            return "coda_eccedenza"
        if "combinazioni" in text:
            return "coda_ambigua"
        return "coda_nessun_abbinamento"

    def level1(
        self,
        tx: BankTransaction,
        category: str,
        ident: Identification,
        invoices: list[Invoice],
        amount: Decimal,
        seq_hint: int | None,
        due_hint: date | None,
        notes: list[str],
    ) -> Decision | None:
        items = self.open_items(tx.booking_date, invoice_ids=[i.id for i in invoices])
        pending = [i for i in items if i.installment_id in self.pending_ids()]
        items = [i for i in items if i not in pending]
        if pending:
            notes.append("rate citate con un abbinamento già proposto")
        if len(invoices) == 1:
            declared = [
                i
                for i in items
                if (seq_hint and i.seq == seq_hint) or (due_hint and i.due_date == due_hint)
            ]
            if declared:  # rata dichiarata nella causale (art. 1193 c.c.): si rispetta
                items = declared
        open_total = sum((i.residual for i in items), ZERO)
        numbers = [i.number for i in invoices]
        customers = {i.customer_id for i in invoices}
        cid = customers.pop() if len(customers) == 1 else None
        base: dict[str, Any] = dict(customer_id=cid, customer_match="fattura",
                                    details={"fatture": numbers})  # fmt: skip
        if not items:
            notes.append(f"fatture citate già pagate ({', '.join(numbers)})")
            return None
        # Ogni fattura citata deve contribuire con almeno una rata.
        invoice_ids = {inv.id for inv in invoices}
        if len(items) <= self.rc.max_combination_items:
            combos = subsets_with_sum(items, amount)
        else:  # molte rate: ogni fattura con le sue rate più vecchie
            combos = per_invoice_prefixes(items, amount)
        partial = incomplete(combos)  # elenco incompleto: niente conferma
        combos = [c for c in combos if {i.invoice_id for i in c} == invoice_ids]
        # Fatture citate e importo esatto: due combinazioni che differiscono solo per il
        # centesimo di resto delle rate non sono un'ambiguità (si paga la più vecchia).
        combo = None if partial else pick_unique(combos, tolerate_rounding=True)
        if combo is not None:
            return Decision(
                category,
                Out.MATCHED,
                1,
                "numero_importo",
                **base,
                allocations=[(i, i.residual) for i in combo],
                confidence=CONFIDENCE[1],
            )
        if combos:
            notes.append(f"{len(combos)} combinazioni di rate con lo stesso importo")
            return None
        if amount > open_total:
            notes.append(f"importo {amount} supera il residuo {open_total} delle fatture citate")
            return None
        if len(invoices) == 1 and amount < open_total:
            parts = allocate_in_order(oldest_first(items), amount)
            gap = open_total - amount
            if gap <= self.rc.amount_tolerance:
                base["details"]["differenza"] = str(gap)  # es. spese trattenute dalla banca
            if ident.customer_id == cid and ident.customer_id is not None:
                return Decision(
                    category,
                    Out.MATCHED,
                    1,
                    "numero_acconto",
                    **base,
                    allocations=parts,
                    confidence=CONFIDENCE[1],
                )
            return Decision(
                category,
                Out.PROPOSED,
                3,
                "numero_acconto_ordinante_diverso",
                "acconto su una fattura citata, ma l'ordinante non è riconosciuto come il cliente",
                **base,
                allocations=parts,
                confidence=CONFIDENCE[3],
            )
        notes.append("importo diverso dal residuo delle fatture citate")
        return None

    def level2_combination(
        self, items: list[OpenItem], amount: Decimal, text: str
    ) -> tuple[Combination | None, str | None, str | None]:
        pending = self.pending_ids()
        items = [i for i in items if i.installment_id not in pending]
        found = structured_combinations(items, amount)
        month = find_month(text)
        if month:
            m, y = month
            in_month = [
                i
                for i in items
                if i.issue_date.month == m and (y is None or i.issue_date.year == y)
            ]
            if 0 < len(in_month) <= self.rc.max_combination_items:
                found["mese"] = subsets_with_sum(in_month, amount)
                if incomplete(found["mese"]):
                    return None, None, "troppe combinazioni di rate con lo stesso importo"
        tagged = [(kind, c) for kind, combos in found.items() for c in combos]
        combo = pick_unique(c for _, c in tagged)
        if combo is None:
            n = len({frozenset(i.installment_id for i in c) for _, c in tagged})
            return None, None, f"{n} combinazioni di rate con lo stesso importo" if n else None
        kind = next(k for k, c in tagged if signature(c) == signature(combo))
        return combo, kind, None

    def cited_elsewhere(self, text: str, items: list[OpenItem], combo: Combination) -> str | None:
        """Numero di fattura (scritto in altro formato) che indica un'altra fattura aperta del
        cliente, non una di quelle abbinate: allora l'abbinamento non è certo."""
        variants = find_variant_numbers(text)
        if not variants:
            return None

        def cited(number: str) -> bool:
            parts = number_parts(number, self.cfg.invoice_numbering)
            if not parts:
                return False
            return any(n == parts[0] and (y is None or y == parts[1]) for n, y in variants)

        if any(cited(i.invoice_number) for i in combo):
            return None
        others = sorted({i.invoice_number for i in items if cited(i.invoice_number)})
        return others[0] if others else None

    def level3(
        self,
        tx: BankTransaction,
        category: str,
        ident: Identification,
        cited: tuple[str, ...],
        amount: Decimal,
        text: str,
        notes: list[str],
    ) -> Decision | None:
        """Proposte: mai confermate in automatico."""
        candidates = [ident.customer_id] if ident.customer_id else [c for c, _ in ident.similar]
        if not candidates:
            return None
        how = ident.how or "nome_simile"
        pending = self.pending_ids()

        def proposal(rule: str, reason: str, cid: int, parts) -> Decision:
            return Decision(
                category,
                Out.PROPOSED,
                3,
                rule,
                reason,
                customer_id=cid,
                customer_match=how,
                allocations=parts,
                confidence=CONFIDENCE[3],
            )

        # Numero scritto in un altro formato, sulle fatture dei clienti candidati.
        variants = [] if cited else find_variant_numbers(text)
        if variants:
            hits = []
            for cid in candidates:
                items = [
                    i
                    for i in self.open_items(tx.booking_date, customer_id=cid)
                    if i.installment_id not in pending
                ]
                for inv_id in {i.invoice_id for i in items}:
                    inv_items = [i for i in items if i.invoice_id == inv_id]
                    parts = number_parts(inv_items[0].invoice_number, self.cfg.invoice_numbering)
                    if parts and any(
                        n == parts[0] and (y is None or y == parts[1]) for n, y in variants
                    ):
                        hits.append((cid, inv_items))
            exact = [(c, s) for c, its in hits if (s := unique_subset(its, amount)) is not None]
            if len(exact) == 1:
                cid, subset = exact[0]
                return proposal(
                    "numero_variante",
                    "numero fattura scritto in un altro formato",
                    cid,
                    [(i, i.residual) for i in subset],
                )
            partial = [(c, its) for c, its in hits if amount < sum((i.residual for i in its), ZERO)]
            if not exact and len(partial) == 1:
                cid, its = partial[0]
                return proposal(
                    "numero_variante_acconto",
                    "acconto su un numero fattura scritto in un altro formato",
                    cid,
                    allocate_in_order(oldest_first(its), amount),
                )

        if cited:
            return None
        # Nome simile (cliente non certo): stesse combinazioni del livello 2, solo proposte.
        if not ident.customer_id and len(candidates) == 1:
            items = self.open_items(tx.booking_date, customer_id=candidates[0])
            combo, _, _ = self.level2_combination(items, amount, text)
            if combo is not None:
                return proposal(
                    "nome_simile",
                    "ordinante con nome simile al cliente",
                    candidates[0],
                    [(i, i.residual) for i in combo],
                )
        # Importo poco minore di una sola rata (spese bancarie trattenute).
        if len(candidates) == 1:
            tol = self.rc.amount_tolerance
            near = [
                i
                for i in self.open_items(tx.booking_date, customer_id=candidates[0])
                if i.installment_id not in pending and amount < i.residual <= amount + tol
            ]
            if len(near) == 1:
                d = proposal(
                    "importo_in_tolleranza",
                    f"importo inferiore di {_eur(near[0].residual - amount)} a una rata "
                    "(probabili spese bancarie)",
                    candidates[0],
                    [(near[0], amount)],
                )
                d.details["differenza"] = str(near[0].residual - amount)
                return d
        return None

    def level4(
        self,
        tx: BankTransaction,
        category: str,
        ident: Identification,
        cited: tuple[str, ...],
        amount: Decimal,
        notes: list[str],
    ) -> Decision | None:
        if self.llm is None or self.result.llm_calls >= self.rc.llm.max_calls:
            return None
        candidates = [ident.customer_id] if ident.customer_id else [c for c, _ in ident.similar]
        if not candidates:
            return None
        pending = self.pending_ids()
        items = [
            i
            for cid in candidates
            for i in self.open_items(tx.booking_date, customer_id=cid)
            if i.installment_id not in pending
        ][: self.rc.llm.max_candidates]
        if not items:
            return None
        request = {
            "causale": tx.description or "",
            "ordinante": tx.payer_name or "",
            "importo": str(amount),
            "data": tx.booking_date.isoformat(),
            "rate_aperte": [
                {
                    "id": i.installment_id,
                    "fattura": i.invoice_number,
                    "data_fattura": i.issue_date.isoformat(),
                    "rata": i.seq,
                    "scadenza": i.due_date.isoformat() if i.due_date else None,
                    "residuo": str(i.residual),
                }
                for i in items
            ],
        }
        self.result.llm_calls += 1
        answer = self.llm(request)
        if not answer:
            notes.append("LLM: nessuna proposta")
            return None
        chosen_ids, confidence, why = answer
        by_id = {i.installment_id: i for i in items}
        if not chosen_ids or any(c not in by_id for c in chosen_ids):
            notes.append("LLM: proposta non valida")
            return None
        chosen = oldest_first(by_id[c] for c in set(chosen_ids))
        total = sum((i.residual for i in chosen), ZERO)
        if amount > total:  # il codice verifica: il modello non decide gli importi
            notes.append("LLM: rate proposte con residuo inferiore all'importo")
            return None
        customers = {i.customer_id for i in chosen}
        d = Decision(
            category,
            Out.PROPOSED,
            4,
            "llm",
            why[:500],
            customer_id=customers.pop() if len(customers) == 1 else None,
            customer_match=ident.how or "nome_simile",
            allocations=allocate_in_order(chosen, amount),
            confidence=max(Decimal("0"), min(confidence, Decimal("0.9"))),
        )
        return d

    # --- dati ----------------------------------------------------------------------------

    def invoices_by_number(
        self, numbers: tuple[str, ...], booking: date
    ) -> tuple[list[Invoice], list[str]]:
        found, missing = [], []
        for number in numbers:
            rows = list(
                self.session.scalars(
                    select(Invoice).where(
                        Invoice.tenant_id == self.tenant.id,
                        Invoice.number == number,
                        Invoice.document_type.not_in(CREDIT_NOTE_TYPES),
                        Invoice.issue_date <= booking,
                    )
                )
            )
            if len(rows) == 1:
                found.append(rows[0])
            else:
                missing.append(number if not rows else f"{number} (ambiguo)")
        return found, missing

    def open_items(
        self,
        booking: date,
        *,
        customer_id: int | None = None,
        invoice_ids: list[int] | None = None,
    ) -> list[OpenItem]:
        query = (
            select(ib, Invoice.number, Invoice.issue_date)
            .join(Invoice, (Invoice.tenant_id == ib.c.tenant_id) & (Invoice.id == ib.c.invoice_id))
            .where(
                ib.c.tenant_id == self.tenant.id, ib.c.residual > 0, Invoice.issue_date <= booking
            )
        )
        if customer_id is not None:
            query = query.where(ib.c.customer_id == customer_id)
        if invoice_ids is not None:
            query = query.where(ib.c.invoice_id.in_(invoice_ids))
        return oldest_first(
            OpenItem(
                installment_id=r.installment_id,
                invoice_id=r.invoice_id,
                invoice_number=r.number,
                issue_date=r.issue_date,
                customer_id=r.customer_id,
                seq=r.seq,
                due_date=r.due_date,
                residual=Decimal(r.residual),
            )
            for r in self.session.execute(query)
        )

    def pending_ids(self) -> set[int]:
        return set(
            self.session.scalars(
                select(Allocation.installment_id).where(
                    Allocation.tenant_id == self.tenant.id,
                    Allocation.status == AllocationStatus.PROPOSED,
                )
            )
        )

    # --- scrittura -----------------------------------------------------------------------

    def apply(
        self, tx: BankTransaction, d: Decision, existing: ReconciliationResult | None
    ) -> ReconciliationResult:
        if existing is not None and self._key(existing) == d.key():
            self.result.unchanged += 1
            return existing
        self.result.count(d)
        method = LEVEL_METHOD.get(d.level)
        for item, amount in d.allocations:
            confirmed = d.outcome == Out.MATCHED
            self.session.add(
                Allocation(
                    tenant_id=self.tenant.id,
                    installment_id=item.installment_id,
                    bank_transaction_id=tx.id,
                    amount=amount,
                    status=AllocationStatus.CONFIRMED if confirmed else AllocationStatus.PROPOSED,
                    method=method,
                    confidence=d.confidence,
                    confirmed_at=self.now if confirmed else None,
                    confirmed_by=ACTOR if confirmed else None,
                )
            )
            self.session.flush()  # i trigger controllano dovuto e disponibile a ogni riga
            self.result.allocations += 1
        if d.allocations:
            d.details["allocazioni"] = [
                {
                    "rata": i.installment_id,
                    "fattura": i.invoice_number,
                    "seq": i.seq,
                    "importo": str(a),
                }
                for i, a in d.allocations
            ]
        if d.rule == "riba_insoluta":
            self.reverse_riba(tx, d)
        if d.rule == "restituzione":
            self.mark_refunded(tx, d)
        if existing is None:
            existing = ReconciliationResult(tenant_id=self.tenant.id, bank_transaction_id=tx.id)
            self.session.add(existing)
        existing.category, existing.outcome, existing.level = d.category, d.outcome, d.level
        existing.rule, existing.reason, existing.customer_id = d.rule, d.reason, d.customer_id
        existing.customer_match = d.customer_match
        existing.related_transaction_id = d.related_transaction_id
        existing.decided_by = ACTOR
        existing.details = d.details
        self.session.flush()
        if d.outcome == Out.MATCHED:
            self.learn_iban(tx, d)
        self.event(f"payment_{d.outcome}", tx, d)
        return existing

    def reverse_riba(self, tx: BankTransaction, d: Decision) -> None:
        credit_id = d.related_transaction_id
        allocations = self.session.scalars(
            select(Allocation).where(
                Allocation.tenant_id == self.tenant.id,
                Allocation.bank_transaction_id == credit_id,
                Allocation.status != AllocationStatus.CANCELLED,
            )
        ).all()
        for a in allocations:
            a.status = AllocationStatus.CANCELLED
            a.cancelled_at, a.cancelled_by = self.now, ACTOR
            a.cancel_reason = f"RiBa insoluta: addebito del {tx.booking_date} (movimento {tx.id})"
            self.result.cancelled += 1
        d.details["allocazioni_annullate"] = [a.id for a in allocations]
        credit_result = self.session.scalar(
            select(ReconciliationResult).where(
                ReconciliationResult.tenant_id == self.tenant.id,
                ReconciliationResult.bank_transaction_id == credit_id,
            )
        )
        if credit_result is not None:
            credit_result.outcome = Out.REVERSED
            credit_result.related_transaction_id = tx.id
            credit_result.reason = "RiBa tornata insoluta"
        self.session.flush()

    def mark_refunded(self, tx: BankTransaction, d: Decision) -> None:
        credit_result = self.session.scalars(  # c'è sempre: è il movimento restituito
            select(ReconciliationResult).where(
                ReconciliationResult.tenant_id == self.tenant.id,
                ReconciliationResult.bank_transaction_id == d.related_transaction_id,
            )
        ).one()
        credit_result.outcome = Out.REFUNDED
        credit_result.related_transaction_id = tx.id
        credit_result.reason = (credit_result.reason or "") + "; restituito al cliente"

    def learn_iban(self, tx: BankTransaction, d: Decision) -> None:
        """IBAN dell'ordinante -> cliente, dopo un abbinamento confermato.

        Confermato solo se il nome dell'ordinante è proprio quello del cliente (uguale, non
        troncato). Negli altri casi (pagatore del gruppo, nome troncato, IBAN già di un
        altro cliente) è solo suggerito: lo conferma una persona.
        """
        customers = {i.customer_id for i, _ in d.allocations}
        if not tx.payer_iban or len(customers) != 1:
            return
        cid = customers.pop()
        known = self.index.ibans.get(tx.payer_iban, {})
        if cid in known:
            return
        name_cid, how = self.index.by_name(tx.payer_name)
        if name_cid == cid and how == "nome" and not known:
            status, note = BankAccountStatus.CONFIRMED, "nome dell'ordinante uguale al cliente"
            self.result.ibans_learned += 1
        else:
            status = BankAccountStatus.SUGGESTED
            note = (
                "IBAN già di un altro cliente"
                if known
                else (
                    "nome troncato dalla banca" if name_cid == cid else "ordinante con nome diverso"
                )
            )
            self.result.ibans_suggested += 1
        confirmed = status == BankAccountStatus.CONFIRMED
        self.session.add(
            CustomerBankAccount(
                tenant_id=self.tenant.id,
                customer_id=cid,
                iban=tx.payer_iban,
                status=status,
                learned_from_transaction_id=tx.id,
                decided_at=self.now if confirmed else None,
                decided_by=ACTOR if confirmed else None,
                note=note,
            )
        )
        self.index.learn(tx.payer_iban, cid, status)

    def event(self, event_type: str, tx: BankTransaction, d: Decision) -> None:
        # Solo identificativi e decisioni: niente causale né nomi (dati personali).
        self.session.add(
            Event(
                tenant_id=self.tenant.id,
                actor_type=ActorType.SYSTEM,
                actor=ACTOR,
                event_type=event_type,
                entity_type="bank_transaction",
                entity_id=tx.id,
                customer_id=d.customer_id,
                reason=d.reason,
                payload={
                    "categoria": d.category,
                    "livello": d.level,
                    "regola": d.rule,
                    "importo": str(tx.amount),
                    "collegato": d.related_transaction_id,
                    "allocazioni": d.details.get("allocazioni", []),
                },
            )
        )


def reconcile(
    session: Session, cfg: TenantConfig, tenant: Tenant, llm: LlmProposer | None = None
) -> RunResult:
    return Reconciler(session, cfg, tenant, llm=llm).run()


def queue_counts(session: Session, tenant_id: int) -> dict[str, int]:
    rows = session.execute(
        select(ReconciliationResult.outcome, func.count())
        .where(ReconciliationResult.tenant_id == tenant_id)
        .group_by(ReconciliationResult.outcome)
    )
    return dict(rows.all())
