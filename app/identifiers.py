"""Controllo e normalizzazione di identificativi: P.IVA italiana e UE (DE, FR), IBAN."""

import re


def piva_check_digit(first10: str) -> str:
    total = 0
    for i, ch in enumerate(first10):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return str((10 - total % 10) % 10)


def is_valid_piva(value: str) -> bool:
    return len(value) == 11 and value.isdigit() and piva_check_digit(value[:10]) == value[10]


def de_vat_check_digit(first8: str) -> str:
    """ISO 7064 MOD 11,10 (partita IVA tedesca)."""
    product = 10
    for ch in first8:
        s = (int(ch) + product) % 10 or 10
        product = (2 * s) % 11
    check = 11 - product
    return "0" if check == 10 else str(check % 10)


def luhn_check_digit(body: str) -> str:
    total = 0
    for i, ch in enumerate(reversed(body)):
        d = int(ch)
        if i % 2 == 0:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return str((10 - total % 10) % 10)


def is_valid_vat(country: str, number: str) -> bool:
    """Cifre di controllo per IT, DE, FR; per gli altri paesi non si sa dire (False)."""
    if country == "IT":
        return is_valid_piva(number)
    if country == "DE":
        return len(number) == 9 and number.isdigit() and de_vat_check_digit(number[:8]) == number[8]
    if country == "FR":
        siren = number[2:]
        return (
            len(number) == 11
            and number.isdigit()
            and luhn_check_digit(siren[:-1]) == siren[-1]
            and int(number[:2]) == (12 + 3 * (int(siren) % 97)) % 97
        )
    return False


VAT_CHECKED_COUNTRIES = frozenset({"IT", "DE", "FR"})


def normalize_vat(country: str | None, number: str | None) -> tuple[str | None, str | None]:
    """('it', 'IT 0123...') -> ('IT', '0123...'). Toglie spazi, punti e il prefisso paese."""
    if not number:
        return None, None
    number = re.sub(r"[\s.\-]", "", number).upper()
    country = (country or "").strip().upper() or None
    if len(number) > 2 and number[:2].isalpha():
        prefix, number = number[:2], number[2:]
        country = country or prefix
    return country or "IT", number


def normalize_iban(value: str | None) -> str | None:
    if not value:
        return None
    return re.sub(r"\s", "", value).upper() or None


def is_valid_iban(iban: str) -> bool:
    iban = normalize_iban(iban) or ""
    if len(iban) < 15 or not iban[:2].isalpha() or not iban[2:4].isdigit():
        return False
    rearranged = iban[4:] + iban[:4]
    try:
        numeric = "".join(str(int(ch, 36)) for ch in rearranged)
    except ValueError:
        return False
    return int(numeric) % 97 == 1
