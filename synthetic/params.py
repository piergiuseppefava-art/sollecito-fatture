"""Parametri dello scenario sintetico. Il seed si passa a parte."""

from dataclasses import dataclass, field, fields, replace
from datetime import date, timedelta
from decimal import Decimal

from synthetic.util import add_months

PROFILES = ("puntuale", "lieve", "cronico", "problematico")

# Casi difficili iniettati apposta: ciascuno compare almeno `hard_case_min` volte.
PAYMENT_CASES = (
    "cumulativo_mese",  # un bonifico per 4+ fatture, causale "saldo fatture <mese>"
    "parziale_senza_causale",
    "numero_scritto_male",
    "pagatore_gruppo",  # paga una società del gruppo con P.IVA e IBAN diversi
    "riba_insoluta",
    "nc_su_scaduta",  # nota di credito su una fattura già scaduta
    "spese_trattenute",  # importo ridotto di qualche euro
    "pagamento_doppio",
)
DOCUMENT_CASES = (
    "senza_dati_pagamento",  # XML senza DatiPagamento
    "scadenza_non_plausibile",  # DataScadenzaPagamento sbagliata nell'XML
    "rate_non_quadrano",  # somma ImportoPagamento diversa dal totale documento
)
CUSTOMER_CASES = ("senza_email_amministrativa",)
HARD_CASES = PAYMENT_CASES + DOCUMENT_CASES + CUSTOMER_CASES


# Dimensioni dello scenario: quello ridotto (--small) ha le sue.
SIZE_KEYS = ("months", "n_customers", "n_foreign", "invoices_per_month", "annual_revenue",
             "hard_case_min")  # fmt: skip


@dataclass(frozen=True)
class Params:
    tenant: str = "lorvani"
    start: date = date(2025, 11, 1)
    months: int = 12
    n_customers: int = 40
    n_foreign: int = 2
    profile_shares: dict[str, float] = field(
        default_factory=lambda: {
            "puntuale": 0.50,
            "lieve": 0.25,
            "cronico": 0.15,
            "problematico": 0.10,
        }
    )
    # Termini assegnati ai clienti italiani (gli esteri pagano 30DF a bonifico).
    terms_mix: dict[str, float] = field(
        default_factory=lambda: {"30DF": 0.20, "60FM": 0.35, "90FM": 0.30, "60-120FM": 0.15}
    )
    foreign_terms: str = "30DF"  # i clienti esteri pagano a bonifico con questi termini
    riba_share: float = 0.35
    invoices_per_month: tuple[int, int] = (150, 250)
    annual_revenue: Decimal = Decimal("15000000")  # imponibile annuo indicativo
    credit_note_share: float = 0.02
    hard_case_min: int = 4

    @property
    def end(self) -> date:
        """Ultimo giorno del periodo (incluso)."""
        return add_months(self.start, self.months) - timedelta(days=1)

    @property
    def reference_date(self) -> date:
        """Data di riferimento: l'estratto conto arriva fin qui."""
        return self.end

    def scaled(self, factor: int) -> "Params":
        """N volte clienti, fatture al mese e fatturato (misure su volumi grandi); mesi,
        termini e quote restano: lo stesso tipo di dati, solo di più."""
        lo, hi = self.invoices_per_month
        return replace(self, n_customers=self.n_customers * factor,
                       n_foreign=self.n_foreign * factor,
                       invoices_per_month=(lo * factor, hi * factor),
                       annual_revenue=self.annual_revenue * factor)  # fmt: skip

    @classmethod
    def small(cls) -> "Params":
        """Scenario ridotto per i test automatici."""
        return cls(
            months=6,
            n_customers=15,
            n_foreign=1,
            invoices_per_month=(40, 60),
            annual_revenue=Decimal("3000000"),
            hard_case_min=1,
        )

    @classmethod
    def for_tenant(cls, slug: str, tenant: dict, small: bool = False) -> "Params":
        """Scenario dell'azienda: i valori predefiniti, corretti da `synthetic.scenario`
        (o `synthetic.small` per lo scenario ridotto) del suo file."""
        base = replace(cls.small() if small else cls(), tenant=slug)
        synthetic = tenant.get("synthetic") or {}
        scenario = synthetic.get("scenario") or {}
        allowed = {f.name for f in fields(cls)} - {"tenant"}
        unknown = (set(scenario) | set(synthetic.get("small") or {})) - allowed
        if unknown:
            raise ValueError(f"synthetic: chiavi non previste {', '.join(sorted(unknown))}")
        values = dict(scenario)
        if small:
            # Dello scenario completo restano termini e quote, non le dimensioni.
            values = {k: v for k, v in values.items() if k not in SIZE_KEYS}
            values |= synthetic.get("small") or {}
        if "start" in values and not isinstance(values["start"], date):
            values["start"] = date.fromisoformat(str(values["start"]))
        if "annual_revenue" in values:
            values["annual_revenue"] = Decimal(str(values["annual_revenue"]))
        if "invoices_per_month" in values:
            values["invoices_per_month"] = tuple(int(x) for x in values["invoices_per_month"])
        for key in ("profile_shares", "terms_mix"):
            if key in values:
                values[key] = {str(k): float(v) for k, v in values[key].items()}
        return replace(base, **values)
