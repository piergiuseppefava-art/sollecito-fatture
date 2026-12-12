"""Lettura della configurazione per azienda: config/tenants/<slug>.yaml.

Tutto ciò che dipende dall'azienda sta lì, non nel codice. Il caricamento controlla le
chiavi necessarie e segnala gli errori con il percorso della chiave; le strutture che
ne risultano sono in `model.py`.
"""

import re
from dataclasses import dataclass, replace
from datetime import date, time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config.model import (
    WEEKDAYS,
    BankAccount,
    ConfigError,
    ContactMapping,
    CsvFormat,
    DeliveryConfig,
    DunningConfig,
    EscalationLevel,
    LlmConfig,
    MessagingConfig,
    NoticeConfig,
    OpeningLlmConfig,
    OperationRule,
    PrivacyConfig,
    ReconciliationConfig,
    ReminderConfig,
    RepliesConfig,
    RoutingConfig,
    RoutingRole,
    SchedulingConfig,
    TenantConfig,
    VolumeGuardConfig,
)
from app.config.schema import unknown_keys
from app.db import bind_tenant
from app.identifiers import is_valid_iban, is_valid_vat
from app.models import Tenant
from app.models.enums import ContactRole, TransactionCategory
from app.receivables.terms import EndOfMonth, make_rule

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config" / "tenants"
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


class MissingField(ConfigError, KeyError):
    """Campo obbligatorio assente. È anche un KeyError: chi lo aspettava non cambia."""

    def __str__(self) -> str:
        return str(self.args[0])


class _Node(dict):
    """Dizionario letto dal file che sa dove si trova: `a["iban"]` senza iban dice
    «bank_accounts[0].iban mancante» invece di un KeyError('iban') senza contesto."""

    path = ""

    def __missing__(self, key: Any) -> Any:
        raise MissingField(f"{self.path}.{key} mancante" if self.path else f"{key} mancante")


def _tracked(value: Any, path: str = "") -> Any:
    if isinstance(value, dict):
        node = _Node({k: _tracked(v, f"{path}.{k}" if path else str(k)) for k, v in value.items()})
        node.path = path
        return node
    if isinstance(value, list):
        return [_tracked(v, f"{path}[{i}]") for i, v in enumerate(value)]
    return value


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
    if "file" in fmt_fields and (
        not isinstance(fmt_fields["file"], str) or "/" in fmt_fields["file"]
    ):
        raise ConfigError(f"{path}.file: solo il nome del file, senza cartelle")
    return CsvFormat(columns={k: str(v) for k, v in columns.items()}, **fmt_fields)


# File già letti: percorso -> (data di modifica, dimensione, configurazione).
_LOADED: dict[Path, tuple[int, int, TenantConfig]] = {}


def load_tenant_config(slug: str, config_dir: Path = CONFIG_DIR) -> TenantConfig:
    """Configurazione dell'azienda, riletta e ricontrollata solo se il file è cambiato.

    Interfaccia, webhook e comandi passano tutti da qui: vedono la stessa versione, e una
    modifica al file vale dalla richiesta successiva, senza riavviare il server. Un file
    modificato e non valido dà errore subito (non resta in uso la versione vecchia)."""
    if not SLUG_RE.match(slug):
        raise ConfigError(f"slug non valido: {slug!r}")
    path = (config_dir / f"{slug}.yaml").resolve()
    try:
        stat = path.stat()
    except FileNotFoundError:
        raise ConfigError(f"configurazione non trovata: {config_dir / f'{slug}.yaml'}") from None
    cached = _LOADED.get(path)
    if cached and cached[:2] == (stat.st_mtime_ns, stat.st_size):
        return cached[2]
    try:
        with path.open(encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path.name}: YAML non valido: {exc}") from exc
    try:
        cfg = _parse(slug, _tracked(data))
    except ConfigError as exc:
        raise ConfigError(f"{path.name}: {exc}") from exc
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        # Un tipo sbagliato (una lista al posto di una sezione, un testo al posto di un
        # elenco): errore di configurazione, così chi legge tutte le aziende salta il file.
        raise ConfigError(f"{path.name}: valore non valido ({type(exc).__name__}: {exc})") from exc
    _LOADED[path] = (stat.st_mtime_ns, stat.st_size, cfg)
    return cfg


