"""Importazione degli estratti conto (CSV, camt.053) in bank_transactions.

Idempotenza: la `dedup_key` è un hash del contenuto del movimento (conto, date, importo,
descrizioni, controparte, riferimento) più il numero di occorrenza tra movimenti identici
nello stesso file. Non dipende dal numero di riga: due estratti con periodi sovrapposti
non creano doppioni. La chiave è la stessa per tutti i formati.

Conto: per il CSV dal nome del file (o `--conto`), per il camt.053 dall'IBAN nel file.
Stesso conto e stessi giorni già importati in un altro formato: file rifiutato con un'anomalia
(i testi dei movimenti differiscono tra i formati e gli incassi risulterebbero doppi).

Ogni estratto ricevuto registra fino a che giorno arriva ("aggiornato al"), anche se il file
era già stato importato (un estratto senza movimenti ha lo stesso contenuto di un altro):
evento `bank_statement_covered` con il conto e la data. In quest'ordine: data indicata da
chi importa (`--al`, pagina Giornata), data del saldo finale letta dal contenuto (formati che
la contengono, come camt.053 o CBI: il CSV di oggi non la ha), data nel nome del file
(`2026-09-07` o `20260907`), ultima data contabile del file. Serve a `app/reconciliation/
bank_data.py`: senza l'estratto aggiornato non si sollecita.
"""

import fnmatch
import hashlib
import json
import re
from collections import Counter
from datetime import date
from decimal import Decimal
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import BankAccount, TenantConfig
from app.identifiers import is_valid_iban, normalize_iban
from app.importers.bank_formats import detect_format
from app.importers.bank_formats.camt053 import CamtError, read_camt053
from app.importers.common import FileRejected, FileResult, Issue, sha256
from app.importers.csv_mapping import CsvError, parse_date, parse_decimal, read_rows, value
from app.models import BankTransaction, Event, SourceFile, Tenant
from app.models.enums import ActorType, IssueSeverity, SourceKind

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


FORMAT_NAMES = {
    SourceKind.BANK_STATEMENT_CSV: "csv",
    SourceKind.BANK_STATEMENT_CAMT053: "camt.053",
    SourceKind.BANK_STATEMENT_CBI: "CBI",
}
BANK_KINDS = tuple(FORMAT_NAMES)


def other_format_overlap(
    session: Session, tenant: Tenant, iban: str, kind: str, start: date, end: date
) -> str | None:
    """Stesso conto e stessi giorni già importati da un estratto in un altro formato: i testi
    dei movimenti differiscono tra i formati, quindi gli stessi incassi risulterebbero doppi."""
    rows = session.execute(
        select(
            SourceFile.kind,
            SourceFile.filename,
            func.min(BankTransaction.booking_date),
            func.max(BankTransaction.booking_date),
        )
        .join(
            BankTransaction,
            (BankTransaction.tenant_id == SourceFile.tenant_id)
            & (BankTransaction.source_file_id == SourceFile.id),
        )
        .where(
            SourceFile.tenant_id == tenant.id,
            SourceFile.kind.in_(BANK_KINDS),
            SourceFile.kind != kind,
            BankTransaction.account_iban == iban,
        )
        .group_by(SourceFile.id, SourceFile.kind, SourceFile.filename)
    ).all()
    for other_kind, filename, first, last in rows:
        if first <= end and last >= start:
            return (
                f"{FORMAT_NAMES[other_kind]} ({filename}, dal {first:%d/%m/%Y} al {last:%d/%m/%Y})"
            )
    return None


def check_other_format(session, tenant, account: BankAccount, kind: str, days: list[date]) -> None:
    if not days:
        return
    other = other_format_overlap(session, tenant, account.iban, kind, min(days), max(days))
    if other:
        raise FileRejected(
            Issue(
                ERR,
                "estratto_in_altro_formato",
                f"conto {account.key}: gli stessi giorni sono già stati importati da un estratto "
                f"in formato {other}. Importare un solo formato per periodo: gli stessi movimenti "
                "risulterebbero doppi.",
            )
        )


