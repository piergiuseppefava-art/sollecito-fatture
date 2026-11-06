"""Documento letto da un file (XML o CSV), prima del salvataggio: formato comune."""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from app.models.enums import CREDIT_NOTE_TYPES

# Tipi documento che generano un credito verso il cliente (rate da incassare).
# Le autofatture (TD16-TD29) e simili non sono crediti verso clienti: si saltano.
RECEIVABLE_TYPES = frozenset({"TD01", "TD02", "TD03", "TD05", "TD06", "TD24", "TD25"})


@dataclass
class ParsedParty:
    legal_name: str
    vat_country: str | None = None
    vat_number: str | None = None
    tax_code: str | None = None
    erp_code: str | None = None
    street: str | None = None
    postal_code: str | None = None
    city: str | None = None
    province: str | None = None
    country: str | None = None
    recipient_code: str | None = None
    pec: str | None = None


@dataclass
class ParsedInstallment:
    seq: int
    due_date: date | None
    amount: Decimal | None
    payment_method: str | None = None
    iban: str | None = None


@dataclass
class ParsedLine:
    """Riga della fattura (DettaglioLinee): non salvata, serve alla copia di cortesia."""

    number: int
    description: str
    quantity: Decimal | None
    unit: str | None
    unit_price: Decimal | None
    total: Decimal | None
    vat_rate: Decimal | None


@dataclass
class ParsedVatSummary:
    """Riepilogo IVA (DatiRiepilogo)."""

    vat_rate: Decimal | None
    taxable: Decimal | None
    tax: Decimal | None
    nature: str | None = None  # N1-N7: operazioni senza IVA


@dataclass
class ParsedDocument:
    source_ref: str  # blocco dell'XML o riga del CSV
    supplier_vat: tuple[str | None, str | None]  # (paese, numero) dell'emittente
    customer: ParsedParty
    document_type: str
    number: str
    issue_date: date
    currency: str
    total: Decimal | None  # ImportoTotaleDocumento, se presente
    summary_total: Decimal | None = None  # da DatiRiepilogo (+ arrotondamento)
    related_number: str | None = None
    related_date: date | None = None
    has_payment_data: bool = True
    installments: list[ParsedInstallment] = field(default_factory=list)
    lines: list[ParsedLine] = field(default_factory=list)
    vat_summary: list[ParsedVatSummary] = field(default_factory=list)

    @property
    def is_credit_note(self) -> bool:
        return self.document_type in CREDIT_NOTE_TYPES

    @property
    def key(self) -> tuple[str, str, date]:
        return (self.document_type, self.number, self.issue_date)
