"""Lettura delle causali e dei nomi degli ordinanti. Funzioni pure, senza database.

La causale è testo scritto dal cliente o dalla sua banca: si estraggono solo numeri e
riferimenti, che poi il codice verifica sui dati. Nulla del testo viene eseguito o seguito.
"""

import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from functools import cache

MONTHS = (
    "gennaio",
    "febbraio",
    "marzo",
    "aprile",
    "maggio",
    "giugno",
    "luglio",
    "agosto",
    "settembre",
    "ottobre",
    "novembre",
    "dicembre",
)
# Forme societarie tolte dal nome per il confronto (dopo aver eliminato i punti).
LEGAL_FORMS = frozenset(
    {"SRL", "SRLS", "SPA", "SNC", "SAS", "SAPA", "SS", "SCARL", "SCRL", "COOP", "GMBH", "AG", "KG",
     "OHG", "SARL", "SA", "SE", "LTD", "BV", "NV", "SL", "SPRL"}
)  # fmt: skip
YEAR_MIN, YEAR_MAX = 1990, 2099


# --- nomi --------------------------------------------------------------------------------


def normalize_name(name: str | None) -> str:
    """Maiuscolo, senza accenti, senza punti; '&' isolato; spazi singoli.

    "Constructions Métalliques Laurent S.A.S." -> "CONSTRUCTIONS METALLIQUES LAURENT SAS"
    """
    if not name:
        return ""
    text = unicodedata.normalize("NFKD", name)
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).upper()
    text = text.replace(".", "").replace("&", " & ")
    text = re.sub(r"[^A-Z0-9&]+", " ", text)
    tokens = text.split()
    # "S R L" scritto a lettere separate in fondo al nome -> "SRL".
    tail: list[str] = []
    while tokens and len(tokens[-1]) == 1 and tokens[-1].isalpha():
        tail.insert(0, tokens.pop())
    if tail:
        joined = "".join(tail)
        tokens += [joined] if joined in LEGAL_FORMS else tail
    return " ".join(tokens)


def core_name(name: str | None) -> str:
    """Nome normalizzato senza la forma societaria finale."""
    tokens = normalize_name(name).split()
    while len(tokens) > 1 and tokens[-1] in LEGAL_FORMS:
        tokens.pop()
    return " ".join(tokens)


# --- numeri di documento ---------------------------------------------------------------


@cache
def numbering_regex(fmt: str) -> re.Pattern:
    """Espressione per un formato di numerazione come "{n}/{year}" o "NC{n}/{year}".

    Il numero non deve essere attaccato ad altre cifre o a una barra, così in
    "del 30/12/2025" non si legge "12/2025". Con un prefisso alfabetico ("NC") il numero
    non deve nemmeno seguire una lettera.
    """
    pattern = re.escape(fmt)
    pattern = pattern.replace(re.escape("{n}"), r"(?P<n>\d{1,7})")
    pattern = pattern.replace(re.escape("{year}"), r"(?P<year>\d{4})")
    before = r"(?<![A-Za-z0-9/])" if fmt[:1].isalpha() else r"(?<![0-9/])"
    return re.compile(before + pattern + r"(?![0-9/])", re.IGNORECASE)


@dataclass(frozen=True)
class References:
    invoices: tuple[str, ...]  # numeri nel formato della numerazione, es. "2105/2025"
    credit_notes: tuple[str, ...]


def _canonical(match: re.Match, fmt: str) -> str | None:
    n, year = match.group("n"), int(match.group("year"))
    if n != str(int(n)) or int(n) == 0 or not YEAR_MIN <= year <= YEAR_MAX:
        return None  # zeri iniziali o anno impossibile: non è il formato normale
    return fmt.format(n=int(n), year=year)


def find_references(text: str | None, invoice_fmt: str, credit_note_fmt: str | None) -> References:
    """Numeri di fattura e di nota di credito scritti nel formato normale.

    Le note di credito si tolgono prima, così "NC4/2026" non diventa la fattura 4/2026.
    """
    text = text or ""
    notes: list[str] = []
    if credit_note_fmt:
        cn_re = numbering_regex(credit_note_fmt)
        for m in cn_re.finditer(text):
            if (number := _canonical(m, credit_note_fmt)) and number not in notes:
                notes.append(number)
        text = cn_re.sub(" ", text)
    invoices: list[str] = []
    for m in numbering_regex(invoice_fmt).finditer(text):
        if (number := _canonical(m, invoice_fmt)) and number not in invoices:
            invoices.append(number)
    return References(tuple(invoices), tuple(notes))


