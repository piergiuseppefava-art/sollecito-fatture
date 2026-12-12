"""Chiavi ammesse nel file di configurazione di un'azienda.

Una chiave scritta male (`quiet_period` invece di `quiet_periods`) verrebbe ignorata in
silenzio e l'azienda lavorerebbe con il valore predefinito: qui ogni chiave non prevista
diventa un errore, con il percorso e la chiave più simile tra quelle ammesse.

Lo schema dice solo quali chiavi esistono; i valori li controlla `loader.py`.
"""

import difflib
from typing import Any

FREE = None  # valore qualsiasi, oppure mappa con chiavi scelte dall'azienda (codici, file)

_CSV_FORMAT = {
    "file": FREE,
    "delimiter": FREE,
    "encoding": FREE,
    "date_format": FREE,
    "decimal_separator": FREE,
    "thousands_separator": FREE,
}
_LLM = {"enabled": FREE, "model": FREE, "effort": FREE, "max_calls": FREE}
_NOTICE = {"enabled": FREE, "template": FREE, "requires_approval": FREE}

CUSTOMER_COLUMNS = (
    "erp_code", "legal_name", "vat_country", "vat_number", "tax_code", "street",
    "postal_code", "city", "province", "country", "erp_payment_code", "recipient_code", "pec",
)  # fmt: skip
INVOICE_COLUMNS = (
    "document_type", "number", "issue_date", "customer_erp_code", "customer_vat_country",
    "customer_vat_number", "customer_name", "total", "installment_seq", "due_date",
    "installment_amount", "payment_method", "iban", "related_number", "related_date",
)  # fmt: skip
BANK_COLUMNS = (
    "booking_date", "value_date", "debit", "credit", "amount", "currency", "operation",
    "description", "payer_name", "payer_iban", "bank_reference",
)  # fmt: skip

SCHEMA: dict[str, Any] = {
    "company": {
        "legal_name": FREE,
        "country": FREE,
        "vat_number": FREE,
        "tax_code": FREE,
        "fiscal_regime": FREE,
        "address": {
            "street": FREE,
            "number": FREE,
            "postal_code": FREE,
            "city": FREE,
            "province": FREE,
            "country": FREE,
        },
        "rea": {
            "office": FREE,
            "number": FREE,
            "share_capital": FREE,
            "sole_shareholder": FREE,
            "liquidation": FREE,
        },
        "phone": FREE,
        "email": FREE,
    },
    "bank_accounts": [
        {"key": FREE, "bank_name": FREE, "iban": FREE, "riba": FREE, "statement_required": FREE}
    ],
    "numbering": {"invoice": FREE, "credit_note": FREE},
    "imports": {
        "source": FREE,
        "frequency": FREE,
        "fatturapa": {"folder": FREE, "due_date_max_days": FREE},
        "customers_csv": _CSV_FORMAT
        | {
            "columns": dict.fromkeys(CUSTOMER_COLUMNS),
            "contacts": [
                {"role": FREE, "primary": FREE, "name": FREE, "email": FREE, "phone": FREE}
            ],
        },
        "invoices_csv": _CSV_FORMAT
        | {
            "columns": dict.fromkeys(INVOICE_COLUMNS),
            "document_types": FREE,
            "payment_methods": FREE,
        },
        "bank_statement_csv": _CSV_FORMAT
        | {"columns": dict.fromkeys(BANK_COLUMNS), "accounts": FREE},
    },
    "payment_terms": FREE,
    "payment_terms_overrides": FREE,
    "scheduling": {
        "end_of_month": FREE,
        "holidays_subdivision": FREE,
        "aging_buckets": FREE,
        "default_terms": FREE,
        "excluded_months": FREE,
        "excluded_shift_day": FREE,
        "due_soon_days": FREE,
    },
    "reconciliation": {
        "operation_categories": [{"match": FREE, "category": FREE}],
        "riba_effect_pattern": FREE,
        "amount_tolerance": FREE,
        "name_similarity": FREE,
        "truncated_name_min_length": FREE,
        "max_combination_items": FREE,
        "refund_max_days": FREE,
        "llm": _LLM | {"max_candidates": FREE},
    },
    "dunning": {
        "approval_mode": FREE,
        "excluded_customers": FREE,
        "escalation": [
            {
                "level": FREE,
                "days_from_due": FREE,
                "days_after_previous": FREE,
                "channel": FREE,
                "template": FREE,
                "requires_approval": FREE,
                "action": FREE,
                "assign_to": FREE,
            }
        ],
        "reminder": {
            "enabled": FREE,
            "days_before_due": FREE,
            "methods": FREE,
            "channel": FREE,
            "template": FREE,
            "requires_approval": FREE,
        },
        "min_amount_eur": FREE,
        "min_installment_residual_eur": FREE,
        "send_days": FREE,
        "quiet_periods": FREE,
        "skip_holidays": FREE,
        "bank_data_lag_days": FREE,
        "partial_payment": FREE,
        "discard_retry_days": FREE,
        "riba_outcome_days": FREE,
        "thank_you": _NOTICE,
        "promise_confirmation": _NOTICE,
    },
    "messaging": {
        "from_name": FREE,
        "from_address": FREE,
        "reply_to": FREE,
        "phone": FREE,
        "payment_account": FREE,
        "languages_by_country": FREE,
        "foreign_language": FREE,
        "customer_languages": FREE,
        "cc_sales_levels": FREE,
        "occasional_from": FREE,
        "frequent_from": FREE,
        "opening_max_chars": FREE,
        "opening_llm": _LLM,
        "late_interest": FREE,
        "invoice_archive": FREE,
        "forward_replies_to": FREE,
        "inbound_authserv_id": FREE,
        "send_max_delay_days": FREE,
        "send_window": FREE,
        "volume_guard": {"factor": FREE, "window_days": FREE, "min_messages": FREE},
        "delivery": {
            "provider": FREE,
            "account": FREE,
            "live_from": FREE,
            "safeguards": FREE,
            "allowlist": FREE,
            "region": FREE,
            "configuration_set": FREE,
        },
    },
    "replies": _LLM
    | {
        "threshold": FREE,
        "threshold_external": FREE,
        "max_promise_days": FREE,
        "paid_claim_days": FREE,
        "undated_promise_days": FREE,
        "extension_days": FREE,
        "paid_claims_max": FREE,
        "repeat_window_days": FREE,
        "documents": {"template": FREE, "requires_approval": FREE},
        "forward_disputes_to": FREE,
    },
    "routing": {"roles": FREE, "disputes": FREE, "extensions": FREE},
    "privacy": {"messages_retention_months": FREE},
    # Solo per il generatore di dati finti (synthetic/): l'applicazione non la legge.
    "synthetic": FREE,
}


def unknown_keys(data: Any, schema: Any = SCHEMA, path: str = "") -> list[str]:
    """Percorsi delle chiavi non previste, con un suggerimento se ce n'è una simile."""
    if schema is FREE:
        return []
    if isinstance(schema, list):
        if not isinstance(data, list):
            return []
        out = []
        for i, item in enumerate(data):
            out += unknown_keys(item, schema[0], f"{path}[{i}]")
        return out
    if not isinstance(data, dict):
        return []
    out = []
    for key, value in data.items():
        where = f"{path}.{key}" if path else str(key)
        if key not in schema:
            similar = difflib.get_close_matches(str(key), list(schema), n=1)
            out.append(where + (f" (forse {similar[0]}?)" if similar else ""))
        else:
            out += unknown_keys(value, schema[key], where)
    return out
