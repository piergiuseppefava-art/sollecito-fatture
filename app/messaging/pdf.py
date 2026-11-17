"""PDF allegati ai messaggi (Fase 8): copia di cortesia delle fatture e lettere da inviare a mano.

La copia di cortesia rilegge l'XML originale della fattura dalle cartelle d'archivio in
configurazione (`messaging.invoice_archive`), riconosciuto per nome e impronta sha256:
così riporta righe, riepilogo IVA e scadenze. Se l'originale non c'è, il PDF riporta i
dati del database (intestazione, totale, scadenze) e lo dice. In ogni caso porta la nota
"priva di valore fiscale": fa fede il documento trasmesso tramite SdI.
"""

import io
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.config import CONFIG_DIR, TenantConfig
from app.importers.common import sha256
from app.importers.documents import ParsedDocument
from app.importers.fatturapa import FatturaPAError, read_fatturapa
from app.importers.p7m import P7mError, unwrap_p7m
from app.messaging.templates import Language
from app.models import Customer, Installment, Invoice, SourceFile
from app.models.enums import CREDIT_NOTE_TYPES

PROJECT_DIR = CONFIG_DIR.parent.parent


def _dec(value: Decimal | None) -> Decimal:
    """Vuoto → zero. Non `value or 0`: uno zero Decimal è falso e diventerebbe l'intero 0."""
    return Decimal(0) if value is None else value


@dataclass(frozen=True)
class Attachment:
    filename: str
    content: bytes
    mime: str = "application/pdf"


def find_original(
    cfg: TenantConfig, source: SourceFile | None, number: str
) -> ParsedDocument | None:
    """Documento letto dall'XML originale, se si trova nell'archivio con la stessa impronta."""
    if source is None:
        return None
    for folder in cfg.messaging.invoice_archive:
        path = (PROJECT_DIR / folder / source.filename).resolve()
        if not path.is_file():
            continue
        data = path.read_bytes()
        if sha256(data) != source.sha256:
            continue  # file diverso da quello importato: non lo si usa
        try:
            if path.suffix.lower() == ".p7m":
                data = unwrap_p7m(data)
            docs, _ = read_fatturapa(data)
        except (FatturaPAError, P7mError):
            return None
        return next((d for d in docs if d.number == number), None)
    return None


def _styles():
    s = getSampleStyleSheet()
    return s["Normal"], s["Heading2"], s["BodyText"]


def _table(rows: list[list], widths: list[float], right_from: int) -> Table:
    t = Table(rows, colWidths=widths, repeatRows=1)
    t.setStyle(
        TableStyle(
            [
                ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 9),
                ("FONT", (0, 1), (-1, -1), "Helvetica", 9),
                ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.black),
                ("ALIGN", (right_from, 0), (-1, -1), "RIGHT"),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )
    return t


def _party_block(title: str, lines: list[str]) -> Paragraph:
    normal, _, _ = _styles()
    body = "<br/>".join(escape(x) for x in lines if x)
    return Paragraph(f"<b>{escape(title)}</b><br/>{body}", normal)


