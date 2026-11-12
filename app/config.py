"""Configurazione per azienda: config/tenants/<slug>.yaml.

Tutto ciò che dipende dall'azienda sta qui, non nel codice. Il caricamento controlla le
chiavi necessarie e segnala gli errori con il percorso della chiave.
"""

import re
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config_schema import unknown_keys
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
    file: str | None = None  # nome del file nella cartella dei dati (comando `dataset`)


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


WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


@dataclass(frozen=True)
class EscalationLevel:
    """Un passo della scala dei solleciti (config `dunning.escalation`)."""

    level: str
    kind: str  # ActionKind: message o task
    days_from_due: int | None = None  # solo il primo livello: giorni dalla scadenza utile
    days_after_previous: int | None = None  # livelli successivi: giorni dall'azione precedente
    channel: str | None = None  # email / pec (messaggi)
    template: str | None = None
    assign_to: str | None = None  # attività: a chi va
    requires_approval: bool = True


@dataclass(frozen=True)
class ReminderConfig:
    """Preavviso prima della scadenza (facoltativo)."""

    enabled: bool = False
    days_before_due: int = 5
    methods: tuple[str, ...] = ()  # modalità di pagamento (MP05...); vuoto = tutte
    channel: str = "email"
    template: str = "preavviso"
    requires_approval: bool = False


@dataclass(frozen=True)
class NoticeConfig:
    """Avviso al cliente fuori dalla scala: ringraziamento, conferma della promessa."""

    enabled: bool = False
    template: str = ""
    requires_approval: bool = False


@dataclass(frozen=True)
class DunningConfig:
    escalation: tuple[EscalationLevel, ...] = ()
    reminder: ReminderConfig = field(default_factory=ReminderConfig)
    min_amount: Decimal = Decimal("50.00")
    # Residuo di una rata sotto cui non si sollecita: spese bancarie trattenute dal cliente
    # (decisione C della Fase 5: nessun abbuono, ma pochi euro non si inseguono).
    min_installment_residual: Decimal = Decimal("0.01")
    send_days: frozenset[int] = frozenset(range(5))  # 0 = lunedì
    quiet_periods: tuple[tuple[int, int, int, int], ...] = ()  # (mese, giorno) da - a
    skip_holidays: bool = True
    # Giorni tra la data contabile di un incasso e il giorno in cui il motore lo vede.
    bank_data_lag_days: int = 1
    # Pagamento parziale dall'ultima azione: repeat_level = ripete il livello (una volta).
    partial_payment: str = "repeat_level"
    discard_retry_days: int = 7  # azione scartata: non riproposta prima di N giorni
    # Ringraziamento quando si chiude pagata una pratica con almeno un sollecito inviato.
    thank_you: NoticeConfig = field(default_factory=NoticeConfig)
    # Conferma al cliente quando una persona registra una sua promessa di pagamento.
    promise_confirmation: NoticeConfig = field(default_factory=NoticeConfig)
    # per_level: decide `requires_approval` di ogni livello; all: una persona approva tutto
    # ciò che arriva al cliente, qualunque cosa dicano i livelli.
    approval_mode: str = "per_level"
    # Clienti mai sollecitati in automatico: codice gestionale -> motivo (anche vuoto).
    excluded_customers: dict[str, str] = field(default_factory=dict)

    @property
    def enabled(self) -> bool:
        return bool(self.escalation)

    @property
    def grace_days(self) -> int:
        """Ritardo dalla scadenza utile oltre il quale una rata è sollecitabile."""
        return self.escalation[0].days_from_due if self.escalation else 0

    def in_quiet_period(self, d) -> bool:
        md = (d.month, d.day)
        for m1, d1, m2, d2 in self.quiet_periods:
            start, end = (m1, d1), (m2, d2)
            if (start <= md <= end) if start <= end else (md >= start or md <= end):
                return True
        return False


@dataclass(frozen=True)
class OpeningLlmConfig:
    enabled: bool = False
    model: str = ""
    effort: str = "low"
    max_calls: int = 100  # chiamate massime per esecuzione (le aperture sono in cache)


