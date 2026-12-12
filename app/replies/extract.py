"""Testo delle risposte e dati estratti: tutto calcolato dal codice, mai dal modello.

Il modello copia alla lettera i frammenti (l'espressione della data, l'importo, i numeri di
fattura, l'indirizzo); qui si controlla che compaiano davvero nell'email e si interpretano
con regole fisse. Se un frammento non si interpreta, il dato manca e la risposta va a una
persona: niente date o importi "indovinati".

Convenzioni delle date (rispetto al giorno di ricezione):
- "fine mese" = ultimo giorno del mese; "fine mese prossimo" = ultimo del mese dopo;
- "fine aprile", "ad aprile", "in aprile" = ultimo giorno di aprile;
- "metà aprile", "metà mese" = il 15; "inizio aprile", "primi di aprile" = il 10;
- "entro il 25", "il 10" (solo il giorno) = quel giorno di questo mese, o del prossimo se
  è già passato;
- "venerdì", "martedì prossimo" = il primo venerdì / martedì dopo la ricezione;
- "settimana prossima" = venerdì della settimana dopo; "entro la settimana" = venerdì;
- "entro 10 giorni" = ricezione + 10 giorni di calendario; "domani", "oggi";
- date scritte (10/03/2026, 15 aprile, April 15, 15. April): quella data. Senza anno,
  l'anno della ricezione, o il successivo se così la data sarebbe passata da oltre 60 giorni.
Italiano, inglese, tedesco e francese.

Date vaghe ("ad aprile", "inizio gennaio", "metà mese", "settimana prossima"): la data si
calcola con le regole sopra, ma va confermata da una persona (`date_is_vague`).
"""

import calendar
import re
import unicodedata
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

MAX_TEXT_CHARS = 8000

# --- pulizia del testo -------------------------------------------------------------------

# Righe da cui inizia il messaggio citato (il nostro sollecito, che contiene importi e date).
_QUOTE_START = re.compile(
    r"^\s*("
    r"il giorno .{0,120} ha scritto:?"
    r"|on .{0,160} wrote:?"
    r"|am .{0,160} schrieb .{0,60}:?"
    r"|-{2,}\s*(messaggio originale|original message|ursprüngliche nachricht|"
    r"messaggio inoltrato|forwarded message)\s*-*"
    r"|_{5,}"
    r")\s*$",
    re.IGNORECASE,
)
_HEADER_LINE = re.compile(r"^\s*(da|from|von|inviato|sent|gesendet|oggetto|subject|betreff|"
                          r"a|to|an|data|date|datum)\s*:", re.IGNORECASE)  # fmt: skip


def clean_reply(text: str) -> tuple[str, bool]:
    """Testo scritto dal cliente, senza il messaggio citato. -> (testo, troncato)."""
    lines = (text or "").replace("\r\n", "\n").split("\n")
    kept: list[str] = []
    for i, line in enumerate(lines):
        if _QUOTE_START.match(line):
            break
        # Intestazione stile Outlook: "Da: ..." seguita da altre intestazioni.
        if (
            _HEADER_LINE.match(line)
            and sum(1 for nxt in lines[i + 1 : i + 4] if _HEADER_LINE.match(nxt)) >= 2
        ):
            break
        if line.lstrip().startswith(">"):
            continue
        kept.append(line.rstrip())
    cleaned = "\n".join(kept).strip()
    if not cleaned:
        # Risposta scritta sotto la citazione: si tengono le righe non citate.
        kept = [
            line.rstrip()
            for line in lines
            if not line.lstrip().startswith(">")
            and not _QUOTE_START.match(line)
            and not _HEADER_LINE.match(line)
        ]
        cleaned = "\n".join(kept).strip()
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    if len(cleaned) > MAX_TEXT_CHARS:
        return cleaned[:MAX_TEXT_CHARS], True
    return cleaned, False


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", text).strip()


def appears_in(fragment: str, *texts: str) -> bool:
    """Il frammento compare (a meno di maiuscole e spazi) in uno dei testi."""
    f = _norm(fragment)
    return bool(f) and any(f in _norm(t or "") for t in texts)


# --- date -------------------------------------------------------------------------------