IMPORT_SOURCES = ("fatturapa", "invoices_csv")
IMPORT_FREQUENCIES = ("daily", "weekly", "monthly")


def _parse(slug: str, data: dict) -> TenantConfig:
    """Il file letto, sezione per sezione. L'ordine delle chiamate è l'ordine dei controlli:
    con più errori si segnala il primo (lo fissa tests/config/test_config_expected.py)."""
    unknown = unknown_keys(data)
    if unknown:
        raise ConfigError("chiavi non previste: " + "; ".join(unknown))
    country, vat = _company(data)
    accounts = _bank_accounts(_get(data, "bank_accounts"))
    imports = _get(data, "imports", required=False, default={}) or {}
    files = _imports(imports, accounts)
    scheduling = _scheduling(data.get("scheduling") or {})
    payment_terms, overrides = _payment_terms(data, scheduling)
    invoice_numbering, credit_note_numbering = _numbering(data.get("numbering") or {})
    routing = _routing(data.get("routing") or {})
    messaging_raw = data.get("messaging") or {}
    delivery = _delivery(slug, messaging_raw.get("delivery") or {})
    # Protezioni del primo periodo con un servizio reale: una persona approva tutto.
    dunning = _dunning(data.get("dunning") or {}, force_all=delivery.guarded)
    _check_coherence(dunning, routing)
    replies = _replies(data.get("replies") or {}, routing)
    if dunning.approval_mode == "all":
        replies = replace(replies, documents_requires_approval=True)

    return TenantConfig(
        slug=slug,
        legal_name=_get(data, "company.legal_name"),
        vat_country=country,
        vat_number=vat,
        bank_accounts=accounts,
        due_date_max_days=int(
            _get(imports, "fatturapa.due_date_max_days", required=False, default=365)
        ),
        customers_csv=files.customers_csv,
        contacts=files.contacts,
        invoices_csv=files.invoices_csv,
        invoice_document_types=files.document_types,
        invoice_payment_methods=files.payment_methods,
        bank_csv=files.bank_csv,
        bank_file_accounts=files.bank_file_accounts,
        payment_terms=payment_terms,
        payment_terms_overrides=overrides,
        scheduling=scheduling,
        invoice_numbering=invoice_numbering,
        credit_note_numbering=credit_note_numbering,
        reconciliation=_reconciliation(data.get("reconciliation") or {}),
        dunning=dunning,
        messaging=_messaging(messaging_raw, accounts, delivery),
        replies=replies,
        routing=routing,
        privacy=_privacy(data.get("privacy") or {}),
        import_sources=files.sources,
        import_frequency=files.frequency,
        invoice_folder=str(_get(imports, "fatturapa.folder", required=False, default="fatture")),
        raw=data,
    )


def _company(data: dict) -> tuple[str, str]:
    """Paese e partita IVA dell'azienda, controllata."""
    country = _get(data, "company.country")
    vat = str(_get(data, "company.vat_number"))
    if not is_valid_vat(country, vat):
        raise ConfigError(f"company.vat_number non valida: {vat}")
    return country, vat


def _bank_accounts(raw: list) -> tuple[BankAccount, ...]:
    accounts = []
    for i, a in enumerate(raw):
        if not is_valid_iban(a["iban"]):
            raise ConfigError(f"bank_accounts[{i}].iban non valido")
        required = a.get("statement_required", True)
        if not isinstance(required, bool):
            raise ConfigError(f"bank_accounts[{i}].statement_required: true o false")
        accounts.append(
            BankAccount(a["key"], a["bank_name"], a["iban"], bool(a.get("riba")), required)
        )
    return tuple(accounts)


@dataclass(frozen=True)
class _ImportFiles:
    """La sezione `imports` letta: formati dei file e da dove arrivano le fatture."""

    customers_csv: CsvFormat | None
    contacts: tuple[ContactMapping, ...]
    invoices_csv: CsvFormat | None
    document_types: dict[str, str]
    payment_methods: dict[str, str]
    bank_csv: CsvFormat | None
    bank_file_accounts: dict[str, str]
    sources: tuple[str, ...]
    frequency: str | None


