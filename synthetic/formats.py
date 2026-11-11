"""Come l'azienda esporta i suoi dati: formati dei CSV, nomi dei file, parole della banca.

Il generatore li legge dal file dell'azienda (`imports`, più la sezione `synthetic`), così
una seconda azienda finta con un altro gestionale e un'altra banca si ottiene scrivendo
solo il suo YAML. Lettura indipendente da `app/config.py`: chi scrive i file e chi li
importa interpretano la stessa configurazione ciascuno per conto proprio.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

# Nomi usati se la configurazione non ne indica altri (gli stessi dell'importazione).
DEFAULT_FILES = {
    "customers_csv": "anagrafica_clienti.csv",
    "invoices_csv": "scadenzario_gestionale.csv",
}

# Testo della "descrizione operazione" per ogni tipo di movimento, come lo scrive la banca.
# Un'altra banca usa altre parole: si cambiano in `synthetic.bank` (e di conseguenza in
# `reconciliation.operation_categories`, che è ciò che l'applicazione legge).
BANK_WORDING = {
    "transfer_in": "BONIFICO SEPA A VOSTRO FAVORE",
    "transfer_in_foreign": "BONIFICO SEPA DALL'ESTERO A VOSTRO FAVORE",
    "transfer_out": "BONIFICO SEPA A FAVORE DI",
    "riba_credit": "ACCREDITO EFFETTO RIBA",
    "riba_return": "INSOLUTO EFFETTO RIBA",
    "riba_return_fee": "COMMISSIONI SU EFFETTO INSOLUTO",
    "riba_fees": "COMMISSIONI INCASSO EFFETTI",
    "internal_transfer": "GIROCONTO",
    "closing_fees": "COMPETENZE DI CHIUSURA",
    "interest": "INTERESSI CREDITORI",
    "payroll": "DISPOSIZIONE STIPENDI",
    "taxes": "PAGAMENTO DELEGA F24",
    "direct_debit": "ADDEBITO DIRETTO SDD",
    # Causale delle RiBa: {effect} numero dell'effetto, {due} scadenza gg/mm/aaaa.
    "riba_effect": "EFF. N. {effect:06d} SCAD. {due}",
}


class FormatError(ValueError):
    pass


@dataclass(frozen=True)
class CsvSpec:
    file: str
    delimiter: str = ";"
    encoding: str = "utf-8"
    date_format: str = "%d/%m/%Y"
    decimal_separator: str = ","
    thousands_separator: str = "."
    columns: dict[str, str] = field(default_factory=dict)
    raw: dict = field(default_factory=dict)

    def date(self, d: date | None) -> str:
        return d.strftime(self.date_format) if d else ""

    def amount(self, value: Decimal | None) -> str:
        """1234.5 -> '1.234,50' oppure '1234.50', secondo i separatori dell'azienda."""
        if value is None:
            return ""
        text = f"{value:,.2f}".replace(",", "_").replace(".", self.decimal_separator)
        return text.replace("_", self.thousands_separator)

    def parse_amount(self, text: str) -> Decimal:
        if not text:
            return Decimal(0)
        if self.thousands_separator:
            text = text.replace(self.thousands_separator, "")
        return Decimal(text.replace(self.decimal_separator, "."))

    def header(self, order: tuple[str, ...]) -> list[str]:
        """Intestazioni dei campi mappati, nell'ordine dato, senza ripetere una colonna."""
        return list(dict.fromkeys(self.columns[k] for k in order if k in self.columns))


def csv_spec(tenant: dict, section: str, file: str | None = None) -> CsvSpec | None:
    raw = (tenant.get("imports") or {}).get(section)
    if raw is None:
        return None
    keys = ("delimiter", "encoding", "date_format", "decimal_separator", "thousands_separator")
    return CsvSpec(
        file=raw.get("file") or file or DEFAULT_FILES.get(section, ""),
        columns={k: str(v) for k, v in (raw.get("columns") or {}).items()},
        raw=raw,
        **{k: raw[k] for k in keys if k in raw},
    )


def require(spec: CsvSpec, section: str, *fields: str) -> None:
    missing = [f for f in fields if f not in spec.columns]
    if missing:
        raise FormatError(f"imports.{section}.columns: al generatore servono {', '.join(missing)}")


def sources(tenant: dict) -> tuple[str, ...]:
    """Fonti delle fatture da scrivere: XML FatturaPA, scadenzario del gestionale o entrambi."""
    imports = tenant.get("imports") or {}
    default = ["fatturapa"] + (["invoices_csv"] if imports.get("invoices_csv") else [])
    value = imports.get("source") or default
    return tuple([value] if isinstance(value, str) else value)


def invoice_folder(tenant: dict) -> str:
    return ((tenant.get("imports") or {}).get("fatturapa") or {}).get("folder") or "fatture"


def statement_file(tenant: dict, account_key: str) -> str:
    """Nome del file dell'estratto di un conto: quello che `accounts` sa riconoscere."""
    accounts = ((tenant.get("imports") or {}).get("bank_statement_csv") or {}).get("accounts")
    for pattern, key in (accounts or {}).items():
        if key == account_key:
            return pattern.replace("*", "")
    return f"estratto_conto_{account_key}.csv"


def bank_wording(tenant: dict) -> dict[str, str]:
    custom = (tenant.get("synthetic") or {}).get("bank") or {}
    unknown = set(custom) - set(BANK_WORDING)
    if unknown:
        raise FormatError(f"synthetic.bank: chiavi non previste {', '.join(sorted(unknown))}")
    return BANK_WORDING | {k: str(v) for k, v in custom.items()}


def payment_code(tenant: dict, terms: str, method: str) -> tuple[str, str | None]:
    """Codice di pagamento del gestionale per termini e modalità (e descrizione, se c'è)."""
    for code, entry in (tenant.get("payment_terms") or {}).items():
        if entry.get("terms") == terms and entry.get("method") == method:
            return str(code), entry.get("description")
    raise FormatError(f"payment_terms: manca un codice per {terms} con modalità {method}")