_MONTHS = {
    # italiano
    "gennaio": 1, "febbraio": 2, "marzo": 3, "aprile": 4, "maggio": 5, "giugno": 6,
    "luglio": 7, "agosto": 8, "settembre": 9, "ottobre": 10, "novembre": 11, "dicembre": 12,
    # inglese
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6, "july": 7,
    "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
    # tedesco
    "januar": 1, "jänner": 1, "februar": 2, "märz": 3, "maerz": 3, "mai": 5, "juni": 6,
    "juli": 7, "oktober": 10, "dezember": 12,
    # francese
    "janvier": 1, "février": 2, "fevrier": 2, "mars": 3, "avril": 4, "juin": 6,
    "juillet": 7, "août": 8, "aout": 8, "septembre": 9, "octobre": 10, "décembre": 12,
    "decembre": 12,
}  # fmt: skip
_WEEKDAYS = {
    "lunedì": 0, "lunedi": 0, "martedì": 1, "martedi": 1, "mercoledì": 2, "mercoledi": 2,
    "giovedì": 3, "giovedi": 3, "venerdì": 4, "venerdi": 4, "sabato": 5, "domenica": 6,
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5,
    "sunday": 6, "montag": 0, "dienstag": 1, "mittwoch": 2, "donnerstag": 3, "freitag": 4,
    "samstag": 5, "sonntag": 6, "lundi": 0, "mardi": 1, "mercredi": 2, "jeudi": 3,
    "vendredi": 4, "samedi": 5, "dimanche": 6,
}  # fmt: skip
_MONTH_RE = "|".join(sorted(_MONTHS, key=len, reverse=True))
_WEEKDAY_RE = "|".join(sorted(_WEEKDAYS, key=len, reverse=True))
# Mesi abbreviati (apr, sept, dez...) non riconosciuti di proposito: troppo ambigui.


