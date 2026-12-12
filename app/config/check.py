"""Verifica e riepilogo della configurazione di un'azienda.

    uv run python -m app.config valida <slug>     (senza slug: tutte le aziende)
    uv run python -m app.config valida <slug> --dns   (anche i record DNS per Brevo)

Controlla il file (chiavi sconosciute, valori, modelli dei testi citati) e stampa in chiaro
che cosa farà il sistema: da rileggere insieme all'azienda prima di importare i dati.
"""

import argparse
import sys
from datetime import date
from pathlib import Path

from app import clock
from app.config.loader import CONFIG_DIR, load_tenant_config
from app.config.model import ConfigError, TenantConfig
from app.messaging.templates import load_language
from app.receivables.terms import due_dates

ROOT = Path(__file__).resolve().parents[2]
WEEKDAY_NAMES = ("lun", "mar", "mer", "gio", "ven", "sab", "dom")
METHODS = {"MP05": "bonifico", "MP12": "RiBa"}
FREQUENCIES = {"daily": "ogni giorno", "weekly": "ogni settimana", "monthly": "ogni mese"}
SOURCES = {"fatturapa": "XML FatturaPA", "invoices_csv": "scadenzario CSV del gestionale"}
EXAMPLE_ISSUE = date(2026, 1, 31)  # fattura di esempio per mostrare come si calcola la scadenza


def languages(cfg: TenantConfig) -> list[str]:
    mc = cfg.messaging
    used = [*mc.languages_by_country.values(), mc.foreign_language, *mc.customer_languages.values()]
    return list(dict.fromkeys(used))


def first_month_end(start: date) -> date:
    month = start.month % 12 + 1
    year = start.year + (start.month == 12)
    for day in (start.day, 30, 29, 28):
        try:
            return date(year, month, day)
        except ValueError:
            continue
    raise AssertionError


def warnings(cfg: TenantConfig, config_dir: Path = CONFIG_DIR) -> list[str]:  # noqa: C901  # un avviso per ramo, in fila
    """Cose che il file permette ma che conviene guardare prima di partire."""
    out = []
    dc, mc = cfg.dunning, cfg.messaging
    templates = {lv.template for lv in dc.escalation if lv.template}
    if dc.reminder.enabled:
        templates.add(dc.reminder.template)
    for notice in (dc.thank_you, dc.promise_confirmation):
        if notice.enabled:
            templates.add(notice.template)
    if cfg.replies.enabled:
        templates.add(cfg.replies.documents_template)
    for code in languages(cfg) if mc.from_address else []:
        try:
            known = load_language(cfg.slug, code, config_dir).data["templates"]
        except ConfigError as exc:
            out.append(f"lingua {code}: {exc}")
            continue
        missing = sorted(t for t in templates if t not in known)
        if missing:
            out.append(f"modelli mancanti nella lingua {code}: {', '.join(missing)}")
    if dc.enabled and not mc.from_address:
        out.append("solleciti attivi ma sezione messaging assente: nessun testo può partire")
    for account in cfg.bank_accounts:
        if cfg.bank_csv and account.key not in cfg.bank_file_accounts.values():
            out.append(
                f"conto {account.key}: nessun nome di file in bank_statement_csv.accounts "
                "(l'estratto andrà importato con --conto)"
            )
    if "fatturapa" not in cfg.import_sources and mc.invoice_archive:
        out.append("messaging.invoice_archive indicato ma gli XML non sono tra le fonti")
    for folder in mc.invoice_archive:
        if not (ROOT / folder).is_dir():
            out.append(f"messaging.invoice_archive: cartella {folder} non trovata")
    if "fatturapa" not in cfg.import_sources and dc.enabled:
        out.append(
            "senza XML le copie di cortesia in PDF si compongono dai dati importati "
            "(senza le righe della fattura)"
        )
    if any(lv.kind == "task" for lv in dc.escalation) and not cfg.routing.roles:
        out.append("attività assegnate a ruoli senza nome né email (manca routing.roles)")
    automatic = [lv.level for lv in dc.escalation if lv.kind == "message"
                 and not lv.requires_approval]  # fmt: skip
    if automatic:
        out.append(f"partono senza approvazione: {', '.join(automatic)}")
    d = mc.delivery
    if d.guarded and d.live_from and clock.today() >= first_month_end(d.live_from):
        out.append(
            f"primo mese di invio reale finito il {first_month_end(d.live_from):%d/%m/%Y}: le "
            "protezioni restano finché non si scrive messaging.delivery.safeguards: false"
        )
    if cfg.reconciliation.llm.enabled or mc.opening_llm.enabled or cfg.replies.enabled:
        active = [
            name
            for name, on in (
                ("abbinamento degli incassi", cfg.reconciliation.llm.enabled),
                ("apertura dei messaggi", mc.opening_llm.enabled),
                ("classificazione delle risposte", cfg.replies.enabled),
            )
            if on
        ]
        out.append(
            f"usa l'API di Claude (serve la chiave, va previsto nel DPA): {', '.join(active)}"
        )
    if mc.late_interest:
        out.append("late_interest: gli interessi di mora non sono ancora calcolati dal sistema")
    return out


