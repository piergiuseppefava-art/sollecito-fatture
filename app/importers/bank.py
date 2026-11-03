"""Importazione dell'estratto conto CSV in bank_transactions.

Idempotenza: la `dedup_key` è un hash del contenuto del movimento (conto, date, importo,
descrizioni, controparte, riferimento) più il numero di occorrenza tra movimenti identici
nello stesso file. Non dipende dal numero di riga: due estratti con periodi sovrapposti
non creano doppioni.
"""

import fnmatch
import hashlib
import json
from collections import Counter
from pathlib import Path

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import BankAccount, TenantConfig
from app.identifiers import is_valid_iban, normalize_iban
from app.importers.common import FileRejected, Issue
from app.importers.csv_mapping import CsvError, parse_date, parse_decimal, read_rows, value
from app.models import BankTransaction, SourceFile, Tenant
from app.models.enums import IssueSeverity

WARN, ERR = IssueSeverity.WARNING, IssueSeverity.ERROR


def resolve_account(cfg: TenantConfig, filename: str, account_key: str | None) -> BankAccount:
    if account_key:
        return cfg.account(account_key)
    matches = {
        key for pattern, key in cfg.bank_file_accounts.items() if fnmatch.fnmatch(filename, pattern)
    }
    if len(matches) != 1:
        raise FileRejected(
            Issue(
                ERR,
                "conto_non_riconosciuto",
                f"non so a quale conto appartiene {filename}: indicarlo con --conto "
                "o aggiungere uno schema in imports.bank_statement_csv.accounts",
            )
        )
    return cfg.account(matches.pop())


def make_handler(account_key: str | None = None):
    def handle_bank_csv(
        session: Session,
        cfg: TenantConfig,
        tenant: Tenant,
        path: Path,
        data: bytes,
        source: SourceFile,
    ) -> tuple[Counter, list[Issue]]:
        fmt = cfg.bank_csv
        if fmt is None:
            raise FileRejected(
                Issue(ERR, "configurazione_mancante", "imports.bank_statement_csv non configurato")
            )
        account = resolve_account(cfg, path.name, account_key)
        counts: Counter = Counter()
        issues: list[Issue] = []
        occurrences: Counter = Counter()
        try:
            rows = list(read_rows(path, fmt))
        except CsvError as exc:
            raise FileRejected(Issue(ERR, "csv_non_leggibile", str(exc))) from exc

        for line, row in rows:
            ref = f"riga {line}"
            try:
                booking = parse_date(value(row, fmt, "booking_date"), fmt)
                value_date = parse_date(value(row, fmt, "value_date"), fmt)
                if "amount" in fmt.columns:
                    amount = parse_decimal(value(row, fmt, "amount"), fmt)
                else:
                    debit = parse_decimal(value(row, fmt, "debit"), fmt)
                    credit = parse_decimal(value(row, fmt, "credit"), fmt)
                    if (debit is None) == (credit is None):
                        raise CsvError("serve un importo in Dare oppure in Avere")
                    amount = credit if credit is not None else -debit
            except CsvError as exc:
                issues.append(
                    Issue(ERR, "movimento_non_leggibile", f"{exc}: riga saltata", source_ref=ref)
                )
                counts["righe saltate"] += 1
                continue
            if booking is None or not amount:
                issues.append(
                    Issue(
                        ERR,
                        "movimento_incompleto",
                        "data o importo mancante: riga saltata",
                        source_ref=ref,
                    )
                )
                counts["righe saltate"] += 1
                continue

            payer_iban = normalize_iban(value(row, fmt, "payer_iban"))
            if payer_iban and (len(payer_iban) > 34 or not is_valid_iban(payer_iban)):
                issues.append(
                    Issue(
                        WARN,
                        "iban_controparte_non_valido",
                        f"IBAN {payer_iban!r} non valido: non salvato",
                        source_ref=ref,
                    )
                )
                payer_iban = None
            fields = {
                "account": account.iban,
                "booking_date": booking.isoformat(),
                "value_date": value_date.isoformat() if value_date else None,
                "amount": str(amount),
                "currency": value(row, fmt, "currency") or "EUR",
                "operation": value(row, fmt, "operation"),
                "description": value(row, fmt, "description"),
                "payer_name": value(row, fmt, "payer_name"),
                "payer_iban": payer_iban,
                "bank_reference": value(row, fmt, "bank_reference"),
            }
            content = json.dumps(fields, sort_keys=True)
            occurrences[content] += 1
            dedup_key = hashlib.sha256(f"{content}#{occurrences[content]}".encode()).hexdigest()
            stmt = (
                insert(BankTransaction)
                .values(
                    tenant_id=tenant.id,
                    account_iban=account.iban,
                    booking_date=booking,
                    value_date=value_date,
                    amount=amount,
                    currency=fields["currency"],
                    operation=fields["operation"],
                    description=fields["description"],
                    payer_name=fields["payer_name"],
                    payer_iban=payer_iban,
                    bank_reference=fields["bank_reference"],
                    dedup_key=dedup_key,
                    source_file_id=source.id,
                    source_ref=ref,
                )
                .on_conflict_do_nothing(index_elements=["tenant_id", "dedup_key"])
                .returning(BankTransaction.id)
            )
            if session.execute(stmt).scalar() is None:
                counts["movimenti già presenti"] += 1
            else:
                counts["movimenti"] += 1
        counts["righe"] = len(rows)
        return counts, issues

    return handle_bank_csv
