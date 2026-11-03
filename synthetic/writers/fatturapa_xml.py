"""Scrittura dei documenti in formato FatturaPA ordinaria (FPR12, schema 1.2.3)."""

from decimal import Decimal
from pathlib import Path

from lxml import etree

from synthetic.model import Customer, Document

NS = "http://ivaservizi.agenziaentrate.gov.it/docs/xsd/fatture/v1.2"
NS_DS = "http://www.w3.org/2000/09/xmldsig#"
NS_XSI = "http://www.w3.org/2001/XMLSchema-instance"
NATURA_INTRA_UE = "N3.2"
RIF_NORMATIVO_INTRA_UE = "Non imponibile art. 41 D.L. 331/1993"


def _sub(parent: etree._Element, tag: str, text: str | None = None) -> etree._Element:
    el = etree.SubElement(parent, tag)
    if text is not None:
        el.text = text
    return el


def _dec(value: Decimal, places: int = 2) -> str:
    return f"{value:.{places}f}"


def _price(value: Decimal) -> str:
    """PrezzoUnitario: almeno 2 decimali, fino a 8."""
    text = f"{value.normalize():f}"
    if "." not in text:
        return text + ".00"
    whole, frac = text.split(".")
    return f"{whole}.{frac.ljust(2, '0')[:8]}"


def file_name(tenant: dict, doc: Document) -> str:
    company = tenant["company"]
    return f"{company['country']}{company['vat_number']}_{doc.transmission_id}.xml"


def build_xml(tenant: dict, doc: Document) -> bytes:
    company = tenant["company"]
    c = doc.customer
    root = etree.Element(
        f"{{{NS}}}FatturaElettronica",
        nsmap={"p": NS, "ds": NS_DS, "xsi": NS_XSI},
        versione="FPR12",
    )
    header = _sub(root, "FatturaElettronicaHeader")

    trasm = _sub(header, "DatiTrasmissione")
    id_t = _sub(trasm, "IdTrasmittente")
    _sub(id_t, "IdPaese", company["country"])
    _sub(id_t, "IdCodice", company["vat_number"])
    _sub(trasm, "ProgressivoInvio", doc.transmission_id)
    _sub(trasm, "FormatoTrasmissione", "FPR12")
    _sub(trasm, "CodiceDestinatario", c.recipient_code)
    if c.recipient_code == "0000000" and c.pec:
        _sub(trasm, "PECDestinatario", c.pec)

    _cedente(_sub(header, "CedentePrestatore"), company)
    _cessionario(_sub(header, "CessionarioCommittente"), c)

    body = _sub(root, "FatturaElettronicaBody")
    gen = _sub(body, "DatiGenerali")
    dgd = _sub(gen, "DatiGeneraliDocumento")
    _sub(dgd, "TipoDocumento", doc.doc_type)
    _sub(dgd, "Divisa", "EUR")
    _sub(dgd, "Data", doc.issue_date.isoformat())
    _sub(dgd, "Numero", doc.number)
    _sub(dgd, "ImportoTotaleDocumento", _dec(doc.total))
    if doc.reason:
        _sub(dgd, "Causale", doc.reason)
    if doc.related:
        coll = _sub(gen, "DatiFattureCollegate")
        _sub(coll, "IdDocumento", doc.related.number)
        _sub(coll, "Data", doc.related.issue_date.isoformat())
    if doc.ddt:
        ddt = _sub(gen, "DatiDDT")
        _sub(ddt, "NumeroDDT", doc.ddt[0])
        _sub(ddt, "DataDDT", doc.ddt[1].isoformat())

    beni = _sub(body, "DatiBeniServizi")
    natura = NATURA_INTRA_UE if doc.vat_rate == 0 else None
    for n, line in enumerate(doc.lines, start=1):
        dl = _sub(beni, "DettaglioLinee")
        _sub(dl, "NumeroLinea", str(n))
        _sub(dl, "Descrizione", line.description)
        _sub(dl, "Quantita", _dec(line.quantity))
        _sub(dl, "UnitaMisura", line.unit)
        _sub(dl, "PrezzoUnitario", _price(line.unit_price))
        _sub(dl, "PrezzoTotale", _dec(line.total))
        _sub(dl, "AliquotaIVA", _dec(doc.vat_rate))
        if natura:
            _sub(dl, "Natura", natura)
    riep = _sub(beni, "DatiRiepilogo")
    _sub(riep, "AliquotaIVA", _dec(doc.vat_rate))
    if natura:
        _sub(riep, "Natura", natura)
    _sub(riep, "ImponibileImporto", _dec(doc.taxable))
    _sub(riep, "Imposta", _dec(doc.vat))
    if natura:
        _sub(riep, "RiferimentoNormativo", RIF_NORMATIVO_INTRA_UE)
    else:
        _sub(riep, "EsigibilitaIVA", "I")

    if doc.installments and doc.with_payment_data:
        _pagamento(_sub(body, "DatiPagamento"), tenant, doc)

    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", pretty_print=True)