def store_movement(
    session: Session,
    tenant: Tenant,
    source: SourceFile,
    account: BankAccount,
    ref: str,
    occurrences: Counter,
    *,
    booking: date,
    value_date: date | None,
    amount,
    currency: str,
    operation: str | None,
    description: str | None,
    payer_name: str | None,
    payer_iban: str | None,
    bank_reference: str | None,
    batch_reference: str | None = None,
) -> bool:
    """Salva un movimento (idempotente); True se è nuovo. Stessa chiave per tutti i formati."""
    fields = {
        "account": account.iban,
        "booking_date": booking.isoformat(),
        "value_date": value_date.isoformat() if value_date else None,
        "amount": str(amount),
        "currency": currency,
        "operation": operation,
        "description": description,
        "payer_name": payer_name,
        "payer_iban": payer_iban,
        "bank_reference": bank_reference,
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
            currency=currency,
            operation=operation,
            description=description,
            payer_name=payer_name,
            payer_iban=payer_iban,
            bank_reference=bank_reference,
            batch_reference=batch_reference,
            dedup_key=dedup_key,
            source_file_id=source.id,
            source_ref=ref,
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "dedup_key"])
        .returning(BankTransaction.id)
    )
    return session.execute(stmt).scalar() is not None


def checked_iban(raw: str | None, ref: str, issues: list[Issue]) -> str | None:
    payer_iban = normalize_iban(raw)
    if payer_iban and (len(payer_iban) > 34 or not is_valid_iban(payer_iban)):
        issues.append(
            Issue(
                WARN,
                "iban_controparte_non_valido",
                f"IBAN {payer_iban!r} non valido: non salvato",
                source_ref=ref,
            )
        )
        return None
    return payer_iban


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

        parsed = []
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
            parsed.append((ref, row, booking, value_date, amount))

        check_other_format(session, tenant, account, SourceKind.BANK_STATEMENT_CSV,
                           [p[2] for p in parsed])  # fmt: skip
        for ref, row, booking, value_date, amount in parsed:
            new = store_movement(
                session, tenant, source, account, ref, occurrences,
                booking=booking, value_date=value_date, amount=amount,
                currency=value(row, fmt, "currency") or "EUR",
                operation=value(row, fmt, "operation"),
                description=value(row, fmt, "description"),
                payer_name=value(row, fmt, "payer_name"),
                payer_iban=checked_iban(value(row, fmt, "payer_iban"), ref, issues),
                bank_reference=value(row, fmt, "bank_reference"),
            )  # fmt: skip
            counts["movimenti" if new else "movimenti già presenti"] += 1
        counts["righe"] = len(rows)
        return counts, issues

    return handle_bank_csv


def account_by_iban(cfg: TenantConfig, iban: str) -> BankAccount:
    for a in cfg.bank_accounts:
        if a.iban == iban:
            return a
    raise FileRejected(
        Issue(
            ERR,
            "conto_non_configurato",
            f"IBAN {iban} non configurato in bank_accounts: l'estratto non è dell'azienda "
            "o manca il conto nella configurazione",
        )  # fmt: skip
    )


