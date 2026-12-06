"""Composizione dei messaggi dalle azioni del motore (Fase 7).

Un messaggio è un modello fisso (config/templates) riempito dal codice: tabella delle
fatture con residui e ritardi fissati dal motore nel giorno della proposta, totale, dati
per il pagamento, causale suggerita con i numeri di fattura. L'unico testo libero è
l'apertura: frase fissa del modello, oppure scritta dall'LLM se attivo e se supera i
controlli (app.messaging.checks). Prima di salvare, il testo completo viene riletto: ogni
importo e ogni data devono essere tra quelli calcolati; ogni fattura, il totale e l'IBAN
devono esserci. Se il controllo fallisce il messaggio non viene salvato.

Il messaggio resta in bozza (`draft`): l'invio è della Fase 8. Le attività (telefonata,
recupero legale) non generano messaggi ma una scheda per chi deve agire (`task_sheet`).
"""

import html
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import ConfigError, TenantConfig
from app.messaging.checks import Expected, check_opening, verify_message
from app.messaging.templates import Language, load_language, render
from app.models import (
    Contact,
    Customer,
    DunningAction,
    DunningActionItem,
    DunningCase,
    Event,
    Installment,
    Invoice,
    Message,
    Promise,
    SourceFile,
    Tenant,
)
from app.models.enums import (
    ActionKind,
    ActionStatus,
    ActorType,
    ContactRole,
    MessageChannel,
    MessageDirection,
    MessageStatus,
    PromiseStatus,
)

ACTOR = "composer"
ZERO = Decimal("0.00")
SEPA_REFERENCE_MAX = 140
CELL = "padding:4px 16px 4px 0;white-space:nowrap"  # celle della tabella in HTML
EFFECTIVE = (ActionStatus.APPROVED, ActionStatus.DONE)
OpeningProvider = Callable[[dict[str, Any]], str | None]


class ComposeError(ValueError):
    pass


@dataclass(frozen=True)
class Row:
    installment_id: int
    number: str
    issue_date: date
    due_date: date
    residual: Decimal
    days_overdue: int  # negativo: giorni alla scadenza (preavviso)
    source_file: str | None


@dataclass
class Composed:
    subject: str
    body_text: str
    body_html: str
    to: list[str]
    cc: list[str]
    contact_id: int | None
    reply_to: str
    attachments: list[dict[str, Any]]
    generation: dict[str, Any]
    expected: Expected | None = None  # dati attesi nel testo (per le modifiche a mano)


