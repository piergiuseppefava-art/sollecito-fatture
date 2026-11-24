"""Estratti conto in formato camt.053.001.02 (ISO 20022), dagli stessi movimenti del CSV.

Un `Stmt` per conto e per giorno di calendario, anche senza movimenti (come gli estratti di
fine giornata delle banche): saldo iniziale (`OPBD`, datato il giorno prima) e finale (`CLBD`)
che quadrano con i movimenti e continuano il giorno precedente. Stessi campi del CSV: tipo di
operazione in `AddtlNtryInf`, causale in `RmtInf/Ustrd`, controparte e IBAN in `RltdPties`,
riferimento della banca in `AcctSvcrRef`; in più i codici `BkTxCd` per categoria. Valido
contro lo schema ufficiale (`schemas/camt053/`).
"""

from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from lxml import etree

from synthetic.model import BankTx

NS = "urn:iso:std:iso:20022:tech:xsd:camt.053.001.02"
OPENING = Decimal("250000.00")  # saldo del conto al giorno prima dell'inizio del dataset
# Codici ISO della transazione per categoria del generatore: dominio, famiglia, sottofamiglia.
CODES = {
    "incasso_cliente": ("PMNT", "RCDT", "ESCT"),
    "riba": ("PMNT", "RCDT", "OTHR"),
    "riba_insoluto": ("PMNT", "RDDT", "UPDD"),
    "altro_incasso": ("PMNT", "RCDT", "ESCT"),
    "spese": ("ACMT", "MDOP", "CHRG"),
    "uscita": ("PMNT", "ICDT", "ESCT"),
}


def _el(parent, name, text=None, **attrs):
    el = etree.SubElement(parent, f"{{{NS}}}{name}", **attrs)
    if text is not None:
        el.text = text
    return el


def _balance(stmt, code: str, amount: Decimal, day: date) -> None:
    bal = _el(stmt, "Bal")
    _el(_el(_el(bal, "Tp"), "CdOrPrtry"), "Cd", code)
    _el(bal, "Amt", f"{abs(amount):.2f}", Ccy="EUR")
    _el(bal, "CdtDbtInd", "CRDT" if amount >= 0 else "DBIT")
    _el(_el(bal, "Dt"), "Dt", day.isoformat())


def _entry(stmt, tx: BankTx) -> None:
    credit = tx.amount > 0
    ntry = _el(stmt, "Ntry")
    _el(ntry, "Amt", f"{abs(tx.amount):.2f}", Ccy="EUR")
    _el(ntry, "CdtDbtInd", "CRDT" if credit else "DBIT")
    _el(ntry, "Sts", "BOOK")
    _el(_el(ntry, "BookgDt"), "Dt", tx.booking_date.isoformat())
    _el(_el(ntry, "ValDt"), "Dt", tx.value_date.isoformat())
    _el(ntry, "AcctSvcrRef", tx.ref)
    domain, family, sub = CODES.get(tx.category, ("PMNT", "RCDT" if credit else "ICDT", "OTHR"))
    dom = _el(_el(ntry, "BkTxCd"), "Domn")
    _el(dom, "Cd", domain)
    fam = _el(dom, "Fmly")
    _el(fam, "Cd", family)
    _el(fam, "SubFmlyCd", sub)
    tx_el = _el(_el(ntry, "NtryDtls"), "TxDtls")
    _el(_el(tx_el, "Refs"), "AcctSvcrRef", tx.ref)
    if tx.counterparty or tx.counterparty_iban:
        parties = _el(tx_el, "RltdPties")
        party, account = ("Dbtr", "DbtrAcct") if credit else ("Cdtr", "CdtrAcct")
        if tx.counterparty:
            _el(_el(parties, party), "Nm", tx.counterparty)
        if tx.counterparty_iban:
            _el(_el(_el(parties, account), "Id"), "IBAN", tx.counterparty_iban)
    if tx.remittance:
        _el(_el(tx_el, "RmtInf"), "Ustrd", tx.remittance)
    _el(ntry, "AddtlNtryInf", tx.description)


def write_camt053(path: Path, iban: str, txs: list[BankTx], start: date, end: date,
                  opening: Decimal = OPENING) -> None:  # fmt: skip
    """Estratti giornalieri del conto `iban` dal giorno `start` al giorno `end` compresi."""
    by_day: dict[date, list[BankTx]] = {}
    for tx in txs:
        by_day.setdefault(tx.booking_date, []).append(tx)
    root = etree.Element(f"{{{NS}}}Document", nsmap={None: NS})
    report = _el(root, "BkToCstmrStmt")
    header = _el(report, "GrpHdr")
    _el(header, "MsgId", f"SINT-{iban[-8:]}-{start:%Y%m%d}")
    _el(header, "CreDtTm", f"{end + timedelta(days=1):%Y-%m-%d}T06:00:00")
    balance, day = opening, start
    while day <= end:
        moved = by_day.get(day, [])
        closing = balance + sum((tx.amount for tx in moved), Decimal("0"))
        stmt = _el(report, "Stmt")
        _el(stmt, "Id", f"{iban[-8:]}-{day:%Y%m%d}")
        _el(stmt, "CreDtTm", f"{day + timedelta(days=1):%Y-%m-%d}T06:00:00")
        period = _el(stmt, "FrToDt")
        _el(period, "FrDtTm", f"{day:%Y-%m-%d}T00:00:00")
        _el(period, "ToDtTm", f"{day:%Y-%m-%d}T23:59:59")
        acct = _el(stmt, "Acct")
        _el(_el(acct, "Id"), "IBAN", iban)
        _el(acct, "Ccy", "EUR")
        _balance(stmt, "OPBD", balance, day - timedelta(days=1))
        _balance(stmt, "CLBD", closing, day)
        for tx in moved:
            _entry(stmt, tx)
        balance, day = closing, day + timedelta(days=1)
    path.write_bytes(etree.tostring(root, xml_declaration=True, encoding="UTF-8",
                                    pretty_print=True))  # fmt: skip