def _imports(imports: dict, accounts: tuple[BankAccount, ...]) -> _ImportFiles:
    cust = imports.get("customers_csv")
    customers_csv = _csv_format(cust, "imports.customers_csv", ("legal_name",))
    contacts = _contacts((cust or {}).get("contacts", []))
    inv = imports.get("invoices_csv")
    invoices_csv = _csv_format(
        inv,
        "imports.invoices_csv",
        ("document_type", "number", "issue_date", "customer_vat_number", "customer_name", "total"),
    )
    bank_csv, bank_file_accounts = _bank_statement_csv(imports.get("bank_statement_csv"),
                                                       accounts)  # fmt: skip
    sources = _import_sources(imports.get("source"), invoices_csv)
    frequency = imports.get("frequency")
    if frequency is not None and frequency not in IMPORT_FREQUENCIES:
        raise ConfigError(f"imports.frequency: {', '.join(IMPORT_FREQUENCIES)}")
    return _ImportFiles(
        customers_csv=customers_csv, contacts=contacts, invoices_csv=invoices_csv,
        document_types=dict((inv or {}).get("document_types") or {}),
        payment_methods=dict((inv or {}).get("payment_methods") or {}),
        bank_csv=bank_csv, bank_file_accounts=bank_file_accounts, sources=sources,
        frequency=frequency,
    )  # fmt: skip


def _bank_statement_csv(bank: dict | None, accounts: tuple[BankAccount, ...],
                        ) -> tuple[CsvFormat | None, dict[str, str]]:  # fmt: skip
    """Formato degli estratti conto in CSV e, per nome di file, il conto a cui vanno."""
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
    return bank_csv, bank_file_accounts


def _contacts(raw: list) -> tuple[ContactMapping, ...]:
    """Le colonne dei referenti nel CSV dei clienti, con il ruolo controllato."""
    for i, c in enumerate(raw):
        if c.get("role") not in {r.value for r in ContactRole}:
            raise ConfigError(f"imports.customers_csv.contacts[{i}].role non valido")
    return tuple(
        ContactMapping(
            role=c["role"],
            primary=bool(c.get("primary")),
            name=c.get("name"),
            email=c.get("email"),
            phone=c.get("phone"),
        )
        for c in raw
    )


def _import_sources(raw: Any, invoices_csv: CsvFormat | None) -> tuple[str, ...]:
    """Da dove arrivano le fatture: FatturaPA, e il CSV se la sezione c'è."""
    default_sources = ["fatturapa"] + (["invoices_csv"] if invoices_csv else [])
    sources = raw or default_sources
    sources = tuple([sources] if isinstance(sources, str) else sources)
    if not sources or any(s not in IMPORT_SOURCES for s in sources):
        raise ConfigError(f"imports.source: valori ammessi {', '.join(IMPORT_SOURCES)}")
    if "invoices_csv" in sources and invoices_csv is None:
        raise ConfigError("imports.source: invoices_csv richiede la sezione imports.invoices_csv")
    return sources


def _scheduling(raw: dict) -> SchedulingConfig:
    try:
        scheduling = SchedulingConfig(
            end_of_month=EndOfMonth(raw.get("end_of_month", EndOfMonth.ADD_DAYS_THEN_EOM)),
            holidays_subdivision=raw.get("holidays_subdivision"),
            aging_buckets=tuple(int(x) for x in raw.get("aging_buckets", (30, 60, 90))),
            default_terms=raw.get("default_terms"),
            excluded_months=tuple(int(x) for x in raw.get("excluded_months") or ()),
            excluded_shift_day=int(raw.get("excluded_shift_day", 10)),
            due_soon_days=int(raw.get("due_soon_days", 7)),
        )
    except ValueError as exc:
        raise ConfigError(f"scheduling: {exc}") from exc
    buckets = scheduling.aging_buckets
    if not buckets or list(buckets) != sorted(set(buckets)) or buckets[0] < 1:
        raise ConfigError("scheduling.aging_buckets: servono soglie crescenti maggiori di 0")
    if scheduling.due_soon_days < 0:
        raise ConfigError("scheduling.due_soon_days: serve un numero di giorni, 0 o più")
    return scheduling


