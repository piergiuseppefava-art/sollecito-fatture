"""Lettura degli XML FatturaPA (funzione pura: nessun accesso al database).

Un file può contenere più documenti (un FatturaElettronicaBody per documento, stesso
emittente e stesso cliente). I namespace vengono ignorati: alcuni file reali qualificano
anche gli elementi interni, che lo schema vorrebbe senza namespace.
"""

from datetime import date
from decimal import Decimal, InvalidOperation

from lxml import etree

from app.identifiers import normalize_iban, normalize_vat
from app.importers.documents import (
    ParsedDocument,
    ParsedInstallment,
    ParsedLine,
    ParsedParty,
    ParsedVatSummary,
)
from app.importers.fatturapa_schema import validation_errors


class FatturaPAError(ValueError):
    """Manca un dato indispensabile: il file non si può importare."""


def _strip_namespaces(root: etree._Element) -> None:
    for el in root.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]


def _text(el: etree._Element | None, path: str) -> str | None:
    if el is None:
        return None
    found = el.find(path)
    if found is None or found.text is None:
        return None
    return found.text.strip() or None


def _required(el: etree._Element, path: str, where: str) -> str:
    value = _text(el, path)
    if value is None:
        raise FatturaPAError(f"{where}: manca {path}")
    return value


def _decimal(text: str | None, what: str) -> Decimal | None:
    if text is None:
        return None
    try:
        return Decimal(text)
    except InvalidOperation as exc:
        raise FatturaPAError(f"{what} non numerico: {text!r}") from exc


def _date(text: str | None, what: str) -> date | None:
    if text is None:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise FatturaPAError(f"{what} non è una data: {text!r}") from exc


def _party(el: etree._Element, header: etree._Element) -> ParsedParty:
    da = el.find("DatiAnagrafici")
    if da is None:
        raise FatturaPAError("CessionarioCommittente: mancano DatiAnagrafici")
    country, number = normalize_vat(
        _text(da, "IdFiscaleIVA/IdPaese"), _text(da, "IdFiscaleIVA/IdCodice")
    )
    tax_code = _text(da, "CodiceFiscale")
    if not number and not tax_code:
        raise FatturaPAError("CessionarioCommittente: né partita IVA né codice fiscale")
    name = _text(da, "Anagrafica/Denominazione")
    if name is None:
        parts = [_text(da, "Anagrafica/Nome"), _text(da, "Anagrafica/Cognome")]
        name = " ".join(p for p in parts if p) or None
    if name is None:
        raise FatturaPAError("CessionarioCommittente: manca la denominazione")
    sede = el.find("Sede")
    street = _text(sede, "Indirizzo")
    civic = _text(sede, "NumeroCivico")
    pec = _text(header, "DatiTrasmissione/PECDestinatario")
    return ParsedParty(
        legal_name=name,
        vat_country=country,
        vat_number=number,
        tax_code=tax_code.upper() if tax_code else None,
        street=f"{street} {civic}" if street and civic else street,
        postal_code=_text(sede, "CAP"),
        city=_text(sede, "Comune"),
        province=_text(sede, "Provincia"),
        country=_text(sede, "Nazione"),
        recipient_code=_text(header, "DatiTrasmissione/CodiceDestinatario"),
        pec=pec.lower() if pec else None,
    )


def _summary_total(body: etree._Element) -> Decimal | None:
    rows = body.findall("DatiBeniServizi/DatiRiepilogo")
    if not rows:
        return None
    total = Decimal("0")
    for r in rows:
        total += _decimal(_text(r, "ImponibileImporto"), "ImponibileImporto") or 0
        total += _decimal(_text(r, "Imposta"), "Imposta") or 0
    total += _decimal(_text(body, "DatiGenerali/DatiGeneraliDocumento/Arrotondamento"), "") or 0
    return total


def _installments(body: etree._Element) -> tuple[bool, list[ParsedInstallment]]:
    details = body.findall("DatiPagamento/DettaglioPagamento")
    out = []
    for seq, d in enumerate(details, start=1):
        out.append(
            ParsedInstallment(
                seq=seq,
                due_date=_date(_text(d, "DataScadenzaPagamento"), "DataScadenzaPagamento"),
                amount=_decimal(_text(d, "ImportoPagamento"), "ImportoPagamento"),
                payment_method=_text(d, "ModalitaPagamento"),
                iban=normalize_iban(_text(d, "IBAN")),
            )
        )
    return bool(details), out


