"""Anagrafica clienti sintetica con profilo di pagatore."""

import unicodedata
from random import Random

from synthetic import formats, ids, names
from synthetic.model import Address, Contact, Customer, ThirdPartyPayer
from synthetic.params import PROFILES, Params
from synthetic.terms import make_rule, parse_terms

REMITTANCE_STYLES = {"completa": 0.35, "breve": 0.30, "gestionale": 0.25, "scarna": 0.10}


def allocate_counts(n: int, shares: dict[str, float]) -> dict[str, int]:
    """Ripartisce n elementi secondo le quote (metodo dei resti più grandi)."""
    total = sum(shares.values())
    raw = {k: n * v / total for k, v in shares.items()}
    counts = {k: int(v) for k, v in raw.items()}
    rest = n - sum(counts.values())
    for k in sorted(raw, key=lambda k: (counts[k] - raw[k], k))[:rest]:
        counts[k] += 1
    return counts


def slugify(text: str) -> str:
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    out = "".join(ch.lower() if ch.isalnum() else "-" for ch in ascii_text)
    return "-".join(part for part in out.split("-") if part)


def bank_display_name(legal_name: str, rng: Random) -> str:
    """Il nome dell'ordinante come lo riporta la banca: maiuscolo, senza punti, a volte troncato."""
    name = legal_name.upper().replace(".", "").replace("  ", " ")
    if rng.random() < 0.3:
        name = name[:30].rstrip()
    return name


def _legal_form(rng: Random) -> str:
    return rng.choices(["S.r.l.", "S.p.A.", "S.n.c.", "S.a.s."], [0.62, 0.15, 0.13, 0.10])[0]


def _italian_name(rng: Random, used: set[str]) -> tuple[str, str]:
    """Ragione sociale e radice per il dominio email."""
    while True:
        s1, s2 = rng.sample(names.SURNAMES, 2)
        sector = rng.choice(names.SECTORS)
        pattern = rng.randrange(5)
        if pattern == 0:
            base = f"{s1} {sector}"
        elif pattern == 1:
            base = f"{sector} {s1} & Figli"
        elif pattern == 2:
            base = f"{s1} & {s2} {sector}"
        elif pattern == 3:
            base = f"{rng.choice(names.ACRONYMS)} {sector}"
        else:
            base = f"{s1} {sector} Lombarda"
        legal = f"{base} {_legal_form(rng)}"
        if base not in used:
            used.add(base)
            return legal, base


def _phone(rng: Random, province: str | None) -> str:
    prefix = names.PHONE_PREFIX.get(province or "", "02")
    return f"{prefix} {rng.randrange(10**5, 10**7)}"


def _person(rng: Random, first_names: list[str] | None = None) -> tuple[str, str]:
    return rng.choice(first_names or names.FIRST_NAMES), rng.choice(names.SURNAMES)


def build_customers(rng: Random, params: Params, tenant: dict) -> list[Customer]:
    n, n_foreign = params.n_customers, params.n_foreign
    n_it = n - n_foreign
    accounts = tenant["bank_accounts"]
    riba_account = next(a["key"] for a in accounts if a.get("riba"))
    main_account = accounts[0]["key"]

    profile_counts = allocate_counts(n, params.profile_shares)
    profiles = [p for p in PROFILES for _ in range(profile_counts[p])]
    rng.shuffle(profiles)

    terms_counts = allocate_counts(n_it, params.terms_mix)
    terms_list = [t for t in params.terms_mix for _ in range(terms_counts[t])]
    rng.shuffle(terms_list)

    short_terms = {t for t in params.terms_mix if parse_terms(t).days[-1] <= 60}
    # RiBa: almeno un cliente problematico (per gli insoluti) e uno non problematico.
    n_riba = max(2, round(n_it * params.riba_share))
    italian_idx = list(range(n_it))
    problematic = [i for i in italian_idx if profiles[i] == "problematico"]
    others = [i for i in italian_idx if profiles[i] != "problematico"]
    riba: set[int] = set()
    for group in (problematic, others):
        # Termini brevi, così i casi RiBa (insoluti) cadono dentro il periodo anche
        # negli scenari ridotti.
        short = [i for i in group if terms_list[i] in short_terms]
        if short or group:
            riba.add(rng.choice(short or group))
    rest = [i for i in italian_idx if i not in riba]
    riba.update(rng.sample(rest, max(0, n_riba - len(riba))))

    # Pesi sul fatturato: pochi clienti grandi, molti piccoli (Pareto, con un tetto).
    raw_weights = [min(rng.paretovariate(1.3), 12.0) for _ in range(n)]
    total_w = sum(raw_weights)
    weights = [w / total_w for w in raw_weights]

    used: set[str] = set()
    customers: list[Customer] = []
    for i in range(n):
        code = f"C{i + 1:04d}"
        profile = profiles[i]
        foreign = i >= n_it
        if foreign:
            country = ["DE", "FR"][(i - n_it) % 2]
            spec = names.FOREIGN[country]
            surname = rng.choice(spec["surnames"])
            legal_name = spec["pattern"].format(s=surname)
            base = legal_name
            city, cap = rng.choice(spec["cities"])
            address = Address(spec["street"], str(rng.randrange(1, 120)), cap, city, None, country)
            vat = ids.random_vat_de(rng) if country == "DE" else ids.random_vat_fr(rng)
            tax_code = None
            terms, method = params.foreign_terms, "MP05"
            bank, abi, cab = ("Regionalbank" if country == "DE" else "Banque Régionale"), "", ""
            iban = ids.random_iban_de(rng) if country == "DE" else ids.random_iban_fr(rng)
            recipient, pec = "XXXXXXX", None
            first_names = spec["first_names"]
        else:
            country = "IT"
            legal_name, base = _italian_name(rng, used)
            city, province, cap = rng.choice(names.CITIES_IT)
            address = Address(
                rng.choice(names.STREETS), str(rng.randrange(1, 150)), cap, city, province, "IT"
            )
            vat = ids.random_piva(rng)
            tax_code = vat
            terms = terms_list[i]
            method = "MP12" if i in riba else "MP05"
            bank, abi = rng.choice(names.CUSTOMER_BANKS)
            cab = f"{rng.randrange(10000, 99999):05d}"
            iban = ids.random_iban_it(rng, abi, cab)
            if rng.random() < 0.6:
                recipient = "".join(rng.choices("ABCDEFGHJKLMNPQRSTUVWXYZ0123456789", k=7))
            else:
                recipient = "0000000"
            pec = None
            first_names = None

        domain = slugify(base) + ".example"
        if not foreign:
            pec = f"{slugify(base)}@{rng.choice(['pec.example', 'legalpec.example'])}"
        first, last = _person(rng, first_names)
        admin_email = rng.choice(
            [f"amministrazione@{domain}", f"{slugify(first)}.{slugify(last)}@{domain}"]
        )
        contacts = [
            Contact(
                f"{first} {last}", admin_email, _phone(rng, address.province), "amministrazione"
            ),
            Contact(None, f"acquisti@{domain}", None, "commerciale"),
        ]

        terms_desc = _terms_description(terms)
        erp_code, custom_desc = formats.payment_code(tenant, terms, method)
        erp_desc = custom_desc or (
            ("Ri.Ba. " if method == "MP12" else "Bonifico bancario ") + terms_desc
        )

        customers.append(
            Customer(
                code=code,
                legal_name=legal_name,
                bank_name=bank_display_name(legal_name, rng),
                country=country,
                vat_number=vat,
                tax_code=tax_code,
                address=address,
                profile=profile,
                weight=weights[i],
                terms=terms,
                method=method,
                erp_payment_code=erp_code,
                erp_payment_desc=erp_desc,
                company_account=riba_account if method == "MP12" else main_account,
                bank=bank,
                abi=abi,
                cab=cab,
                iban=iban,
                recipient_code=recipient,
                pec=pec,
                contacts=contacts,
                remittance_style=rng.choices(
                    list(REMITTANCE_STYLES), list(REMITTANCE_STYLES.values())
                )[0],
                pays_cumulatively=profile != "problematico" and rng.random() < 0.5,
                rule=make_rule(tenant, terms, erp_code),
            )
        )
    return customers