def delivery_line(cfg: TenantConfig) -> str:
    """Servizio d'invio e, se reale, account, partenza, protezioni e cosa vale qui."""
    from app.sending.transport import real_sending_problem

    d = cfg.messaging.delivery
    if not d.real:
        return "invio: Mailpit (sviluppo, nessuna email reale)"
    if d.provider == "ses":
        text = (
            f"invio: Amazon SES, regione {d.region}, configuration set {d.configuration_set}, "
            f"account {d.account} (chiavi {d.account}_ACCESS_KEY_ID e "
            f"{d.account}_SECRET_ACCESS_KEY nel .env), dal {d.live_from:%d/%m/%Y}"
        )
    else:
        text = (f"invio: Brevo, account {d.account} (chiavi {d.account}_SMTP_LOGIN e "
                f"{d.account}_SMTP_KEY nel .env), dal {d.live_from:%d/%m/%Y}")  # fmt: skip
    if d.guarded:
        text += f"\n  protezioni del primo periodo: solo verso {', '.join(d.allowlist)}"
    problem = real_sending_problem(cfg)
    if problem:
        text += f"\n  su questa macchina: Mailpit ({problem})"
    return text


def summary(cfg: TenantConfig) -> str:  # noqa: C901  # resta com'è (blocco 4)
    dc, mc, sc, rc = cfg.dunning, cfg.messaging, cfg.scheduling, cfg.replies
    lines = [f"{cfg.legal_name} ({cfg.slug}) — P.IVA {cfg.vat_country}{cfg.vat_number}", ""]
    add = lines.append

    add("CONTI")
    for a in cfg.bank_accounts:
        files = [p for p, key in cfg.bank_file_accounts.items() if key == a.key]
        add(f"  {a.key}: {a.bank_name}, {a.iban}{' (riceve le RiBa)' if a.riba else ''}"
            + (f" — file {', '.join(files)}" if files else "")
            + ("" if a.statement_required else " — estratto non obbligatorio"))  # fmt: skip

    add("\nDATI IN ARRIVO")
    add("  fatture da: " + " + ".join(SOURCES[s] for s in cfg.import_sources)
        + (f", {FREQUENCIES[cfg.import_frequency]}" if cfg.import_frequency else ""))  # fmt: skip
    if cfg.invoices_csv and "invoices_csv" in cfg.import_sources:
        add(f"  scadenzario: {cfg.invoices_csv.file or 'scadenzario_gestionale.csv'}")
    if cfg.customers_csv:
        add(f"  anagrafica: {cfg.customers_csv.file or 'anagrafica_clienti.csv'}")
    notes_numbering = cfg.credit_note_numbering
    add(f"  numerazione: fatture {cfg.invoice_numbering}"
        + (f", note di credito {notes_numbering}" if notes_numbering else ""))  # fmt: skip

    add("\nTERMINI DI PAGAMENTO")
    for code, entry in cfg.payment_terms.items():
        rule = cfg.terms_rule(entry["terms"], entry.get("excluded_months"))
        dates = ", ".join(f"{d:%d/%m/%Y}" for d in due_dates(rule, EXAMPLE_ISSUE))
        method = METHODS.get(entry.get("method"), entry.get("method") or "")
        add(f"  {code:<10} {entry['terms']:<12} {method:<9} fattura del "
            f"{EXAMPLE_ISSUE:%d/%m/%Y} -> {dates}")  # fmt: skip
    for code, entry in cfg.payment_terms_overrides.items():
        add(f"  cliente {code}: {entry['terms']}")
    eom = ("data fattura + giorni, poi fine mese" if sc.end_of_month == "add_days_then_eom"
           else "mesi commerciali dopo il mese della fattura, poi fine mese")  # fmt: skip
    add(f"  fine mese: {eom}")
    if sc.excluded_months:
        months = ", ".join(str(m) for m in sc.excluded_months)
        add(f"  mesi esclusi: {months} (la scadenza slitta al giorno {sc.excluded_shift_day} "
            "del mese dopo)")  # fmt: skip
    add(f"  senza codice: {sc.default_terms or 'scadenza non calcolata, segnalata'}")

    add("\nSOLLECITI")
    if not dc.enabled:
        add("  nessuna scala configurata: il motore non propone nulla")
    if dc.reminder.enabled:
        r = dc.reminder
        who = ", ".join(METHODS.get(m, m) for m in r.methods) or "tutti"
        add(f"  {r.days_before_due} giorni prima della scadenza: preavviso ({who}) — "
            + ("da approvare" if r.requires_approval else "parte da solo"))  # fmt: skip
    day = 0
    for lv in dc.escalation:
        day += lv.days_from_due or lv.days_after_previous or 0
        if lv.kind == "task":
            what = f"attività per {cfg.routing.assignee(lv.assign_to)}"
        else:
            what = f"{lv.channel}, modello {lv.template}"
        how = "da approvare" if lv.requires_approval else "parte da solo"
        add(f"  +{day:>3} giorni dalla scadenza: {lv.level} ({what}) — {how}")
    if dc.enabled:
        add("  (i giorni contano dalla scadenza utile e dall'approvazione del passo precedente)")
    add(f"  soglie: scaduto minimo {dc.min_amount} €, rata minima {dc.min_installment_residual} €")
    start, end = cfg.messaging.send_window
    add("  invio: " + ", ".join(WEEKDAY_NAMES[d] for d in sorted(dc.send_days))
        + ("; festivi esclusi" if dc.skip_holidays else "")
        + f"; dalle {start:%H:%M} alle {end:%H:%M}")  # fmt: skip
    for m1, d1, m2, d2 in dc.quiet_periods:
        add(f"  pausa: dal {d1:02d}/{m1:02d} al {d2:02d}/{m2:02d}")
    add("  approvazione: " + ("tutto passa da una persona" if dc.approval_mode == "all"
                              else "decisa passo per passo")
        + (" (protezioni del primo periodo)" if mc.delivery.guarded else ""))  # fmt: skip
    add("  pagamento parziale: " + ("ripete lo stesso passo una volta"
                                    if dc.partial_payment == "repeat_level"
                                    else "si passa comunque al passo successivo"))  # fmt: skip
    for code, why in dc.excluded_customers.items():
        add(f"  escluso: {code}" + (f" ({why})" if why else ""))

    if mc.from_address:
        add("\nMESSAGGI")
        add(f"  da: {mc.from_name} <{mc.from_address}> — risposte a {mc.reply_to}")
        add(f"  conto per i bonifici: {mc.payment_account or cfg.bank_accounts[0].key}")
        langs = ", ".join(f"{k}: {v}" for k, v in mc.languages_by_country.items())
        add(f"  lingue: {langs}; altri paesi: {mc.foreign_language}")
        if mc.cc_sales_levels:
            add(f"  commerciale in copia: {', '.join(mc.cc_sales_levels)}")
        add(f"  copia delle risposte a: {mc.forward_replies_to or 'nessuno'}")
        add("  mittente delle risposte verificato da: "
            + (f"Authentication-Results di {mc.inbound_authserv_id}" if mc.inbound_authserv_id
               else "solo i verdetti del webhook (in produzione, senza verdetti, nessun "
                    "effetto automatico)"))  # fmt: skip
        add("  " + delivery_line(cfg))

    add("\nRISPOSTE DEI CLIENTI")
    if rc.enabled:
        add(f"  classificate da {rc.model}; soglia {rc.threshold} ({rc.threshold_external} per "
            "documenti e contatti)")  # fmt: skip
        add(f"  'già pagato': sospensione di {rc.paid_claim_days} giorni lavorativi; "
            f"dilazione: {rc.extension_days}")  # fmt: skip
        add(f"  promessa oltre {rc.max_promise_days} giorni: decide una persona")
    else:
        add("  classificazione spenta: tutte le risposte vanno nella coda manuale")

    add("\nINSTRADAMENTO")
    for role in cfg.routing.roles.values():
        add(f"  {role.key}: {role.label}")
    others = ", ".join(rc.forward_disputes_to)
    add("  contestazioni: commerciale del cliente" + (f" + {others}" if others else ""))
    add("  dilazioni: " + (", ".join(rc.forward_extensions_to) or "solo nella coda manuale"))

    months = cfg.privacy.messages_retention_months
    add("\nDATI PERSONALI")
    add(f"  testi dei messaggi anonimizzati dopo {months} mesi" if months
        else "  testi dei messaggi conservati senza limite (privacy non impostata)")  # fmt: skip

    notes = warnings(cfg)
    if notes:
        add("\nDA GUARDARE")
        lines.extend(f"  - {n}" for n in notes)
    return "\n".join(lines)


