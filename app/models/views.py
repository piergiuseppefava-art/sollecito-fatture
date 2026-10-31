"""Viste di sola lettura, create nelle migrazioni (non gestite da autogenerate)."""

from sqlalchemy import BigInteger, Boolean, Column, Date, MetaData, Numeric, String, Table

view_metadata = MetaData()

# Residuo di ogni rata = importo - allocazioni confermate. Mai salvato a mano.
installment_balance = Table(
    "v_installment_balance",
    view_metadata,
    Column("tenant_id", BigInteger),
    Column("installment_id", BigInteger, primary_key=True),
    Column("invoice_id", BigInteger),
    Column("customer_id", BigInteger),
    Column("seq", BigInteger),
    Column("due_date", Date),
    Column("amount", Numeric(14, 2)),
    Column("allocated", Numeric(14, 2)),  # confermato
    Column("residual", Numeric(14, 2)),
    Column("pending_amount", Numeric(14, 2)),  # proposto, in attesa di conferma
    Column("has_pending_match", Boolean),
    Column("status", String(10)),  # open / partial / paid
)
