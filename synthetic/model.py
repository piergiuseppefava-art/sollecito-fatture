"""Strutture dati del generatore: cosa viene scritto nei file e cosa nella verità."""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal


@dataclass
class Address:
    street: str
    number: str | None
    postal_code: str
    city: str
    province: str | None
    country: str


@dataclass
class Contact:
    name: str | None
    email: str | None
    phone: str | None
    role: str  # amministrazione | commerciale


@dataclass
class ThirdPartyPayer:
    """Società del gruppo del cliente che paga al suo posto (non è in anagrafica)."""

    legal_name: str
    bank_name: str  # come appare nell'estratto conto
    vat_country: str
    vat_number: str
    iban: str


@dataclass(eq=False)  # identità, non confronto campo per campo
class Customer:
    code: str
    legal_name: str
    bank_name: str  # nome dell'ordinante come lo riporta la banca
    country: str
    vat_number: str
    tax_code: str | None
    address: Address
    profile: str
    weight: float  # peso sul fatturato
    terms: str
    method: str  # MP05 bonifico, MP12 RiBa
    erp_payment_code: str  # codice pagamento del gestionale (per la mappatura in Fase 3)
    erp_payment_desc: str
    company_account: str  # chiave del conto dell'azienda indicato in fattura
    bank: str  # banca del cliente (appoggio RiBa / conto da cui paga)
    abi: str
    cab: str
    iban: str  # conto da cui partono i bonifici
    recipient_code: str  # CodiceDestinatario SdI
    pec: str | None
    contacts: list[Contact]
    remittance_style: str  # come scrive la causale dei bonifici
    pays_cumulatively: bool  # paga in un unico bonifico le rate con la stessa scadenza
    third_party: ThirdPartyPayer | None = None
    rule: object | None = None  # synthetic.terms.Rule: termini con le regole dell'azienda
    avg_invoice: Decimal = Decimal("0")
    selection_weight: float = 0.0
    tags: list[str] = field(default_factory=list)


@dataclass
class Line:
    description: str
    quantity: Decimal
    unit: str
    unit_price: Decimal
    total: Decimal


@dataclass(eq=False)  # identità, non confronto campo per campo
class Installment:
    seq: int
    due_date: date  # scadenza reale (concordata)
    amount: Decimal  # importo reale della rata
    xml_due_date: date | None = None  # come scritta nell'XML (può essere sbagliata)
    xml_amount: Decimal | None = None
    case: str | None = None  # caso difficile forzato su questa rata
    group: int | None = None  # rate pagate insieme nel caso cumulativo_mese
    tags: list[str] = field(default_factory=list)
    credit_note: "Document | None" = None
    effect_number: int | None = None  # numero effetto RiBa

    def __post_init__(self) -> None:
        if self.xml_due_date is None:
            self.xml_due_date = self.due_date
        if self.xml_amount is None:
            self.xml_amount = self.amount


@dataclass(eq=False)  # identità, non confronto campo per campo
class Document:
    doc_type: str  # TD01 fattura, TD04 nota di credito
    issue_date: date
    customer: Customer
    lines: list[Line]
    vat_rate: Decimal  # 22.00 oppure 0.00 (non imponibile, cessione intra-UE)
    taxable: Decimal
    vat: Decimal
    total: Decimal
    installments: list[Installment] = field(default_factory=list)
    related: "Document | None" = None  # per le note di credito
    reason: str | None = None  # causale del documento
    ddt: tuple[str, date] | None = None
    number: str = ""
    seq: int = 0  # progressivo annuale da cui nasce il numero
    transmission_id: str = ""  # ProgressivoInvio (anche nel nome del file)
    with_payment_data: bool = True
    tags: list[str] = field(default_factory=list)

    @property
    def is_credit_note(self) -> bool:
        return self.doc_type == "TD04"


@dataclass(eq=False)  # identità, non confronto campo per campo
class BankTx:
    account: str  # chiave del conto dell'azienda
    booking_date: date
    value_date: date
    amount: Decimal  # positivo = accredito, negativo = addebito
    description: str  # tipo operazione come la scrive la banca
    remittance: str  # causale libera
    counterparty: str
    counterparty_iban: str | None
    category: str  # incasso_cliente | riba | riba_insoluto | spese | altro_incasso | uscita
    customer_code: str | None = None  # cliente a cui si riferisce davvero (verità)
    third_party: bool = False
    tags: list[str] = field(default_factory=list)
    ref: str = ""  # riferimento univoco della banca (assegnato alla scrittura)


@dataclass(eq=False)  # identità, non confronto campo per campo
class TruthAllocation:
    installment: Installment
    invoice: Document
    amount: Decimal
    tx: BankTx | None = None
    credit_note: Document | None = None
    cancelled_by: BankTx | None = None
    tags: list[str] = field(default_factory=list)

    @property
    def confirmed(self) -> bool:
        return self.cancelled_by is None


@dataclass(eq=False)  # identità, non confronto campo per campo
class Scenario:
    case: str
    customer: Customer
    documents: list[Document]
    txs: list[BankTx]
    note: str = ""
