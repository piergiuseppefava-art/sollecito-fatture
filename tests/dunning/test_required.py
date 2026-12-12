"""`required`: un campo facoltativo nel database che in quel punto c'è sempre. Se manca,
errore chiaro: mai un valore di ripiego che farebbe calcolare una data sbagliata."""

import pytest

from app.dunning.engine import required


def test_restituisce_il_valore():
    assert required(0, "giorni") == 0  # 0 non è «mancante»
    assert required("C0001", "codice") == "C0001"


def test_valore_mancante_e_un_errore_con_il_nome_del_campo():
    with pytest.raises(RuntimeError, match="scadenza: valore mancante"):
        required(None, "scadenza")
