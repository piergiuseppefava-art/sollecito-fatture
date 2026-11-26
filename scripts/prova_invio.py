"""Prova reale dell'invio con Amazon SES (`docs/PROVA_SES.md`) o con Brevo
(`docs/PROVA_INVIO_REALE.md`).

    uv run python -m scripts.prova_invio prepara --caselle a@gmail.com b@outlook.com
    uv run python -m scripts.prova_invio prepara --servizio brevo --caselle ...
    uv run python -m scripts.prova_invio mostra

`prepara` scrive `config/tenants/prova.yaml` (fuori dal repository: contiene le caselle di
prova), crea nel database principale l'azienda finta «prova» con quattro clienti i cui
referenti sono le caselle, calcola i solleciti di oggi e ne scrive i testi con i modelli
(nessuna chiamata a Claude). Rifarlo non duplica nulla. `mostra` stampa destinatari e testi
dei messaggi in attesa. Nessuno dei due invia: l'invio lo lancia l'utente, dopo aver
approvato i messaggi (`app.dunning.cli approva`), con `SOLLECITO_AMBIENTE=produzione` e
`MAIL_TRANSPORT=ses` (o `brevo`) sulla riga di comando. Dati e importi sono inventati.
"""

import argparse
from datetime import date, timedelta
from decimal import Decimal

import yaml
from sqlalchemy import select

from app.config import CONFIG_DIR, load_tenant_config, sync_tenant
from app.db import get_session
from app.dunning.engine import run_day
from app.messaging.cli import generate, print_message
from app.models import (
    Contact,
    Customer,
    DunningAction,
    Event,
    Installment,
    Invoice,
    Message,
    Tenant,
)
from app.models.enums import ActionStatus, DueDateSource

SLUG = "prova"
DOMAIN = "prove.synapseplus.it.com"
SES_REGION = "eu-south-1"  # Milano
SES_CONFIGURATION_SET = "sollecito-prova"


def vat_check(base: str) -> str:
    """P.IVA italiana: 10 cifre più la cifra di controllo."""
    odd = sum(int(d) for d in base[0::2])
    even = sum(2 * int(d) - (9 if int(d) > 4 else 0) for d in base[1::2])
    return base + str((10 - (odd + even) % 10) % 10)


def write_config(inboxes: list[str], live_from: date, domain: str = DOMAIN,
                 service: str = "ses") -> None:  # fmt: skip
    """Il file di Lorvani con identità, dominio e invio della prova."""
    data = yaml.safe_load((CONFIG_DIR / "lorvani.yaml").read_text(encoding="utf-8"))
    vat = vat_check("0990000001")
    data["company"] |= {"legal_name": "Officine Prova S.r.l.", "vat_number": vat,
                        "tax_code": vat, "email": f"amministrazione@{domain}"}  # fmt: skip
    data["messaging"] |= {
        "from_address": f"amministrazione@{domain}",
        "reply_to": f"{{ref}}@risposte.{domain}",
        "forward_replies_to": inboxes[0],
        "cc_sales_levels": [],
        "invoice_archive": [],
        "opening_llm": data["messaging"]["opening_llm"] | {"enabled": False},
        "delivery": {"provider": service, "live_from": live_from, "safeguards": True,
                     "allowlist": list(inboxes)}
        | ({"region": SES_REGION, "configuration_set": SES_CONFIGURATION_SET}
           if service == "ses" else {}),
    }  # fmt: skip
    data["replies"]["enabled"] = False
    for role in data["routing"]["roles"].values():
        role["email"] = role["email"].replace("lorvani.example", domain)
    head = (
        "# Azienda finta per la prova reale dell'invio (docs/PROVA_SES.md).\n"
        "# Scritto da scripts/prova_invio.py; fuori dal repository (caselle personali).\n\n"
    )
    text = yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=100)
    (CONFIG_DIR / f"{SLUG}.yaml").write_text(head + text, encoding="utf-8")


def customers(inboxes: list[str], day: date) -> list[dict]:
    """Quattro clienti: sollecito in italiano, preavviso, sollecito in inglese, due fatture."""
    a, b = inboxes[0], inboxes[1 % len(inboxes)]
    d = timedelta
    return [
        {"erp": "P001", "name": "Rossi Impianti S.r.l.", "country": "IT", "email": a,
         "invoices": [("901/2026", day - d(25), "1840.00")]},
        {"erp": "P002", "name": "Bianchi Meccanica S.p.A.", "country": "IT", "email": b,
         "invoices": [("902/2026", day + d(5), "2365.40")]},
        {"erp": "P003", "name": "Müller Maschinenbau GmbH", "country": "DE", "email": b,
         "invoices": [("903/2026", day - d(25), "4120.00")]},
        {"erp": "P004", "name": "Ferri Costruzioni S.r.l.", "country": "IT", "email": a,
         "invoices": [("904/2026", day - d(40), "980.00"), ("905/2026", day - d(20), "615.30")]},
    ]  # fmt: skip