def _payment_terms(data: dict, scheduling: SchedulingConfig) -> tuple[dict, dict]:
    """Termini di pagamento (codice dell'ERP -> regola) ed eccezioni per cliente; ogni
    regola, e quella predefinita, si prova a costruire subito."""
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
    for code, entry in payment_terms.items():
        _check_rule(f"payment_terms.{code}", entry["terms"], entry.get("excluded_months"),
                    scheduling)  # fmt: skip
    for code, entry in overrides.items():
        _check_rule(f"payment_terms_overrides.{code}", entry["terms"],
                    entry.get("excluded_months"), scheduling)  # fmt: skip
    if scheduling.default_terms:
        _check_rule("scheduling.default_terms", scheduling.default_terms, None, scheduling)
    return payment_terms, overrides


def _check_rule(where: str, code: str, months: list[int] | None,
                scheduling: SchedulingConfig) -> None:  # fmt: skip
    try:
        m = scheduling.excluded_months if months is None else tuple(months)
        make_rule(code, scheduling.end_of_month, m, scheduling.excluded_shift_day)
    except ValueError as exc:
        raise ConfigError(f"{where}: {exc}") from exc


def _numbering(raw: dict) -> tuple[str, str | None]:
    """Formati dei numeri di fattura e di nota di credito ({n} e {year} obbligatori)."""
    invoice_numbering = str(raw.get("invoice", "{n}/{year}"))
    credit_note_numbering = raw.get("credit_note")
    for key, fmt in (("invoice", invoice_numbering), ("credit_note", credit_note_numbering)):
        if fmt is not None and ("{n}" not in fmt or "{year}" not in fmt):
            raise ConfigError(f"numbering.{key}: servono {{n}} e {{year}}")
    return invoice_numbering, credit_note_numbering