DATE_RE = re.compile(r"(?<!\d)\d{1,2}[/.-]\d{1,2}(?:[/.-](?:\d{4}|\d{2}))?(?!\d)")
VARIANT_PATTERNS = (
    # anno / numero: "FT 2025/2295"
    (re.compile(r"(?<!\d)(?P<year>(?:19|20)\d{2})\s*[/-]\s*(?P<n>\d{1,6})(?!\d)"), True),
    # numero e anno separati: "2109 2025", "2105-25", "nr 741 / 26"
    (re.compile(r"(?<!\d)(?P<n>\d{1,6})\s*(?:[/-]|\s)\s*(?P<year>(?:19|20)\d{2}|\d{2})(?!\d)"),
     True),
    # numero dopo una parola che indica la fattura: "FT741", "n.741"
    (re.compile(r"(?:\bFT|\bFATT|\bFATTURA|\bFATTURE|\bNR|\bN)\.?\s*(?P<n>\d{1,6})(?!\d)", re.I),
     False),
)  # fmt: skip


def find_variant_numbers(text: str | None) -> list[tuple[int, int | None]]:
    """Numeri di fattura scritti in altri formati: (numero, anno o None).

    Servono solo per PROPORRE: il risultato è ambiguo per natura (es. "2109 2025").
    Le date ("del 15/12") vengono tolte prima.
    """
    text = DATE_RE.sub(" ", text or "")
    found: list[tuple[int, int | None]] = []
    for pattern, has_year in VARIANT_PATTERNS:
        for m in pattern.finditer(text):
            n = int(m.group("n"))
            if n == 0:
                continue
            year: int | None = None
            if has_year:
                y = int(m.group("year"))
                year = y if y >= 100 else 2000 + y
                if not YEAR_MIN <= year <= YEAR_MAX:
                    continue
            if (n, year) not in found:
                found.append((n, year))
    return found


def number_parts(number: str, fmt: str) -> tuple[int, int] | None:
    """(progressivo, anno) di un numero di documento nel formato dato."""
    m = numbering_regex(fmt).fullmatch(number)
    if not m:
        return None
    return int(m.group("n")), int(m.group("year"))


# --- rata, mese, effetto RiBa -------------------------------------------------------------

INSTALLMENT_RE = re.compile(r"\bRATA\s*(?:N[R]?\.?\s*)?(\d{1,2})\b", re.IGNORECASE)
MONTH_RE = re.compile(r"\b(" + "|".join(MONTHS) + r")\b(?:\s+((?:19|20)\d{2}))?", re.IGNORECASE)


def find_installment_seq(text: str | None) -> int | None:
    """Rata dichiarata nella causale ("... rata 2")."""
    seqs = {int(m.group(1)) for m in INSTALLMENT_RE.finditer(text or "")}
    return seqs.pop() if len(seqs) == 1 else None


def find_month(text: str | None) -> tuple[int, int | None] | None:
    """Mese delle fatture citato nella causale ("saldo fatture marzo 2026"): (mese, anno)."""
    found = {
        (MONTHS.index(m.group(1).lower()) + 1, m.group(2)) for m in MONTH_RE.finditer(text or "")
    }
    if len(found) != 1:
        return None
    month, year = found.pop()
    return month, int(year) if year else None


@dataclass(frozen=True)
class RibaEffect:
    effect: int
    due_date: date | None


def parse_riba_effect(text: str | None, pattern: str | None) -> RibaEffect | None:
    if not pattern or not text:
        return None
    m = re.search(pattern, text)
    if not m:
        return None
    due = None
    if "due" in m.re.groupindex and m.group("due"):
        d, mo, y = (int(x) for x in re.split(r"[/.-]", m.group("due")))
        try:
            due = date(y, mo, d)
        except ValueError:
            due = None
    return RibaEffect(int(m.group("effect")), due)