def _terms_description(code: str) -> str:
    days, kind = code[:-2], code[-2:]
    days = days.replace("-", "/")
    return f"{days} gg d.f." + (" f.m." if kind == "FM" else "")


# Nomi coperti (video e presentazioni): alfabeto NATO e poi stelle. Parole ben diverse tra loro,
# così l'abbinamento per nome non confonde un cliente con un altro.
MASK_WORDS = (
    "Alfa Bravo Charlie Delta Echo Foxtrot Golf Hotel India Juliett Kilo Lima Mike November "
    "Oscar Papa Quebec Romeo Sierra Tango Uniform Victor Whiskey Xray Yankee Zulu Orione Vega "
    "Sirio Altair Rigel Antares Polaris Deneb Castore Polluce Spica Mira Lyra Atlante Elettra "
    "Cassiopea Andromeda Perseo Pegaso Aldebaran Betelgeuse Canopo Arturo Fomalhaut"
).split()


def mask_names(customers: list[Customer]) -> None:
    """Sostituisce nomi, referenti e indirizzi email con segnaposto evidenti («Cliente Alfa
    S.r.l.», «Referente Alfa»): stessi dati, stessi casi, nessun nome che somigli a un'azienda
    vera. Gira subito dopo `build_customers`, prima che i nomi finiscano altrove (pagamenti,
    causali, società del gruppo); non usa numeri casuali, quindi il resto del dataset non cambia."""
    if len(customers) > len(MASK_WORDS):
        raise ValueError(f"nomi coperti: al massimo {len(MASK_WORDS)} clienti")
    for c, word in zip(customers, MASK_WORDS, strict=False):
        form = c.legal_name.rsplit(" ", 1)[-1]  # S.r.l., S.p.A., GmbH, SAS...
        truncated = c.bank_name != c.legal_name.upper().replace(".", "").replace("  ", " ")
        c.legal_name = f"Cliente {word} {form}"
        # Come la banca: maiuscolo senza punti; se l'originale era troncato, senza la forma.
        full = c.legal_name.upper().replace(".", "")
        c.bank_name = full.rsplit(" ", 1)[0] if truncated else full
        slug = slugify(word)
        domain = f"cliente-{slug}.example"
        if c.pec:
            c.pec = f"cliente-{slug}@{c.pec.split('@', 1)[1]}"
        for ct in c.contacts:
            if ct.name:
                ct.name = f"Referente {word}"
            if ct.email:
                local = ct.email.split("@", 1)[0]
                if "." in local:  # nome.cognome@... diventa referente.alfa@...
                    local = f"referente.{slug}"
                ct.email = f"{local}@{domain}"


def make_third_party(rng: Random, customer: Customer) -> ThirdPartyPayer:
    """Società del gruppo del cliente, con P.IVA e IBAN propri."""
    root = customer.legal_name.rsplit(" ", 1)[0]
    legal = f"{root} {rng.choice(names.GROUP_SUFFIXES)}"
    bank, abi = rng.choice(names.CUSTOMER_BANKS)
    return ThirdPartyPayer(
        legal_name=legal,
        bank_name=bank_display_name(legal, rng),
        vat_country="IT",
        vat_number=ids.random_piva(rng),
        iban=ids.random_iban_it(rng, abi),
    )