@dataclass(frozen=True)
class MessagingConfig:
    """Composizione dei messaggi (Fase 7): mittente, pagamento, lingue, apertura."""

    from_name: str = ""
    from_address: str = ""
    # {ref}: pratica-<id> o cliente-<id>; la risposta si collega da sola (Fase 8).
    reply_to: str = ""
    phone: str = ""
    payment_account: str = ""  # chiave di bank_accounts (vuoto = il primo)
    languages_by_country: dict[str, str] = field(default_factory=lambda: {"IT": "it"})
    foreign_language: str = "en"
    customer_languages: dict[str, str] = field(default_factory=dict)  # codice -> lingua
    cc_sales_levels: tuple[str, ...] = ()  # livelli con il commerciale in copia
    # Storico del cliente (solleciti negli ultimi 12 mesi) -> tono dell'apertura.
    occasional_from: int = 1
    frequent_from: int = 4
    opening_max_chars: int = 400
    opening_llm: OpeningLlmConfig = field(default_factory=OpeningLlmConfig)
    late_interest: bool = False  # interessi D.Lgs. 231/2002 nella messa in mora (non attivo)
    # Fase 8: cartelle con gli XML originali (copia di cortesia in PDF), dalla radice del
    # progetto; a chi inoltrare le risposte dei clienti; ritardo massimo d'invio.
    invoice_archive: tuple[str, ...] = ()
    forward_replies_to: str = ""
    send_max_delay_days: int = 3

    @property
    def reply_domain(self) -> str:
        """Dominio delle risposte, dall'indirizzo di risposta ({ref}@dominio)."""
        return self.reply_to.rpartition("@")[2].lower()


@dataclass(frozen=True)
class RepliesConfig:
    """Classificazione delle risposte dei clienti e azioni conseguenti (Fase 9).

    I giorni delle sospensioni sono lavorativi; le soglie sono la confidenza minima del
    modello per agire in automatico (più alta per ciò che tocca il cliente o i contatti).
    """

    enabled: bool = False
    model: str = ""
    effort: str = "low"
    max_calls: int = 200  # chiamate massime per esecuzione
    threshold: Decimal = Decimal("0.80")
    threshold_external: Decimal = Decimal("0.90")  # richiesta documenti, contatto sbagliato
    max_promise_days: int = 60  # promessa più lontana: la conferma una persona
    paid_claim_days: int = 5  # "già pagato": sospensione in attesa dell'incasso
    undated_promise_days: int = 7  # promessa senza data: sospensione, una persona la fissa
    extension_days: int = 5  # richiesta di dilazione: sospensione mentre si decide
    # "Già pagato" e promesse: oltre questo numero nella finestra, decide una persona.
    paid_claims_max: int = 1
    repeat_window_days: int = 90
    documents_template: str = "invio_documenti"
    documents_requires_approval: bool = True
    forward_disputes_to: tuple[str, ...] = ()  # oltre al commerciale del cliente
    forward_extensions_to: tuple[str, ...] = ()  # richieste di dilazione (routing.extensions)


@dataclass(frozen=True)
class RoutingRole:
    """Una persona o un ufficio dell'azienda a cui arrivano attività e inoltri."""

    key: str
    name: str = ""
    email: str = ""

    @property
    def label(self) -> str:
        return ", ".join(x for x in (self.name, self.email) if x) or self.key