def handle_camt053(
    session: Session,
    cfg: TenantConfig,
    tenant: Tenant,
    path: Path,
    data: bytes,
    source: SourceFile,
) -> tuple[Counter, list[Issue]]:
    """Estratto camt.053: uno o più conti, riconosciuti dall'IBAN nel file."""
    try:
        statements = read_camt053(data)
    except CamtError as exc:
        raise FileRejected(Issue(ERR, "camt_non_leggibile", str(exc))) from exc
    counts: Counter = Counter()
    issues: list[Issue] = []
    occurrences: Counter = Counter()
    accounts = [(account_by_iban(cfg, st.iban), st) for st in statements]
    for account, st in accounts:
        check_other_format(session, tenant, account, SourceKind.BANK_STATEMENT_CAMT053,
                           [e.booking_date for e in st.entries])  # fmt: skip
    for account, st in accounts:
        for i, e in enumerate(st.entries, start=1):
            ref = f"{account.key} movimento {i}" + (
                f" (operazione della distinta {e.batch_reference})" if e.batch_reference else ""
            )
            new = store_movement(
                session, tenant, source, account, ref, occurrences,
                booking=e.booking_date, value_date=e.value_date, amount=e.amount,
                currency=e.currency, operation=e.operation, description=e.description,
                payer_name=e.payer_name,
                payer_iban=checked_iban(e.payer_iban, ref, issues),
                bank_reference=e.bank_reference, batch_reference=e.batch_reference,
            )  # fmt: skip
            counts["movimenti" if new else "movimenti già presenti"] += 1
        counts["non contabilizzati"] += st.skipped
        counts["conti"] += 1
        check_balances(session, tenant, account, st, path.name, issues)
    return counts, issues


def _balance_event(session, tenant, event_type, account, payload, reason=None) -> None:
    session.add(Event(tenant_id=tenant.id, actor_type=ActorType.SYSTEM, actor="importer",
                      event_type=event_type, reason=reason,
                      payload={"conto": account.key, "iban": account.iban} | payload))  # fmt: skip


def check_balances(session: Session, tenant: Tenant, account: BankAccount, st, filename: str,
                   issues: list[Issue]) -> None:  # fmt: skip
    """Quadratura (iniziale + movimenti = finale) e continuità con l'estratto precedente dello
    stesso conto (iniziale = finale precedente). Se no: i movimenti restano importati, ma il
    conto è bloccato (`bank_statement_broken`) finché una persona non sblocca."""
    if st.opening is None or st.closing is None or st.closing_date is None:
        return
    moved = sum((e.amount for e in st.entries), Decimal("0"))
    if st.opening + moved != st.closing:
        reason = (f"saldi che non quadrano in {filename}: iniziale {st.opening} + movimenti "
                  f"{moved} = {st.opening + moved}, finale {st.closing}")  # fmt: skip
        issues.append(Issue(ERR, "saldi_non_quadrano", reason, source_ref=account.key))
        _balance_event(session, tenant, "bank_statement_broken", account,
                       {"tipo": "quadratura", "al": st.closing_date.isoformat(),
                        "file": filename}, reason)  # fmt: skip
    previous = session.scalars(
        select(Event)
        .where(
            Event.tenant_id == tenant.id,
            Event.event_type == "bank_statement_balance",
            Event.payload["iban"].astext == account.iban,
            Event.payload["data_finale"].astext < st.closing_date.isoformat(),
        )
        .order_by(Event.payload["data_finale"].astext.desc(), Event.id.desc())
        .limit(1)
    ).first()
    if previous is not None and Decimal(previous.payload["saldo_finale"]) != st.opening:
        before = date.fromisoformat(previous.payload["data_finale"])
        reason = (f"manca un estratto tra il {before:%d/%m/%Y} e il {st.closing_date:%d/%m/%Y}: "
                  f"saldo iniziale {st.opening} diverso dal finale precedente "
                  f"{previous.payload['saldo_finale']} ({filename})")  # fmt: skip
        issues.append(Issue(ERR, "saldi_non_continui", reason, source_ref=account.key))
        _balance_event(session, tenant, "bank_statement_broken", account,
                       {"tipo": "continuita", "dal": before.isoformat(),
                        "al": st.closing_date.isoformat(), "file": filename}, reason)  # fmt: skip
    _balance_event(session, tenant, "bank_statement_balance", account, {
        "saldo_iniziale": str(st.opening),
        "data_iniziale": st.opening_date.isoformat() if st.opening_date else None,
        "saldo_finale": str(st.closing), "data_finale": st.closing_date.isoformat(),
        "file": filename,
    })  # fmt: skip