def _last_day(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def _add_months(year: int, month: int, n: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + n
    return index // 12, index % 12 + 1


def _safe_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _resolve_year(month: int, day_fn, received: date) -> date | None:
    """Data di un mese senza anno: quest'anno, o il prossimo se passata da oltre 60 giorni."""
    d = day_fn(received.year, month)
    if d is not None and d < received - timedelta(days=60):
        d = day_fn(received.year + 1, month)
    return d


def _friday(d: date) -> date:
    return d + timedelta(days=(4 - d.weekday()) % 7) if d.weekday() <= 4 else d


def parse_promised_date(fragment: str | None, received: date) -> date | None:  # noqa: C901  # una forma di data per ramo
    """Espressione della data scritta dal cliente -> data, o None se non interpretabile."""
    if not fragment:
        return None
    f = _norm(fragment)

    # Date scritte con i numeri: 10/03/2026, 30/06, 15.04.2026, 15-04-26.
    m = re.search(r"(?<![\d/])(\d{1,2})[/.\-](\d{1,2})(?:[/.\-](\d{4}|\d{2}))?(?![\d/])", f)
    if m:
        day, month = int(m.group(1)), int(m.group(2))
        if m.group(3):
            year = int(m.group(3))
            year += 2000 if year < 100 else 0
            return _safe_date(year, month, day)
        if 1 <= month <= 12:
            return _resolve_year(month, lambda y, mo: _safe_date(y, mo, day), received)
        return None

    # 15 aprile [2026], 1° marzo, 15th april, 15. april
    m = re.search(rf"\b(\d{{1,2}})(?:°|º|st|nd|rd|th|\.)?\s+(?:di\s+|of\s+)?({_MONTH_RE})\b"
                  r"(?:\s+(\d{4}))?", f)  # fmt: skip
    if not m:  # april 15[th][, 2026]
        m2 = re.search(rf"\b({_MONTH_RE})\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?\s+(\d{{4}}))?", f)
        if m2:
            m = m2
            day, month = int(m2.group(2)), _MONTHS[m2.group(1)]
            year = m2.group(3)
    else:
        day, month, year = int(m.group(1)), _MONTHS[m.group(2)], m.group(3)
    if m:
        if year:
            return _safe_date(int(year), month, day)
        return _resolve_year(month, lambda y, mo: _safe_date(y, mo, day), received)

    # fine mese prossimo / fine del prossimo mese / end of next month / ende nächsten monats
    if re.search(r"fine (del )?(mese prossimo|prossimo mese)|end of next month|"
                 r"ende (des )?nächsten monats|fin du mois prochain", f):  # fmt: skip
        return _last_day(*_add_months(received.year, received.month, 1))
    # fine mese / end of the month / monatsende / ende des monats
    if re.search(r"fine (del )?mese|end of (the )?month|monatsende|ende (des )?monats|"
                 r"fin (du |de )mois", f):  # fmt: skip
        return _last_day(received.year, received.month)
    # inizio / primi del mese prossimo
    if re.search(r"(inizio|primi (giorni )?del) (mese prossimo|prossimo mese)|"
                 r"early next month|anfang nächsten monats|début du mois prochain", f):  # fmt: skip
        y, mo = _add_months(received.year, received.month, 1)
        return date(y, mo, 10)
    # metà mese
    if re.search(r"metà (del )?mese|mid-?month|mitte des monats|monatsmitte|mi-mois", f):
        d = _safe_date(received.year, received.month, 15)
        if d < received:
            d = date(*_add_months(received.year, received.month, 1), 15)
        return d

    # fine / metà / inizio + mese, oppure "a / in / entro + mese"
    m = re.search(rf"\b(fine|end of|ende|fin|metà|mid-?|mitte|mi-|inizio|primi( giorni)? di|"
                  rf"early|anfang|début|debut|a|ad|in|im|en|entro|by|bis)\s*({_MONTH_RE})\b"
                  r"(?:\s+(\d{4}))?", f)  # fmt: skip
    if m:
        word, month = m.group(1), _MONTHS[m.group(3)]
        if word in ("metà", "mid", "mid-", "mitte", "mi-"):
            day_fn = lambda y, mo: date(y, mo, 15)  # noqa: E731
        elif word.startswith(("inizio", "primi", "early", "anfang", "début", "debut")):
            day_fn = lambda y, mo: date(y, mo, 10)  # noqa: E731
        else:  # fine / a / in / entro: ultimo giorno del mese
            day_fn = _last_day
        if m.group(4):
            return day_fn(int(m.group(4)), month)
        return _resolve_year(month, day_fn, received)

    # entro N giorni / within N days / innerhalb von N tagen / tra N giorni
    m = re.search(r"(?:entro|tra|fra|within|in|innerhalb( von)?|sous|dans|d'ici)\s+"
                  r"(\d{1,3})\s+(giorni|days|tagen|jours)", f)  # fmt: skip
    if m:
        return received + timedelta(days=int(m.group(2)))

    if re.search(r"settimana prossima|prossima settimana|next week|nächste[nr]? woche|"
                 r"semaine prochaine", f):  # fmt: skip
        monday_next = received + timedelta(days=7 - received.weekday())
        return monday_next + timedelta(days=4)
    if re.search(r"(entro|in) (la|questa) settimana|fine settimana|this week|"
                 r"end of (the )?week|diese[rn]? woche|cette semaine", f):  # fmt: skip
        return _friday(received) if received.weekday() <= 4 else received

    m = re.search(rf"\b({_WEEKDAY_RE})\b", f)
    if m:
        target = _WEEKDAYS[m.group(1)]
        delta = (target - received.weekday()) % 7 or 7
        return received + timedelta(days=delta)

    if re.search(r"dopodomani|day after tomorrow|übermorgen|après-demain", f):
        return received + timedelta(days=2)
    if re.search(r"\b(domani|tomorrow|morgen|demain)\b", f):
        return received + timedelta(days=1)
    if re.search(r"\b(oggi|today|heute|in giornata|aujourd'hui)", f):
        return received

    # Solo il giorno: entro il 25, il 10, del 10, by the 15th, bis zum 15.
    m = re.search(r"(?:\bil|\bdel|\bal|by the|on the|bis zum|\bam|\ble|\bau)\s+(\d{1,2})"
                  r"(?:st|nd|rd|th|\.)?(?!\s*(?:%|giorni|days|tage|jours|€|eur|euro|/|\d))",
                  f)  # fmt: skip
    if m:
        day = int(m.group(1))
        d = _safe_date(received.year, received.month, day)
        if d is None or d < received:
            d = _safe_date(*_add_months(received.year, received.month, 1), day)
        return d
    return None


_VAGUE = re.compile(
    rf"\b(a|ad|in|im|en|inizio|primi( giorni)? di|early|anfang|début|debut|metà|mid-?|mitte|"
    rf"mi-)\s*({_MONTH_RE})\b"
    r"|(inizio|primi (giorni )?del) (mese prossimo|prossimo mese)|early next month"
    r"|anfang nächsten monats|début du mois prochain"
    r"|metà (del )?mese|mid-?month|mitte des monats|monatsmitte|mi-mois"
    r"|settimana prossima|prossima settimana|next week|nächste[nr]? woche|semaine prochaine"
)


def date_is_vague(fragment: str | None) -> bool:
    """Espressione che indica un periodo, non un giorno: la data va confermata."""
    if not fragment:
        return False
    f = _norm(fragment)
    if re.search(r"\d{1,2}[/.\-]\d{1,2}", f) or re.search(
        rf"\b\d{{1,2}}(?:°|º|st|nd|rd|th|\.)?\s+(?:di\s+|of\s+)?({_MONTH_RE})\b", f
    ):
        return False
    return bool(_VAGUE.search(f))


# --- testo per il modello ----------------------------------------------------------------

_DISCLAIMER = re.compile(
    r"riservat|confidential|destinatari|intended (solely|only)|2016/679|196/2003|"
    r"ricevuto (questo|il presente) messaggio per errore|received this (e-?mail|message) in "
    r"error|consider the environment|rispetta l'ambiente|vertraulich|confidentiel",
    re.IGNORECASE,
)
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]){11,30}\b")
_LONG_NUMBER = re.compile(r"(?<![\w/.,])\+?\d(?:[ \-]?\d){8,}(?![\w/])")


