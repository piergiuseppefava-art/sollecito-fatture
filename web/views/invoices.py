"""Fatture: elenco con filtri, ordinamento, pagine ed esportazione; dettaglio; importazione.

I filtri stanno nell'indirizzo della pagina (`?stato=Scaduta&ordina=ritardo...`): un elenco
filtrato si salva nei preferiti e il tasto «indietro» funziona. Le righe vengono da
`app.reporting.invoices.invoice_rows` (stato, residuo, ritardo calcolati dal codice);
qui solo filtri, ordine e formati.
"""

import csv
import io
import re
import zipfile
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlencode

from app import pipeline
from app.config import TenantConfig
from app.importers.cli import import_invoices
from app.importers.common import FileResult
from app.models import Tenant
from app.receivables.apply import update_schedule
from app.reporting.invoices import OPEN_STATUSES, STATUSES, InvoiceRow, invoice_rows
from web.context import Ctx
from web.formats import plural
from web.views import anomalies as anomalies_view

SORTS = {
    "numero": "Numero", "cliente": "Cliente", "emissione": "Emissione", "scadenza": "Scadenza",
    "importo": "Importo", "residuo": "Residuo", "ritardo": "Ritardo", "stato": "Stato",
    "sollecito": "Ultimo sollecito",
}  # fmt: skip
PER_PAGE = (25, 50, 100)
FIELDS = {"emissione": "Data di emissione", "scadenza": "Data di scadenza"}
_NUM = re.compile(r"\d+")


@lru_cache(maxsize=200_000)
def number_key(number: str) -> tuple:
    """«2005/2025» prima di «91/2026» e «91/2026» prima di «126/2026»: anno, poi numero.

    In memoria, per numero: ogni pagina ordina tutte le fatture e con 22.480 fatture
    l'espressione regolare costava ~65 ms a richiesta. Il limite tiene la cache sotto le
    poche decine di MB anche con più aziende; la chiave dipende solo dal testo del numero."""
    parts = [int(x) for x in _NUM.findall(number)]
    year = next((p for p in reversed(parts) if p > 1900), 0)
    first = parts[0] if parts else 0
    return (year, first, number)


SORT_KEYS = {
    "numero": lambda r: number_key(r.number),
    "cliente": lambda r: (r.customer_name.casefold(), number_key(r.number)),
    "emissione": lambda r: (r.issue_date, number_key(r.number)),
    "scadenza": lambda r: (r.due_date or date.max, number_key(r.number)),
    "importo": lambda r: (r.total, number_key(r.number)),
    "residuo": lambda r: (r.residual, number_key(r.number)),
    "ritardo": lambda r: (r.days_overdue, r.residual),
    "stato": lambda r: (STATUSES.index(r.status), number_key(r.number)),
    "sollecito": lambda r: (r.last_dunning_on or date.min, number_key(r.number)),
}


def _date(raw: str | None) -> date | None:
    try:
        return date.fromisoformat(raw) if raw else None
    except ValueError:
        return None


def _int(raw: str | None, default: int | None = None) -> int | None:
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


@dataclass
class Filters:
    q: str = ""
    statuses: list[str] = field(default_factory=list)
    customer_id: int | None = None
    field: str = "emissione"
    start: date | None = None
    end: date | None = None
    open_only: bool = False
    sort: str = "emissione"
    desc: bool = True
    page: int = 1
    per_page: int = 25

    @classmethod
    def parse(cls, params) -> "Filters":
        """Dai parametri dell'indirizzo; i valori sbagliati diventano quelli normali."""
        f = cls()
        f.q = (params.get("q") or "").strip()[:100]
        f.statuses = [s for s in params.getlist("stato") if s in STATUSES]
        f.customer_id = _int(params.get("cliente"))
        f.field = params.get("campo") if params.get("campo") in FIELDS else "emissione"
        f.start, f.end = _date(params.get("dal")), _date(params.get("al"))
        f.open_only = params.get("aperte") == "1"
        f.sort = params.get("ordina") if params.get("ordina") in SORTS else "emissione"
        f.desc = params.get("verso", "desc") != "asc"
        f.page = max(1, _int(params.get("pagina"), 1) or 1)
        f.per_page = _int(params.get("righe"), 25) if _int(params.get("righe")) in PER_PAGE else 25
        return f

    def params(self, **change) -> list[tuple[str, str]]:
        f = replace(self, **change)
        out: list[tuple[str, str]] = []
        if f.q:
            out.append(("q", f.q))
        out += [("stato", s) for s in f.statuses]
        if f.customer_id:
            out.append(("cliente", str(f.customer_id)))
        if f.start or f.end:
            out.append(("campo", f.field))
        if f.start:
            out.append(("dal", f.start.isoformat()))
        if f.end:
            out.append(("al", f.end.isoformat()))
        if f.open_only:
            out.append(("aperte", "1"))
        if (f.sort, f.desc) != ("emissione", True):
            out += [("ordina", f.sort), ("verso", "desc" if f.desc else "asc")]
        if f.per_page != 25:
            out.append(("righe", str(f.per_page)))
        if f.page > 1:
            out.append(("pagina", str(f.page)))
        return out

    def url(self, path: str = "/fatture", **change) -> str:
        query = urlencode(self.params(**change))
        return f"{path}?{query}" if query else path

    def sort_url(self, key: str) -> str:
        """Clic sull'intestazione: stessa colonna inverte il verso, colonna nuova parte dal
        valore più alto per importi, ritardi e date, dall'inizio dell'alfabeto per i nomi."""
        if key == self.sort:
            return self.url(sort=key, desc=not self.desc, page=1)
        return self.url(sort=key, desc=key not in ("cliente", "stato"), page=1)

    def toggle_status(self, status: str) -> str:
        chosen = [s for s in self.statuses if s != status]
        if status not in self.statuses:
            chosen.append(status)
        return self.url(statuses=[s for s in STATUSES if s in chosen], page=1)

    @property
    def active(self) -> bool:
        return bool(self.q or self.statuses or self.customer_id or self.start or self.end
                    or self.open_only)  # fmt: skip


