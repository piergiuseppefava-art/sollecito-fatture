"""Impostazioni: azienda, conti, invio, importazioni e utenti dal file dell'azienda (sola
lettura), più la password di chi è collegato."""

import os
from decimal import Decimal

from sqlalchemy import select

from app.models import User
from app.sending.transport import ENVIRONMENT, real_sending_problem
from web.auth import MIN_PASSWORD, ROLE_LABELS
from web.context import Ctx
from web.formats import MONTHS
from web.views.schedule import METHODS

TABS = {"azienda": "Azienda", "conti": "Conti e invio", "importazioni": "Importazioni",
        "utenti": "Utenti", "account": "Il mio account"}  # fmt: skip
SOURCES = {"fatturapa": "Fatture elettroniche (XML FatturaPA)",
           "invoices_csv": "Fatture da file CSV del gestionale"}  # fmt: skip
FREQUENCY = {"daily": "ogni giorno", "weekly": "ogni settimana", "monthly": "ogni mese"}
END_OF_MONTH = {"add_days_then_eom": "si contano i giorni, poi fine mese",
                "add_months_then_eom": "si contano i mesi, poi fine mese"}  # fmt: skip
PROVIDERS = {"mailpit": "Mailpit (prova, nessuna email reale)", "ses": "Amazon SES",
             "brevo": "Brevo"}  # fmt: skip
REGIMES = {"RF01": "ordinario"}
LANGUAGES = {"it": "italiano", "en": "inglese", "de": "tedesco", "fr": "francese",
             "es": "spagnolo"}  # fmt: skip


def _decimal(raw) -> Decimal | None:
    try:
        return Decimal(str(raw)) if raw not in (None, "") else None
    except ArithmeticError:
        return None


def _company(raw: dict) -> dict:
    c = raw.get("company") or {}
    a = c.get("address") or {}
    rea = c.get("rea") or {}
    street = " ".join(str(x) for x in (a.get("street"), a.get("number")) if x)
    town = " ".join(str(x) for x in (a.get("postal_code"), a.get("city")) if x)
    province = f" ({a['province']})" if a.get("province") else ""
    return {
        "address": ", ".join(x for x in (street, town + province) if x.strip()),
        "tax_code": c.get("tax_code"), "regime": c.get("fiscal_regime"),
        "regime_word": REGIMES.get(c.get("fiscal_regime"), ""),
        "rea": f"{rea['office']} {rea['number']}" if rea.get("office") else None,
        "capital": _decimal(rea.get("share_capital")),
        "phone": c.get("phone"), "email": c.get("email"),
    }  # fmt: skip


def _terms(cfg) -> list[tuple[str, str, str]]:
    out = []
    for code, t in sorted(cfg.payment_terms.items()):
        method = t.get("method") if isinstance(t, dict) else None
        terms = t.get("terms") if isinstance(t, dict) else t
        out.append((code, str(terms), METHODS.get(method, method or "–")))
    return out


def page_context(c: Ctx, params) -> dict:
    tab = params.get("scheda") if params.get("scheda") in TABS else "azienda"
    cfg, m = c.cfg, c.cfg.messaging
    users = list(c.db.scalars(select(User).where(User.tenant_id == c.tenant.id)
                              .order_by(User.active.desc(), User.full_name)))  # fmt: skip
    payment = next((a for a in cfg.bank_accounts if a.key == m.payment_account),
                   cfg.bank_accounts[0] if cfg.bank_accounts else None)  # fmt: skip
    others = set(m.languages_by_country.values()) | {m.foreign_language}
    langs = ["it", *sorted(others - {"it"})] if "it" in others else sorted(others)
    return {
        "tab": tab, "tabs": TABS, "cfg": cfg, "m": m,
        "co": _company(cfg.raw),  # «company» è già della barra laterale
        "payment_account": payment,
        "delivery": m.delivery,
        "provider": PROVIDERS.get(m.delivery.provider, m.delivery.provider),
        "mailpit_reason": real_sending_problem(cfg),
        "environment": os.environ.get(ENVIRONMENT) or "sviluppo",
        "languages": ", ".join(LANGUAGES.get(x, x) for x in langs),
        "sources": [SOURCES.get(x, x) for x in cfg.import_sources],
        "frequency": FREQUENCY.get(cfg.import_frequency or "", "non indicata"),
        "end_of_month": END_OF_MONTH.get(str(cfg.scheduling.end_of_month),
                                         str(cfg.scheduling.end_of_month)),
        "excluded_months": ", ".join(MONTHS[x - 1] for x in cfg.scheduling.excluded_months),
        "terms": _terms(cfg),
        "users": users, "role_labels": ROLE_LABELS, "min_password": MIN_PASSWORD,
        "config_file": f"config/tenants/{c.tenant.slug}.yaml", "slug": c.tenant.slug,
    }  # fmt: skip
