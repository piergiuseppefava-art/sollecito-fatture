"""Guardia permanente della lettura della configurazione: per ogni file del repository il
risultato completo, e per una serie di file sbagliati il messaggio esatto (anche quale
errore si segnala per primo quando ce ne sono due). Risultati attesi in
`tests/fixtures/configurazione/`, rigenerati solo in locale (`tests/expected.py`).

Protegge la divisione di `app/config/loader.py::_parse` (terza revisione, blocco 4): il
comportamento non deve cambiare, messaggi compresi.
"""

import dataclasses
import enum
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.config import CONFIG_DIR, ConfigError, load_tenant_config
from tests.expected import UPDATE, dump, updating

ROOT = Path(__file__).resolve().parents[2]
EXPECTED = ROOT / "tests" / "fixtures" / "configurazione"
FILES = {
    "lorvani": CONFIG_DIR / "lorvani.yaml",
    "valbruna": CONFIG_DIR / "valbruna.yaml",
    "modello": ROOT / "config" / "esempi" / "modello.yaml",
}


def plain(value: Any) -> Any:
    """La configurazione letta, in JSON: tipi compresi (una tupla non diventa una lista,
    un Decimal non diventa un float), senza `raw` (è il file stesso)."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        out = {f.name: plain(getattr(value, f.name)) for f in dataclasses.fields(value)
               if f.name != "raw"}  # fmt: skip
        return {"tipo": type(value).__name__} | out
    if isinstance(value, enum.Enum):
        return f"{type(value).__name__}.{value.name}"
    if isinstance(value, bool | int | float | str) or value is None:
        return value
    if isinstance(value, tuple):
        return {"tupla": [plain(v) for v in value]}
    if isinstance(value, list):
        return [plain(v) for v in value]
    if isinstance(value, set | frozenset):
        return {"insieme": sorted(repr(v) for v in value)}
    if isinstance(value, dict):
        return {repr(k) if not isinstance(k, str) else k: plain(v) for k, v in value.items()}
    return repr(value)  # Decimal, date, time, regole delle scadenze


def compare(name: str, actual: Any) -> None:
    path = EXPECTED / f"{name}.json"
    if updating():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dump(actual), encoding="utf-8")
        return
    if not path.exists():
        pytest.fail(f"mancano i risultati attesi {path}: {UPDATE}=1 per generarli")
    expected = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(expected, dict) and isinstance(actual, dict):
        assert sorted(actual) == sorted(expected)
        for key in sorted(expected):
            assert actual[key] == expected[key], key
    assert actual == expected


@pytest.mark.parametrize("name", sorted(FILES))
def test_file_letti(name, tmp_path):
    (tmp_path / f"{name}.yaml").write_bytes(FILES[name].read_bytes())  # cache per percorso
    cfg = load_tenant_config(name, tmp_path)
    compare(f"letto-{name}", plain(cfg))


# --- file sbagliati ------------------------------------------------------------------------


def first(d: dict, key: str) -> Any:
    """Il primo elemento di una sezione-mappa (codici scelti dall'azienda)."""
    return next(iter(d[key].values()))


Mutation = Callable[[dict], Any]


class Raw(str):
    """Il contenuto intero del file al posto del modello modificato."""


# Ogni caso tocca un controllo di _parse (o delle funzioni che chiama), nell'ordine in cui
# il codice li fa; gli ultimi mettono due errori insieme: conta quale si segnala.
CASES: dict[str, Mutation] = {
    "chiave sconosciuta": lambda d: d.update(solleciti={}),
    "chiave simile": lambda d: d["dunning"].update(quiet_period=[]),
    "estratto csv colonna sconosciuta": lambda d: d["imports"]["bank_statement_csv"][
        "columns"].update(importo="Importo"),
    "livello con chiave sconosciuta": lambda d: d["dunning"]["escalation"][0].update(giorni=3),
    "società senza partita IVA": lambda d: d["company"].pop("vat_number"),
    "partita IVA sbagliata": lambda d: d["company"].update(vat_number="12345678901"),
    "conti non lista": lambda d: d.update(bank_accounts="IT00"),
    "conto senza iban": lambda d: d["bank_accounts"][0].pop("iban"),
    "iban sbagliato": lambda d: d["bank_accounts"][0].update(iban="IT00X0000000000000000000000"),
    "estratto obbligatorio non booleano": lambda d: d["bank_accounts"][0].update(
        statement_required="sì"),
    "conto senza chiave": lambda d: d["bank_accounts"][1].pop("key"),
    "conto senza banca": lambda d: d["bank_accounts"][0].pop("bank_name"),
    "clienti csv senza nome": lambda d: d["imports"]["customers_csv"]["columns"].pop(
        "legal_name"),
    "clienti csv in cartella": lambda d: d["imports"]["customers_csv"].update(file="../x.csv"),
    "contatto con ruolo sbagliato": lambda d: d["imports"]["customers_csv"]["contacts"][0]
    .update(role="capo"),
    "fatture csv senza numero": lambda d: d["imports"]["invoices_csv"]["columns"].pop("number"),
    "estratto csv senza importi": lambda d: [
        d["imports"]["bank_statement_csv"]["columns"].pop(k, None)
        for k in ("debit", "credit", "amount")],
    "file d'estratto su conto sconosciuto": lambda d: d["imports"]["bank_statement_csv"]
    .update(accounts={"*.csv": "nessuno"}),
    "fonte sconosciuta": lambda d: d["imports"].update(source="excel"),
    "fonte csv senza sezione": lambda d: (d["imports"].pop("invoices_csv"),
                                          d["imports"].update(source="invoices_csv")),
    "frequenza sconosciuta": lambda d: d["imports"].update(frequency="ogni tanto"),
    "fine mese sconosciuto": lambda d: d.setdefault("scheduling", {}).update(
        end_of_month="mai"),
    "fasce non numeriche": lambda d: d.setdefault("scheduling", {}).update(
        aging_buckets=["trenta"]),
    "fasce non crescenti": lambda d: d.setdefault("scheduling", {}).update(
        aging_buckets=[60, 30]),
    "fasce da zero": lambda d: d.setdefault("scheduling", {}).update(aging_buckets=[0, 30]),
    "in scadenza negativo": lambda d: d.setdefault("scheduling", {}).update(
        due_soon_days=-1),
    "termini senza terms": lambda d: d["payment_terms"].update(X1={"descrizione": "x"}),
    "termini non mappa": lambda d: d["payment_terms"].update(X1="30 gg"),
    "termini sbagliati": lambda d: first(d, "payment_terms").update(terms="mai"),
    "mesi esclusi sbagliati": lambda d: first(d, "payment_terms").update(
        excluded_months=[13]),
    "eccezione senza terms": lambda d: d.setdefault("payment_terms_overrides", {}).update(
        C0001={"x": 1}),
    "eccezione sbagliata": lambda d: d.setdefault("payment_terms_overrides", {}).update(
        C0002="mai"),
    "termini predefiniti sbagliati": lambda d: d.setdefault("scheduling", {}).update(
        default_terms="mai"),
    "numerazione senza anno": lambda d: d.setdefault("numbering", {}).update(invoice="{n}"),
    "numerazione note senza n": lambda d: d.setdefault("numbering", {}).update(
        credit_note="NC/{year}"),
    "ruolo con email sbagliata": lambda d: d["routing"]["roles"]["qualita"].update(
        email="qualita"),
    "instradamento a un non ruolo": lambda d: d["routing"].update(disputes=["nessuno"]),
    "ruoli non mappa": lambda d: d["routing"].update(roles=["x"]),
    "livello assegnato a un non ruolo": lambda d: d["dunning"]["escalation"][2].update(
        assign_to="legale"),
    "approvazione sconosciuta": lambda d: d["dunning"].update(approval_mode="mai"),
    "clienti esclusi non mappa": lambda d: d["dunning"].update(excluded_customers="C0001"),
    "finestra d'invio rovesciata": lambda d: d["messaging"].update(send_window="18:00-08:00"),
    "conservazione negativa": lambda d: d.setdefault("privacy", {}).update(
        messages_retention_months=-1),
    "file che non è una mappa": lambda d: Raw("- solo\n- una lista\n"),
    # (fine dei casi singoli)
    # due errori insieme: si segnala il primo nell'ordine dei controlli
    "partita IVA e fasce": lambda d: (d["company"].update(vat_number="1"),
                                      d.setdefault("scheduling", {}).update(
                                          aging_buckets=[60, 30])),
    "fonte e numerazione": lambda d: (d["imports"].update(source="excel"),
                                      d.update(numbering={"invoice": "{n}"})),
    "numerazione e approvazione": lambda d: (d.update(numbering={"invoice": "{n}"}),
                                             d["dunning"].update(approval_mode="mai")),
    "approvazione e conservazione": lambda d: (d["dunning"].update(approval_mode="mai"),
                                               d.setdefault("privacy", {}).update(
                                                   messages_retention_months=-1)),
    "routing e finestra": lambda d: (d["routing"].update(disputes=["nessuno"]),
                                     d["messaging"].update(send_window="18:00-08:00")),
}  # fmt: skip


SINGLE = list(CASES)[: list(CASES).index("file che non è una mappa")]


def outcome(mutate: Mutation, folder: Path) -> str:
    data = yaml.safe_load(FILES["lorvani"].read_text(encoding="utf-8"))
    text = mutate(data)
    folder.mkdir()
    content = text if isinstance(text, Raw) else yaml.safe_dump(data, allow_unicode=True)
    (folder / "prova.yaml").write_text(content, encoding="utf-8")
    try:
        load_tenant_config("prova", folder)
    except ConfigError as exc:
        return f"ConfigError: {exc}"
    return "accettato"


def together(mutations: list[Mutation]) -> Mutation:
    """Più errori nello stesso file; quelli che non si possono applicare dopo gli altri
    (una sezione già tolta) si saltano."""

    def mutate(d: dict) -> None:
        for m in mutations:
            try:
                m(d)
            except (KeyError, IndexError, AttributeError, TypeError):
                pass

    return mutate


def test_ordine_dei_controlli(tmp_path):
    """Per ogni caso, il file con quell'errore e tutti quelli dopo: si segnala il primo che
    il codice controlla. Se un controllo passa davanti a un altro, cambia il messaggio."""
    single = [(name, CASES[name]) for name in SINGLE]
    actual = {f"da «{name}» in poi": outcome(together([m for _, m in single[i:]]),
                                             tmp_path / str(i))
              for i, (name, _) in enumerate(single)}  # fmt: skip
    compare("ordine", actual)


def test_messaggi_dei_file_sbagliati(tmp_path):
    actual = {name: outcome(mutate, tmp_path / str(i))
              for i, (name, mutate) in enumerate(CASES.items())}  # fmt: skip
    # Ogni caso deve essere un errore: un caso accettato non proverebbe niente.
    assert [n for n, out in actual.items() if out == "accettato"] == []
    compare("errori", actual)


def test_file_stabili():
    files = sorted(EXPECTED.glob("*.json"))
    assert [f.stem for f in files] == ["errori"] + [f"letto-{n}" for n in sorted(FILES)] + [
        "ordine"
    ]
    for f in files:
        content = f.read_text(encoding="utf-8")
        assert dump(json.loads(content)) == content, f.name
