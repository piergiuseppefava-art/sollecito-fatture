"""Complessità delle funzioni (ruff, regola C901, tetto 15 in pyproject.toml): le funzioni
di oggi oltre il tetto sono escluse una per una con `# noqa: C901  # motivo`. Qui si
controlla che le esclusioni siano esattamente quelle che servono: una funzione nuova
troppo complessa la ferma già ruff; una funzione semplificata deve perdere l'esclusione."""

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NOQA = re.compile(r"#\s*noqa:\s*C901\b")
EXPLAINED = re.compile(r"#\s*noqa:\s*C901\s+#\s*\S.{4,}")


def too_complex() -> set[str]:
    """Le funzioni oltre il tetto, contando anche quelle escluse."""
    out = subprocess.run(
        [sys.executable, "-m", "ruff", "check", "--select", "C901", "--ignore-noqa",
         "--output-format", "json", "--exit-zero", "."],
        cwd=ROOT, capture_output=True, text=True, check=True,
    )  # fmt: skip
    return {f"{Path(d['filename']).relative_to(ROOT)}:{d['location']['row']}"
            for d in json.loads(out.stdout)}  # fmt: skip


def excluded() -> dict[str, str]:
    found = {}
    for path in ROOT.rglob("*.py"):
        if any(part in {".venv", "node_modules", ".git"} for part in path.parts):
            continue
        if path == Path(__file__).resolve():  # qui la regola è solo descritta
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if NOQA.search(line):
                found[f"{path.relative_to(ROOT)}:{n}"] = line
    return found


def test_esclusioni_esatte():
    marks = excluded()
    assert sorted(set(marks) - too_complex()) == [], "esclusioni non più necessarie: toglierle"
    assert sorted(too_complex() - set(marks)) == [], "funzioni troppo complesse non escluse"


def test_ogni_esclusione_ha_il_motivo():
    assert [k for k, line in excluded().items() if not EXPLAINED.search(line)] == []
