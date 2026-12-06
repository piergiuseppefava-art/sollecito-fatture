"""Genera le fixture camt.053 dei test: `uv run python tests/fixtures/estratti/genera.py`.

Scritte da noi seguendo lo schema ufficiale (`app/importers/schemas/camt053/`), che le
valida nei test.
Conti dell'azienda finta Lorvani; importi e date scelti perché i saldi tornino (o no, apposta).
Vanno affiancate dai file reali della banca del pilota quando arriveranno.
"""

from pathlib import Path

OUT = Path(__file__).parent
OROBICA, PADANO = "IT79J0351211102000483908741", "IT98A0889953210000455006550"
PAYER = "IT60X0542811101000000123456"
NS02 = "urn:iso:std:iso:20022:tech:xsd:camt.053.001.02"
NS08 = "urn:iso:std:iso:20022:tech:xsd:camt.053.001.08"


def bal(code, amt, ind, day):
    return f"""      <Bal>
        <Tp><CdOrPrtry><Cd>{code}</Cd></CdOrPrtry></Tp>
        <Amt Ccy="EUR">{amt}</Amt>
        <CdtDbtInd>{ind}</CdtDbtInd>
        <Dt><Dt>{day}</Dt></Dt>
      </Bal>
"""


def entry(
    amt, ind, day, ref, dom, fam, sub, abi, info, ustrd=None, party=None, iban=None, status="BOOK"
):
    role, acct = ("Dbtr", "DbtrAcct") if ind == "CRDT" else ("Cdtr", "CdtrAcct")
    rlt = ""
    if party or iban:
        rlt = "            <RltdPties>\n"
        if party:
            rlt += f"              <{role}><Nm>{party}</Nm></{role}>\n"
        if iban:
            rlt += f"              <{acct}><Id><IBAN>{iban}</IBAN></Id></{acct}>\n"
        rlt += "            </RltdPties>\n"
    rmt = f"            <RmtInf><Ustrd>{ustrd}</Ustrd></RmtInf>\n" if ustrd else ""
    return f"""      <Ntry>
        <Amt Ccy="EUR">{amt}</Amt>
        <CdtDbtInd>{ind}</CdtDbtInd>
        <Sts>{status}</Sts>
        <BookgDt><Dt>{day}</Dt></BookgDt>
        <ValDt><Dt>{day}</Dt></ValDt>
        <AcctSvcrRef>{ref}</AcctSvcrRef>
        <BkTxCd>
          <Domn><Cd>{dom}</Cd><Fmly><Cd>{fam}</Cd><SubFmlyCd>{sub}</SubFmlyCd></Fmly></Domn>
          <Prtry><Cd>{abi}</Cd><Issr>ABI</Issr></Prtry>
        </BkTxCd>
        <NtryDtls>
          <TxDtls>
            <Refs><AcctSvcrRef>{ref}</AcctSvcrRef></Refs>
{rlt}{rmt}          </TxDtls>
        </NtryDtls>
        <AddtlNtryInf>{info}</AddtlNtryInf>
      </Ntry>
"""


def stmt(sid, iban, opening, closing, day_open, day, entries, frm="2026-05-08", to="2026-05-08"):
    balances = bal("OPBD", opening, "CRDT", day_open) + bal("CLBD", closing, "CRDT", day)
    body = "".join(entries)
    return f"""    <Stmt>
      <Id>{sid}</Id>
      <CreDtTm>2026-05-09T06:00:00</CreDtTm>
      <FrToDt><FrDtTm>{frm}T00:00:00</FrDtTm><ToDtTm>{to}T23:59:59</ToDtTm></FrToDt>
      <Acct><Id><IBAN>{iban}</IBAN></Id><Ccy>EUR</Ccy></Acct>
{balances}{body}    </Stmt>
"""