def apply(rows: list[InvoiceRow], f: Filters, with_status: bool = True) -> list[InvoiceRow]:
    out = rows
    if f.q:
        q = f.q.casefold()
        out = [r for r in out if q in r.number.casefold() or q in r.customer_name.casefold()]
    if f.customer_id:
        out = [r for r in out if r.customer_id == f.customer_id]
    if f.start or f.end:

        def when(r: InvoiceRow) -> date | None:
            return r.issue_date if f.field == "emissione" else r.due_date

        out = [r for r in out if (d := when(r)) is not None
               and (f.start is None or d >= f.start) and (f.end is None or d <= f.end)]  # fmt: skip
    if f.open_only:
        out = [r for r in out if r.status in OPEN_STATUSES]
    if with_status and f.statuses:
        out = [r for r in out if r.status in f.statuses]
    return out


def ordered(rows: list[InvoiceRow], f: Filters) -> list[InvoiceRow]:
    """A pari merito decide l'id, nello stesso verso: l'ordine di una pagina è definito."""
    key = SORT_KEYS[f.sort]
    return sorted(rows, key=lambda r: (key(r), r.invoice_id), reverse=f.desc)


@dataclass
class Page:
    rows: list[InvoiceRow]
    total: int
    page: int
    pages: int
    first: int  # numero della prima riga mostrata (da 1)
    last: int
    window: list[int | None]  # numeri di pagina da mostrare; None = «…»