def _check_coherence(dunning: DunningConfig, routing: RoutingConfig) -> None:
    """Controlli tra sezioni: le attività dei livelli vanno a un ruolo di routing.roles."""
    for lv in dunning.escalation:
        if lv.kind == "task" and routing.roles and lv.assign_to not in routing.roles:
            raise ConfigError(
                f"dunning.escalation {lv.level}: assign_to {lv.assign_to!r} non è tra i ruoli "
                f"di routing.roles ({', '.join(routing.roles)})"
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


def _decimal(value: Any, where: str) -> Decimal:
    try:
        return Decimal(str(value))
    except InvalidOperation as exc:
        raise ConfigError(f"{where} non valido: {value!r}") from exc


def _quiet_period(value: Any, where: str) -> tuple[int, int, int, int]:
    m = re.fullmatch(r"(\d{2})-(\d{2})/(\d{2})-(\d{2})", str(value))
    if not m:
        raise ConfigError(f"{where}: formato MM-GG/MM-GG, es. 08-08/08-25")
    m1, d1, m2, d2 = (int(x) for x in m.groups())
    for month, day in ((m1, d1), (m2, d2)):
        if not (1 <= month <= 12 and 1 <= day <= 31):
            raise ConfigError(f"{where}: data non valida")
    return m1, d1, m2, d2


def _dunning(raw: dict, force_all: bool = False) -> DunningConfig:  # noqa: C901  # resta com'è (blocco 4)
    levels: list[EscalationLevel] = []
    for i, e in enumerate(raw.get("escalation") or []):
        where = f"dunning.escalation[{i}]"
        if not isinstance(e, dict) or not e.get("level"):
            raise ConfigError(f"{where}: serve 'level'")
        name = str(e["level"])
        if name in {lv.level for lv in levels} or name == "preavviso":
            raise ConfigError(f"{where}.level: nome ripetuto o riservato ({name})")
        action = e.get("action")
        if action not in (None, "create_task"):
            raise ConfigError(f"{where}.action: solo create_task")
        kind = "task" if action == "create_task" else "message"
        channel = e.get("channel")
        if kind == "message":
            if channel not in ("email", "pec"):
                raise ConfigError(f"{where}.channel: email o pec")
            if not e.get("template"):
                raise ConfigError(f"{where}.template: obbligatorio per un messaggio")
        elif not e.get("assign_to"):
            raise ConfigError(f"{where}.assign_to: obbligatorio per un'attività")
        first = not levels
        key = "days_from_due" if first else "days_after_previous"
        other = "days_after_previous" if first else "days_from_due"
        if key not in e or other in e:
            raise ConfigError(
                f"{where}: il primo livello usa days_from_due, i successivi days_after_previous"
            )
        days = int(e[key])
        if days < 1:
            raise ConfigError(f"{where}.{key}: almeno 1 giorno")
        levels.append(
            EscalationLevel(
                level=name,
                kind=kind,
                days_from_due=days if first else None,
                days_after_previous=None if first else days,
                channel=channel if kind == "message" else None,
                template=e.get("template") if kind == "message" else None,
                assign_to=e.get("assign_to") if kind == "task" else None,
                requires_approval=bool(e.get("requires_approval", True)),
            )
        )
    rem_raw = raw.get("reminder") or {}
    reminder = ReminderConfig(
        enabled=bool(rem_raw.get("enabled", False)),
        days_before_due=int(rem_raw.get("days_before_due", 5)),
        methods=tuple(str(m) for m in rem_raw.get("methods") or ()),
        channel=str(rem_raw.get("channel", "email")),
        template=str(rem_raw.get("template", "preavviso")),
        requires_approval=bool(rem_raw.get("requires_approval", False)),
    )
    if reminder.channel not in ("email", "pec") or reminder.days_before_due < 1:
        raise ConfigError("dunning.reminder: channel email o pec, days_before_due almeno 1")
    days = raw.get("send_days", list(WEEKDAYS[:5]))
    if not days or any(d not in WEEKDAYS for d in days):
        raise ConfigError(f"dunning.send_days: valori ammessi {', '.join(WEEKDAYS)}")
    min_amount = _decimal(raw.get("min_amount_eur", "50.00"), "dunning.min_amount_eur")
    if min_amount < 0:
        raise ConfigError("dunning.min_amount_eur negativo")
    min_residual = _decimal(
        raw.get("min_installment_residual_eur", "0.01"), "dunning.min_installment_residual_eur"
    )
    if min_residual <= 0:
        raise ConfigError("dunning.min_installment_residual_eur: maggiore di zero")
    partial = str(raw.get("partial_payment", "repeat_level"))
    if partial not in ("repeat_level", "advance"):
        raise ConfigError("dunning.partial_payment: repeat_level o advance")
    lag = int(raw.get("bank_data_lag_days", 1))
    retry = int(raw.get("discard_retry_days", 7))
    riba_days = int(raw.get("riba_outcome_days", 10))
    if lag < 0 or retry < 1 or riba_days < 1:
        raise ConfigError(
            "dunning: bank_data_lag_days >= 0, discard_retry_days >= 1, riba_outcome_days >= 1"
        )

    mode = str(raw.get("approval_mode", "per_level"))
    if mode not in ("per_level", "all"):
        raise ConfigError("dunning.approval_mode: per_level o all")
    if force_all:
        mode = "all"
    if mode == "all":
        levels = [replace(lv, requires_approval=True) for lv in levels]
        reminder = replace(reminder, requires_approval=True)
    excluded_raw = raw.get("excluded_customers") or {}
    if isinstance(excluded_raw, list):
        excluded_raw = dict.fromkeys(excluded_raw, "")
    if not isinstance(excluded_raw, dict):
        raise ConfigError("dunning.excluded_customers: elenco di codici o mappa codice: motivo")
    excluded = {str(k).strip(): str(v or "").strip() for k, v in excluded_raw.items()}
    if "" in excluded:
        raise ConfigError("dunning.excluded_customers: codice cliente vuoto")

    def notice(key: str) -> NoticeConfig:
        n = raw.get(key) or {}
        cfg = NoticeConfig(
            enabled=bool(n.get("enabled", False)),
            template=str(n.get("template", "")),
            requires_approval=mode == "all" or bool(n.get("requires_approval", False)),
        )
        if cfg.enabled and not cfg.template:
            raise ConfigError(f"dunning.{key}.template: obbligatorio se attivo")
        return cfg

    return DunningConfig(
        thank_you=notice("thank_you"),
        promise_confirmation=notice("promise_confirmation"),
        escalation=tuple(levels),
        reminder=reminder,
        min_amount=min_amount,
        min_installment_residual=min_residual,
        send_days=frozenset(WEEKDAYS.index(d) for d in days),
        quiet_periods=tuple(
            _quiet_period(q, f"dunning.quiet_periods[{i}]")
            for i, q in enumerate(raw.get("quiet_periods") or [])
        ),
        skip_holidays=bool(raw.get("skip_holidays", True)),
        bank_data_lag_days=lag,
        partial_payment=partial,
        discard_retry_days=retry,
        riba_outcome_days=riba_days,
        approval_mode=mode,
        excluded_customers=excluded,
    )


def _messaging(
    raw: dict, accounts: tuple[BankAccount, ...], delivery: DeliveryConfig | None = None
) -> MessagingConfig:
    if not raw:
        return MessagingConfig()
    for key in ("from_name", "from_address", "reply_to"):
        if not raw.get(key):
            raise ConfigError(f"messaging.{key}: obbligatorio")
    if "{ref}" not in str(raw["reply_to"]):
        raise ConfigError("messaging.reply_to: serve {ref} (identificativo della pratica)")
    account = str(raw.get("payment_account", ""))
    if account and account not in {a.key for a in accounts}:
        raise ConfigError(f"messaging.payment_account: conto {account!r} non in bank_accounts")
    llm_raw = raw.get("opening_llm") or {}
    llm = OpeningLlmConfig(
        enabled=bool(llm_raw.get("enabled", False)),
        model=str(llm_raw.get("model", "")),
        effort=str(llm_raw.get("effort", "low")),
        max_calls=int(llm_raw.get("max_calls", 100)),
    )
    if llm.enabled and not llm.model:
        raise ConfigError("messaging.opening_llm.model: obbligatorio se attivo")
    if llm.effort not in ("low", "medium", "high", "xhigh", "max"):
        raise ConfigError("messaging.opening_llm.effort: low, medium, high, xhigh o max")
    cfg = MessagingConfig(
        from_name=str(raw["from_name"]),
        from_address=str(raw["from_address"]),
        reply_to=str(raw["reply_to"]),
        phone=str(raw.get("phone", "")),
        payment_account=account,
        languages_by_country={
            str(k): str(v) for k, v in (raw.get("languages_by_country") or {"IT": "it"}).items()
        },
        foreign_language=str(raw.get("foreign_language", "en")),
        customer_languages={
            str(k): str(v) for k, v in (raw.get("customer_languages") or {}).items()
        },
        cc_sales_levels=tuple(str(x) for x in raw.get("cc_sales_levels") or ()),
        occasional_from=int(raw.get("occasional_from", 1)),
        frequent_from=int(raw.get("frequent_from", 4)),
        opening_max_chars=int(raw.get("opening_max_chars", 400)),
        opening_llm=llm,
        late_interest=bool(raw.get("late_interest", False)),
        invoice_archive=tuple(str(x) for x in raw.get("invoice_archive") or ()),
        forward_replies_to=str(raw.get("forward_replies_to", "")),
        inbound_authserv_id=str(raw.get("inbound_authserv_id", "")).strip().lower(),
        send_max_delay_days=int(raw.get("send_max_delay_days", 3)),
        send_window=_send_window(raw.get("send_window", "08:00-18:00")),
        volume_guard=_volume_guard(raw.get("volume_guard") or {}),
        delivery=delivery or DeliveryConfig(),
    )
    if not 1 <= cfg.occasional_from < cfg.frequent_from:
        raise ConfigError("messaging: serve 1 <= occasional_from < frequent_from")
    return cfg


SEND_WINDOW_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)$")


