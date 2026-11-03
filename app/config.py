"""Configurazione per azienda: config/tenants/<slug>.yaml.

Tutto ciò che dipende dall'azienda sta qui, non nel codice. Il caricamento controlla le
chiavi necessarie e segnala gli errori con il percorso della chiave.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.identifiers import is_valid_iban, is_valid_vat
from app.models import Tenant
from app.models.enums import ContactRole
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
        raw=data,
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