def for_model(text: str) -> str:
    """Testo da mandare al modello: senza firma dopo "--", avvisi legali, IBAN e numeri
    lunghi (telefoni, P.IVA, CRO). Le email e i numeri di fattura restano."""
    lines = text.split("\n")
    for i, line in enumerate(lines):
        if line.strip() in ("--", "-- ", "—"):
            lines = lines[:i]
            break
    paragraphs = [p for p in "\n".join(lines).split("\n\n")
                  if len(_DISCLAIMER.findall(p)) < 2]  # fmt: skip
    out = "\n\n".join(paragraphs).strip()
    out = _IBAN.sub("[IBAN]", out)
    return _LONG_NUMBER.sub("[numero]", out)


# --- importi -----------------------------------------------------------------------------

_NUMBER = re.compile(r"\d[\d.,' ]*\d|\d")


def parse_amount(fragment: str | None) -> Decimal | None:
    """Importo scritto dal cliente -> Decimal con 2 decimali, o None se non univoco."""
    if not fragment or "%" in fragment:
        return None
    numbers = [n.strip() for n in _NUMBER.findall(fragment.replace(" ", " "))]
    numbers = [n for n in numbers if n]
    if len(numbers) != 1:
        return None
    raw = numbers[0].replace(" ", "").replace("'", "")
    if "," in raw and "." in raw:
        decimal_sep = "," if raw.rfind(",") > raw.rfind(".") else "."
    elif "," in raw or "." in raw:
        sep = "," if "," in raw else "."
        parts = raw.split(sep)
        decimal_sep = sep if len(parts) == 2 and len(parts[1]) in (1, 2) else None
    else:
        decimal_sep = None
    if decimal_sep:
        integer, _, decimals = raw.rpartition(decimal_sep)
        thousands = "." if decimal_sep == "," else ","
        integer = integer.replace(thousands, "")
        if not integer.isdigit() or not decimals.isdigit():
            return None
        raw = f"{integer}.{decimals}"
    else:
        groups = re.split(r"[.,]", raw)
        if len(groups) > 1 and any(len(g) != 3 for g in groups[1:]):
            return None
        raw = "".join(groups)
    try:
        value = Decimal(raw).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None
    return value if value > 0 else None


# --- fatture e indirizzi -----------------------------------------------------------------


def invoice_ref(fragment: str) -> str | None:
    """'FT 2034/2026' -> '2034/2026'; 'n. 2349' -> '2349' (senza anno)."""
    m = re.search(r"(?<!\d)(\d{1,6})\s*/\s*(\d{4}|\d{2})(?!\d)", fragment)
    if m:
        year = int(m.group(2))
        year += 2000 if year < 100 else 0
        return f"{int(m.group(1))}/{year}"
    m = re.search(r"(?<!\d)(\d{3,6})(?!\d)", fragment)
    return str(int(m.group(1))) if m else None


_EMAIL = re.compile(r"[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}", re.IGNORECASE)


def email_address(fragment: str | None) -> str | None:
    if not fragment:
        return None
    found = _EMAIL.findall(fragment)
    return found[0].lower().rstrip(".") if len(found) == 1 else None