def _send_window(value: Any) -> tuple[time, time]:
    m = SEND_WINDOW_RE.match(str(value)) if isinstance(value, str) else None
    if not m:
        raise ConfigError(f"messaging.send_window: {value!r}, serve \"HH:MM-HH:MM\" "
                          "(ore di Roma, per esempio \"08:00-18:00\")")  # fmt: skip
    start, end = time(int(m[1]), int(m[2])), time(int(m[3]), int(m[4]))
    if start >= end:
        raise ConfigError(f"messaging.send_window: {value!r}, l'inizio deve precedere la fine")
    return start, end


PROVIDERS = ("mailpit", "brevo", "ses")
ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,40}$")
# Solo regioni UE: i dati dei clienti (indirizzi, testi, risposte) restano in Europa.
EU_REGION_RE = re.compile(r"^eu-[a-z]+-\d$")
CONFIGURATION_SET_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def env_account(slug: str, provider: str = "brevo") -> str:
    """Prefisso predefinito delle chiavi di invio nel .env: BREVO_<SLUG> o SES_<SLUG>."""
    prefix = "SES_" if provider == "ses" else "BREVO_"
    return prefix + re.sub(r"[^A-Z0-9]", "_", slug.upper())


def _delivery(slug: str, raw: dict) -> DeliveryConfig:
    provider = str(raw.get("provider", "mailpit"))
    if provider not in PROVIDERS:
        raise ConfigError(f"messaging.delivery.provider: {', '.join(PROVIDERS)}")
    account = str(raw.get("account") or env_account(slug, provider))
    if not ENV_NAME_RE.match(account):
        raise ConfigError(
            "messaging.delivery.account: nome (prefisso) delle chiavi nel .env, per esempio "
            "BREVO_LORVANI o SES_LORVANI; le chiavi non vanno mai nel file"
        )
    region = str(raw.get("region") or "").strip()
    configuration_set = str(raw.get("configuration_set") or "").strip()
    if provider == "ses":
        if not EU_REGION_RE.match(region):
            raise ConfigError(
                "messaging.delivery.region: regione AWS europea, per esempio eu-south-1 "
                "(Milano): i dati dei clienti restano in Europa"
            )
        if not CONFIGURATION_SET_RE.match(configuration_set):
            raise ConfigError(
                "messaging.delivery.configuration_set: nome del configuration set SES "
                "(lettere, cifre, - e _): senza, gli esiti di consegna non arrivano"
            )
    elif region or configuration_set:
        raise ConfigError("messaging.delivery: region e configuration_set solo con provider ses")
    live_from = raw.get("live_from")
    if live_from is not None and not isinstance(live_from, date):
        raise ConfigError("messaging.delivery.live_from: data AAAA-MM-GG")
    allowlist = []
    for item in raw.get("allowlist") or ():
        item = str(item).strip().lower()
        if not (EMAIL_RE.match(item) or re.match(r"^@[^@\s]+\.[^@\s]+$", item)):
            raise ConfigError(f"messaging.delivery.allowlist: {item!r} non è un indirizzo "
                              "né un @dominio")  # fmt: skip
        allowlist.append(item)
    cfg = DeliveryConfig(
        provider=provider,
        account=account,
        live_from=live_from,
        safeguards=bool(raw.get("safeguards", True)),
        allowlist=tuple(allowlist),
        region=region,
        configuration_set=configuration_set,
    )
    if cfg.real and cfg.live_from is None:
        raise ConfigError("messaging.delivery.live_from: obbligatorio con un servizio reale")
    if cfg.guarded and not cfg.allowlist:
        raise ConfigError(
            "messaging.delivery.allowlist: obbligatoria finché ci sono le protezioni del primo "
            "periodo (safeguards: true); per toglierle scrivere safeguards: false"
        )
    return cfg