def doc(ns, stmts, msg="MSG-20260509-001"):
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Document xmlns="{ns}">
  <BkToCstmrStmt>
    <GrpHdr>
      <MsgId>{msg}</MsgId>
      <CreDtTm>2026-05-09T06:00:00</CreDtTm>
    </GrpHdr>
{"".join(stmts)}  </BkToCstmrStmt>
</Document>
"""


def bonifico(amt, day, ref, causale, who=None, iban=None):
    return entry(
        amt,
        "CRDT",
        day,
        ref,
        "PMNT",
        "RCDT",
        "ESCT",
        "48",
        "BONIFICO A VOSTRO FAVORE",
        causale,
        who,
        iban,
    )


def distinta(amt, day, ref, info, parts, with_amounts=True):
    """Movimento con più operazioni (TxDtls): (importo, riferimento, ordinante, causale)."""
    txs = ""
    for part_amt, part_ref, who, causale in parts:
        amt_dtls = (
            (f'            <AmtDtls><TxAmt><Amt Ccy="EUR">{part_amt}</Amt></TxAmt></AmtDtls>\n')
            if with_amounts
            else ""
        )
        txs += f"""          <TxDtls>
            <Refs><AcctSvcrRef>{part_ref}</AcctSvcrRef></Refs>
{amt_dtls}            <RltdPties><Dbtr><Nm>{who}</Nm></Dbtr></RltdPties>
            <RmtInf><Ustrd>{causale}</Ustrd></RmtInf>
            <AddtlTxInf>ACCREDITO EFFETTO</AddtlTxInf>
          </TxDtls>
"""
    return f"""      <Ntry>
        <Amt Ccy="EUR">{amt}</Amt>
        <CdtDbtInd>CRDT</CdtDbtInd>
        <Sts>BOOK</Sts>
        <BookgDt><Dt>{day}</Dt></BookgDt>
        <ValDt><Dt>{day}</Dt></ValDt>
        <AcctSvcrRef>{ref}</AcctSvcrRef>
        <BkTxCd>
          <Domn><Cd>PMNT</Cd><Fmly><Cd>RCDT</Cd><SubFmlyCd>OTHR</SubFmlyCd></Fmly></Domn>
        </BkTxCd>
        <NtryDtls>
{txs}        </NtryDtls>
        <AddtlNtryInf>{info}</AddtlNtryInf>
      </Ntry>