def add_data(session, cfg, tenant: Tenant, inboxes: list[str], day: date) -> int:
    added = 0
    for n, c in enumerate(customers(inboxes, day), start=1):
        found = session.scalar(
            select(Customer).where(Customer.tenant_id == tenant.id, Customer.erp_code == c["erp"])
        )
        if found:
            continue
        country = c["country"]
        cust = Customer(tenant_id=tenant.id, legal_name=c["name"], erp_code=c["erp"],
                        vat_country=country, country=country,
                        vat_number=vat_check(f"099000010{n}") if country == "IT"
                        else f"81100000{n}")  # fmt: skip
        session.add(cust)
        session.flush()
        session.add(Contact(tenant_id=tenant.id, customer_id=cust.id, role="administration",
                            email=c["email"], is_primary=True))  # fmt: skip
        for number, due, amount in c["invoices"]:
            inv = Invoice(tenant_id=tenant.id, customer_id=cust.id, document_type="TD01",
                          number=number, issue_date=due - timedelta(days=60),
                          total_amount=Decimal(amount))  # fmt: skip
            inv.installments = [
                Installment(tenant_id=tenant.id, seq=1, due_date=due, amount=Decimal(amount),
                            due_date_source=DueDateSource.XML, payment_method="MP05")
            ]  # fmt: skip
            session.add(inv)
        added += 1
    # Estratti conto «arrivati» fino a oggi: senza, motore e invio restano fermi.
    for acc in cfg.bank_accounts:
        session.add(Event(tenant_id=tenant.id, actor_type="system", actor="prova_invio",
                          event_type="bank_statement_covered",
                          payload={"conto": acc.key, "iban": acc.iban,
                                   "fino_al": day.isoformat(), "origine": "prova"}))  # fmt: skip
    session.flush()
    return added


def prepare(inboxes: list[str], day: date, service: str = "ses") -> None:
    write_config(inboxes, day, service=service)
    cfg = load_tenant_config(SLUG)
    with get_session() as session:
        tenant = sync_tenant(session, cfg)
        added = add_data(session, cfg, tenant, inboxes, day)
        result = run_day(session, cfg, tenant, day)
        done, errors = generate(session, cfg, tenant)
        session.commit()
    print(f"File: {CONFIG_DIR / (SLUG + '.yaml')}  (lista ammessa: {', '.join(inboxes)})")
    print(f"Clienti nuovi: {added}; motore del {day}: {result}")
    print(f"Testi scritti: {sum(done.values())}" + (f"; errori: {errors}" if errors else ""))


def show() -> None:
    cfg = load_tenant_config(SLUG)
    with get_session() as session:
        tenant = session.scalar(select(Tenant).where(Tenant.slug == SLUG))
        actions = session.scalars(
            select(DunningAction)
            .where(DunningAction.tenant_id == tenant.id, DunningAction.message_id.is_not(None),
                   DunningAction.status.in_([ActionStatus.PENDING_APPROVAL,
                                             ActionStatus.APPROVED]))
            .order_by(DunningAction.id)
        ).all()  # fmt: skip
        print(f"Invio: {cfg.messaging.delivery.provider}, account "
              f"{cfg.messaging.delivery.account}; messaggi in attesa: {len(actions)}")  # fmt: skip
        for a in actions:
            print("\n" + "=" * 78)
            print(f"AZIONE {a.id}  {a.level}  [{a.status}]  {a.total} EUR")
            print("=" * 78)
            print_message(session.get(Message, a.message_id), html=False)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Prova reale dell'invio con Brevo")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepara")
    p.add_argument("--caselle", nargs="+", required=True, help="caselle di prova (lista ammessa)")
    p.add_argument("--al", type=date.fromisoformat, default=date.today())
    p.add_argument("--servizio", choices=("ses", "brevo"), default="ses")
    sub.add_parser("mostra")
    args = parser.parse_args(argv)
    if args.command == "prepara":
        prepare(args.caselle, args.al, args.servizio)
    else:
        show()


if __name__ == "__main__":
    main()
