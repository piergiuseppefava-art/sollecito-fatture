"""Lettura degli estratti conto camt.053 (ISO 20022, BankToCustomerStatement).

Funzione pura: nessun accesso al database né alla rete; XML letto senza DTD né entità
esterne. Si leggono i nomi locali degli elementi, così le versioni dello schema (.001.02,
.001.08, ...) con la stessa struttura per i campi usati si leggono allo stesso modo.

Per ogni `Stmt` (un conto e un periodo):
- conto: `Acct/Id/IBAN`;
- saldi: iniziale `OPBD` (o `PRCD`), finale `CLBD`, ognuno con la sua data (`Dt/Dt`): la data
  del saldo finale è l'«aggiornato al» dell'estratto;
- movimenti: solo quelli contabilizzati (`Sts` = BOOK), con importo e segno da `CdtDbtInd`,
  date contabile e valuta, riferimento della banca (`AcctSvcrRef`), causale (`RmtInf/Ustrd`,
  più righe unite; in mancanza il riferimento strutturato), ordinante o beneficiario con IBAN,
  tipo di operazione (`AddtlNtryInf`, codici `BkTxCd` e causale ABI proprietaria).
Un movimento con più `TxDtls` (distinta cumulativa) resta un solo movimento, come nel CSV.
"""

from datetime import date
from decimal import Decimal, InvalidOperation

from lxml import etree

from app.importers.bank_formats import ParsedEntry, ParsedStatement


class CamtError(ValueError):
    pass


def _parser() -> etree.XMLParser:
    return etree.XMLParser(no_network=True, resolve_entities=False, load_dtd=False, huge_tree=False)


def _local(el) -> str:
    return etree.QName(el).localname if isinstance(el.tag, str) else ""


def _child(el, *path):
    """Primo discendente lungo il percorso di nomi locali, o None."""
    for name in path:
        if el is None:
            return None
        el = next((c for c in el if _local(c) == name), None)
    return el


def _children(el, name):
    return [c for c in el if _local(c) == name] if el is not None else []


def _text(el, *path) -> str | None:
    found = _child(el, *path)
    text = (found.text or "").strip() if found is not None else ""
    return text or None


def _date(el, *path) -> date | None:
    """Data da un `DateAndDateTimeChoice` (`Dt` o `DtTm`) o da un testo ISO."""
    node = _child(el, *path)
    if node is None:
        return None
    raw = _text(node, "Dt") or _text(node, "DtTm") or (node.text or "").strip()
    try:
        return date.fromisoformat(raw[:10]) if raw else None
    except ValueError as exc:
        raise CamtError(f"data non valida: {raw!r}") from exc


def _amount(el, sign_el) -> Decimal:
    try:
        value = Decimal((el.text or "").strip())
    except InvalidOperation as exc:
        raise CamtError(f"importo non valido: {el.text!r}") from exc
    indicator = (sign_el.text or "").strip() if sign_el is not None else ""
    if indicator not in ("CRDT", "DBIT"):
        raise CamtError(f"CdtDbtInd non valido: {indicator!r}")
    return value if indicator == "CRDT" else -value


def _balance(stmt, codes: tuple[str, ...]) -> tuple[Decimal | None, date | None]:
    for code in codes:
        for bal in _children(stmt, "Bal"):
            if _text(bal, "Tp", "CdOrPrtry", "Cd") == code:
                return _amount(_child(bal, "Amt"), _child(bal, "CdtDbtInd")), _date(bal, "Dt")
    return None, None


def _operation(ntry) -> str | None:
    parts = [_text(ntry, "AddtlNtryInf")]
    domain = _child(ntry, "BkTxCd", "Domn")
    if domain is not None:
        codes = [_text(domain, "Cd"), _text(domain, "Fmly", "Cd"),
                 _text(domain, "Fmly", "SubFmlyCd")]  # fmt: skip
        parts.append("/".join(c for c in codes if c))
    proprietary = _text(ntry, "BkTxCd", "Prtry", "Cd")
    if proprietary:
        parts.append(f"ABI {proprietary}")
    joined = " ".join(p for p in parts if p)
    return joined or None


def _entry(ntry) -> ParsedEntry:
    amount = _amount(_child(ntry, "Amt"), _child(ntry, "CdtDbtInd"))
    booking = _date(ntry, "BookgDt")
    if booking is None:
        raise CamtError("movimento senza data contabile")
    details = [tx for d in _children(ntry, "NtryDtls") for tx in _children(d, "TxDtls")]
    lines: list[str] = []
    name = iban = reference = None
    party, account = ("Dbtr", "DbtrAcct") if amount > 0 else ("Cdtr", "CdtrAcct")
    for tx in details:
        rmt = _child(tx, "RmtInf")
        lines += [t for t in (_text(u) for u in _children(rmt, "Ustrd")) if t]
        if not lines:
            ref = _text(rmt, "Strd", "CdtrRefInf", "Ref")
            if ref:
                lines.append(ref)
        name = name or _text(tx, "RltdPties", party, "Nm")
        iban = iban or _text(tx, "RltdPties", account, "Id", "IBAN")
        reference = reference or _text(tx, "Refs", "AcctSvcrRef") or _text(tx, "Refs", "EndToEndId")
    return ParsedEntry(
        booking_date=booking,
        value_date=_date(ntry, "ValDt"),
        amount=amount,
        currency=_child(ntry, "Amt").get("Ccy") or "EUR",
        operation=_operation(ntry),
        description=" ".join(lines) or None,
        payer_name=name,
        payer_iban=iban.replace(" ", "").upper() if iban else None,
        bank_reference=_text(ntry, "AcctSvcrRef") or reference,
    )


def read_camt053(data: bytes) -> list[ParsedStatement]:
    try:
        root = etree.fromstring(data, _parser())
    except etree.XMLSyntaxError as exc:
        raise CamtError(f"XML non leggibile: {exc}") from exc
    report = _child(root, "BkToCstmrStmt")
    if _local(root) != "Document" or report is None:
        raise CamtError("non è un estratto camt.053 (manca BkToCstmrStmt)")
    statements = []
    for stmt in _children(report, "Stmt"):
        iban = _text(stmt, "Acct", "Id", "IBAN")
        if not iban:
            raise CamtError("estratto senza IBAN del conto")
        opening, opening_date = _balance(stmt, ("OPBD", "PRCD"))
        closing, closing_date = _balance(stmt, ("CLBD",))
        booked, skipped = [], 0
        for ntry in _children(stmt, "Ntry"):
            if _text(ntry, "Sts") not in (None, "BOOK"):
                skipped += 1
                continue
            booked.append(_entry(ntry))
        statements.append(
            ParsedStatement(
                iban=iban.replace(" ", "").upper(),
                opening=opening,
                opening_date=opening_date,
                closing=closing,
                closing_date=closing_date,
                period_from=_date(stmt, "FrToDt", "FrDtTm"),
                period_to=_date(stmt, "FrToDt", "ToDtTm"),
                entries=tuple(booked),
                skipped=skipped,
            )
        )
    if not statements:
        raise CamtError("nessun estratto (Stmt) nel file")
    return statements