@dataclass(frozen=True)
class RoutingConfig:
    """Instradamento interno: chi riceve contestazioni, dilazioni e attività."""

    roles: dict[str, RoutingRole] = field(default_factory=dict)
    disputes: tuple[str, ...] = ()  # indirizzi, già risolti dai ruoli
    extensions: tuple[str, ...] = ()

    def assignee(self, key: str | None) -> str:
        """Come mostrare a chi è assegnata un'attività: ruolo, con nome ed email se noti."""
        role = self.roles.get(key or "")
        return f"{key} ({role.label})" if role and role.label != key else (key or "")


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
    dunning: DunningConfig = field(default_factory=DunningConfig)
    messaging: MessagingConfig = field(default_factory=MessagingConfig)
    replies: RepliesConfig = field(default_factory=RepliesConfig)
    routing: RoutingConfig = field(default_factory=RoutingConfig)
    # Da dove arrivano le fatture: fatturapa (XML), invoices_csv (scadenzario del
    # gestionale) o entrambi. Vale per il comando `dataset`.
    import_sources: tuple[str, ...] = ("fatturapa",)
    import_frequency: str | None = None  # daily / weekly / monthly: solo informativa
    invoice_folder: str = "fatture"  # cartella degli XML dentro la cartella dei dati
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
    if "file" in fmt_fields and (
        not isinstance(fmt_fields["file"], str) or "/" in fmt_fields["file"]
    ):
        raise ConfigError(f"{path}.file: solo il nome del file, senza cartelle")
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


IMPORT_SOURCES = ("fatturapa", "invoices_csv")
IMPORT_FREQUENCIES = ("daily", "weekly", "monthly")


def _parse(slug: str, data: dict) -> TenantConfig:
    unknown = unknown_keys(data)
    if unknown:
        raise ConfigError("chiavi non previste: " + "; ".join(unknown))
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

    default_sources = ["fatturapa"] + (["invoices_csv"] if invoices_csv else [])
    sources = imports.get("source") or default_sources
    sources = tuple([sources] if isinstance(sources, str) else sources)
    if not sources or any(s not in IMPORT_SOURCES for s in sources):
        raise ConfigError(f"imports.source: valori ammessi {', '.join(IMPORT_SOURCES)}")
    if "invoices_csv" in sources and invoices_csv is None:
        raise ConfigError("imports.source: invoices_csv richiede la sezione imports.invoices_csv")
    frequency = imports.get("frequency")
    if frequency is not None and frequency not in IMPORT_FREQUENCIES:
        raise ConfigError(f"imports.frequency: {', '.join(IMPORT_FREQUENCIES)}")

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

    routing = _routing(data.get("routing") or {})
    dunning = _dunning(data.get("dunning") or {})
    for lv in dunning.escalation:
        if lv.kind == "task" and routing.roles and lv.assign_to not in routing.roles:
            raise ConfigError(
                f"dunning.escalation {lv.level}: assign_to {lv.assign_to!r} non è tra i ruoli "
                f"di routing.roles ({', '.join(routing.roles)})"
            )
    replies = _replies(data.get("replies") or {}, routing)
    if dunning.approval_mode == "all":
        replies = replace(replies, documents_requires_approval=True)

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
        dunning=dunning,
        messaging=_messaging(data.get("messaging") or {}, tuple(accounts)),
        replies=replies,
        routing=routing,
        import_sources=sources,
        import_frequency=frequency,
        invoice_folder=str(_get(imports, "fatturapa.folder", required=False, default="fatture")),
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


def _dunning(raw: dict) -> DunningConfig:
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
    if lag < 0 or retry < 1:
        raise ConfigError("dunning: bank_data_lag_days >= 0, discard_retry_days >= 1")

    mode = str(raw.get("approval_mode", "per_level"))
    if mode not in ("per_level", "all"):
        raise ConfigError("dunning.approval_mode: per_level o all")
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
        approval_mode=mode,
        excluded_customers=excluded,
    )


def _messaging(raw: dict, accounts: tuple[BankAccount, ...]) -> MessagingConfig:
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
        send_max_delay_days=int(raw.get("send_max_delay_days", 3)),
    )
    if not 1 <= cfg.occasional_from < cfg.frequent_from:
        raise ConfigError("messaging: serve 1 <= occasional_from < frequent_from")
    return cfg


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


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
            threshold=Decimal(str(raw.get("threshold", "0.80"))),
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
    return tenant


if __name__ == "__main__":  # uv run python -m app.config valida <slug>
    from app.config_check import main

    main()
