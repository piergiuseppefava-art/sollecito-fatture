"""modello dati iniziale

Revision ID: 9aec5a518817
Revises: 
Create Date: 2026-10-31 14:28:21.616267

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '9aec5a518817'
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# --- Parti scritte a mano: vista dei residui e trigger di integrità ---------------

UPGRADE_SQL = [
    # Residuo di ogni rata = importo - allocazioni confermate. Le proposte non riducono
    # il residuo ma vengono esposte (bloccano il sollecito). security_invoker: la vista
    # rispetta i permessi (e in futuro la row level security) di chi la interroga.
    """
    CREATE VIEW v_installment_balance WITH (security_invoker = true) AS
    SELECT i.tenant_id,
           i.id AS installment_id,
           i.invoice_id,
           inv.customer_id,
           i.seq,
           i.due_date,
           i.amount,
           a.allocated,
           (i.amount - a.allocated)::numeric(14, 2) AS residual,
           a.pending_amount,
           a.pending_amount > 0 AS has_pending_match,
           CASE
               WHEN i.amount - a.allocated = 0 THEN 'paid'
               WHEN a.allocated > 0 THEN 'partial'
               ELSE 'open'
           END AS status
      FROM installments i
      JOIN invoices inv ON inv.tenant_id = i.tenant_id AND inv.id = i.invoice_id
      CROSS JOIN LATERAL (
            SELECT coalesce(sum(al.amount) FILTER (WHERE al.status = 'confirmed'), 0)
                       ::numeric(14, 2) AS allocated,
                   coalesce(sum(al.amount) FILTER (WHERE al.status = 'proposed'), 0)
                       ::numeric(14, 2) AS pending_amount
              FROM allocations al
             WHERE al.tenant_id = i.tenant_id AND al.installment_id = i.id
      ) a
    """,
    # Le note di credito non hanno rate: altrimenti sembrerebbero crediti da sollecitare.
    """
    CREATE FUNCTION installments_not_on_credit_note() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF EXISTS (SELECT 1 FROM invoices
                    WHERE id = NEW.invoice_id AND document_type IN ('TD04', 'TD08')) THEN
            RAISE EXCEPTION USING ERRCODE = 'check_violation',
                MESSAGE = format('la fattura %s è una nota di credito: niente rate',
                                 NEW.invoice_id);
        END IF;
        RETURN NEW;
    END $$
    """,
    """
    CREATE TRIGGER trg_installments_not_on_credit_note
    BEFORE INSERT OR UPDATE OF invoice_id ON installments
    FOR EACH ROW EXECUTE FUNCTION installments_not_on_credit_note()
    """,
    # Un'allocazione confermata non può superare né il dovuto della rata né il
    # disponibile dell'origine (accredito bancario o nota di credito dello stesso
    # cliente). Le righe vengono bloccate (FOR UPDATE) per serializzare le conferme
    # concorrenti sulla stessa rata o sullo stesso movimento.
    """
    CREATE FUNCTION allocations_check_limits() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
        v_inst_amount   numeric;
        v_inst_currency text;
        v_inst_customer bigint;
        v_src_amount    numeric;
        v_src_currency  text;
        v_used          numeric;
        v_doc_type      text;
        v_cn_customer   bigint;
    BEGIN
        SELECT i.amount, inv.currency, inv.customer_id
          INTO v_inst_amount, v_inst_currency, v_inst_customer
          FROM installments i
          JOIN invoices inv ON inv.id = i.invoice_id
         WHERE i.id = NEW.installment_id
           FOR UPDATE OF i;

        SELECT coalesce(sum(amount), 0) INTO v_used
          FROM allocations
         WHERE installment_id = NEW.installment_id AND status = 'confirmed';
        IF v_used > v_inst_amount THEN
            RAISE EXCEPTION USING ERRCODE = 'check_violation',
                MESSAGE = format('rata %s: allocato %s supera l''importo %s',
                                 NEW.installment_id, v_used, v_inst_amount);
        END IF;

        IF NEW.bank_transaction_id IS NOT NULL THEN
            SELECT amount, currency INTO v_src_amount, v_src_currency
              FROM bank_transactions WHERE id = NEW.bank_transaction_id FOR UPDATE;
            IF v_src_amount <= 0 THEN
                RAISE EXCEPTION USING ERRCODE = 'check_violation',
                    MESSAGE = format('movimento %s non è un accredito', NEW.bank_transaction_id);
            END IF;
            SELECT coalesce(sum(amount), 0) INTO v_used
              FROM allocations
             WHERE bank_transaction_id = NEW.bank_transaction_id AND status = 'confirmed';
        ELSE
            SELECT total_amount, currency, document_type, customer_id
              INTO v_src_amount, v_src_currency, v_doc_type, v_cn_customer
              FROM invoices WHERE id = NEW.credit_note_id FOR UPDATE;
            IF v_doc_type NOT IN ('TD04', 'TD08') THEN
                RAISE EXCEPTION USING ERRCODE = 'check_violation',
                    MESSAGE = format('documento %s non è una nota di credito', NEW.credit_note_id);
            END IF;
            IF v_cn_customer <> v_inst_customer THEN
                RAISE EXCEPTION USING ERRCODE = 'check_violation',
                    MESSAGE = format('nota di credito %s di un altro cliente', NEW.credit_note_id);
            END IF;
            SELECT coalesce(sum(amount), 0) INTO v_used
              FROM allocations
             WHERE credit_note_id = NEW.credit_note_id AND status = 'confirmed';
        END IF;

        IF v_src_currency <> v_inst_currency THEN
            RAISE EXCEPTION USING ERRCODE = 'check_violation',
                MESSAGE = format('valuta %s diversa da quella della rata (%s)',
                                 v_src_currency, v_inst_currency);
        END IF;
        IF v_used > v_src_amount THEN
            RAISE EXCEPTION USING ERRCODE = 'check_violation',
                MESSAGE = format('allocato %s supera il disponibile %s dell''origine',
                                 v_used, v_src_amount);
        END IF;
        RETURN NULL;
    END $$
    """,
    """
    CREATE TRIGGER trg_allocations_check_limits
    AFTER INSERT OR UPDATE ON allocations
    FOR EACH ROW WHEN (NEW.status = 'confirmed')
    EXECUTE FUNCTION allocations_check_limits()
    """,
    # Storico delle allocazioni: importo, rata e origine non cambiano mai; una conferma
    # si può solo annullare (con motivo); un'annullata non si tocca più; si possono
    # cancellare solo le proposte mai confermate.
    """
    CREATE FUNCTION allocations_guard() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            IF OLD.status <> 'proposed' THEN
                RAISE EXCEPTION USING ERRCODE = 'restrict_violation',
                    MESSAGE = format('allocazione %s %s: non si cancella, si annulla',
                                     OLD.id, OLD.status);
            END IF;
            RETURN OLD;
        END IF;

        IF (NEW.tenant_id, NEW.installment_id, NEW.bank_transaction_id, NEW.credit_note_id,
            NEW.amount, NEW.method)
           IS DISTINCT FROM
           (OLD.tenant_id, OLD.installment_id, OLD.bank_transaction_id, OLD.credit_note_id,
            OLD.amount, OLD.method) THEN
            RAISE EXCEPTION USING ERRCODE = 'restrict_violation',
                MESSAGE = format('allocazione %s: rata, origine, importo e metodo '
                                 'non sono modificabili', OLD.id);
        END IF;
        IF OLD.status = 'cancelled' THEN
            RAISE EXCEPTION USING ERRCODE = 'restrict_violation',
                MESSAGE = format('allocazione %s annullata: non modificabile', OLD.id);
        END IF;
        IF OLD.status = 'confirmed' AND (
               NEW.status <> 'cancelled'
            OR (NEW.confirmed_at, NEW.confirmed_by)
               IS DISTINCT FROM (OLD.confirmed_at, OLD.confirmed_by)) THEN
            RAISE EXCEPTION USING ERRCODE = 'restrict_violation',
                MESSAGE = format('allocazione %s confermata: si può solo annullare', OLD.id);
        END IF;
        RETURN NEW;
    END $$
    """,
    """
    CREATE TRIGGER trg_allocations_guard
    BEFORE UPDATE OR DELETE ON allocations
    FOR EACH ROW EXECUTE FUNCTION allocations_guard()
    """,
    # Registro di audit: solo inserimenti.
    """
    CREATE FUNCTION events_append_only() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION USING ERRCODE = 'restrict_violation',
            MESSAGE = 'events è un registro di audit: solo inserimenti';
    END $$
    """,
    """
    CREATE TRIGGER trg_events_append_only
    BEFORE UPDATE OR DELETE ON events
    FOR EACH ROW EXECUTE FUNCTION events_append_only()
    """,
    """
    CREATE TRIGGER trg_events_no_truncate
    BEFORE TRUNCATE ON events
    FOR EACH STATEMENT EXECUTE FUNCTION events_append_only()
    """,
]

DOWNGRADE_SQL = [
    "DROP TRIGGER IF EXISTS trg_events_no_truncate ON events",
    "DROP TRIGGER IF EXISTS trg_events_append_only ON events",
    "DROP FUNCTION IF EXISTS events_append_only()",
    "DROP TRIGGER IF EXISTS trg_allocations_guard ON allocations",
    "DROP FUNCTION IF EXISTS allocations_guard()",
    "DROP TRIGGER IF EXISTS trg_allocations_check_limits ON allocations",
    "DROP FUNCTION IF EXISTS allocations_check_limits()",
    "DROP TRIGGER IF EXISTS trg_installments_not_on_credit_note ON installments",
    "DROP FUNCTION IF EXISTS installments_not_on_credit_note()",
    "DROP VIEW IF EXISTS v_installment_balance",
]


def upgrade() -> None:
    """Upgrade schema."""
    # ### commands auto generated by Alembic - please adjust! ###
    op.create_table('tenants',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('slug', sa.String(length=50), nullable=False),
    sa.Column('legal_name', sa.String(length=200), nullable=False),
    sa.Column('vat_country', sa.String(length=2), server_default='IT', nullable=False),
    sa.Column('vat_number', sa.String(length=28), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("slug ~ '^[a-z0-9][a-z0-9_-]*$'", name=op.f('ck_tenants_slug_format')),
    sa.CheckConstraint("vat_country ~ '^[A-Z]{2}$'", name=op.f('ck_tenants_vat_country_format')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_tenants')),
    sa.UniqueConstraint('slug', name=op.f('uq_tenants_slug')),
    sa.UniqueConstraint('vat_country', 'vat_number', name=op.f('uq_tenants_vat_country_vat_number'))
    )
    op.create_table('source_files',
    sa.Column('kind', sa.String(length=30), nullable=False),
    sa.Column('filename', sa.String(length=255), nullable=False),
    sa.Column('sha256', sa.String(length=64), nullable=False),
    sa.Column('size_bytes', sa.BigInteger(), nullable=False),
    sa.Column('imported_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('tenant_id', sa.BigInteger(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("kind IN ('fatturapa_xml', 'invoices_csv', 'customers_csv', 'bank_statement_csv')", name=op.f('ck_source_files_kind')),
    sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name=op.f('ck_source_files_sha256_format')),
    sa.CheckConstraint('size_bytes >= 0', name=op.f('ck_source_files_size_bytes_non_negative')),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], name=op.f('fk_source_files_tenant_id_tenants'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_source_files')),
    sa.UniqueConstraint('tenant_id', 'id', name=op.f('uq_source_files_tenant_id_id')),
    sa.UniqueConstraint('tenant_id', 'sha256', name=op.f('uq_source_files_tenant_id_sha256'))
    )
    op.create_index(op.f('ix_source_files_tenant_id'), 'source_files', ['tenant_id'], unique=False)
    op.create_table('bank_transactions',
    sa.Column('account_iban', sa.String(length=34), nullable=False),
    sa.Column('booking_date', sa.Date(), nullable=False),
    sa.Column('value_date', sa.Date(), nullable=True),
    sa.Column('amount', sa.Numeric(precision=14, scale=2), nullable=False),
    sa.Column('currency', sa.String(length=3), server_default='EUR', nullable=False),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('payer_name', sa.String(length=200), nullable=True),
    sa.Column('payer_iban', sa.String(length=34), nullable=True),
    sa.Column('bank_reference', sa.String(length=100), nullable=True),
    sa.Column('dedup_key', sa.String(length=64), nullable=False),
    sa.Column('source_file_id', sa.BigInteger(), nullable=True),
    sa.Column('source_ref', sa.String(length=100), nullable=True),
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('tenant_id', sa.BigInteger(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name=op.f('ck_bank_transactions_currency_format')),
    sa.CheckConstraint('amount <> 0', name=op.f('ck_bank_transactions_amount_non_zero')),
    sa.ForeignKeyConstraint(['tenant_id', 'source_file_id'], ['source_files.tenant_id', 'source_files.id'], name=op.f('fk_bank_transactions_tenant_id_source_file_id_source_files'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], name=op.f('fk_bank_transactions_tenant_id_tenants'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_bank_transactions')),
    sa.UniqueConstraint('tenant_id', 'dedup_key', name=op.f('uq_bank_transactions_tenant_id_dedup_key')),
    sa.UniqueConstraint('tenant_id', 'id', name=op.f('uq_bank_transactions_tenant_id_id'))
    )
    op.create_index(op.f('ix_bank_transactions_booking_date'), 'bank_transactions', ['booking_date'], unique=False)
    op.create_index(op.f('ix_bank_transactions_payer_iban'), 'bank_transactions', ['payer_iban'], unique=False)
    op.create_index(op.f('ix_bank_transactions_source_file_id'), 'bank_transactions', ['source_file_id'], unique=False)
    op.create_index(op.f('ix_bank_transactions_tenant_id'), 'bank_transactions', ['tenant_id'], unique=False)
    op.create_table('customers',
    sa.Column('legal_name', sa.String(length=200), nullable=False),
    sa.Column('vat_country', sa.String(length=2), nullable=True),
    sa.Column('vat_number', sa.String(length=28), nullable=True),
    sa.Column('tax_code', sa.String(length=16), nullable=True),
    sa.Column('erp_code', sa.String(length=50), nullable=True),
    sa.Column('source_file_id', sa.BigInteger(), nullable=True),
    sa.Column('source_ref', sa.String(length=100), nullable=True),
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('tenant_id', sa.BigInteger(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("vat_country ~ '^[A-Z]{2}$'", name=op.f('ck_customers_vat_country_format')),
    sa.CheckConstraint('(vat_country IS NULL) = (vat_number IS NULL)', name=op.f('ck_customers_vat_country_with_number')),
    sa.CheckConstraint('num_nonnulls(vat_number, tax_code, erp_code) >= 1', name=op.f('ck_customers_has_identifier')),
    sa.ForeignKeyConstraint(['tenant_id', 'source_file_id'], ['source_files.tenant_id', 'source_files.id'], name=op.f('fk_customers_tenant_id_source_file_id_source_files'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], name=op.f('fk_customers_tenant_id_tenants'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_customers')),
    sa.UniqueConstraint('tenant_id', 'id', name=op.f('uq_customers_tenant_id_id'))
    )
    op.create_index(op.f('ix_customers_source_file_id'), 'customers', ['source_file_id'], unique=False)
    op.create_index(op.f('ix_customers_tax_code'), 'customers', ['tax_code'], unique=False)
    op.create_index(op.f('ix_customers_tenant_id'), 'customers', ['tenant_id'], unique=False)
    op.create_index('uq_customers_tenant_erp_code', 'customers', ['tenant_id', 'erp_code'], unique=True, postgresql_where=sa.text('erp_code IS NOT NULL'))
    op.create_index('uq_customers_tenant_vat', 'customers', ['tenant_id', 'vat_country', 'vat_number'], unique=True, postgresql_where=sa.text('vat_number IS NOT NULL'))
    op.create_table('contacts',
    sa.Column('customer_id', sa.BigInteger(), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=True),
    sa.Column('email', sa.String(length=320), nullable=True),
    sa.Column('phone', sa.String(length=30), nullable=True),
    sa.Column('role', sa.String(length=20), server_default='administration', nullable=False),
    sa.Column('is_primary', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('source_file_id', sa.BigInteger(), nullable=True),
    sa.Column('source_ref', sa.String(length=100), nullable=True),
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('tenant_id', sa.BigInteger(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("email ~ '^[^@\\s]+@[^@\\s]+$'", name=op.f('ck_contacts_email_format')),
    sa.CheckConstraint("role IN ('administration', 'sales', 'other')", name=op.f('ck_contacts_role')),
    sa.CheckConstraint('num_nonnulls(email, phone) >= 1', name=op.f('ck_contacts_has_channel')),
    sa.ForeignKeyConstraint(['tenant_id', 'customer_id'], ['customers.tenant_id', 'customers.id'], name=op.f('fk_contacts_tenant_id_customer_id_customers'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['tenant_id', 'source_file_id'], ['source_files.tenant_id', 'source_files.id'], name=op.f('fk_contacts_tenant_id_source_file_id_source_files'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], name=op.f('fk_contacts_tenant_id_tenants'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_contacts')),
    sa.UniqueConstraint('tenant_id', 'id', name=op.f('uq_contacts_tenant_id_id'))
    )
    op.create_index(op.f('ix_contacts_customer_id'), 'contacts', ['customer_id'], unique=False)
    op.create_index(op.f('ix_contacts_source_file_id'), 'contacts', ['source_file_id'], unique=False)
    op.create_index(op.f('ix_contacts_tenant_id'), 'contacts', ['tenant_id'], unique=False)
    op.create_table('dunning_cases',
    sa.Column('customer_id', sa.BigInteger(), nullable=False),
    sa.Column('status', sa.String(length=10), server_default='open', nullable=False),
    sa.Column('current_level', sa.String(length=50), nullable=True),
    sa.Column('next_action', sa.String(length=50), nullable=True),
    sa.Column('next_action_on', sa.Date(), nullable=True),
    sa.Column('opened_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('outcome', sa.String(length=20), nullable=True),
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('tenant_id', sa.BigInteger(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("(status = 'closed') = (closed_at IS NOT NULL)", name=op.f('ck_dunning_cases_closed_has_timestamp')),
    sa.CheckConstraint("outcome IN ('paid', 'legal', 'written_off', 'cancelled')", name=op.f('ck_dunning_cases_outcome')),
    sa.CheckConstraint("status = 'closed' OR outcome IS NULL", name=op.f('ck_dunning_cases_outcome_only_when_closed')),
    sa.CheckConstraint("status IN ('open', 'closed')", name=op.f('ck_dunning_cases_status')),
    sa.ForeignKeyConstraint(['tenant_id', 'customer_id'], ['customers.tenant_id', 'customers.id'], name=op.f('fk_dunning_cases_tenant_id_customer_id_customers'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], name=op.f('fk_dunning_cases_tenant_id_tenants'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_dunning_cases')),
    sa.UniqueConstraint('tenant_id', 'id', name=op.f('uq_dunning_cases_tenant_id_id'))
    )
    op.create_index(op.f('ix_dunning_cases_customer_id'), 'dunning_cases', ['customer_id'], unique=False)
    op.create_index(op.f('ix_dunning_cases_next_action_on'), 'dunning_cases', ['next_action_on'], unique=False)
    op.create_index(op.f('ix_dunning_cases_tenant_id'), 'dunning_cases', ['tenant_id'], unique=False)
    op.create_index('uq_dunning_cases_open_per_customer', 'dunning_cases', ['tenant_id', 'customer_id'], unique=True, postgresql_where=sa.text("status = 'open'"))
    op.create_table('events',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('tenant_id', sa.BigInteger(), nullable=False),
    sa.Column('occurred_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('actor_type', sa.String(length=10), nullable=False),
    sa.Column('actor', sa.String(length=100), nullable=False),
    sa.Column('event_type', sa.String(length=100), nullable=False),
    sa.Column('entity_type', sa.String(length=50), nullable=True),
    sa.Column('entity_id', sa.BigInteger(), nullable=True),
    sa.Column('customer_id', sa.BigInteger(), nullable=True),
    sa.Column('reason', sa.Text(), nullable=True),
    sa.Column('payload', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'"), nullable=False),
    sa.CheckConstraint("actor_type IN ('system', 'user')", name=op.f('ck_events_actor_type')),
    sa.ForeignKeyConstraint(['tenant_id', 'customer_id'], ['customers.tenant_id', 'customers.id'], name=op.f('fk_events_tenant_id_customer_id_customers'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], name=op.f('fk_events_tenant_id_tenants'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_events'))
    )
    op.create_index(op.f('ix_events_customer_id'), 'events', ['customer_id'], unique=False)
    op.create_index('ix_events_entity', 'events', ['tenant_id', 'entity_type', 'entity_id'], unique=False)
    op.create_index(op.f('ix_events_event_type'), 'events', ['event_type'], unique=False)
    op.create_index(op.f('ix_events_occurred_at'), 'events', ['occurred_at'], unique=False)
    op.create_index(op.f('ix_events_tenant_id'), 'events', ['tenant_id'], unique=False)
    op.create_table('invoices',
    sa.Column('customer_id', sa.BigInteger(), nullable=False),
    sa.Column('document_type', sa.String(length=4), nullable=False),
    sa.Column('number', sa.String(length=20), nullable=False),
    sa.Column('issue_date', sa.Date(), nullable=False),
    sa.Column('total_amount', sa.Numeric(precision=14, scale=2), nullable=False),
    sa.Column('currency', sa.String(length=3), server_default='EUR', nullable=False),
    sa.Column('related_invoice_id', sa.BigInteger(), nullable=True),
    sa.Column('source_file_id', sa.BigInteger(), nullable=True),
    sa.Column('source_ref', sa.String(length=100), nullable=True),
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('tenant_id', sa.BigInteger(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name=op.f('ck_invoices_currency_format')),
    sa.CheckConstraint("document_type ~ '^TD[0-9]{2}$'", name=op.f('ck_invoices_document_type_format')),
    sa.CheckConstraint('related_invoice_id <> id', name=op.f('ck_invoices_not_self_related')),
    sa.ForeignKeyConstraint(['tenant_id', 'customer_id'], ['customers.tenant_id', 'customers.id'], name=op.f('fk_invoices_tenant_id_customer_id_customers'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['tenant_id', 'related_invoice_id'], ['invoices.tenant_id', 'invoices.id'], name=op.f('fk_invoices_tenant_id_related_invoice_id_invoices'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['tenant_id', 'source_file_id'], ['source_files.tenant_id', 'source_files.id'], name=op.f('fk_invoices_tenant_id_source_file_id_source_files'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], name=op.f('fk_invoices_tenant_id_tenants'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_invoices')),
    sa.UniqueConstraint('tenant_id', 'document_type', 'number', 'issue_date', name=op.f('uq_invoices_tenant_id_document_type_number_issue_date')),
    sa.UniqueConstraint('tenant_id', 'id', name=op.f('uq_invoices_tenant_id_id'))
    )
    op.create_index(op.f('ix_invoices_customer_id'), 'invoices', ['customer_id'], unique=False)
    op.create_index(op.f('ix_invoices_related_invoice_id'), 'invoices', ['related_invoice_id'], unique=False)
    op.create_index(op.f('ix_invoices_source_file_id'), 'invoices', ['source_file_id'], unique=False)
    op.create_index(op.f('ix_invoices_tenant_id'), 'invoices', ['tenant_id'], unique=False)
    op.create_table('holds',
    sa.Column('customer_id', sa.BigInteger(), nullable=False),
    sa.Column('invoice_id', sa.BigInteger(), nullable=True),
    sa.Column('reason', sa.String(length=20), nullable=False),
    sa.Column('note', sa.Text(), nullable=True),
    sa.Column('starts_on', sa.Date(), server_default=sa.text('CURRENT_DATE'), nullable=False),
    sa.Column('expires_on', sa.Date(), nullable=True),
    sa.Column('created_by', sa.String(length=100), nullable=False),
    sa.Column('released_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('released_by', sa.String(length=100), nullable=True),
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('tenant_id', sa.BigInteger(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("reason IN ('dispute', 'agreement', 'excluded', 'other')", name=op.f('ck_holds_reason')),
    sa.CheckConstraint('(released_at IS NULL) = (released_by IS NULL)', name=op.f('ck_holds_released_with_author')),
    sa.CheckConstraint('expires_on IS NULL OR expires_on >= starts_on', name=op.f('ck_holds_valid_period')),
    sa.ForeignKeyConstraint(['tenant_id', 'customer_id'], ['customers.tenant_id', 'customers.id'], name=op.f('fk_holds_tenant_id_customer_id_customers'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['tenant_id', 'invoice_id'], ['invoices.tenant_id', 'invoices.id'], name=op.f('fk_holds_tenant_id_invoice_id_invoices'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], name=op.f('fk_holds_tenant_id_tenants'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_holds')),
    sa.UniqueConstraint('tenant_id', 'id', name=op.f('uq_holds_tenant_id_id'))
    )
    op.create_index(op.f('ix_holds_customer_id'), 'holds', ['customer_id'], unique=False)
    op.create_index(op.f('ix_holds_invoice_id'), 'holds', ['invoice_id'], unique=False)
    op.create_index(op.f('ix_holds_tenant_id'), 'holds', ['tenant_id'], unique=False)
    op.create_table('installments',
    sa.Column('invoice_id', sa.BigInteger(), nullable=False),
    sa.Column('seq', sa.SmallInteger(), nullable=False),
    sa.Column('due_date', sa.Date(), nullable=True),
    sa.Column('due_date_source', sa.String(length=10), nullable=True),
    sa.Column('amount', sa.Numeric(precision=14, scale=2), nullable=False),
    sa.Column('payment_method', sa.String(length=4), nullable=True),
    sa.Column('iban', sa.String(length=34), nullable=True),
    sa.Column('source_file_id', sa.BigInteger(), nullable=True),
    sa.Column('source_ref', sa.String(length=100), nullable=True),
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('tenant_id', sa.BigInteger(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("due_date_source IN ('xml', 'terms', 'manual')", name=op.f('ck_installments_due_date_source')),
    sa.CheckConstraint("iban ~ '^[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}$'", name=op.f('ck_installments_iban_format')),
    sa.CheckConstraint("payment_method ~ '^MP[0-9]{2}$'", name=op.f('ck_installments_payment_method_format')),
    sa.CheckConstraint('(due_date IS NULL) = (due_date_source IS NULL)', name=op.f('ck_installments_due_date_with_source')),
    sa.CheckConstraint('amount > 0', name=op.f('ck_installments_amount_positive')),
    sa.CheckConstraint('seq >= 1', name=op.f('ck_installments_seq_positive')),
    sa.ForeignKeyConstraint(['tenant_id', 'invoice_id'], ['invoices.tenant_id', 'invoices.id'], name=op.f('fk_installments_tenant_id_invoice_id_invoices'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['tenant_id', 'source_file_id'], ['source_files.tenant_id', 'source_files.id'], name=op.f('fk_installments_tenant_id_source_file_id_source_files'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], name=op.f('fk_installments_tenant_id_tenants'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_installments')),
    sa.UniqueConstraint('tenant_id', 'id', name=op.f('uq_installments_tenant_id_id')),
    sa.UniqueConstraint('tenant_id', 'invoice_id', 'seq', name=op.f('uq_installments_tenant_id_invoice_id_seq'))
    )
    op.create_index(op.f('ix_installments_due_date'), 'installments', ['due_date'], unique=False)
    op.create_index(op.f('ix_installments_invoice_id'), 'installments', ['invoice_id'], unique=False)
    op.create_index(op.f('ix_installments_source_file_id'), 'installments', ['source_file_id'], unique=False)
    op.create_index(op.f('ix_installments_tenant_id'), 'installments', ['tenant_id'], unique=False)
    op.create_table('messages',
    sa.Column('customer_id', sa.BigInteger(), nullable=True),
    sa.Column('contact_id', sa.BigInteger(), nullable=True),
    sa.Column('dunning_case_id', sa.BigInteger(), nullable=True),
    sa.Column('direction', sa.String(length=10), nullable=False),
    sa.Column('channel', sa.String(length=10), server_default='email', nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('from_address', sa.String(length=320), nullable=True),
    sa.Column('to_addresses', sa.ARRAY(sa.String(length=320)), server_default=sa.text("'{}'"), nullable=False),
    sa.Column('cc_addresses', sa.ARRAY(sa.String(length=320)), server_default=sa.text("'{}'"), nullable=False),
    sa.Column('reply_to', sa.String(length=320), nullable=True),
    sa.Column('subject', sa.Text(), nullable=True),
    sa.Column('body_text', sa.Text(), nullable=True),
    sa.Column('body_html', sa.Text(), nullable=True),
    sa.Column('provider_message_id', sa.String(length=255), nullable=True),
    sa.Column('internet_message_id', sa.String(length=998), nullable=True),
    sa.Column('in_reply_to', sa.String(length=998), nullable=True),
    sa.Column('sent_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('received_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('classification', sa.String(length=40), nullable=True),
    sa.Column('classification_confidence', sa.Numeric(precision=4, scale=3), nullable=True),
    sa.Column('classification_data', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('tenant_id', sa.BigInteger(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("channel IN ('email', 'pec')", name=op.f('ck_messages_channel')),
    sa.CheckConstraint("direction IN ('outbound', 'inbound')", name=op.f('ck_messages_direction')),
    sa.CheckConstraint("status IN ('draft', 'pending_approval', 'approved', 'sent', 'delivered', 'bounced', 'failed', 'received', 'discarded')", name=op.f('ck_messages_status')),
    sa.CheckConstraint('classification_confidence BETWEEN 0 AND 1', name=op.f('ck_messages_confidence_range')),
    sa.ForeignKeyConstraint(['tenant_id', 'contact_id'], ['contacts.tenant_id', 'contacts.id'], name=op.f('fk_messages_tenant_id_contact_id_contacts'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['tenant_id', 'customer_id'], ['customers.tenant_id', 'customers.id'], name=op.f('fk_messages_tenant_id_customer_id_customers'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['tenant_id', 'dunning_case_id'], ['dunning_cases.tenant_id', 'dunning_cases.id'], name=op.f('fk_messages_tenant_id_dunning_case_id_dunning_cases'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], name=op.f('fk_messages_tenant_id_tenants'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_messages')),
    sa.UniqueConstraint('tenant_id', 'id', name=op.f('uq_messages_tenant_id_id'))
    )
    op.create_index(op.f('ix_messages_contact_id'), 'messages', ['contact_id'], unique=False)
    op.create_index(op.f('ix_messages_customer_id'), 'messages', ['customer_id'], unique=False)
    op.create_index(op.f('ix_messages_dunning_case_id'), 'messages', ['dunning_case_id'], unique=False)
    op.create_index(op.f('ix_messages_internet_message_id'), 'messages', ['internet_message_id'], unique=False)
    op.create_index(op.f('ix_messages_provider_message_id'), 'messages', ['provider_message_id'], unique=False)
    op.create_index(op.f('ix_messages_tenant_id'), 'messages', ['tenant_id'], unique=False)
    op.create_table('allocations',
    sa.Column('installment_id', sa.BigInteger(), nullable=False),
    sa.Column('bank_transaction_id', sa.BigInteger(), nullable=True),
    sa.Column('credit_note_id', sa.BigInteger(), nullable=True),
    sa.Column('amount', sa.Numeric(precision=14, scale=2), nullable=False),
    sa.Column('status', sa.String(length=10), server_default='proposed', nullable=False),
    sa.Column('method', sa.String(length=20), nullable=False),
    sa.Column('confidence', sa.Numeric(precision=4, scale=3), nullable=True),
    sa.Column('confirmed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('confirmed_by', sa.String(length=100), nullable=True),
    sa.Column('cancelled_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('cancelled_by', sa.String(length=100), nullable=True),
    sa.Column('cancel_reason', sa.Text(), nullable=True),
    sa.Column('proposed_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('tenant_id', sa.BigInteger(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("method IN ('exact', 'customer_amount', 'fuzzy', 'llm', 'manual', 'credit_note')", name=op.f('ck_allocations_method')),
    sa.CheckConstraint("status <> 'cancelled' OR (cancelled_at IS NOT NULL AND cancel_reason IS NOT NULL)", name=op.f('ck_allocations_cancelled_has_reason')),
    sa.CheckConstraint("status <> 'confirmed' OR confirmed_at IS NOT NULL", name=op.f('ck_allocations_confirmed_has_timestamp')),
    sa.CheckConstraint("status IN ('proposed', 'confirmed', 'cancelled')", name=op.f('ck_allocations_status')),
    sa.CheckConstraint('amount > 0', name=op.f('ck_allocations_amount_positive')),
    sa.CheckConstraint('confidence BETWEEN 0 AND 1', name=op.f('ck_allocations_confidence_range')),
    sa.CheckConstraint('num_nonnulls(bank_transaction_id, credit_note_id) = 1', name=op.f('ck_allocations_single_source')),
    sa.ForeignKeyConstraint(['tenant_id', 'bank_transaction_id'], ['bank_transactions.tenant_id', 'bank_transactions.id'], name=op.f('fk_allocations_tenant_id_bank_transaction_id_bank_transactions'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['tenant_id', 'credit_note_id'], ['invoices.tenant_id', 'invoices.id'], name=op.f('fk_allocations_tenant_id_credit_note_id_invoices'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['tenant_id', 'installment_id'], ['installments.tenant_id', 'installments.id'], name=op.f('fk_allocations_tenant_id_installment_id_installments'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], name=op.f('fk_allocations_tenant_id_tenants'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_allocations')),
    sa.UniqueConstraint('tenant_id', 'id', name=op.f('uq_allocations_tenant_id_id'))
    )
    op.create_index(op.f('ix_allocations_bank_transaction_id'), 'allocations', ['bank_transaction_id'], unique=False)
    op.create_index(op.f('ix_allocations_credit_note_id'), 'allocations', ['credit_note_id'], unique=False)
    op.create_index(op.f('ix_allocations_installment_id'), 'allocations', ['installment_id'], unique=False)
    op.create_index(op.f('ix_allocations_tenant_id'), 'allocations', ['tenant_id'], unique=False)
    op.create_table('promises',
    sa.Column('customer_id', sa.BigInteger(), nullable=False),
    sa.Column('dunning_case_id', sa.BigInteger(), nullable=True),
    sa.Column('message_id', sa.BigInteger(), nullable=True),
    sa.Column('promised_date', sa.Date(), nullable=False),
    sa.Column('amount', sa.Numeric(precision=14, scale=2), nullable=True),
    sa.Column('source', sa.String(length=10), nullable=False),
    sa.Column('status', sa.String(length=10), server_default='open', nullable=False),
    sa.Column('created_by', sa.String(length=100), nullable=False),
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('tenant_id', sa.BigInteger(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("source IN ('email', 'phone', 'manual')", name=op.f('ck_promises_source')),
    sa.CheckConstraint("status IN ('open', 'kept', 'broken', 'cancelled')", name=op.f('ck_promises_status')),
    sa.CheckConstraint('amount > 0', name=op.f('ck_promises_amount_positive')),
    sa.ForeignKeyConstraint(['tenant_id', 'customer_id'], ['customers.tenant_id', 'customers.id'], name=op.f('fk_promises_tenant_id_customer_id_customers'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['tenant_id', 'dunning_case_id'], ['dunning_cases.tenant_id', 'dunning_cases.id'], name=op.f('fk_promises_tenant_id_dunning_case_id_dunning_cases'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['tenant_id', 'message_id'], ['messages.tenant_id', 'messages.id'], name=op.f('fk_promises_tenant_id_message_id_messages'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], name=op.f('fk_promises_tenant_id_tenants'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_promises')),
    sa.UniqueConstraint('tenant_id', 'id', name=op.f('uq_promises_tenant_id_id'))
    )
    op.create_index(op.f('ix_promises_customer_id'), 'promises', ['customer_id'], unique=False)
    op.create_index(op.f('ix_promises_dunning_case_id'), 'promises', ['dunning_case_id'], unique=False)
    op.create_index(op.f('ix_promises_message_id'), 'promises', ['message_id'], unique=False)
    op.create_index(op.f('ix_promises_tenant_id'), 'promises', ['tenant_id'], unique=False)
    # ### end Alembic commands ###
    for statement in UPGRADE_SQL:
        op.execute(statement)


def downgrade() -> None:
    """Downgrade schema."""
    for statement in DOWNGRADE_SQL:
        op.execute(statement)
    # ### commands auto generated by Alembic - please adjust! ###
    op.drop_index(op.f('ix_promises_tenant_id'), table_name='promises')
    op.drop_index(op.f('ix_promises_message_id'), table_name='promises')
    op.drop_index(op.f('ix_promises_dunning_case_id'), table_name='promises')
    op.drop_index(op.f('ix_promises_customer_id'), table_name='promises')
    op.drop_table('promises')
    op.drop_index(op.f('ix_allocations_tenant_id'), table_name='allocations')
    op.drop_index(op.f('ix_allocations_installment_id'), table_name='allocations')
    op.drop_index(op.f('ix_allocations_credit_note_id'), table_name='allocations')
    op.drop_index(op.f('ix_allocations_bank_transaction_id'), table_name='allocations')
    op.drop_table('allocations')
    op.drop_index(op.f('ix_messages_tenant_id'), table_name='messages')
    op.drop_index(op.f('ix_messages_provider_message_id'), table_name='messages')
    op.drop_index(op.f('ix_messages_internet_message_id'), table_name='messages')
    op.drop_index(op.f('ix_messages_dunning_case_id'), table_name='messages')
    op.drop_index(op.f('ix_messages_customer_id'), table_name='messages')
    op.drop_index(op.f('ix_messages_contact_id'), table_name='messages')
    op.drop_table('messages')
    op.drop_index(op.f('ix_installments_tenant_id'), table_name='installments')
    op.drop_index(op.f('ix_installments_source_file_id'), table_name='installments')
    op.drop_index(op.f('ix_installments_invoice_id'), table_name='installments')
    op.drop_index(op.f('ix_installments_due_date'), table_name='installments')
    op.drop_table('installments')
    op.drop_index(op.f('ix_holds_tenant_id'), table_name='holds')
    op.drop_index(op.f('ix_holds_invoice_id'), table_name='holds')
    op.drop_index(op.f('ix_holds_customer_id'), table_name='holds')
    op.drop_table('holds')
    op.drop_index(op.f('ix_invoices_tenant_id'), table_name='invoices')
    op.drop_index(op.f('ix_invoices_source_file_id'), table_name='invoices')
    op.drop_index(op.f('ix_invoices_related_invoice_id'), table_name='invoices')
    op.drop_index(op.f('ix_invoices_customer_id'), table_name='invoices')
    op.drop_table('invoices')
    op.drop_index(op.f('ix_events_tenant_id'), table_name='events')
    op.drop_index(op.f('ix_events_occurred_at'), table_name='events')
    op.drop_index(op.f('ix_events_event_type'), table_name='events')
    op.drop_index('ix_events_entity', table_name='events')
    op.drop_index(op.f('ix_events_customer_id'), table_name='events')
    op.drop_table('events')
    op.drop_index('uq_dunning_cases_open_per_customer', table_name='dunning_cases', postgresql_where=sa.text("status = 'open'"))
    op.drop_index(op.f('ix_dunning_cases_tenant_id'), table_name='dunning_cases')
    op.drop_index(op.f('ix_dunning_cases_next_action_on'), table_name='dunning_cases')
    op.drop_index(op.f('ix_dunning_cases_customer_id'), table_name='dunning_cases')
    op.drop_table('dunning_cases')
    op.drop_index(op.f('ix_contacts_tenant_id'), table_name='contacts')
    op.drop_index(op.f('ix_contacts_source_file_id'), table_name='contacts')
    op.drop_index(op.f('ix_contacts_customer_id'), table_name='contacts')
    op.drop_table('contacts')
    op.drop_index('uq_customers_tenant_vat', table_name='customers', postgresql_where=sa.text('vat_number IS NOT NULL'))
    op.drop_index('uq_customers_tenant_erp_code', table_name='customers', postgresql_where=sa.text('erp_code IS NOT NULL'))
    op.drop_index(op.f('ix_customers_tenant_id'), table_name='customers')
    op.drop_index(op.f('ix_customers_tax_code'), table_name='customers')
    op.drop_index(op.f('ix_customers_source_file_id'), table_name='customers')
    op.drop_table('customers')
    op.drop_index(op.f('ix_bank_transactions_tenant_id'), table_name='bank_transactions')
    op.drop_index(op.f('ix_bank_transactions_source_file_id'), table_name='bank_transactions')
    op.drop_index(op.f('ix_bank_transactions_payer_iban'), table_name='bank_transactions')
    op.drop_index(op.f('ix_bank_transactions_booking_date'), table_name='bank_transactions')
    op.drop_table('bank_transactions')
    op.drop_index(op.f('ix_source_files_tenant_id'), table_name='source_files')
    op.drop_table('source_files')
    op.drop_table('tenants')
    # ### end Alembic commands ###
