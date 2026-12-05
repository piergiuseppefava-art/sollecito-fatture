"""Flusso comune a tutti gli importatori: un file = una transazione.

- Lo stesso file (stesso sha256) non si importa due volte.
- Se il file viene rifiutato non resta nulla di parziale: si registra solo l'anomalia.
- Ogni file importato lascia un evento `file_imported` con i conteggi (nessun dato personale).
"""

import hashlib
import json
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import TenantConfig
from app.importers import archive
from app.models import Event, ImportIssue, SourceFile, Tenant
from app.models.enums import ActorType, IssueSeverity

ACTOR = "importer"


@dataclass
class Issue:
    severity: IssueSeverity
    code: str
    message: str
    source_ref: str | None = None
    entity_type: str | None = None
    entity_id: int | None = None
    customer_id: int | None = None
    details: dict[str, Any] = field(default_factory=dict)
    # Ambito dell'impronta: None = legata al file (stesso problema in un altro file =
    # un'altra anomalia); una stringa = legata a un'entità (es. "customer:12").
    scope: str | None = None


class FileRejected(Exception):
    def __init__(self, issue: Issue) -> None:
        super().__init__(issue.message)
        self.issue = issue


@dataclass
class FileResult:
    path: Path
    kind: str
    status: str  # importato | già importato | rifiutato
    counts: Counter = field(default_factory=Counter)
    issues: list[Issue] = field(default_factory=list)
    statement_until: date | None = None  # estratti conto: "aggiornato al"


Handler = Callable[
    [Session, TenantConfig, Tenant, Path, bytes, SourceFile], tuple[Counter, list[Issue]]
]


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fingerprint(issue: Issue, file_sha: str) -> str:
    parts = (
        [issue.code, issue.scope]
        if issue.scope
        else [issue.code, file_sha, issue.source_ref, issue.entity_type, issue.entity_id]
    )
    return sha256(json.dumps(parts, default=str).encode())


def record_issue(
    session: Session, tenant_id: int, source_file_id: int | None, file_sha: str, issue: Issue
) -> None:
    """Registra l'anomalia; se è già registrata (stessa impronta) non fa nulla."""
    stmt = (
        insert(ImportIssue)
        .values(
            tenant_id=tenant_id,
            source_file_id=source_file_id,
            source_ref=issue.source_ref,
            severity=issue.severity,
            code=issue.code,
            entity_type=issue.entity_type,
            entity_id=issue.entity_id,
            customer_id=issue.customer_id,
            message=issue.message,
            details=issue.details,
            fingerprint=fingerprint(issue, file_sha),
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "fingerprint"])
    )
    session.execute(stmt)


def run_file(
    session: Session,
    cfg: TenantConfig,
    tenant: Tenant,
    path: Path,
    kind: str,
    handler: Handler,
) -> FileResult:
    data = path.read_bytes()
    digest = sha256(data)
    archive.store(cfg.slug, digest, path.name, data)
    exists = session.scalar(
        select(SourceFile.id).where(SourceFile.tenant_id == tenant.id, SourceFile.sha256 == digest)
    )
    if exists:
        return FileResult(path, kind, "già importato")

    try:
        with session.begin_nested():
            source = SourceFile(
                tenant_id=tenant.id,
                kind=kind,
                filename=path.name,
                sha256=digest,
                size_bytes=len(data),
            )
            session.add(source)
            session.flush()
            counts, issues = handler(session, cfg, tenant, path, data, source)
            for issue in issues:
                record_issue(session, tenant.id, source.id, digest, issue)
            session.add(
                Event(
                    tenant_id=tenant.id,
                    actor_type=ActorType.SYSTEM,
                    actor=ACTOR,
                    event_type="file_imported",
                    entity_type="source_file",
                    entity_id=source.id,
                    payload={"kind": kind, "counts": dict(counts), "issues": len(issues)},
                )
            )
            session.flush()
    except FileRejected as rejected:
        issue = rejected.issue
        issue.details = {"file": path.name, "sha256": digest} | issue.details
        with session.begin_nested():
            record_issue(session, tenant.id, None, digest, issue)
        session.commit()
        return FileResult(path, kind, "rifiutato", issues=[issue])
    session.commit()
    return FileResult(path, kind, "importato", counts, issues)
