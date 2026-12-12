"""Un `type: ignore` spegne il controllo dei tipi su una riga: si accetta solo con il codice
dell'errore e un commento che spiega perché (`# type: ignore[codice]  # motivo`)."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FOLDERS = ("app", "web", "scripts", "synthetic", "tests")
IGNORE = re.compile(r"type:\s*ignore")
EXPLAINED = re.compile(r"#\s*type:\s*ignore\[[a-z-]+(?:,\s*[a-z-]+)*\]\s+#\s*\S.{4,}")


def unexplained(text: str) -> list[int]:
    return [n for n, line in enumerate(text.splitlines(), 1)
            if IGNORE.search(line) and not EXPLAINED.search(line)]  # fmt: skip


def test_il_controllo_riconosce_le_righe_senza_motivo():
    assert unexplained("x = f()  # type: ignore\n") == [1]
    assert unexplained("x = f()  # type: ignore[arg-type]\n") == [1]
    assert unexplained("x = f()  # type: ignore[arg-type]  # la libreria non ha i tipi\n") == []


def test_ogni_type_ignore_ha_codice_e_motivo():
    found = []
    for folder in FOLDERS:
        for path in (ROOT / folder).rglob("*.py"):
            if path.name == "test_type_ignores.py":
                continue
            found += [f"{path.relative_to(ROOT)}:{n}" for n in unexplained(path.read_text())]
    assert found == []
