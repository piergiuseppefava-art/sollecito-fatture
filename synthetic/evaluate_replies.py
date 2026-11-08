"""Misura del classificatore delle risposte sulle risposte etichettate a mano (Fase 9).

uv run python -m synthetic.evaluate_replies [--insieme sviluppo|verifica|difficili|...|tutte]
    [--modello claude-haiku-5-5 --modello claude-sonnet-5-5 ...] [--effort low --effort medium]
    [--soglia 0.80] [--senza-cache]

Le risposte del modello restano in cache (data/cache/risposte/) per modello, effort,
versione del prompt e testo: rifare la misura senza cambiare nulla non costa nulla.
Il rapporto va in data/reports/risposte/.

Misure:
- accuratezza: categoria finale (dopo le regole del codice) uguale all'etichetta;
- errori critici: contestazione classificata come promessa o già pagato (devono essere 0);
- date / importi: sulle promesse, data e importo calcolati dal codice uguali all'etichetta;
- fatture, contatto: numeri di fattura e nuovo indirizzo estratti;
- automatiche: risposte che non vanno in coda manuale, e quante di queste sono sbagliate.
"""

import argparse
import json
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import yaml
from dotenv import load_dotenv

from app.replies.classifier import (
    CATEGORIES,
    ClaudeClassifier,
    Decision,
    ModelAnswer,
    cache_key,
    classify_text,
    request_payload,
)

ROOT = Path(__file__).resolve().parent.parent
SETS_DIR = Path(__file__).resolve().parent / "replies"
CACHE_DIR = ROOT / "data" / "cache" / "risposte"
REPORT_DIR = ROOT / "data" / "reports" / "risposte"

# $ per milione di token: ingresso, uscita, lettura cache (scrittura cache = 1,25 x ingresso).
PRICES = {
    "claude-haiku-5-5": (Decimal("0.10"), Decimal("0.50"), Decimal("0.01")),
    "claude-sonnet-5-5": (Decimal("2"), Decimal("10"), Decimal("0.20")),
    "claude-opus-5-5": (Decimal("4"), Decimal("20"), Decimal("0.20")),
}


@dataclass
class Example:
    id: str
    received: date
    subject: str
    text: str
    category: str
    date: date | None
    amount: Decimal | None
    invoices: list[str]
    contact: str | None
    note: str | None


def load_set(name: str) -> list[Example]:
    names = sorted(f.stem for f in SETS_DIR.glob("*.yaml")) if name == "tutte" else [name]
    out = []
    for n in names:
        for row in yaml.safe_load((SETS_DIR / f"{n}.yaml").read_text(encoding="utf-8")):
            exp = row["atteso"]
            if exp["categoria"] not in CATEGORIES:
                raise ValueError(f"{row['id']}: categoria {exp['categoria']!r}")
            out.append(
                Example(
                    id=row["id"],
                    received=row["ricevuta"],
                    subject=row.get("oggetto", ""),
                    text=row["testo"],
                    category=exp["categoria"],
                    date=exp.get("data"),
                    amount=Decimal(exp["importo"]) if exp.get("importo") else None,
                    invoices=list(exp.get("fatture") or []),
                    contact=exp.get("contatto"),
                    note=row.get("nota"),
                )
            )
    return out


class CachedClassifier:
    """Classificatore con le risposte salvate su disco (solo quelle riuscite)."""

    def __init__(self, model: str, effort: str, use_cache: bool = True, repeat: int = 0):
        self.inner = ClaudeClassifier(model, effort)
        self.model, self.effort, self.use_cache = model, effort, use_cache
        self.repeat, self.calls = repeat, 0

    def __call__(self, subject, text) -> ModelAnswer:
        key = cache_key(self.model, self.effort, request_payload(subject, text))
        path = CACHE_DIR / f"{key}{f'-r{self.repeat}' if self.repeat else ''}.json"
        if self.use_cache and path.exists():
            raw = json.loads(path.read_text())
            return ModelAnswer(raw["data"], None, raw["model"], raw["usage"], raw["seconds"])
        self.calls += 1
        answer = self.inner(subject, text)
        if answer.data is not None:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"data": answer.data, "model": answer.model,
                                        "usage": answer.usage, "seconds": answer.seconds},
                                       ensure_ascii=False))  # fmt: skip
        return answer


def invoices_match(expected: list[str], got: list[str]) -> bool:
    """Stesse fatture; un numero senza anno vale se il numero coincide."""
    if len(expected) != len(got):
        return False
    remaining = list(expected)
    for g in got:
        hit = next((e for e in remaining if e == g or ("/" not in g and e.split("/")[0] == g)),
                   None)  # fmt: skip
        if hit is None:
            return False
        remaining.remove(hit)
    return True