# --- estratto "aggiornato al" ------------------------------------------------------------

_DATE_IN_NAME = re.compile(r"(?<!\d)(\d{4})-?(\d{2})-?(\d{2})(?!\d)")


def date_in_filename(name: str) -> date | None:
    """Ultima data valida nel nome del file: `..._2026-09-07.csv` o `..._20260907.csv`."""
    found = None
    for y, m, d in _DATE_IN_NAME.findall(Path(name).stem):
        try:
            found = date(int(y), int(m), int(d))
        except ValueError:
            continue
    return found


def statement_until(
    explicit: date | None, content: date | None, filename: str, last_booking: date | None
) -> tuple[date | None, str | None]:
    """Data fino a cui arriva l'estratto e da dove viene, nell'ordine di precedenza."""
    for candidate, origin in (
        (explicit, "indicata"),
        (content, "saldo finale del file"),
        (date_in_filename(filename), "nome del file"),
        (last_booking, "ultima data contabile"),
    ):
        if candidate is not None:
            return candidate, origin
    return None, None


def statement_dates(
    session: Session,
    cfg: TenantConfig,
    tenant: Tenant,
    path: Path,
    account_key: str | None,
    data: bytes,
    source_id: int | None,
) -> list[tuple[BankAccount, date | None, date | None]]:
    """(conto, data del saldo finale letta dal file, ultima data contabile) per ogni conto."""
    if detect_format(data) == "camt053":
        out = []
        for st in read_camt053(data):
            try:
                account = account_by_iban(cfg, st.iban)
            except FileRejected:
                continue
            last = max((e.booking_date for e in st.entries), default=None)
            out.append((account, st.closing_date or st.period_to, last))
        return out
    account = resolve_account(cfg, path.name, account_key)
    last = session.scalar(
        select(func.max(BankTransaction.booking_date)).where(
            BankTransaction.tenant_id == tenant.id, BankTransaction.source_file_id == source_id
        )
    )
    return [(account, None, last)]  # il CSV non contiene il saldo finale


def record_statement(
    session: Session,
    cfg: TenantConfig,
    tenant: Tenant,
    path: Path,
    account_key: str | None,
    explicit: date | None,
    result: FileResult,
) -> None:
    """Registra fino a quando arriva l'estratto ricevuto (anche se già importato), conto per
    conto: un evento solo se la data è nuova per quel conto (reimportare non scrive nulla)."""
    if result.status not in ("importato", "già importato"):
        return
    data = path.read_bytes()
    source_id = session.scalar(
        select(SourceFile.id).where(
            SourceFile.tenant_id == tenant.id, SourceFile.sha256 == sha256(data)
        )
    )
    try:
        dates = statement_dates(session, cfg, tenant, path, account_key, data, source_id)
    except (FileRejected, CamtError):
        return
    for account, content, last in dates:
        until, origin = statement_until(explicit, content, path.name, last)
        if until is None:
            continue
        result.statement_until = max(filter(None, (result.statement_until, until)))
        known = session.scalar(
            select(func.max(Event.payload["fino_al"].astext)).where(
                Event.tenant_id == tenant.id,
                Event.event_type == "bank_statement_covered",
                Event.payload["iban"].astext == account.iban,
            )
        )
        if known and known >= until.isoformat():
            continue  # niente di nuovo per questo conto
        session.add(
            Event(
                tenant_id=tenant.id,
                actor_type=ActorType.SYSTEM,
                actor="importer",
                event_type="bank_statement_covered",
                entity_type="source_file",
                entity_id=source_id,
                payload={"conto": account.key, "iban": account.iban,
                         "fino_al": until.isoformat(), "origine": origin, "file": path.name},
            )
        )  # fmt: skip
    session.commit()