def _volume_guard(raw: dict) -> VolumeGuardConfig:
    guard = VolumeGuardConfig(
        factor=int(raw.get("factor", 3)),
        window_days=int(raw.get("window_days", 30)),
        min_messages=int(raw.get("min_messages", 10)),
    )
    if guard.factor < 2 or guard.window_days < 7 or guard.min_messages < 1:
        raise ConfigError(
            "messaging.volume_guard: factor >= 2, window_days >= 7, min_messages >= 1"
        )
    return guard


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _privacy(raw: dict) -> PrivacyConfig:
    months = raw.get("messages_retention_months")
    if months is None:
        return PrivacyConfig()
    if isinstance(months, bool) or not isinstance(months, int) or months < 1:
        raise ConfigError("privacy.messages_retention_months: un numero intero di mesi, almeno 1")
    return PrivacyConfig(messages_retention_months=months)


def _routing(raw: dict) -> RoutingConfig:
    roles: dict[str, RoutingRole] = {}
    for key, entry in (raw.get("roles") or {}).items():
        entry = entry or {}
        if not isinstance(entry, dict) or set(entry) - {"name", "email"}:
            raise ConfigError(f"routing.roles.{key}: ammessi solo name ed email")
        email = str(entry.get("email") or "").strip().lower()
        if email and not EMAIL_RE.match(email):
            raise ConfigError(f"routing.roles.{key}.email non valida: {email}")
        roles[str(key)] = RoutingRole(str(key), str(entry.get("name") or "").strip(), email)

    def recipients(name: str) -> tuple[str, ...]:
        """Ruoli (con email) o indirizzi scritti per esteso, senza doppioni."""
        out = []
        for item in raw.get(name) or []:
            item = str(item).strip()
            if item in roles:
                if not roles[item].email:
                    raise ConfigError(f"routing.{name}: il ruolo {item!r} non ha un'email")
                out.append(roles[item].email)
            elif EMAIL_RE.match(item):
                out.append(item.lower())
            else:
                raise ConfigError(f"routing.{name}: {item!r} non è un ruolo né un indirizzo")
        return tuple(dict.fromkeys(out))

    return RoutingConfig(
        roles=roles, disputes=recipients("disputes"), extensions=recipients("extensions")
    )