@dataclass
class Row:
    ex: Example
    decision: Decision
    answer: ModelAnswer


def cost(model: str, usage: dict[str, int]) -> Decimal:
    p_in, p_out, p_read = PRICES.get(model, (Decimal(0), Decimal(0), Decimal(0)))
    total = (
        usage.get("input", 0) * p_in
        + usage.get("output", 0) * p_out
        + usage.get("cache_read", 0) * p_read
        + usage.get("cache_write", 0) * p_in * Decimal("1.25")
    )
    return total / Decimal(1_000_000)


def run(examples: list[Example], model: str, effort: str, threshold: Decimal, use_cache: bool,
        repeat: int = 0, workers: int = 8) -> tuple[list[Row], CachedClassifier]:  # fmt: skip
    clf = CachedClassifier(model, effort, use_cache, repeat)

    def one(ex: Example) -> Row:
        decision, answer, _ = classify_text(clf, ex.subject, ex.text, ex.received,
                                            threshold=threshold)  # fmt: skip
        return Row(ex, decision, answer)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(one, examples)), clf


def measure(rows: list[Row], model: str) -> dict:
    n = len(rows)
    correct = [r for r in rows if r.decision.category == r.ex.category]
    critical = [r for r in rows if r.ex.category == "contestazione"
                and r.decision.category in ("promessa", "gia_pagato")]  # fmt: skip
    promises = [r for r in rows if r.ex.category == "promessa"]
    dates_ok = [r for r in promises if r.decision.promised_date == r.ex.date]
    amounts_ok = [r for r in promises if r.decision.promised_amount == r.ex.amount]
    invoices_ok = [r for r in rows if invoices_match(r.ex.invoices, r.decision.invoices)]
    contacts = [r for r in rows if r.ex.category == "contatto_errato"]
    contacts_ok = [r for r in contacts if (r.decision.new_contact or None) == r.ex.contact]
    auto = [r for r in rows if not r.decision.needs_review]
    auto_wrong = [r for r in auto if r.decision.category != r.ex.category]
    failed = [r for r in rows if r.decision.category is None]
    usage = Counter()
    for r in rows:
        usage.update(r.answer.usage)
    seconds = sorted(r.answer.seconds for r in rows if r.answer.seconds)
    return {
        "n": n,
        "accuratezza": len(correct) / n,
        "corrette": len(correct),
        "critici": len(critical),
        "date": f"{len(dates_ok)}/{len(promises)}",
        "importi": f"{len(amounts_ok)}/{len(promises)}",
        "fatture": f"{len(invoices_ok)}/{n}",
        "contatti": f"{len(contacts_ok)}/{len(contacts)}",
        "automatiche": f"{len(auto)}/{n}",
        "auto_errate": len(auto_wrong),
        "fallite": len(failed),
        "costo": cost(model, usage),
        "costo_1000": cost(model, usage) / n * 1000 if n else Decimal(0),
        "tempo_mediano": seconds[len(seconds) // 2] if seconds else 0.0,
        "token_uscita_medi": usage.get("output", 0) / n if n else 0,
    }


def confusion(rows: list[Row]) -> str:
    cats = list(CATEGORIES) + ["(nessuna)"]
    short = {c: c[:6] for c in cats}
    grid = Counter((r.ex.category, r.decision.category or "(nessuna)") for r in rows)
    lines = ["| etichetta \\ esito | " + " | ".join(short[c] for c in cats) + " |",
             "|---" * (len(cats) + 1) + "|"]  # fmt: skip
    for e in CATEGORIES:
        lines.append(f"| {e} | " + " | ".join(str(grid[(e, g)] or "") for g in cats) + " |")
    return "\n".join(lines)


def error_lines(rows: list[Row]) -> list[str]:
    out = []
    for r in rows:
        d, ex = r.decision, r.ex
        problems = []
        if d.category != ex.category:
            problems.append(f"categoria {d.category} (attesa {ex.category})")
        if ex.category == "promessa" and d.promised_date != ex.date:
            problems.append(f"data {d.promised_date} (attesa {ex.date})")
        if ex.category == "promessa" and d.promised_amount != ex.amount:
            problems.append(f"importo {d.promised_amount} (atteso {ex.amount})")
        if not invoices_match(ex.invoices, d.invoices):
            problems.append(f"fatture {d.invoices} (attese {ex.invoices})")
        if ex.category == "contatto_errato" and (d.new_contact or None) != ex.contact:
            problems.append(f"contatto {d.new_contact} (atteso {ex.contact})")
        if problems:
            frag = (r.answer.data or {}).get("data_promessa")
            extra = f"; frammento data {frag!r}" if frag else ""
            why = f" — motivi: {', '.join(d.reasons)}" if d.reasons else ""
            out.append(f"- **{ex.id}** conf. {d.confidence}: " + "; ".join(problems) + why + extra)
    return out


def main(argv: list[str] | None = None) -> None:
    load_dotenv(ROOT / ".env")
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument(
        "--insieme",
        default="sviluppo",
        help="nome di un file in synthetic/replies/ (senza .yaml), o tutte",
    )
    p.add_argument("--modello", action="append")
    p.add_argument("--effort", action="append")
    p.add_argument("--soglia", default="0.80")
    p.add_argument("--senza-cache", action="store_true")
    p.add_argument("--solo", help="id separati da virgola")
    p.add_argument(
        "--ripetizioni",
        type=int,
        default=1,
        help="ripete la misura N volte (risposte del modello diverse)",
    )
    args = p.parse_args(argv)
    models = args.modello or ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"]
    efforts = args.effort or ["low"]
    threshold = Decimal(args.soglia)
    examples = load_set(args.insieme)
    if args.solo:
        wanted = set(args.solo.split(","))
        examples = [e for e in examples if e.id in wanted]

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    report = [f"# Classificazione delle risposte — insieme {args.insieme} ({len(examples)})",
              "", f"Soglia di confidenza {threshold}. {stamp}.", ""]  # fmt: skip
    summary = []
    for model in models:
        for effort in efforts:
            for rep in range(args.ripetizioni):
                rows, clf = run(examples, model, effort, threshold, not args.senza_cache, rep)
                m = measure(rows, model)
                label = effort if args.ripetizioni == 1 else f"{effort}#{rep + 1}"
                summary.append((model, label, m, clf.calls))
                report += [f"## {model} · effort {label}", "",
                       f"Accuratezza {m['accuratezza']:.1%} ({m['corrette']}/{m['n']}), "
                       f"errori critici {m['critici']}, date {m['date']}, importi {m['importi']}, "
                       f"fatture {m['fatture']}, contatti {m['contatti']}, automatiche "
                       f"{m['automatiche']} (sbagliate {m['auto_errate']}), "
                       f"fallite {m['fallite']}.",
                       "", confusion(rows), "", *error_lines(rows), ""]  # fmt: skip

    header = (f"{'modello':<20}{'effort':<8}{'accur.':>8}{'critici':>8}{'date':>7}"
              f"{'importi':>8}{'fatture':>8}{'contatti':>9}{'autom.':>8}{'aut.err':>8}"
              f"{'fallite':>8}{'$/1000':>8}{'sec':>6}{'tok.out':>8}{'chiam.':>7}")  # fmt: skip
    print(header)
    table = ["| modello | effort | accuratezza | critici | date | importi | fatture | contatti "
             "| automatiche | aut. errate | fallite | $ ogni 1000 | sec mediani | token uscita |",
             "|---" * 14 + "|"]  # fmt: skip
    for model, effort, m, calls in summary:
        print(f"{model:<20}{effort:<8}{m['accuratezza']:>8.1%}{m['critici']:>8}{m['date']:>7}"
              f"{m['importi']:>8}{m['fatture']:>8}{m['contatti']:>9}{m['automatiche']:>8}"
              f"{m['auto_errate']:>8}{m['fallite']:>8}{m['costo_1000']:>8.2f}"
              f"{m['tempo_mediano']:>6.1f}{m['token_uscita_medi']:>8.0f}{calls:>7}")  # fmt: skip
        table.append(f"| {model} | {effort} | {m['accuratezza']:.1%} | {m['critici']} | "
                     f"{m['date']} | {m['importi']} | {m['fatture']} | {m['contatti']} | "
                     f"{m['automatiche']} | {m['auto_errate']} | {m['fallite']} | "
                     f"{m['costo_1000']:.2f} | {m['tempo_mediano']:.1f} | "
                     f"{m['token_uscita_medi']:.0f} |")  # fmt: skip
    report[4:4] = table + [""]
    path = REPORT_DIR / f"{args.insieme}-{stamp}.md"
    path.write_text("\n".join(report), encoding="utf-8")
    print(f"\nRapporto: {path.relative_to(ROOT)}")


if __name__ == "__main__":
    sys.exit(main())
