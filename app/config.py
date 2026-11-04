"""Configurazione per azienda: config/tenants/<slug>.yaml.

Tutto ciò che dipende dall'azienda sta qui, non nel codice. Il caricamento controlla le
chiavi necessarie e segnala gli errori con il percorso della chiave.
"""

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.identifiers import is_valid_iban, is_valid_vat
from app.models import Tenant
from app.models.enums import ContactRole, TransactionCategory
from app.scheduling.terms import EndOfMonth, TermsRule, make_rule

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config" / "tenants"
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class CsvFormat:
    delimiter: str = ";"
    encoding: str = "utf-8"
    date_format: str = "%d/%m/%Y"
    decimal_separator: str = ","
    thousands_separator: str = "."
    columns: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ContactMapping:
    role: str
    primary: bool = False
    name: str | None = None
    email: str | None = None
    phone: str | None = None


@dataclass(frozen=True)
class BankAccount:
    key: str
    bank_name: str
    iban: str
    riba: bool = False


@dataclass(frozen=True)
class SchedulingConfig:
    end_of_month: EndOfMonth = EndOfMonth.ADD_DAYS_THEN_EOM
    holidays_subdivision: str | None = None  # es. "BG": aggiunge il patrono
    aging_buckets: tuple[int, ...] = (30, 60, 90)  # non scaduto, 1-30, 31-60, 61-90, >90
    default_terms: str | None = None  # termini se il cliente non ne ha (None = non calcolare)
    excluded_months: tuple[int, ...] = ()  # mesi esclusi per tutti i clienti
    excluded_shift_day: int = 10  # giorno del mese successivo a cui slitta la scadenza


@dataclass(frozen=True)
class OperationRule:
    """Tipo di movimento riconosciuto da un testo nella descrizione dell'operazione."""

    match: str  # confronto senza distinzione tra maiuscole e minuscole
    category: str  # TransactionCategory


@dataclass(frozen=True)
class LlmConfig:
    enabled: bool = False
    model: str = ""
    effort: str = "low"  # low / medium / high / xhigh / max
    max_calls: int = 50  # chiamate massime per esecuzione
    max_candidates: int = 40  # rate aperte passate al modello


@dataclass(frozen=True)
class ReconciliationConfig:
    operation_categories: tuple[OperationRule, ...] = ()
    # Causale delle RiBa: numero effetto e scadenza (collega l'insoluto all'accredito).
    riba_effect_pattern: str | None = None
    # Differenza massima per proporre un abbinamento con importo diverso (spese bancarie).
    amount_tolerance: Decimal = Decimal("25.00")
    name_similarity: int = 90  # soglia rapidfuzz 0-100 per proporre un cliente dal nome
    truncated_name_min_length: int = 20  # nome dell'ordinante troncato dalla banca
    max_combination_items: int = 16  # rate considerate nelle combinazioni libere
    refund_max_days: int = 120  # restituzione di un incasso entro N giorni
    llm: LlmConfig = field(default_factory=LlmConfig)


@dataclass(frozen=True)
class TenantConfig:
    slug: str
    legal_name: str
    vat_country: str
    vat_number: str
    bank_accounts: tuple[BankAccount, ...]
    due_date_max_days: int
    customers_csv: CsvFormat | None
    contacts: tuple[ContactMapping, ...]
    invoices_csv: CsvFormat | None
    invoice_document_types: dict[str, str]
    invoice_payment_methods: dict[str, str]
    bank_csv: CsvFormat | None
    bank_file_accounts: dict[str, str]  # glob sul nome file -> chiave del conto
    payment_terms: dict[str, dict[str, Any]]
    payment_terms_overrides: dict[str, dict[str, Any]] = field(default_factory=dict)
    scheduling: SchedulingConfig = field(default_factory=SchedulingConfig)
    # Formati di numerazione ({n} progressivo, {year} anno): servono a leggere le causali.
    invoice_numbering: str = "{n}/{year}"
    credit_note_numbering: str | None = None
    reconciliation: ReconciliationConfig = field(default_factory=ReconciliationConfig)
    raw: dict[str, Any] = field(repr=False, default_factory=dict)

    def terms_rule(self, code: str, excluded_months: list[int] | None = None) -> TermsRule:
        """Regola completa per un codice termini, con le impostazioni dell'azienda.

        I mesi esclusi indicati per il codice o per il cliente sostituiscono quelli generali.
        """
        s = self.scheduling
        months = s.excluded_months if excluded_months is None else tuple(excluded_months)
        return make_rule(code, s.end_of_month, months, s.excluded_shift_day)

    def account(self, key: str) -> BankAccount:
        for a in self.bank_accounts:
            if a.key == key:
                return a
        raise ConfigError(f"{self.slug}: conto '{key}' non presente in bank_accounts")


def _get(data: dict, path: str, required: bool = True, default: Any = None) -> Any:
    node: Any = data
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            if required:
                raise ConfigError(f"chiave mancante: {path}")
            return default
        node = node[part]
    return node


