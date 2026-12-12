"""Strutture della configurazione di un'azienda: una dataclass per sezione del file YAML.

Solo i dati, già controllati: la lettura e i controlli del file sono in `loader.py`.
"""

from dataclasses import dataclass, field
from datetime import date, time
from decimal import Decimal
from typing import Any

from app.receivables.terms import EndOfMonth, TermsRule, make_rule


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
    # Senza l'estratto aggiornato di questo conto non si sollecita (motore e invio fermi).
    statement_required: bool = True


@dataclass(frozen=True)
class SchedulingConfig:
    end_of_month: EndOfMonth = EndOfMonth.ADD_DAYS_THEN_EOM
    holidays_subdivision: str | None = None  # es. "BG": aggiunge il patrono
    aging_buckets: tuple[int, ...] = (30, 60, 90)  # non scaduto, 1-30, 31-60, 61-90, >90
    default_terms: str | None = None  # termini se il cliente non ne ha (None = non calcolare)
    excluded_months: tuple[int, ...] = ()  # mesi esclusi per tutti i clienti
    excluded_shift_day: int = 10  # giorno del mese successivo a cui slitta la scadenza
    due_soon_days: int = 7  # «in scadenza»: scade entro questi giorni (interfaccia web)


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
    # Ri.Ba. scaduta senza esito della banca (né incasso né insoluto) da più di N giorni:
    # segnalata nella pagina Giornata. Senza esito non si sollecita comunque.
    riba_outcome_days: int = 10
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
class VolumeGuardConfig:
    """Limite di sicurezza dell'invio: oltre `factor` volte la media dei messaggi inviati per
    giorno d'invio negli ultimi `window_days` giorni (e oltre `min_messages`) si chiede la
    conferma di una persona. Protegge da un import sbagliato."""

    factor: int = 3
    window_days: int = 30
    min_messages: int = 10


@dataclass(frozen=True)
class DeliveryConfig:
    """Servizio che consegna le email dell'azienda (`messaging.delivery`).

    `mailpit` (predefinito): casella locale di sviluppo, nessuna email reale. `brevo`: un
    account Brevo per azienda, le cui chiavi stanno nel .env con il prefisso `account`
    (`<account>_SMTP_LOGIN`, `<account>_SMTP_KEY`), mai nel file YAML: se Brevo sospende
    l'account di un'azienda, le altre non sono toccate. `ses`: Amazon SES, un account AWS per
    azienda, in una regione UE (`region`), con le chiavi dell'utente IAM dell'azienda nel .env
    (`<account>_ACCESS_KEY_ID`, `<account>_SECRET_ACCESS_KEY`) e un `configuration_set` che
    pubblica solo gli esiti di consegna (mai aperture e clic: niente tracciamento).

    Protezioni (`safeguards`, attive in modo predefinito per ogni nuova azienda): una persona
    approva tutto ciò che parte e si invia solo agli indirizzi di `allowlist` (indirizzi
    completi o `@dominio`). Pensate per il primo mese da `live_from`; si tolgono solo
    scrivendo `safeguards: false` nel file.
    """

    provider: str = "mailpit"
    account: str = ""  # prefisso delle chiavi nel .env (predefinito BREVO_<SLUG> o SES_<SLUG>)
    live_from: date | None = None  # primo giorno di invio reale
    safeguards: bool = True
    allowlist: tuple[str, ...] = ()
    region: str = ""  # solo SES: regione AWS (UE), per esempio eu-south-1 (Milano)
    configuration_set: str = ""  # solo SES: configuration set con gli esiti di consegna

    @property
    def real(self) -> bool:
        return self.provider != "mailpit"

    @property
    def guarded(self) -> bool:
        """Protezioni del primo periodo in vigore (solo con un servizio reale)."""
        return self.real and self.safeguards

    def allows(self, address: str) -> bool:
        address = address.strip().lower()
        domain = "@" + address.rpartition("@")[2]
        return address in self.allowlist or domain in self.allowlist


@dataclass(frozen=True)
class MessagingConfig:
    """Composizione dei messaggi (Fase 7): mittente, pagamento, lingue, apertura."""

    from_name: str = ""
    from_address: str = ""
    # {ref}: pratica-<id>-<codice> o cliente-<id>-<codice> (codice casuale); la risposta si
    # collega da sola cercando l'indirizzo tra i messaggi inviati.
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
    # Identificativo (authserv-id) del nostro servizio di ricezione nell'intestazione
    # Authentication-Results: solo quella conta per verificare il mittente delle risposte.
    inbound_authserv_id: str = ""
    # Azione approvata e non inviata entro N giorni lavorativi: torna in approvazione.
    send_max_delay_days: int = 3
    # Ore di Roma in cui si invia (inizio compreso, fine esclusa): un giro della giornata
    # recuperato la sera prepara ma non invia. Vale anche per il pulsante «Invia».
    send_window: tuple[time, time] = (time(8), time(18))
    volume_guard: VolumeGuardConfig = field(default_factory=VolumeGuardConfig)
    delivery: DeliveryConfig = field(default_factory=DeliveryConfig)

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
    threshold: Decimal = Decimal("0.85")  # sotto: decide una persona (specifica, sez. 7)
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
class PrivacyConfig:
    """Conservazione dei dati personali (sicurezza, punto 6; docs/GDPR.md)."""

    # Dopo quanti mesi testi, oggetti e indirizzi dei messaggi si anonimizzano
    # (`python -m app.privacy.cli anonimizza`). None: mai, finché l'azienda non lo decide.
    messages_retention_months: int | None = None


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
    privacy: PrivacyConfig = field(default_factory=PrivacyConfig)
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