class Composer:
    def __init__(
        self,
        session: Session,
        cfg: TenantConfig,
        tenant: Tenant,
        opening: OpeningProvider | None = None,
    ):
        if not cfg.messaging.from_address:
            raise ConfigError(f"{cfg.slug}: manca la sezione messaging")
        self.session, self.cfg, self.tenant = session, cfg, tenant
        self.mc = cfg.messaging
        self.opening_provider = opening
        self._openings: dict[tuple, tuple[str, str, list[str]]] = {}
        key = self.mc.payment_account or cfg.bank_accounts[0].key
        self.account = cfg.account(key)

    # --- composizione --------------------------------------------------------------------

    def compose(self, action: DunningAction) -> Message:
        """Crea il messaggio in bozza dell'azione e lo collega. Errore se i dati non tornano."""
        if action.kind == ActionKind.TASK:
            raise ComposeError(f"azione {action.id}: un'attività ha una scheda, non un messaggio")
        if action.message_id is not None:
            raise ComposeError(f"azione {action.id}: messaggio già generato")
        if action.status not in (ActionStatus.PENDING_APPROVAL, *EFFECTIVE):
            raise ComposeError(f"azione {action.id}: stato {action.status}, niente messaggio")
        c = self.build(action)
        msg = Message(
            tenant_id=self.tenant.id,
            customer_id=action.customer_id,
            contact_id=c.contact_id,
            dunning_case_id=action.dunning_case_id,
            direction=MessageDirection.OUTBOUND,
            channel=action.channel or MessageChannel.EMAIL,
            status=MessageStatus.DRAFT,
            from_address=self.mc.from_address,
            to_addresses=c.to,
            cc_addresses=c.cc,
            reply_to=c.reply_to,
            subject=c.subject,
            body_text=c.body_text,
            body_html=c.body_html,
            attachments=c.attachments,
            generation=c.generation,
        )
        self.session.add(msg)
        self.session.flush()
        action.message_id = msg.id
        self.session.add(
            Event(
                tenant_id=self.tenant.id,
                actor_type=ActorType.SYSTEM,
                actor=ACTOR,
                event_type="message_composed",
                entity_type="message",
                entity_id=msg.id,
                customer_id=action.customer_id,
                payload={
                    "azione": action.id,
                    "modello": action.template,
                    "lingua": c.generation["lingua"],
                    "apertura": c.generation["apertura"],
                },
            )
        )
        self.session.flush()
        return msg

    def build(self, action: DunningAction) -> Composed:
        customer = self.session.get(Customer, action.customer_id)
        lang = load_language(self.cfg.slug, self.language(customer))
        name = action.template
        tpl = lang.template(name)
        rows = self.rows(action)
        if not rows:
            raise ComposeError(f"azione {action.id}: nessuna fattura da citare")
        reminder = action.kind == ActionKind.REMINDER
        total = sum((r.residual for r in rows), ZERO)
        klass = self.customer_class(action)
        partial = bool(action.repeat)
        broken = self.broken_promise(action)
        opening, source, rejected = self.opening(lang, name, tpl, klass, partial, broken)

        notes = [lang.common("partial_note")] if partial else []
        if broken:
            notes.append(lang.common("broken_note"))
        numbers = [r.number for r in rows]
        reference = lang.common("reference").format(numbers=", ".join(numbers))
        if len(reference) > SEPA_REFERENCE_MAX:
            reference = lang.common("reference_long").format(
                customer_code=customer.erp_code or customer.id
            )
        values: dict[str, str] = {
            "company": self.cfg.legal_name,
            "customer": customer.legal_name,
            "from_name": self.mc.from_name,
            "phone": self.mc.phone,
            "greeting": lang.common("greeting"),
            "opening": opening,
            "notes": ("\n" + "\n".join(notes) + "\n") if notes else "",
            "total": lang.amount(total),
            "invoice_list": ", ".join(numbers),
            "iban": self.account.iban,
            "bank": self.account.bank_name,
            "beneficiary": self.cfg.legal_name,
            "reference": reference,
        }
        promise = None
        if name == self.cfg.dunning.promise_confirmation.template:
            promise = self.promise_for(action)
            values["promised_date"] = lang.date(promise.promised_date)
            values["promise_amount"] = lang.common("promise_amount").format(
                amount=lang.amount(promise.amount or total)
            )
        for key in ("payment", "closing", "signature"):
            values[key] = render(lang.common(key), values).rstrip()
        # Frase finale (chi scrive a chi e perché): dopo la firma, anche dove un'azienda ha la
        # sua; vuota nel modello dell'azienda = nessuna frase.
        footer = render(lang.common("footer") or "", values).strip()
        if footer:
            values["signature"] += "\n\n" + footer
        table_text = self.table_text(lang, rows, total, reminder)
        body_text = render(tpl["body"], values | {"table": table_text})
        body_text = _tidy(body_text)
        marker = "\x00TABELLA\x00"
        html_values = {k: html.escape(v) for k, v in values.items()} | {"table": marker}
        body_html = _paragraphs(_tidy(render(tpl["body"], html_values))).replace(
            f"<p>{marker}</p>", self.table_html(lang, rows, total, reminder)
        )
        subject = render(tpl["subject"], values)

        expected = Expected(
            invoices=set(numbers),
            amounts={r.residual for r in rows},
            dates={r.issue_date for r in rows} | {r.due_date for r in rows},
            total=total,
            iban=self.account.iban if "$payment" in tpl["body"] else None,
        )
        if promise is not None:
            expected.dates.add(promise.promised_date)
            if promise.amount:
                expected.amounts.add(promise.amount)
        if name == self.cfg.dunning.thank_you.template:
            expected.total, expected.amounts, expected.dates = None, set(), set()
        problems = verify_message(body_text, expected, lang)
        if problems:
            raise ComposeError(f"azione {action.id}: controllo dei dati fallito: {problems}")

        to, cc, contact_id = self.recipients(action, customer)
        ref = (
            f"pratica-{action.dunning_case_id}"
            if action.dunning_case_id
            else f"cliente-{customer.id}"
        )
        # Codice casuale: l'indirizzo non si indovina; la risposta si collega cercando
        # l'indirizzo esatto tra i messaggi inviati (app/replies/inbound.py).
        ref = f"{ref}-{secrets.token_hex(5)}"
        attachments = (
            []
            if name == self.cfg.dunning.thank_you.template
            else [{"fattura": r.number, "file": r.source_file} for r in _unique_invoices(rows)]
        )
        return Composed(
            subject=subject,
            body_text=body_text,
            body_html=body_html,
            to=to,
            cc=cc,
            contact_id=contact_id,
            reply_to=self.mc.reply_to.format(ref=ref),
            attachments=attachments,
            generation={
                "modello": name,
                "lingua": lang.code,
                "tipo_cliente": klass,
                "apertura": source,
                "aperture_scartate": rejected,
                "controllo_dati": "ok",
            },
            expected=expected,
        )

    # --- dati ----------------------------------------------------------------------------

    def language(self, customer: Customer) -> str:
        if customer.erp_code and customer.erp_code in self.mc.customer_languages:
            return self.mc.customer_languages[customer.erp_code]
        country = customer.country or customer.vat_country or "IT"
        return self.mc.languages_by_country.get(country, self.mc.foreign_language)

    def rows(self, action: DunningAction) -> list[Row]:
        source = action
        if action.template == self.cfg.dunning.thank_you.template and action.dunning_case_id:
            # Ringraziamento: le fatture dell'ultimo sollecito inviato nella pratica.
            source = self.session.scalar(
                select(DunningAction)
                .where(
                    DunningAction.tenant_id == self.tenant.id,
                    DunningAction.dunning_case_id == action.dunning_case_id,
                    DunningAction.kind == ActionKind.MESSAGE,
                    DunningAction.status.in_(EFFECTIVE),
                )
                .order_by(DunningAction.id.desc())
                .limit(1)
            )
            if source is None:
                return []
        query = (
            select(DunningActionItem, Invoice.number, Invoice.issue_date, SourceFile.filename)
            .join(
                Installment,
                (Installment.tenant_id == DunningActionItem.tenant_id)
                & (Installment.id == DunningActionItem.installment_id),
            )
            .join(
                Invoice,
                (Invoice.tenant_id == Installment.tenant_id)
                & (Invoice.id == Installment.invoice_id),
            )
            .outerjoin(
                SourceFile,
                (SourceFile.tenant_id == Invoice.tenant_id)
                & (SourceFile.id == Invoice.source_file_id),
            )
            .where(
                DunningActionItem.tenant_id == self.tenant.id,
                DunningActionItem.action_id == source.id,
            )
            .order_by(DunningActionItem.due_date, Invoice.number, Installment.seq)
        )
        return [
            Row(it.installment_id, number, issued, it.due_date, it.residual, it.days_overdue, fn)
            for it, number, issued, fn in self.session.execute(query)
        ]

    def customer_class(self, action: DunningAction) -> str:
        """Tono dall'abitudine del cliente: solleciti ricevuti negli ultimi 12 mesi."""
        since = action.planned_on - timedelta(days=365)
        n = self.session.scalar(
            select(func.count())
            .select_from(DunningAction)
            .where(
                DunningAction.tenant_id == self.tenant.id,
                DunningAction.customer_id == action.customer_id,
                DunningAction.kind == ActionKind.MESSAGE,
                DunningAction.status.in_(EFFECTIVE),
                DunningAction.planned_on >= since,
                DunningAction.planned_on < action.planned_on,
            )
        )
        if n >= self.mc.frequent_from:
            return "ritardi_frequenti"
        if n >= self.mc.occasional_from:
            return "ritardi_occasionali"
        return "buon_pagatore"

    def broken_promise(self, action: DunningAction) -> bool:
        if action.kind != ActionKind.MESSAGE:
            return False
        return bool(
            self.session.scalar(
                select(func.count())
                .select_from(Promise)
                .where(
                    Promise.tenant_id == self.tenant.id,
                    Promise.customer_id == action.customer_id,
                    Promise.status == PromiseStatus.BROKEN,
                    Promise.promised_date >= action.planned_on - timedelta(days=60),
                    Promise.promised_date <= action.planned_on,
                )
            )
        )

    def promise_for(self, action: DunningAction) -> Promise:
        promise = self.session.scalar(
            select(Promise)
            .where(
                Promise.tenant_id == self.tenant.id,
                Promise.customer_id == action.customer_id,
                Promise.created_at <= action.created_at,
            )
            .order_by(Promise.id.desc())
            .limit(1)
        )
        if promise is None:
            raise ComposeError(f"azione {action.id}: promessa non trovata")
        return promise

    def recipients(
        self, action: DunningAction, customer: Customer
    ) -> tuple[list[str], list[str], int | None]:
        if action.channel == MessageChannel.PEC:
            return ([customer.pec] if customer.pec else []), [], None
        contacts = self.session.scalars(
            select(Contact)
            .where(
                Contact.tenant_id == self.tenant.id,
                Contact.customer_id == customer.id,
                Contact.active,
                Contact.email.is_not(None),
            )
            .order_by(Contact.is_primary.desc(), Contact.id)
        ).all()
        admin = [c for c in contacts if c.role == ContactRole.ADMINISTRATION]
        sales = [c for c in contacts if c.role == ContactRole.SALES]
        main = admin or [c for c in contacts if c.role != ContactRole.SALES] or sales
        to = [c.email for c in main]
        cc = []
        if action.level in self.mc.cc_sales_levels:
            cc = [c.email for c in sales if c.email not in to]
        return to, cc, (main[0].id if main else None)

    # --- apertura ------------------------------------------------------------------------

    def opening(
        self, lang: Language, name: str, tpl: dict, klass: str, partial: bool, broken: bool
    ) -> tuple[str, str, list[str]]:
        """(testo, origine "llm"/"fissa", motivi degli scarti)."""
        fixed = lang.fixed_opening(name, klass)
        if self.opening_provider is None or tpl.get("llm") is False:
            return fixed, "fissa", []
        key = (lang.code, name, klass, partial, broken)
        if key in self._openings:
            return self._openings[key]
        request = {
            "messaggio": name,
            "tono": tpl.get("tone", ""),
            "lingua": {"it": "italiano", "en": "inglese"}.get(lang.code, lang.code),
            "cliente": klass.replace("_", " "),
            "pagamento_parziale": partial,
            "promessa_non_mantenuta": broken,
        }
        rejected: list[str] = []
        result = (fixed, "fissa", rejected)
        for _ in range(2):  # una seconda possibilità, poi la frase fissa
            text = self.opening_provider(request)
            if text is None:
                break
            problems = check_opening(
                text, lang, bool(tpl.get("allows_legal")), self.mc.opening_max_chars
            )
            if not problems:
                result = (text, "llm", rejected)
                break
            rejected.extend(problems)
        self._openings[key] = result
        return result

    # --- tabelle -------------------------------------------------------------------------

    def _cells(self, lang: Language, rows: list[Row], reminder: bool) -> list[list[str]]:
        days = lang.common("days")
        return [
            [
                r.number,
                lang.date(r.issue_date),
                lang.date(r.due_date),
                lang.amount(r.residual),
                # Preavviso: giorni alla scadenza. Altrimenti il ritardo; una rata non ancora
                # scaduta (avviso con i documenti chiesti dal cliente) non ha ritardo.
                days.format(days=abs(r.days_overdue)) if reminder or r.days_overdue > 0 else "—",
            ]
            for r in rows
        ]

    def _header(self, lang: Language, reminder: bool) -> list[str]:
        cols = lang.common("columns")
        last = cols["due_in"] if reminder else cols["late"]
        return [cols["invoice"], cols["date"], cols["due"], cols["residual"], last]

    def table_text(self, lang: Language, rows: list[Row], total: Decimal, reminder: bool) -> str:
        header = self._header(lang, reminder)
        cells = self._cells(lang, rows, reminder)
        total_row = [lang.common("columns")["total"], "", "", lang.amount(total), ""]
        widths = [max(len(r[i]) for r in [header, *cells, total_row]) for i in range(5)]

        def line(r: list[str]) -> str:
            left = [r[i].ljust(widths[i]) for i in range(3)]
            right = [r[i].rjust(widths[i]) for i in range(3, 5)]
            return "  ".join(left + right).rstrip()

        rule = "-" * len(line(header))
        return "\n".join([line(header), rule, *map(line, cells), rule, line(total_row)])

    def table_html(self, lang: Language, rows: list[Row], total: Decimal, reminder: bool) -> str:
        """Tabella sobria: righe sottili, numeri a destra (le colonne dalla quarta in poi)."""
        esc = html.escape

        def cell(tag: str, text: str, i: int, line: str) -> str:
            align = "right" if i >= 3 else "left"
            style = f"{CELL};text-align:{align};border-bottom:1px solid {line}"
            return f'<{tag} style="{style}">{esc(text)}</{tag}>'

        header = self._header(lang, reminder)
        head = "".join(cell("th", h, i, "#bbbbbb") for i, h in enumerate(header))
        body = "".join(
            "<tr>" + "".join(cell("td", c, i, "#e5e5e5") for i, c in enumerate(r)) + "</tr>"
            for r in self._cells(lang, rows, reminder)
        )
        total_row = [lang.common("columns")["total"], "", "", lang.amount(total), ""]
        foot = "".join(
            f'<th style="{CELL};text-align:{"right" if i >= 3 else "left"}">{esc(c)}</th>'
            for i, c in enumerate(total_row)
        )
        return (
            '<table cellpadding="0" cellspacing="0" role="presentation" '
            'style="border-collapse:collapse;margin:8px 0 16px">'
            f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody>"
            f"<tfoot><tr>{foot}</tr></tfoot></table>"
        )


