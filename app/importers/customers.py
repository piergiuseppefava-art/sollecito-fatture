"""Clienti e referenti: ricerca/creazione dai documenti e importazione dell'anagrafica.

Regole:
- il cliente si riconosce per P.IVA (paese + numero), poi per codice gestionale, poi per
  codice fiscale;
- i documenti creano il cliente se manca, ma non modificano un cliente esistente;
- l'anagrafica prevale: i valori non vuoti sovrascrivono, quelli vuoti non cancellano;
- i referenti non si duplicano (cliente + ruolo + email, oppure + telefono) e non si
  cancellano: se spariscono dall'anagrafica viene segnalato.
"""

import re
from collections import Counter
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import TenantConfig
from app.identifiers import VAT_CHECKED_COUNTRIES, is_valid_vat, normalize_vat
from app.importers.common import FileRejected, Issue
from app.importers.csv_mapping import CsvError, read_rows, value
from app.importers.documents import ParsedParty
from app.models import Contact, Customer, SourceFile, Tenant
from app.models.enums import IssueSeverity

WARN, ERR, INFO = IssueSeverity.WARNING, IssueSeverity.ERROR, IssueSeverity.INFO
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
CUSTOMER_FIELDS = (
    "legal_name",
    "tax_code",
    "street",
    "postal_code",
    "city",
    "province",
    "country",
    "recipient_code",
    "pec",
    "erp_payment_code",
)


def find_customer(
    session: Session,
    tenant_id: int,
    vat: tuple[str | None, str | None],
    erp_code: str | None = None,
    tax_code: str | None = None,
) -> Customer | None:
    """Cliente con questa P.IVA; altrimenti per codice gestionale o codice fiscale, ma solo
    se non ha una P.IVA diversa: un cliente con P.IVA diversa non è lo stesso cliente."""
    base = select(Customer).where(Customer.tenant_id == tenant_id)
    if vat[1]:
        found = session.scalar(
            base.where(Customer.vat_country == vat[0], Customer.vat_number == vat[1])
        )
        if found:
            return found

    def compatible(c: Customer) -> bool:
        return not vat[1] or c.vat_number is None

    if erp_code:
        found = session.scalar(base.where(Customer.erp_code == erp_code))
        if found and compatible(found):
            return found
    if tax_code:
        found = [c for c in session.scalars(base.where(Customer.tax_code == tax_code))]
        if len(found) == 1 and compatible(found[0]):
            return found[0]
    return None


def erp_code_owner(session: Session, tenant_id: int, erp_code: str | None) -> Customer | None:
    if not erp_code:
        return None
    return session.scalar(
        select(Customer).where(Customer.tenant_id == tenant_id, Customer.erp_code == erp_code)
    )


def _erp_conflict(erp_code: str, owner: Customer, ref: str, skipped: bool) -> Issue:
    outcome = "riga saltata" if skipped else "codice non assegnato"
    return Issue(
        ERR if skipped else WARN,
        "codice_cliente_conflitto",
        f"codice {erp_code} già usato da un cliente con P.IVA {owner.vat_number}: {outcome}",
        source_ref=ref,
        customer_id=owner.id,
    )


def _vat_issue(customer: Customer) -> Issue | None:
    country, number = customer.vat_country, customer.vat_number
    if number and country in VAT_CHECKED_COUNTRIES and not is_valid_vat(country, number):
        return Issue(
            WARN,
            "piva_non_valida",
            f"partita IVA {country}{number} con cifra di controllo errata",
            entity_type="customer",
            entity_id=customer.id,
            customer_id=customer.id,
            scope=f"piva_non_valida:{customer.id}",
        )
    return None


def find_or_create_customer(
    session: Session, tenant: Tenant, party: ParsedParty, source: SourceFile, ref: str
) -> tuple[Customer, bool, list[Issue]]:
    vat = (party.vat_country, party.vat_number)
    customer = find_customer(session, tenant.id, vat, party.erp_code, party.tax_code)
    if customer is not None:
        return customer, False, []
    issues = []
    erp_code = party.erp_code
    if owner := erp_code_owner(session, tenant.id, erp_code):
        issues.append(_erp_conflict(erp_code, owner, ref, skipped=False))
        erp_code = None
    customer = Customer(
        tenant_id=tenant.id,
        legal_name=party.legal_name,
        vat_country=vat[0] if vat[1] else None,
        vat_number=vat[1],
        tax_code=party.tax_code,
        erp_code=erp_code,
        street=party.street,
        postal_code=party.postal_code,
        city=party.city,
        province=party.province,
        country=party.country,
        recipient_code=party.recipient_code,
        pec=party.pec,
        source_file_id=source.id,
        source_ref=ref,
    )
    session.add(customer)
    session.flush()
    if issue := _vat_issue(customer):
        issues.append(issue)
    return customer, True, issues


def _cell(row: dict[str, str], column: str | None) -> str | None:
    if column is None:
        return None
    return (row.get(column) or "").strip() or None


def _email(text: str | None) -> str | None:
    return text.lower() if text else None


