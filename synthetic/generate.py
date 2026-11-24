"""Generatore del dataset sintetico.

    uv run python -m synthetic.generate --seed 42 --out data/synthetic/seed-42 [--small] [--force]
    uv run python -m synthetic.generate --tenant valbruna   (in data/synthetic/valbruna-seed-42)
    uv run python -m synthetic.generate --estratti camt053  (in data/synthetic/seed-42-camt053)

`--estratti camt053`: stessi dati, stessa verità, ma gli estratti conto in camt.053 (un file
XML per conto, un estratto per giorno con i saldi) invece che in CSV.

Stesso seed e stessi parametri => file identici byte per byte (vedi manifest.json).
Azienda, formati dei file e scenario vengono dal file dell'azienda (config/tenants/<slug>.yaml:
`imports`, `payment_terms`, `scheduling`, `numbering` e la sezione `synthetic`).
"""

import argparse
import hashlib
import json
import shutil
import sys
from dataclasses import asdict
from pathlib import Path
from random import Random

import yaml

from synthetic import customers as customers_mod
from synthetic import formats, hard_cases, invoices, noise
from synthetic.params import HARD_CASES, Params
from synthetic.payments import Ledger, PaymentSimulator
from synthetic.writers import camt053, csv_files, fatturapa_xml, truth

ROOT = Path(__file__).resolve().parent.parent
# 2: aggiunto scadenzario_gestionale.csv. I formati letti dal file dell'azienda (Fase 11) non
# cambiano i file di lorvani, quindi la versione resta la stessa.
GENERATOR_VERSION = "2"
MANIFEST = "manifest.json"


def load_tenant(slug: str) -> dict:
    with (ROOT / "config" / "tenants" / f"{slug}.yaml").open(encoding="utf-8") as f:
        return yaml.safe_load(f)


def _rng(seed: int, stage: str) -> Random:
    """Un generatore per fase: cambiare una fase non sposta i numeri casuali delle altre."""
    return Random(f"{seed}:{stage}")


def generate(seed: int, params: Params, out_dir: Path, statements: str = "csv") -> dict:
    tenant = load_tenant(params.tenant)

    customers = customers_mod.build_customers(_rng(seed, "customers"), params, tenant)
    docs = invoices.build_invoices(_rng(seed, "invoices"), params, customers)
    forced_notes, scenarios = hard_cases.assign_cases(
        _rng(seed, "hard_cases"), params, customers, docs
    )
    random_notes = invoices.add_random_credit_notes(_rng(seed, "credit_notes"), params, docs)
    credit_notes = forced_notes + random_notes
    all_docs = docs + credit_notes
    invoices.assign_numbers(all_docs, tenant, params)

    led = PaymentSimulator(_rng(seed, "payments"), params, tenant).run(docs, credit_notes)
    noise.add_noise(_rng(seed, "noise"), params, led)
    led.scenarios.extend(scenarios)
    _assign_refs(led)

    _write(out_dir, tenant, params, customers, docs, all_docs, led, statements)
    manifest = _manifest(seed, params, out_dir, customers, docs, credit_notes, led)
    if statements != "csv":  # il dataset CSV resta identico a prima, manifest compreso
        manifest["estratti"] = statements
    (out_dir / MANIFEST).write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return manifest


def _assign_refs(led: Ledger) -> None:
    """Ordina i movimenti per conto e data e assegna il riferimento univoco della banca."""
    keys = list(led.accounts)
    order = {id(tx): i for i, tx in enumerate(led.txs)}
    led.txs.sort(key=lambda t: (keys.index(t.account), t.booking_date, order[id(t)]))
    for n, tx in enumerate(led.txs, start=1):
        tx.ref = f"{keys.index(tx.account) + 1}{tx.booking_date:%y%m%d}{n:06d}"


def _write(out_dir, tenant, params, customers, docs, all_docs, led, statements="csv") -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    sources = formats.sources(tenant)
    if "fatturapa" in sources:
        fatturapa_xml.write_all(out_dir / formats.invoice_folder(tenant), tenant, all_docs)
    bank = formats.csv_spec(tenant, "bank_statement_csv", "")
    ibans = {a["key"]: a["iban"] for a in tenant["bank_accounts"]}
    for key in led.accounts:
        txs = [tx for tx in led.txs if tx.account == key]
        path = out_dir / formats.statement_file(tenant, key)
        if statements == "camt053":
            camt053.write_camt053(path.with_suffix(".xml"), ibans[key], txs, params.start,
                                  params.reference_date)  # fmt: skip
        else:
            csv_files.write_bank_statement(path, bank, txs)
    registry = formats.csv_spec(tenant, "customers_csv")
    csv_files.write_customers(out_dir / registry.file, registry, customers)
    schedule = formats.csv_spec(tenant, "invoices_csv")
    if schedule and "invoices_csv" in sources:
        csv_files.write_erp_schedule(out_dir / schedule.file, schedule, tenant, all_docs)
    truth.write_truth(out_dir / "verita", led, customers, docs, params.reference_date)


def _manifest(seed, params, out_dir, customers, docs, credit_notes, led) -> dict:
    files = {}
    for path in sorted(out_dir.rglob("*")):
        if path.is_file() and path.name != MANIFEST:
            rel = path.relative_to(out_dir).as_posix()
            files[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    case_counts = {case: 0 for case in HARD_CASES}
    for s in led.scenarios:
        case_counts[s.case] = case_counts.get(s.case, 0) + 1
    return {
        "generator_version": GENERATOR_VERSION,
        "seed": seed,
        "params": json.loads(json.dumps(asdict(params), default=str)),
        "reference_date": params.reference_date.isoformat(),
        "counts": {
            "clienti": len(customers),
            "fatture": len(docs),
            "note_credito": len(credit_notes),
            "rate": sum(len(d.installments) for d in docs),
            "movimenti": len(led.txs),
            "allocazioni": len(led.allocations),
        },
        "casi": case_counts,
        "files": files,
    }


def _prepare_out_dir(out_dir: Path, force: bool) -> None:
    if out_dir.exists() and any(out_dir.iterdir()):
        if not force:
            sys.exit(f"{out_dir} non è vuota: usa --force per rigenerare")
        if not (out_dir / MANIFEST).exists():
            sys.exit(f"{out_dir} non contiene {MANIFEST}: non la cancello")
        shutil.rmtree(out_dir)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Genera il dataset sintetico")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--tenant", default="lorvani", help="azienda finta (file in config)")
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--small", action="store_true", help="scenario ridotto (test)")
    parser.add_argument("--force", action="store_true", help="rigenera una cartella esistente")
    parser.add_argument("--estratti", choices=["csv", "camt053"], default="csv",
                        help="formato degli estratti conto")  # fmt: skip
    args = parser.parse_args(argv)
    params = Params.for_tenant(args.tenant, load_tenant(args.tenant), small=args.small)
    name = f"seed-{args.seed}" if args.tenant == "lorvani" else f"{args.tenant}-seed-{args.seed}"
    if args.estratti != "csv":
        name += f"-{args.estratti}"
    out_dir = args.out or ROOT / "data" / "synthetic" / name
    _prepare_out_dir(out_dir, args.force)
    manifest = generate(args.seed, params, out_dir, args.estratti)
    print(f"Dataset in {out_dir}")
    for k, v in manifest["counts"].items():
        print(f"  {k}: {v}")
    print("  casi difficili:", ", ".join(f"{k}={v}" for k, v in manifest["casi"].items()))


if __name__ == "__main__":
    main()