def invoice_pdf(
    cfg: TenantConfig,
    lang: Language,
    invoice: Invoice,
    installments: list[Installment],
    customer: Customer,
    original: ParsedDocument | None,
) -> Attachment:
    labels = lang.data["pdf"]
    normal, heading, _ = _styles()
    company = cfg.raw.get("company", {})
    addr = company.get("address", {})
    kind = (
        labels["credit_note"] if invoice.document_type in CREDIT_NOTE_TYPES else labels["invoice"]
    )
    title = labels["title"].format(
        kind=kind, number=invoice.number, date=lang.date(invoice.issue_date)
    )
    supplier = _party_block(labels["supplier"], [
        cfg.legal_name,
        f"{addr.get('street', '')} {addr.get('number', '')}".strip(),
        f"{addr.get('postal_code', '')} {addr.get('city', '')} ({addr.get('province', '')})",
        f"{labels['vat_number']} {cfg.vat_country}{cfg.vat_number}",
    ])  # fmt: skip
    client = _party_block(labels["customer"], [
        customer.legal_name,
        customer.street or "",
        " ".join(x for x in (customer.postal_code, customer.city) if x),
        f"{labels['vat_number']} {customer.vat_country or ''}{customer.vat_number or ''}",
    ])  # fmt: skip
    story = [
        Paragraph(escape(title), heading),
        Table([[supplier, client]], colWidths=[90 * mm, 90 * mm]),
        Spacer(1, 6 * mm),
    ]
    if original and original.lines:
        rows = [labels["lines"]] + [
            [
                Paragraph(escape(line.description), normal),
                "" if line.quantity is None else f"{line.quantity.normalize():f}",
                line.unit or "",
                "" if line.unit_price is None else lang.number(line.unit_price),
                "" if line.total is None else lang.number(line.total),
                "" if line.vat_rate is None else lang.number(line.vat_rate),
            ]
            for line in original.lines
        ]
        story.append(_table(rows, [80 * mm, 18 * mm, 12 * mm, 24 * mm, 26 * mm, 16 * mm], 1))
        story.append(Spacer(1, 4 * mm))
        summary = [labels["vat_summary"]] + [
            [
                v.nature if v.vat_rate is not None and v.vat_rate == 0 and v.nature
                else lang.number(_dec(v.vat_rate)),
                lang.number(_dec(v.taxable)),
                lang.number(_dec(v.tax)),
            ]
            for v in original.vat_summary
        ]  # fmt: skip
        story.append(_table(summary, [30 * mm, 35 * mm, 35 * mm], 0))
    else:
        story.append(Paragraph(escape(labels["no_lines"]), normal))
    story += [
        Spacer(1, 4 * mm),
        Paragraph(f"<b>{escape(labels['total'])}: {escape(lang.amount(invoice.total_amount))}</b>",
                  normal),
        Spacer(1, 4 * mm),
    ]  # fmt: skip
    if installments:
        story.append(Paragraph(f"<b>{escape(labels['due_dates'])}</b>", normal))
        for inst in installments:
            when = lang.date(inst.due_date) if inst.due_date else "-"
            text = labels["installment"].format(seq=inst.seq, date=when,
                                                amount=lang.amount(inst.amount))  # fmt: skip
            story.append(Paragraph(escape(text), normal))
        account = cfg.account(cfg.messaging.payment_account or cfg.bank_accounts[0].key)
        story.append(
            Paragraph(
                escape(labels["payment"].format(iban=account.iban, bank=account.bank_name)), normal
            )
        )
    story += [Spacer(1, 8 * mm), Paragraph(f"<i>{escape(labels['note'])}</i>", normal)]
    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=A4, title=title, invariant=1,
                      leftMargin=15 * mm, rightMargin=15 * mm).build(story)  # fmt: skip
    safe = invoice.number.replace("/", "-")
    return Attachment(f"{kind.lower().replace(' ', '_')}_{safe}.pdf", buf.getvalue())


def letter_pdf(title: str, text: str) -> bytes:
    """Lettera (es. messa in mora da inviare via PEC): il testo del messaggio impaginato."""
    normal, heading, _ = _styles()
    story = [Paragraph(escape(title), heading)]
    for block in text.strip().split("\n\n"):
        if all(line.startswith(("-", " ")) or "  " in line for line in block.splitlines()):
            story.append(Paragraph(
                "<font face='Courier' size='8'>"
                + "<br/>".join(escape(x).replace(" ", "&nbsp;") for x in block.splitlines())
                + "</font>", normal))  # fmt: skip
        else:
            story.append(Paragraph(escape(block).replace("\n", "<br/>"), normal))
        story.append(Spacer(1, 3 * mm))
    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=A4, title=title, invariant=1).build(story)
    return buf.getvalue()


def project_path(relative: str) -> Path:
    return PROJECT_DIR / relative