def _csv_format(
    data: dict | None, path: str, required_columns: tuple[str, ...]
) -> CsvFormat | None:
    if data is None:
        return None
    columns = data.get("columns") or {}
    missing = [c for c in required_columns if c not in columns]
    if missing:
        raise ConfigError(f"{path}.columns: mancano {', '.join(missing)}")
    fmt_fields = {
        k: data[k] for k in CsvFormat.__dataclass_fields__ if k in data and k != "columns"
    }
    return CsvFormat(columns={k: str(v) for k, v in columns.items()}, **fmt_fields)


def load_tenant_config(slug: str, config_dir: Path = CONFIG_DIR) -> TenantConfig:
    if not SLUG_RE.match(slug):
        raise ConfigError(f"slug non valido: {slug!r}")
    path = config_dir / f"{slug}.yaml"
    if not path.exists():
        raise ConfigError(f"configurazione non trovata: {path}")
    with path.open(encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    try:
        return _parse(slug, data)
    except ConfigError as exc:
        raise ConfigError(f"{path.name}: {exc}") from exc


def _parse(slug: str, data: dict) -> TenantConfig:
    country = _get(data, "company.country")
    vat = str(_get(data, "company.vat_number"))
    if not is_valid_vat(country, vat):
        raise ConfigError(f"company.vat_number non valida: {vat}")

    accounts = []
    for i, a in enumerate(_get(data, "bank_accounts")):
        if not is_valid_iban(a["iban"]):
            raise ConfigError(f"bank_accounts[{i}].iban non valido")
        accounts.append(BankAccount(a["key"], a["bank_name"], a["iban"], bool(a.get("riba"))))

    imports = _get(data, "imports", required=False, default={}) or {}
    cust = imports.get("customers_csv")
    customers_csv = _csv_format(cust, "imports.customers_csv", ("legal_name",))
    for i, c in enumerate((cust or {}).get("contacts", [])):
        if c.get("role") not in {r.value for r in ContactRole}:
            raise ConfigError(f"imports.customers_csv.contacts[{i}].role non valido")
    contacts = tuple(
        ContactMapping(
            role=c["role"],
            primary=bool(c.get("primary")),
            name=c.get("name"),
            email=c.get("email"),
            phone=c.get("phone"),
        )
        for c in (cust or {}).get("contacts", [])
    )
    inv = imports.get("invoices_csv")
    invoices_csv = _csv_format(
        inv,
        "imports.invoices_csv",
        ("document_type", "number", "issue_date", "customer_vat_number", "customer_name", "total"),
    )
    bank = imports.get("bank_statement_csv")
    bank_csv = _csv_format(bank, "imports.bank_statement_csv", ("booking_date", "description"))
    if bank_csv and not (
        {"debit", "credit"} <= bank_csv.columns.keys() or "amount" in bank_csv.columns
    ):
        raise ConfigError("imports.bank_statement_csv.columns: servono debit+credit oppure amount")
    bank_file_accounts = dict((bank or {}).get("accounts") or {})
    keys = {a.key for a in accounts}
    for pattern, key in bank_file_accounts.items():
        if key not in keys:
            raise ConfigError(f"imports.bank_statement_csv.accounts[{pattern!r}]: conto {key!r}")

    sched_raw = data.get("scheduling") or {}
    try:
        scheduling = SchedulingConfig(
            end_of_month=EndOfMonth(sched_raw.get("end_of_month", EndOfMonth.ADD_DAYS_THEN_EOM)),
            holidays_subdivision=sched_raw.get("holidays_subdivision"),
            aging_buckets=tuple(int(x) for x in sched_raw.get("aging_buckets", (30, 60, 90))),
            default_terms=sched_raw.get("default_terms"),
            excluded_months=tuple(int(x) for x in sched_raw.get("excluded_months") or ()),
            excluded_shift_day=int(sched_raw.get("excluded_shift_day", 10)),
        )
    except ValueError as exc:
        raise ConfigError(f"scheduling: {exc}") from exc
    buckets = scheduling.aging_buckets
    if not buckets or list(buckets) != sorted(set(buckets)) or buckets[0] < 1:
        raise ConfigError("scheduling.aging_buckets: servono soglie crescenti maggiori di 0")

    payment_terms = {}
    for code, entry in (data.get("payment_terms") or {}).items():
        if not isinstance(entry, dict) or "terms" not in entry:
            raise ConfigError(f"payment_terms.{code}: serve almeno 'terms'")
        payment_terms[str(code)] = entry
    overrides = {}
    for code, entry in (data.get("payment_terms_overrides") or {}).items():
        overrides[str(code)] = entry if isinstance(entry, dict) else {"terms": entry}
        if "terms" not in overrides[str(code)]:
            raise ConfigError(f"payment_terms_overrides.{code}: serve 'terms'")

    def check_rule(where: str, code: str, months: list[int] | None) -> None:
        try:
            m = scheduling.excluded_months if months is None else tuple(months)
            make_rule(code, scheduling.end_of_month, m, scheduling.excluded_shift_day)
        except ValueError as exc:
            raise ConfigError(f"{where}: {exc}") from exc

    for code, entry in payment_terms.items():
        check_rule(f"payment_terms.{code}", entry["terms"], entry.get("excluded_months"))
    for code, entry in overrides.items():
        check_rule(f"payment_terms_overrides.{code}", entry["terms"], entry.get("excluded_months"))
    if scheduling.default_terms:
        check_rule("scheduling.default_terms", scheduling.default_terms, None)

    numbering = data.get("numbering") or {}
    invoice_numbering = str(numbering.get("invoice", "{n}/{year}"))
    credit_note_numbering = numbering.get("credit_note")
    for key, fmt in (("invoice", invoice_numbering), ("credit_note", credit_note_numbering)):
        if fmt is not None and ("{n}" not in fmt or "{year}" not in fmt):
            raise ConfigError(f"numbering.{key}: servono {{n}} e {{year}}")

    return TenantConfig(
        slug=slug,
        legal_name=_get(data, "company.legal_name"),
        vat_country=country,
        vat_number=vat,
        bank_accounts=tuple(accounts),
        due_date_max_days=int(
            _get(imports, "fatturapa.due_date_max_days", required=False, default=365)
        ),
        customers_csv=customers_csv,
        contacts=contacts,
        invoices_csv=invoices_csv,
        invoice_document_types=dict((inv or {}).get("document_types") or {}),
        invoice_payment_methods=dict((inv or {}).get("payment_methods") or {}),
        bank_csv=bank_csv,
        bank_file_accounts=bank_file_accounts,
        payment_terms=payment_terms,
        payment_terms_overrides=overrides,
        scheduling=scheduling,
        invoice_numbering=invoice_numbering,
        credit_note_numbering=credit_note_numbering,
        reconciliation=_reconciliation(data.get("reconciliation") or {}),
        raw=data,
    )


def _reconciliation(raw: dict) -> ReconciliationConfig:
    rules = []
    for i, r in enumerate(raw.get("operation_categories") or []):
        if not isinstance(r, dict) or not r.get("match"):
            raise ConfigError(f"reconciliation.operation_categories[{i}]: serve 'match'")
        if r.get("category") not in {c.value for c in TransactionCategory}:
            raise ConfigError(f"reconciliation.operation_categories[{i}].category non valida")
        rules.append(OperationRule(str(r["match"]), r["category"]))
    pattern = raw.get("riba_effect_pattern")
    if pattern is not None:
        try:
            compiled = re.compile(pattern)
        except re.error as exc:
            raise ConfigError(f"reconciliation.riba_effect_pattern: {exc}") from exc
        if "effect" not in compiled.groupindex:
            raise ConfigError("reconciliation.riba_effect_pattern: serve il gruppo (?P<effect>...)")
    llm_raw = raw.get("llm") or {}
    llm = LlmConfig(
        enabled=bool(llm_raw.get("enabled", False)),
        model=str(llm_raw.get("model", "")),
        effort=str(llm_raw.get("effort", "low")),
        max_calls=int(llm_raw.get("max_calls", 50)),
        max_candidates=int(llm_raw.get("max_candidates", 40)),
    )
    if llm.effort not in ("low", "medium", "high", "xhigh", "max"):
        raise ConfigError("reconciliation.llm.effort: low, medium, high, xhigh o max")
    if llm.enabled and not llm.model:
        raise ConfigError("reconciliation.llm.model: obbligatorio se llm.enabled")
    try:
        tolerance = Decimal(str(raw.get("amount_tolerance", "25.00")))
    except InvalidOperation as exc:
        raise ConfigError("reconciliation.amount_tolerance non valida") from exc
    if tolerance < 0:
        raise ConfigError("reconciliation.amount_tolerance negativa")
    similarity = int(raw.get("name_similarity", 90))
    if not 50 <= similarity <= 100:
        raise ConfigError("reconciliation.name_similarity: tra 50 e 100")
    return ReconciliationConfig(
        operation_categories=tuple(rules),
        riba_effect_pattern=pattern,
        amount_tolerance=tolerance,
        name_similarity=similarity,
        truncated_name_min_length=int(raw.get("truncated_name_min_length", 20)),
        max_combination_items=int(raw.get("max_combination_items", 16)),
        refund_max_days=int(raw.get("refund_max_days", 120)),
        llm=llm,
    )


def sync_tenant(session: Session, cfg: TenantConfig) -> Tenant:
    """Crea il tenant dal file di configurazione o ne aggiorna la ragione sociale.

    La P.IVA è l'identità dell'azienda: se nel database è diversa ci si ferma.
    """
    tenant = session.scalar(select(Tenant).where(Tenant.slug == cfg.slug))
    if tenant is None:
        tenant = Tenant(
            slug=cfg.slug,
            legal_name=cfg.legal_name,
            vat_country=cfg.vat_country,
            vat_number=cfg.vat_number,
        )
        session.add(tenant)
    elif (tenant.vat_country, tenant.vat_number) != (cfg.vat_country, cfg.vat_number):
        raise ConfigError(
            f"{cfg.slug}: P.IVA nel database ({tenant.vat_number}) diversa da quella "
            f"della configurazione ({cfg.vat_number})"
        )
    else:
        tenant.legal_name = cfg.legal_name
    session.flush()
    return tenant