def paginate(rows: list[InvoiceRow], f: Filters) -> Page:
    total = len(rows)
    pages = max(1, -(-total // f.per_page))
    page = min(f.page, pages)
    start = (page - 1) * f.per_page
    shown = rows[start : start + f.per_page]
    wanted = sorted({1, pages, page - 1, page, page + 1} & set(range(1, pages + 1)))
    window: list[int | None] = []
    for n in wanted:
        if window and n - (window[-1] or 0) > 1:
            window.append(None)
        window.append(n)
    return Page(shown, total, page, pages, start + 1 if total else 0, start + len(shown), window)


def list_context(c: Ctx, params) -> dict:
    f = Filters.parse(params)
    rows = invoice_rows(c.db, c.cfg, c.tenant.id, c.day)
    base = apply(rows, f, with_status=False)
    counts = Counter(r.status for r in base)
    chosen = ordered(apply(base, f), f) if f.statuses else ordered(base, f)
    customers = sorted({(r.customer_id, r.customer_name) for r in rows},
                       key=lambda x: x[1].casefold())  # fmt: skip
    return {
        "f": f,
        "page": paginate(chosen, f),
        "counts": counts,
        "statuses": STATUSES,
        "sorts": SORTS,
        "fields": FIELDS,
        "per_page_options": PER_PAGE,
        "customers": customers,
        "filtered_total": sum((r.total for r in chosen), Decimal("0.00")),
        "filtered_residual": sum((r.residual for r in chosen), Decimal("0.00")),
        "all_count": len(rows),
        "anomalies": anomalies_view.open_count(c),
    }  # fmt: skip


# --- esportazione -------------------------------------------------------------------------------

HEADER = ["Numero", "Cliente", "Emissione", "Scadenza", "Importo", "Pagato", "Residuo",
          "Giorni di ritardo", "Stato", "Ultimo sollecito", "Prossima azione"]  # fmt: skip
_FORMULA = ("=", "+", "-", "@", "\t", "\r")


def cell(value) -> str:
    """Testo per il foglio di calcolo, con i numeri all'italiana; niente formule: un nome che
    comincia con «=» resta testo (i nomi arrivano dai file importati)."""
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return f"{value:.2f}".replace(".", ",")
    if isinstance(value, date):
        return value.strftime("%d/%m/%Y")
    text = str(value)
    return "'" + text if text.startswith(_FORMULA) else text


def export_csv(rows: list[InvoiceRow]) -> bytes:
    out = io.StringIO()
    w = csv.writer(out, delimiter=";", lineterminator="\r\n")
    w.writerow(HEADER)
    for r in rows:
        w.writerow([cell(v) for v in (
            r.number, r.customer_name, r.issue_date, r.due_date, r.total, r.paid, r.residual,
            r.days_overdue, r.status, r.last_dunning_on, r.next_action)])  # fmt: skip
    return ("﻿" + out.getvalue()).encode("utf-8")  # BOM: Excel riconosce l'UTF-8


def export_rows(c: Ctx, params) -> list[InvoiceRow]:
    """Le righe selezionate (`id`) o, senza selezione, tutte quelle filtrate e ordinate."""
    f = Filters.parse(params)
    rows = invoice_rows(c.db, c.cfg, c.tenant.id, c.day)
    ids = {i for i in (_int(x) for x in params.getlist("id")) if i}
    if ids:
        return ordered([r for r in rows if r.invoice_id in ids], f)
    return ordered(apply(rows, f), f)


# --- importazione -------------------------------------------------------------------------------

MAX_FILE = 20 * 1024 * 1024  # per file caricato
MAX_TOTAL = 100 * 1024 * 1024  # dopo aver aperto gli zip
MAX_FILES = 2000
ALLOWED = (".xml", ".p7m", ".csv")
_SAFE = re.compile(r"[^A-Za-z0-9._-]")


class UploadError(ValueError):
    pass


def safe_name(name: str) -> str:
    return _SAFE.sub("_", Path(name.replace("\\", "/")).name)[:120] or "file"


def unpack(files: list[tuple[str, bytes]]) -> list[tuple[str, bytes]]:
    """File caricati → file da importare: gli zip si aprono (solo XML, p7m e CSV, nessun
    percorso, limiti di dimensione e numero per non riempire il disco)."""
    out: list[tuple[str, bytes]] = []
    total = 0
    for name, data in files:
        if len(data) > MAX_FILE:
            raise UploadError(f"{safe_name(name)}: oltre 20 MB")
        if name.lower().endswith(".zip"):
            try:
                archive = zipfile.ZipFile(io.BytesIO(data))
            except zipfile.BadZipFile as exc:
                raise UploadError(f"{safe_name(name)}: zip non leggibile") from exc
            for info in archive.infolist():
                if info.is_dir() or not info.filename.lower().endswith(ALLOWED):
                    continue
                total += info.file_size
                if total > MAX_TOTAL or len(out) >= MAX_FILES:
                    raise UploadError("troppi dati nello zip: dividilo in più parti")
                with archive.open(info) as member:
                    content = member.read(MAX_FILE + 1)
                if len(content) > MAX_FILE:
                    raise UploadError(f"{safe_name(info.filename)}: oltre 20 MB")
                out.append((info.filename, content))
        elif name.lower().endswith(ALLOWED):
            total += len(data)
            out.append((name, data))
        else:
            raise UploadError(f"{safe_name(name)}: si caricano solo XML, p7m, CSV o zip")
        if total > MAX_TOTAL or len(out) > MAX_FILES:
            raise UploadError("troppi file in una volta: dividili in più caricamenti")
    if not out:
        raise UploadError("nessun file di fatture tra quelli caricati")
    return out


def save_files(cfg: TenantConfig, files: list[tuple[str, bytes]]) -> list[Path]:
    """In una cartella nuova di data/uploads/<azienda>/ (fuori da git), nomi ripuliti e unici."""
    folder = pipeline.UPLOADS / cfg.slug / f"{datetime.now():%Y%m%d-%H%M%S-%f}-fatture"
    folder.mkdir(parents=True, exist_ok=True)
    paths, used = [], set()
    for name, data in files:
        safe = safe_name(name)
        stem, n = safe, 1
        while safe.lower() in used:
            n += 1
            safe = f"{n}_{stem}"
        used.add(safe.lower())
        path = folder / safe
        path.write_bytes(data)
        paths.append(path)
    return paths


@dataclass
class ImportSummary:
    imported: int
    already: int
    rejected: int
    invoices: int
    issues: int
    files: list[FileResult]

    @property
    def text(self) -> str:
        parts = []
        if self.imported:
            parts.append(plural(self.imported, "file importato", "file importati"))
        if self.already:
            parts.append(plural(self.already, "già presente", "già presenti"))
        if self.rejected:
            parts.append(plural(self.rejected, "rifiutato", "rifiutati"))
        return ", ".join(parts) or "Nessun file"


def import_uploaded(c: Ctx, files: list[tuple[str, bytes]]) -> ImportSummary:
    paths = save_files(c.cfg, unpack(files))
    return run_import(c.db, c.cfg, c.tenant, paths)


def run_import(session, cfg: TenantConfig, tenant: Tenant, paths: list[Path]) -> ImportSummary:
    results = import_invoices(session, cfg, tenant, paths)  # idempotente: niente doppioni
    update_schedule(session, cfg, tenant)
    session.commit()
    status = Counter(r.status for r in results)
    return ImportSummary(
        imported=status["importato"], already=status["già importato"],
        rejected=status["rifiutato"],
        invoices=sum(r.counts.get("fatture", 0) for r in results),
        issues=sum(len(r.issues) for r in results), files=results,
    )  # fmt: skip
