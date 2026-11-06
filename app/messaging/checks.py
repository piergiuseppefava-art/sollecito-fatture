"""Controlli automatici sui testi generati.

1. Apertura (l'unico testo che può scrivere l'LLM): niente cifre, niente nomi di mesi o
   giorni, niente IBAN o indirizzi email, lunghezza massima, nessun riferimento legale o
   minaccia se il modello non li prevede.
2. Messaggio completo: ogni importo e ogni data nel testo devono essere tra quelli
   calcolati dal codice; ogni fattura, il totale e l'IBAN devono esserci.
"""

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from app.messaging.templates import Language

MONTHS = {
    "it": ("gennaio febbraio marzo aprile maggio giugno luglio agosto settembre ottobre "
           "novembre dicembre lunedì martedì mercoledì giovedì venerdì sabato domenica"),
    "en": ("january february march april june july august september october november "
           "december monday tuesday wednesday thursday friday saturday sunday"),
}  # fmt: skip
EMAIL_RE = re.compile(r"\S+@\S+")
DATE_RE = re.compile(r"\b\d{1,2}/\d{1,2}/\d{4}\b")


def _word_re(entry: str) -> str:
    """ "parola" = inizio di parola; "=parola" = parola intera."""
    if entry.startswith("="):
        return rf"\b{re.escape(entry[1:])}\b"
    return rf"\b{re.escape(entry)}"


def check_opening(text: str, lang: Language, allows_legal: bool, max_chars: int) -> list[str]:
    problems = []
    if not text.strip():
        problems.append("vuota")
    if len(text) > max_chars:
        problems.append(f"troppo lunga ({len(text)} caratteri)")
    if re.search(r"\d", text):
        problems.append("contiene cifre")
    lowered = text.lower()
    words = set(re.findall(r"\w+", lowered))
    if words & set(MONTHS.get(lang.code, "").split()):
        problems.append("contiene mesi o giorni")
    if EMAIL_RE.search(text):
        problems.append("contiene un indirizzo")
    if not allows_legal:
        hits = [w.lstrip("=") for w in lang.forbidden_words if re.search(_word_re(w), lowered)]
        if hits:
            problems.append("riferimenti legali o minacce: " + ", ".join(hits))
    return problems


@dataclass
class Expected:
    """Dati del messaggio calcolati dal codice."""

    invoices: set[str] = field(default_factory=set)
    amounts: set[Decimal] = field(default_factory=set)
    dates: set[date] = field(default_factory=set)
    total: Decimal | None = None
    iban: str | None = None


def verify_message(text: str, expected: Expected, lang: Language) -> list[str]:
    problems = []
    allowed_amounts = {lang.number(a) for a in expected.amounts}
    if expected.total is not None:
        allowed_amounts.add(lang.number(expected.total))
    fmt = lang.data["format"]
    dec, th = re.escape(fmt["decimal_separator"]), re.escape(fmt["thousands_separator"])
    amount_re = re.compile(rf"(?<![\d{th}{dec}])\d{{1,3}}(?:{th}\d{{3}})*{dec}\d{{2}}(?!\d)")
    for found in amount_re.findall(text):
        if found not in allowed_amounts:
            problems.append(f"importo non previsto: {found}")
    allowed_dates = {lang.date(d) for d in expected.dates}
    for found in DATE_RE.findall(text):
        if found not in allowed_dates:
            problems.append(f"data non prevista: {found}")
    for number in expected.invoices:
        if not re.search(rf"(?<![\w/]){re.escape(number)}(?![\w/])", text):
            problems.append(f"fattura mancante: {number}")
    if expected.total is not None and lang.number(expected.total) not in text:
        problems.append("totale mancante")
    if expected.iban and expected.iban not in text:
        problems.append("IBAN mancante")
    return problems
