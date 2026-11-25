"""Formati degli estratti conto: struttura comune e riconoscimento dal contenuto.

Ogni lettore (camt.053, CBI) è una funzione pura che restituisce una lista di
`ParsedStatement`, uno per conto e periodo; il CSV resta in `app/importers/bank.py`.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal


@dataclass(frozen=True)
class ParsedEntry:
    """Un movimento contabilizzato, con l'importo con segno (accrediti positivi)."""

    booking_date: date
    value_date: date | None
    amount: Decimal
    currency: str
    operation: str | None  # tipo di operazione (descrizione e codici della banca)
    description: str | None  # causale
    payer_name: str | None  # ordinante (accrediti) o beneficiario (addebiti)
    payer_iban: str | None
    bank_reference: str | None
    # Parte di una distinta divisa nelle sue operazioni: riferimento del movimento originale.
    batch_reference: str | None = None


@dataclass(frozen=True)
class ParsedStatement:
    """Estratto di un conto: saldi con le loro date e movimenti."""

    iban: str
    opening: Decimal | None
    opening_date: date | None
    closing: Decimal | None
    closing_date: date | None  # "aggiornato al": data del saldo finale contabile
    period_from: date | None
    period_to: date | None
    entries: tuple[ParsedEntry, ...] = field(default_factory=tuple)
    skipped: int = 0  # movimenti non contabilizzati (in attesa, informativi)


def detect_format(data: bytes) -> str:
    """`camt053`, `cbi` o `csv`, dal contenuto (non dal nome del file)."""
    head = data[:2048].lstrip(b"\xef\xbb\xbf \t\r\n")
    if head.startswith(b"<") and b"camt.053" in data[:4096]:
        return "camt053"
    if head[:3] in (b" RH", b"RH ") or head[:2] == b"RH":
        return "cbi"
    return "csv"