"""


ORO_ENTRIES = [
    bonifico(
        "1234.50",
        "2026-05-08",
        "OR2605080001",
        "Saldo fattura 77/2026",
        "ROSSI IMPIANTI SRL",
        PAYER,
    ),
    bonifico(
        "610.00", "2026-05-08", "OR2605080002", "Acconto ordine 2026-114", "BIANCHI METALLI SPA"
    ),
    entry(
        "2.50",
        "DBIT",
        "2026-05-08",
        "OR2605080003",
        "ACMT",
        "MDOP",
        "CHRG",
        "66",
        "COMMISSIONI",
        "Commissioni bonifici maggio",
    ),
    entry(
        "99.00",
        "CRDT",
        "2026-05-08",
        "OR2605080004",
        "PMNT",
        "RCDT",
        "ESCT",
        "48",
        "BONIFICO A VOSTRO FAVORE",
        "Non ancora contabilizzato",
        "X SRL",
        status="PDNG",
    ),
]


def main() -> None:
    # 10.000,00 + 1.234,50 + 610,00 - 2,50 = 11.842,00 (il movimento PDNG non conta)
    oro = stmt(
        "OR-20260508", OROBICA, "10000.00", "11842.00", "2026-05-07", "2026-05-08", ORO_ENTRIES
    )
    files = {
        "camt053_orobica_20260508.xml": doc(NS02, [oro]),
        "camt053_due_conti.xml": doc(
            NS02,
            [
                oro,
                stmt("PA-20260508", PADANO, "5000.00", "5000.00", "2026-05-07", "2026-05-08", []),
            ],
            "MSG-20260509-002",
        ),
        "camt053_v08.xml": doc(NS08, [oro], "MSG-20260509-003"),
        # Saldo finale sbagliato: il file non quadra (export troncato, filtri dell'home banking).
        "camt053_non_quadra.xml": doc(
            NS02,
            [
                stmt(
                    "OR-20260508",
                    OROBICA,
                    "10000.00",
                    "11900.00",
                    "2026-05-07",
                    "2026-05-08",
                    ORO_ENTRIES,
                )
            ],
            "MSG-20260509-004",
        ),
        # Il giorno dopo l'8/5 (lunedì 11/5): parte dal saldo finale dell'8/5.
        "camt053_orobica_20260511.xml": doc(
            NS02,
            [
                stmt(
                    "OR-20260511",
                    OROBICA,
                    "11842.00",
                    "12842.00",
                    "2026-05-08",
                    "2026-05-11",
                    [
                        bonifico(
                            "1000.00", "2026-05-11", "OR2605110001", "Fattura 81/2026", "VERDI SRL"
                        )
                    ],
                    "2026-05-11",
                    "2026-05-11",
                )
            ],
            "MSG-20260512-001",
        ),
        # Martedì 12/5 importato senza l'11/5: il saldo iniziale non è il finale dell'8/5.
        "camt053_orobica_20260512.xml": doc(
            NS02,
            [
                stmt(
                    "OR-20260512",
                    OROBICA,
                    "12842.00",
                    "13342.00",
                    "2026-05-11",
                    "2026-05-12",
                    [
                        bonifico(
                            "500.00", "2026-05-12", "OR2605120001", "Fattura 85/2026", "NERI SPA"
                        )
                    ],
                    "2026-05-12",
                    "2026-05-12",
                )
            ],
            "MSG-20260513-001",
        ),
    }
    # Distinte: 3 effetti che sommano (si dividono); 2 che non sommano e 2 senza importi
    # (restano un solo movimento). 5.000,00 + 1.000,00 + 200,00 + 120,00 = 6.320,00.
    files["camt053_distinte.xml"] = doc(
        NS02,
        [
            stmt(
                "PA-20260508",
                PADANO,
                "5000.00",
                "6320.00",
                "2026-05-07",
                "2026-05-08",
                [
                    distinta(
                        "1000.00",
                        "2026-05-08",
                        "PA-DIST-0001",
                        "ACCREDITO EFFETTI SBF",
                        [
                            (
                                "500.00",
                                "PA2605080001",
                                "ROSSI IMPIANTI SRL",
                                "EFF. N. 000101 SCAD. 08/05/2026 RIF. FT 77/2026",
                            ),
                            (
                                "300.00",
                                "PA2605080002",
                                "BIANCHI METALLI SPA",
                                "EFF. N. 000102 SCAD. 08/05/2026 RIF. FT 78/2026",
                            ),
                            (
                                "200.00",
                                "PA2605080003",
                                "VERDI SRL",
                                "EFF. N. 000103 SCAD. 08/05/2026 RIF. FT 79/2026",
                            ),
                        ],
                    ),
                    distinta(
                        "200.00",
                        "2026-05-08",
                        "PA-DIST-0002",
                        "ACCREDITO EFFETTI SBF",
                        [
                            ("100.00", "PA2605080004", "NERI SPA", "EFF. N. 000104"),
                            ("50.00", "PA2605080005", "GIALLI SRL", "EFF. N. 000105"),
                        ],
                    ),
                    distinta(
                        "120.00",
                        "2026-05-08",
                        "PA-DIST-0003",
                        "ACCREDITO EFFETTI SBF",
                        [
                            ("70.00", "PA2605080006", "BLU SRL", "EFF. N. 000106"),
                            ("50.00", "PA2605080007", "ROSA SRL", "EFF. N. 000107"),
                        ],
                        with_amounts=False,
                    ),
                ],
            )
        ],
        "MSG-20260509-005",
    )
    for name, text in files.items():
        (OUT / name).write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
