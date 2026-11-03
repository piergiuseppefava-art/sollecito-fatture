"""Lettore CSV generico guidato dalla configurazione (colonne, date, decimali, codifica)."""

import csv
from collections.abc import Iterator
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from app.config import CsvFormat


class CsvError(ValueError):
    pass


def _encoding(fmt: CsvFormat) -> str:
    # utf-8-sig accetta anche il BOM che alcuni gestionali aggiungono.
    return (
        "utf-8-sig" if fmt.encoding.lower().replace("_", "-") in ("utf-8", "utf8") else fmt.encoding
    )


def read_rows(path: Path, fmt: CsvFormat) -> Iterator[tuple[int, dict[str, str]]]:
    """Righe del file come dizionari, con il numero di riga (l'intestazione è la riga 1).

    Tutte le colonne indicate in configurazione devono esserci: un file con colonne
    diverse da quelle attese viene rifiutato invece di essere letto male.
    """
    try:
        f = path.open(encoding=_encoding(fmt), newline="")
        with f:
            reader = csv.DictReader(f, delimiter=fmt.delimiter)
            header = reader.fieldnames or []
            missing = [c for c in fmt.columns.values() if c not in header]
            if missing:
                raise CsvError(f"colonne mancanti: {', '.join(missing)}")
            for row in reader:
                yield reader.line_num, row
    except UnicodeDecodeError as exc:
        raise CsvError(f"codifica diversa da {fmt.encoding}: {exc.reason}") from exc


def value(row: dict[str, str], fmt: CsvFormat, field: str) -> str | None:
    """Valore del campo (spazi tolti), None se vuoto o se il campo non è mappato."""
    column = fmt.columns.get(field)
    if column is None:
        return None
    text = (row.get(column) or "").strip()
    return text or None


def parse_date(text: str | None, fmt: CsvFormat) -> date | None:
    if not text:
        return None
    try:
        return datetime.strptime(text, fmt.date_format).date()
    except ValueError as exc:
        raise CsvError(f"data non valida {text!r} (formato atteso {fmt.date_format})") from exc


def parse_decimal(text: str | None, fmt: CsvFormat) -> Decimal | None:
    if not text:
        return None
    clean = text.replace(" ", "")
    if fmt.thousands_separator:
        clean = clean.replace(fmt.thousands_separator, "")
    if fmt.decimal_separator != ".":
        clean = clean.replace(fmt.decimal_separator, ".")
    try:
        amount = Decimal(clean)
    except InvalidOperation as exc:
        raise CsvError(f"importo non valido {text!r}") from exc
    if amount != amount.quantize(Decimal("0.01")):
        raise CsvError(f"importo con più di due decimali {text!r}")
    return amount.quantize(Decimal("0.01"))