def handle_customers_csv(  # noqa: C901  # da dividere quando si tocca
    session: Session,
    cfg: TenantConfig,
    tenant: Tenant,
    path: Path,
    data: bytes,
    source: SourceFile,
) -> tuple[Counter, list[Issue]]:
    fmt = cfg.customers_csv
    if fmt is None:
        raise FileRejected(
            Issue(ERR, "configurazione_mancante", "imports.customers_csv non configurato")
        )
    counts: Counter = Counter()
    issues: list[Issue] = []
    seen_contacts: set[int] = set()
    seen_customers: list[Customer] = []
    try:
        rows = list(read_rows(path, fmt))
    except CsvError as exc:
        raise FileRejected(Issue(ERR, "csv_non_leggibile", str(exc))) from exc

    for line, row in rows:
        ref = f"riga {line}"

        def get(field: str, row: dict[str, str] = row) -> str | None:
            return value(row, fmt, field)

        name = get("legal_name")
        vat = normalize_vat(get("vat_country"), get("vat_number"))
        erp_code, tax_code = get("erp_code"), (get("tax_code") or "").upper() or None
        if not name or not (vat[1] or erp_code or tax_code):
            issues.append(
                Issue(
                    ERR,
                    "riga_anagrafica_incompleta",
                    "manca la ragione sociale o un identificativo: riga saltata",
                    source_ref=ref,
                )
            )
            counts["righe saltate"] += 1
            continue

        customer = find_customer(session, tenant.id, vat, erp_code, tax_code)
        owner = erp_code_owner(session, tenant.id, erp_code)
        if owner is not None and (customer is None or owner.id != customer.id):
            issues.append(_erp_conflict(erp_code, owner, ref, skipped=True))
            counts["righe saltate"] += 1
            continue
        if customer is None:
            customer = Customer(tenant_id=tenant.id, legal_name=name)
            session.add(customer)
            counts["clienti creati"] += 1
        else:
            counts["clienti aggiornati"] += 1
        if vat[1]:
            customer.vat_country, customer.vat_number = vat
        if erp_code:
            customer.erp_code = erp_code
        for f in CUSTOMER_FIELDS:
            v = name if f == "legal_name" else get(f)
            if f == "tax_code" and v:
                v = v.upper()
            if f == "pec" and v:
                v = v.lower()
            if v:
                setattr(customer, f, v)
        customer.source_file_id, customer.source_ref = source.id, ref
        session.flush()
        seen_customers.append(customer)
        if issue := _vat_issue(customer):
            issues.append(issue)

        for mapping in cfg.contacts:
            contact_name = _cell(row, mapping.name)
            email = _email(_cell(row, mapping.email))
            phone = _cell(row, mapping.phone)
            if email and not EMAIL_RE.match(email):
                issues.append(
                    Issue(
                        WARN,
                        "email_non_valida",
                        f"email {email!r} non valida: ignorata",
                        source_ref=ref,
                        customer_id=customer.id,
                    )
                )
                email = None
            if not email and not phone:
                if contact_name:
                    issues.append(
                        Issue(
                            INFO,
                            "referente_senza_recapiti",
                            f"{contact_name}: né email né telefono",
                            source_ref=ref,
                            customer_id=customer.id,
                        )
                    )
                continue
            contact = _find_contact(session, customer, mapping.role, email, phone)
            if contact is None:
                contact = Contact(tenant_id=tenant.id, customer_id=customer.id, role=mapping.role)
                session.add(contact)
                counts["referenti creati"] += 1
            contact.name = contact_name or contact.name
            contact.email = email or contact.email
            contact.phone = phone or contact.phone
            contact.is_primary = mapping.primary
            contact.active = True
            contact.source_file_id, contact.source_ref = source.id, ref
            session.flush()
            seen_contacts.add(contact.id)

    # Referenti importati in precedenza che non compaiono più: si segnalano, non si cancellano.
    for customer in seen_customers:
        for contact in session.scalars(
            select(Contact).where(
                Contact.tenant_id == tenant.id,
                Contact.customer_id == customer.id,
                Contact.active.is_(True),
                Contact.source_file_id.is_not(None),
            )
        ):
            if contact.id not in seen_contacts:
                issues.append(
                    Issue(
                        INFO,
                        "referente_non_piu_in_anagrafica",
                        "referente non "
                        "presente nell'ultima anagrafica: verificare se va disattivato",
                        entity_type="contact",
                        entity_id=contact.id,
                        customer_id=customer.id,
                    )
                )
    counts["righe"] = len(rows)
    return counts, issues


def _find_contact(
    session: Session, customer: Customer, role: str, email: str | None, phone: str | None
) -> Contact | None:
    base = select(Contact).where(
        Contact.tenant_id == customer.tenant_id,
        Contact.customer_id == customer.id,
        Contact.role == role,
    )
    if email:
        return session.scalar(base.where(Contact.email == email))
    return session.scalar(base.where(Contact.email.is_(None), Contact.phone == phone))