def _replies(raw: dict, routing: RoutingConfig | None = None) -> RepliesConfig:
    routing = routing or RoutingConfig()
    if not raw:
        return RepliesConfig(
            forward_disputes_to=routing.disputes, forward_extensions_to=routing.extensions
        )
    docs = raw.get("documents") or {}
    try:
        cfg = RepliesConfig(
            enabled=bool(raw.get("enabled", False)),
            model=str(raw.get("model", "")),
            effort=str(raw.get("effort", "low")),
            max_calls=int(raw.get("max_calls", 200)),
            threshold=Decimal(str(raw.get("threshold", "0.85"))),
            threshold_external=Decimal(str(raw.get("threshold_external", "0.90"))),
            max_promise_days=int(raw.get("max_promise_days", 60)),
            paid_claim_days=int(raw.get("paid_claim_days", 5)),
            undated_promise_days=int(raw.get("undated_promise_days", 7)),
            extension_days=int(raw.get("extension_days", 5)),
            paid_claims_max=int(raw.get("paid_claims_max", 1)),
            repeat_window_days=int(raw.get("repeat_window_days", 90)),
            documents_template=str(docs.get("template", "invio_documenti")),
            documents_requires_approval=bool(docs.get("requires_approval", True)),
            forward_disputes_to=tuple(
                dict.fromkeys(
                    [*(str(x) for x in raw.get("forward_disputes_to") or ()), *routing.disputes]
                )
            ),
            forward_extensions_to=routing.extensions,
        )
    except (InvalidOperation, ValueError) as exc:
        raise ConfigError(f"replies: valore non valido ({exc})") from exc
    if cfg.enabled and not cfg.model:
        raise ConfigError("replies.model: obbligatorio se attivo")
    if cfg.effort not in ("low", "medium", "high", "xhigh", "max"):
        raise ConfigError("replies.effort: low, medium, high, xhigh o max")
    for name in ("threshold", "threshold_external"):
        if not Decimal(0) <= getattr(cfg, name) <= Decimal(1):
            raise ConfigError(f"replies.{name}: tra 0 e 1")
    for name in ("paid_claim_days", "undated_promise_days", "extension_days",
                 "max_promise_days", "repeat_window_days"):  # fmt: skip
        if getattr(cfg, name) < 1:
            raise ConfigError(f"replies.{name}: almeno 1")
    return cfg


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
    bind_tenant(session, tenant.id)  # da qui la sessione lavora per questa azienda
    return tenant