def print_dns(cfg: TenantConfig, resolve=None) -> bool:
    """Stampa il controllo dei record DNS; True se ne manca qualcuno."""
    from app.config.dns_check import MISSING, check_dns, dns_resolver

    print("\nDNS PER L'INVIO")
    if not cfg.messaging.delivery.real:
        print("  invio con Mailpit: nessun record da controllare")
        return False
    if cfg.messaging.delivery.provider == "ses":
        # DKIM di SES, MAIL FROM e MX verso SES: passo 4 del piano SES.
        print("  invio con Amazon SES: controllo dei record non ancora disponibile")
        return False
    checks = check_dns(cfg, resolve or dns_resolver)
    for c in checks:
        print(f"  {c.line()}")
    return any(c.status == MISSING for c in checks)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Verifica della configurazione di un'azienda")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("valida", help="controlla il file e stampa il riepilogo")
    p.add_argument("slug", nargs="*", help="azienda (vuoto: tutte)")
    p.add_argument("--dir", type=Path, default=CONFIG_DIR, help="cartella dei file YAML")
    p.add_argument(
        "--dns",
        action="store_true",
        help="controlla anche i record DNS per l'invio con Brevo (serve la rete)",
    )
    args = parser.parse_args(argv)
    slugs = args.slug or sorted(p.stem for p in args.dir.glob("*.yaml"))
    failed = False
    for n, slug in enumerate(slugs):
        if n:
            print("\n" + "=" * 78 + "\n")
        try:
            cfg = load_tenant_config(slug, args.dir)
            print(summary(cfg))
            if args.dns:
                failed |= print_dns(cfg)
        except ConfigError as exc:
            failed = True
            print(f"ERRORE {slug}: {exc}")
    sys.exit(1 if failed else 0)
