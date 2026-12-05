"""Codici di stato e tipologie usati dalle tabelle (salvati come testo con CHECK)."""

from enum import StrEnum

# Tipi documento FatturaPA che riducono il credito (note di credito).
CREDIT_NOTE_TYPES = frozenset({"TD04", "TD08"})


class SourceKind(StrEnum):
    FATTURAPA_XML = "fatturapa_xml"
    INVOICES_CSV = "invoices_csv"
    CUSTOMERS_CSV = "customers_csv"
    BANK_STATEMENT_CSV = "bank_statement_csv"
    BANK_STATEMENT_CAMT053 = "bank_statement_camt053"
    BANK_STATEMENT_CBI = "bank_statement_cbi"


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
    PAYMENT_CLAIMED = "payment_claimed"  # il cliente dice di aver pagato (Fase 9)
    UNDER_REVIEW = "under_review"  # risposta da valutare: dilazione, promessa senza data
    SPAM_COMPLAINT = "spam_complaint"  # il cliente ha segnalato un sollecito come spam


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
    BELOW_THRESHOLD = "below_threshold"  # resta un residuo sotto la soglia minima
    LEGAL = "legal"
    WRITTEN_OFF = "written_off"
    CANCELLED = "cancelled"


class ActionKind(StrEnum):
    """Azione proposta dal motore di escalation (Fase 6)."""

    REMINDER = "reminder"  # preavviso prima della scadenza, fuori da una pratica
    MESSAGE = "message"  # sollecito via email o PEC
    TASK = "task"  # attività per una persona (es. telefonata)
    NOTICE = "notice"  # avviso al cliente: ringraziamento, conferma della promessa


class ActionStatus(StrEnum):
    PENDING_APPROVAL = "pending_approval"  # in coda di approvazione
    APPROVED = "approved"  # approvata (da una persona o dalla configurazione)
    DONE = "done"  # eseguita: messaggio inviato o attività svolta (Fasi 8 e 10)
    DISCARDED = "discarded"  # scartata da una persona
    SUPERSEDED = "superseded"  # superata: pagamento, blocco o importi cambiati


class ActionIssue(StrEnum):
    """Problemi che impediscono l'esecuzione automatica: serve una persona."""

    NO_EMAIL = "manca_email"
    NO_PEC = "manca_pec"
    UNAPPLIED_CREDIT = "credito_da_attribuire"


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
    SENDING = "sending"  # consegna in corso: se resta così, una persona verifica se è partito
    SENT = "sent"
    DELIVERED = "delivered"
    BOUNCED = "bounced"
    FAILED = "failed"
    RECEIVED = "received"  # in entrata, da classificare
    CLASSIFIED = "classified"  # in entrata, classificata e gestita in automatico
    TO_REVIEW = "to_review"  # in entrata, serve una persona (coda manuale)
    REVIEWED = "reviewed"  # in entrata, gestita da una persona
    DISCARDED = "discarded"


class UserRole(StrEnum):
    """Ruolo di chi usa l'interfaccia web."""

    ADMIN = "admin"  # amministratore: tutto, compresi gli utenti
    OPERATOR = "operator"  # ufficio crediti: approva, abbina, invia
    VIEWER = "viewer"  # sola lettura (direzione, commercialista)


class ActorType(StrEnum):
    SYSTEM = "system"
    USER = "user"


class TransactionCategory(StrEnum):
    """Tipo di movimento bancario, deciso dalla riconciliazione (Fase 5)."""

    CUSTOMER_PAYMENT = "customer_payment"  # accredito che può pagare rate (bonifico)
    RIBA_CREDIT = "riba_credit"  # accredito di un effetto RiBa
    RIBA_RETURN = "riba_return"  # addebito di una RiBa insoluta
    INTERNAL_TRANSFER = "internal_transfer"  # giroconto tra conti dell'azienda
    REFUND = "refund"  # restituzione di un incasso (es. pagamento doppio)
    BANK_FEE = "bank_fee"  # commissioni, competenze
    OTHER_INCOME = "other_income"  # accredito che non paga fatture (interessi...)
    OUTGOING = "outgoing"  # altro addebito (fornitori, stipendi, imposte)


class ReconciliationOutcome(StrEnum):
    MATCHED = "matched"  # abbinato a rate con allocazioni confermate
    PROPOSED = "proposed"  # abbinamento proposto, in attesa di conferma
    QUEUED = "queued"  # coda manuale
    IGNORED = "ignored"  # non riguarda le fatture (giroconto, uscita, spese...)
    REVERSED = "reversed"  # accredito RiBa stornato da un insoluto
    REFUNDED = "refunded"  # incasso restituito al cliente
    LINKED = "linked"  # addebito collegato a un incasso (insoluto, restituzione)


class BankAccountStatus(StrEnum):
    CONFIRMED = "confirmed"  # usato per riconoscere il cliente
    SUGGESTED = "suggested"  # da confermare (es. pagatore del gruppo): non usato
    REJECTED = "rejected"  # una persona ha detto che non è del cliente