def _lines(body: etree._Element) -> list[ParsedLine]:
    out = []
    for n, d in enumerate(body.findall("DatiBeniServizi/DettaglioLinee"), start=1):
        number = _text(d, "NumeroLinea")
        out.append(
            ParsedLine(
                number=int(number) if number and number.isdigit() else n,
                description=_text(d, "Descrizione") or "",
                quantity=_decimal(_text(d, "Quantita"), "Quantita"),
                unit=_text(d, "UnitaMisura"),
                unit_price=_decimal(_text(d, "PrezzoUnitario"), "PrezzoUnitario"),
                total=_decimal(_text(d, "PrezzoTotale"), "PrezzoTotale"),
                vat_rate=_decimal(_text(d, "AliquotaIVA"), "AliquotaIVA"),
            )
        )
    return out


def _vat_summary(body: etree._Element) -> list[ParsedVatSummary]:
    return [
        ParsedVatSummary(
            vat_rate=_decimal(_text(r, "AliquotaIVA"), "AliquotaIVA"),
            taxable=_decimal(_text(r, "ImponibileImporto"), "ImponibileImporto"),
            tax=_decimal(_text(r, "Imposta"), "Imposta"),
            nature=_text(r, "Natura"),
        )
        for r in body.findall("DatiBeniServizi/DatiRiepilogo")
    ]


def read_fatturapa(data: bytes) -> tuple[list[ParsedDocument], list[str]]:
    """Documenti contenuti nel file ed eventuali errori di validazione XSD.

    Gli errori XSD non bloccano: lo SdI ha già accettato il file, che potrebbe seguire
    una versione precedente delle specifiche. Blocca solo la mancanza di dati necessari.
    """
    xsd_errors = validation_errors(data)
    parser = etree.XMLParser(no_network=True, resolve_entities=False, load_dtd=False)
    try:
        root = etree.fromstring(data, parser)
    except etree.XMLSyntaxError as exc:
        raise FatturaPAError(f"XML non ben formato: {exc}") from exc
    _strip_namespaces(root)
    if root.tag != "FatturaElettronica":
        raise FatturaPAError(f"elemento radice {root.tag!r}: non è una FatturaPA")

    header = root.find("FatturaElettronicaHeader")
    if header is None:
        raise FatturaPAError("manca FatturaElettronicaHeader")
    ced = header.find("CedentePrestatore/DatiAnagrafici")
    supplier = normalize_vat(
        _text(ced, "IdFiscaleIVA/IdPaese"), _text(ced, "IdFiscaleIVA/IdCodice")
    )
    ces = header.find("CessionarioCommittente")
    if ces is None:
        raise FatturaPAError("manca CessionarioCommittente")
    customer = _party(ces, header)

    bodies = root.findall("FatturaElettronicaBody")
    if not bodies:
        raise FatturaPAError("nessun FatturaElettronicaBody")
    docs = []
    for n, body in enumerate(bodies, start=1):
        where = f"documento {n}"
        dgd = body.find("DatiGenerali/DatiGeneraliDocumento")
        if dgd is None:
            raise FatturaPAError(f"{where}: manca DatiGeneraliDocumento")
        issue_date = _date(_required(dgd, "Data", where), "Data")
        coll = body.find("DatiGenerali/DatiFattureCollegate")
        has_payment, installments = _installments(body)
        docs.append(
            ParsedDocument(
                source_ref=f"body {n}",
                supplier_vat=supplier,
                customer=customer,
                document_type=_required(dgd, "TipoDocumento", where),
                number=_required(dgd, "Numero", where),
                issue_date=issue_date,
                currency=_text(dgd, "Divisa") or "EUR",
                total=_decimal(_text(dgd, "ImportoTotaleDocumento"), "ImportoTotaleDocumento"),
                summary_total=_summary_total(body),
                related_number=_text(coll, "IdDocumento"),
                related_date=_date(_text(coll, "Data"), "DatiFattureCollegate/Data"),
                has_payment_data=has_payment,
                installments=installments,
                lines=_lines(body),
                vat_summary=_vat_summary(body),
            )
        )
    return docs, xsd_errors
