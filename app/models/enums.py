"""Codici di stato e tipologie usati dalle tabelle (salvati come testo con CHECK)."""

from enum import StrEnum

# Tipi documento FatturaPA che riducono il credito (note di credito).
CREDIT_NOTE_TYPES = frozenset({"TD04", "TD08"})


class SourceKind(StrEnum):
    FATTURAPA_XML = "fatturapa_xml"
    INVOICES_CSV = "invoices_csv"
    CUSTOMERS_CSV = "customers_csv"
    BANK_STATEMENT_CSV = "bank_statement_csv"


class IssueSeverity(StrEnum):
    ERROR = "error"  # dato non importato o inutilizzabile senza intervento
    WARNING = "warning"  # importato, ma da verificare (es. scadenza scartata)
    INFO = "info"


class ContactRole(StrEnum):
    ADMINISTRATION = "administration"
    SALES = "sales"
    OTHER = "other"


class DueDateSource(StrEnum):
    XML = "xml"  # DataScadenzaPagamento della fattura
    TERMS = "terms"  # calcolata dai termini di pagamento (Fase 4)
    MANUAL = "manual"


class AllocationStatus(StrEnum):
    PROPOSED = "proposed"  # non riduce il residuo, ma blocca il sollecito
    CONFIRMED = "confirmed"  # riduce il residuo
    CANCELLED = "cancelled"  # es. RiBa insoluta: resta nello storico, non conta


class AllocationMethod(StrEnum):
    EXACT = "exact"
    CUSTOMER_AMOUNT = "customer_amount"
    FUZZY = "fuzzy"
    LLM = "llm"
    MANUAL = "manual"
    CREDIT_NOTE = "credit_note"


class HoldReason(StrEnum):
    DISPUTE = "dispute"
    AGREEMENT = "agreement"
    EXCLUDED = "excluded"
    OTHER = "other"


class PromiseSource(StrEnum):
    EMAIL = "email"
    PHONE = "phone"
    MANUAL = "manual"


class PromiseStatus(StrEnum):
    OPEN = "open"
    KEPT = "kept"
    BROKEN = "broken"
    CANCELLED = "cancelled"


class CaseStatus(StrEnum):
    OPEN = "open"
    CLOSED = "closed"


class CaseOutcome(StrEnum):
    PAID = "paid"
    LEGAL = "legal"
    WRITTEN_OFF = "written_off"
    CANCELLED = "cancelled"


class MessageDirection(StrEnum):
    OUTBOUND = "outbound"
    INBOUND = "inbound"


class MessageChannel(StrEnum):
    EMAIL = "email"
    PEC = "pec"


class MessageStatus(StrEnum):
    DRAFT = "draft"
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    SENT = "sent"
    DELIVERED = "delivered"
    BOUNCED = "bounced"
    FAILED = "failed"
    RECEIVED = "received"
    DISCARDED = "discarded"


class ActorType(StrEnum):
    SYSTEM = "system"
    USER = "user"
