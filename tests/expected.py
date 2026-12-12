"""Risultati attesi salvati su file, per le guardie (elenchi, dettaglio fattura,
configurazione): JSON stabile, rigenerato solo in locale e mai in CI.

    SOLLECITO_AGGIORNA_ATTESI=1 uv run pytest <file della guardia>

Una CI che riscrive i propri risultati attesi non controllerebbe nulla: con CI=true la
rigenerazione fa fallire il test.
"""

import json
import os

import pytest

UPDATE = "SOLLECITO_AGGIORNA_ATTESI"


def updating() -> bool:
    if not os.environ.get(UPDATE):
        return False
    if os.environ.get("CI", "").lower() == "true":
        pytest.fail(f"{UPDATE} in CI: i risultati attesi si rigenerano solo in locale")
    return True


def dump(data: dict) -> str:
    """JSON stabile: chiavi ordinate, indentazione fissa, una riga per voce."""
    return json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