def _unique_invoices(rows: list[Row]) -> list[Row]:
    seen, out = set(), []
    for r in rows:
        if r.number not in seen:
            seen.add(r.number)
            out.append(r)
    return out


def _tidy(text: str) -> str:
    """Al massimo una riga vuota di fila; niente spazi in fondo alle righe."""
    lines = [ln.rstrip() for ln in text.strip().splitlines()]
    out: list[str] = []
    for ln in lines:
        if ln == "" and out and out[-1] == "":
            continue
        out.append(ln)
    return "\n".join(out) + "\n"


def _paragraphs(text: str) -> str:
    blocks = [b for b in text.strip().split("\n\n") if b.strip()]
    return "\n".join("<p>" + b.replace("\n", "<br>\n") + "</p>" for b in blocks)


# --- attività: scheda per chi deve agire -------------------------------------------------


def task_sheet(session: Session, cfg: TenantConfig, tenant: Tenant, action: DunningAction) -> str:
    """Scheda di un'attività (telefonata, recupero legale): fatture, contatti, storico."""
    if action.kind != ActionKind.TASK:
        raise ComposeError(f"azione {action.id}: non è un'attività")
    lang = load_language(cfg.slug, "it")
    customer = session.get(Customer, action.customer_id)
    composer = Composer(session, cfg, tenant)
    rows = composer.rows(action)
    total = sum((r.residual for r in rows), ZERO)
    lines = [
        f"Attività: {action.level} del {action.planned_on} — per: "
        f"{cfg.routing.assignee(action.assign_to)}",
        f"Cliente: {customer.erp_code or '-'} {customer.legal_name}",
    ]
    for c in session.scalars(
        select(Contact).where(Contact.tenant_id == tenant.id, Contact.customer_id == customer.id)
    ):
        what = ", ".join(x for x in (c.name, c.email, c.phone) if x)
        lines.append(f"  referente ({c.role}{'' if c.active else ', non attivo'}): {what}")
    lines += ["", composer.table_text(lang, rows, total, reminder=False), "", "Storico:"]
    case = session.get(DunningCase, action.dunning_case_id)
    history = session.scalars(
        select(DunningAction)
        .where(
            DunningAction.tenant_id == tenant.id,
            DunningAction.dunning_case_id == case.id,
            DunningAction.id < action.id,  # solo quanto successo prima dell'attività
        )
        .order_by(DunningAction.id)
    ).all()
    for a in history:
        level = a.level + (" (ripetuto)" if a.repeat else "")
        lines.append(f"  {a.planned_on}  {level:<26} {a.status:<16} {lang.amount(a.total)}")
    if not history:
        lines.append("  nessuna azione precedente")
    for p in session.scalars(
        select(Promise)
        .where(
            Promise.tenant_id == tenant.id,
            Promise.customer_id == customer.id,
            Promise.promised_date <= action.planned_on,
        )
        .order_by(Promise.id)
    ):
        lines.append(f"  promessa al {lang.date(p.promised_date)}: {p.status}")
    return "\n".join(lines) + "\n"