def _address(parent: etree._Element, a: dict) -> None:
    _sub(parent, "Indirizzo", a["street"])
    if a.get("number"):
        _sub(parent, "NumeroCivico", a["number"])
    _sub(parent, "CAP", a["postal_code"])
    _sub(parent, "Comune", a["city"])
    if a.get("province"):
        _sub(parent, "Provincia", a["province"])
    _sub(parent, "Nazione", a["country"])


def _cedente(ced: etree._Element, company: dict) -> None:
    da = _sub(ced, "DatiAnagrafici")
    idf = _sub(da, "IdFiscaleIVA")
    _sub(idf, "IdPaese", company["country"])
    _sub(idf, "IdCodice", company["vat_number"])
    _sub(da, "CodiceFiscale", company["tax_code"])
    _sub(_sub(da, "Anagrafica"), "Denominazione", company["legal_name"])
    _sub(da, "RegimeFiscale", company["fiscal_regime"])
    _address(_sub(ced, "Sede"), company["address"])
    rea = company["rea"]
    isc = _sub(ced, "IscrizioneREA")
    _sub(isc, "Ufficio", rea["office"])
    _sub(isc, "NumeroREA", rea["number"])
    _sub(isc, "CapitaleSociale", rea["share_capital"])
    _sub(isc, "SocioUnico", rea["sole_shareholder"])
    _sub(isc, "StatoLiquidazione", rea["liquidation"])
    cont = _sub(ced, "Contatti")
    _sub(cont, "Telefono", company["phone"])
    _sub(cont, "Email", company["email"])


def _cessionario(ces: etree._Element, c: Customer) -> None:
    da = _sub(ces, "DatiAnagrafici")
    idf = _sub(da, "IdFiscaleIVA")
    _sub(idf, "IdPaese", c.country)
    _sub(idf, "IdCodice", c.vat_number)
    if c.tax_code:
        _sub(da, "CodiceFiscale", c.tax_code)
    _sub(_sub(da, "Anagrafica"), "Denominazione", c.legal_name)
    a = c.address
    _address(
        _sub(ces, "Sede"),
        {
            "street": a.street,
            "number": a.number,
            "postal_code": a.postal_code,
            "city": a.city,
            "province": a.province,
            "country": a.country,
        },
    )


def _pagamento(dp: etree._Element, tenant: dict, doc: Document) -> None:
    c = doc.customer
    _sub(dp, "CondizioniPagamento", "TP01" if len(doc.installments) > 1 else "TP02")
    account = next(a for a in tenant["bank_accounts"] if a["key"] == c.company_account)
    for inst in doc.installments:
        det = _sub(dp, "DettaglioPagamento")
        _sub(det, "ModalitaPagamento", c.method)
        _sub(det, "DataScadenzaPagamento", inst.xml_due_date.isoformat())
        _sub(det, "ImportoPagamento", _dec(inst.xml_amount))
        if c.method == "MP12":
            # RiBa: banca d'appoggio del cliente.
            _sub(det, "IstitutoFinanziario", c.bank)
            _sub(det, "ABI", c.abi)
            _sub(det, "CAB", c.cab)
        else:
            _sub(det, "IstitutoFinanziario", account["bank_name"])
            _sub(det, "IBAN", account["iban"])


def write_all(out_dir: Path, tenant: dict, documents: list[Document]) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for doc in documents:
        (out_dir / file_name(tenant, doc)).write_bytes(build_xml(tenant, doc))
