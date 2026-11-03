"""Identificativi sintetici con cifre di controllo valide: P.IVA, IBAN, partite IVA UE.

I numeri sono inventati: hanno solo il formato e i controlli corretti. Una P.IVA
inventata può coincidere per caso con quella di un'azienda reale; i dati restano locali.
"""

from random import Random
from string import ascii_uppercase

# --- Partita IVA italiana ---------------------------------------------------------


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


def random_piva(rng: Random) -> str:
    matricola = f"{rng.randrange(1, 10**7):07d}"
    ufficio = f"{rng.randrange(1, 101):03d}"  # uffici provinciali 001-100
    first10 = matricola + ufficio
    return first10 + piva_check_digit(first10)


# --- IBAN --------------------------------------------------------------------------


def _iban_check_digits(country: str, bban: str) -> str:
    rearranged = bban + country + "00"
    numeric = "".join(str(int(ch, 36)) for ch in rearranged)
    return f"{98 - int(numeric) % 97:02d}"


def is_valid_iban(iban: str) -> bool:
    iban = iban.replace(" ", "").upper()
    if len(iban) < 15 or not iban[:2].isalpha() or not iban[2:4].isdigit():
        return False
    rearranged = iban[4:] + iban[:4]
    try:
        numeric = "".join(str(int(ch, 36)) for ch in rearranged)
    except ValueError:
        return False
    return int(numeric) % 97 == 1


# CIN italiano: valori per le posizioni dispari (cifre 0-9 e lettere A-Z).
_CIN_ODD_DIGITS = [1, 0, 5, 7, 9, 13, 15, 17, 19, 21]
_CIN_ODD_LETTERS = [1, 0, 5, 7, 9, 13, 15, 17, 19, 21, 2, 4, 18, 20, 11, 3, 6, 8, 12, 14, 16,
                    10, 22, 25, 24, 23]  # fmt: skip


def italian_cin(abi: str, cab: str, account: str) -> str:
    total = 0
    for i, ch in enumerate(abi + cab + account):
        if i % 2 == 0:  # posizione dispari (1-based)
            total += _CIN_ODD_DIGITS[int(ch)] if ch.isdigit() else _CIN_ODD_LETTERS[ord(ch) - 65]
        else:
            total += int(ch) if ch.isdigit() else ord(ch) - 65
    return ascii_uppercase[total % 26]


def iban_it(abi: str, cab: str, account: str) -> str:
    assert len(abi) == 5 and len(cab) == 5 and len(account) == 12
    bban = italian_cin(abi, cab, account) + abi + cab + account
    return "IT" + _iban_check_digits("IT", bban) + bban


def random_iban_it(rng: Random, abi: str, cab: str | None = None) -> str:
    cab = cab or f"{rng.randrange(10000, 99999):05d}"
    return iban_it(abi, cab, f"{rng.randrange(10**4, 10**9):012d}")


def iban_de(blz: str, account: str) -> str:
    bban = blz + account
    return "DE" + _iban_check_digits("DE", bban) + bban


def random_iban_de(rng: Random) -> str:
    return iban_de(f"{rng.randrange(10**7, 10**8)}", f"{rng.randrange(10**9):010d}")


def iban_fr(bank: str, branch: str, account: str) -> str:
    key = 97 - (89 * int(bank) + 15 * int(branch) + 3 * int(account)) % 97
    bban = f"{bank}{branch}{account}{key:02d}"
    return "FR" + _iban_check_digits("FR", bban) + bban


def random_iban_fr(rng: Random) -> str:
    return iban_fr(
        f"{rng.randrange(10000, 99999)}",
        f"{rng.randrange(10000, 99999)}",
        f"{rng.randrange(10**10):011d}",
    )


# --- Partite IVA UE (Germania, Francia) --------------------------------------------


def de_vat_check_digit(first8: str) -> str:
    product = 10
    for ch in first8:
        s = (int(ch) + product) % 10 or 10
        product = (2 * s) % 11
    check = 11 - product
    return "0" if check == 10 else str(check % 10)


def random_vat_de(rng: Random) -> str:
    first8 = f"{rng.randrange(10**7, 10**8)}"
    return first8 + de_vat_check_digit(first8)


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


def is_valid_luhn(value: str) -> bool:
    return luhn_check_digit(value[:-1]) == value[-1]


def random_vat_fr(rng: Random) -> str:
    body = f"{rng.randrange(10**7, 10**8)}"
    siren = body + luhn_check_digit(body)
    key = (12 + 3 * (int(siren) % 97)) % 97
    return f"{key:02d}{siren}"


def is_valid_vat(country: str, number: str) -> bool:
    if country == "IT":
        return is_valid_piva(number)
    if country == "DE":
        return len(number) == 9 and number.isdigit() and de_vat_check_digit(number[:8]) == number[8]
    if country == "FR":
        siren = number[2:]
        return (
            len(number) == 11
            and number.isdigit()
            and is_valid_luhn(siren)
            and int(number[:2]) == (12 + 3 * (int(siren) % 97)) % 97
        )
    return False
