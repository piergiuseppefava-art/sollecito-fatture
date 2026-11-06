"""Modelli dei messaggi: config/templates/<lingua>.yaml più le voci sostituite dall'azienda.

Le voci dell'azienda (config/tenants/<slug>/templates/<lingua>.yaml) sostituiscono quelle
predefinite chiave per chiave, a qualunque profondità.
"""

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from functools import cache
from pathlib import Path
from string import Template
from typing import Any

import yaml

from app.config import CONFIG_DIR, ConfigError

DEFAULT_DIR = CONFIG_DIR.parent / "templates"
CLASSES = ("buon_pagatore", "ritardi_occasionali", "ritardi_frequenti")


def _merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


@dataclass(frozen=True)
class Language:
    code: str
    data: dict[str, Any]

    # --- formati -------------------------------------------------------------------------

    def amount(self, value: Decimal) -> str:
        fmt = self.data["format"]
        q = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return fmt["currency"].format(amount=("-" if q < 0 else "") + self.number(q))

    def number(self, value: Decimal) -> str:
        """Solo la cifra, senza valuta (per riconoscerla nel testo)."""
        fmt = self.data["format"]
        q = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        whole, frac = f"{abs(q):.2f}".split(".")
        groups = []
        while whole:
            groups.insert(0, whole[-3:])
            whole = whole[:-3]
        return fmt["thousands_separator"].join(groups) + fmt["decimal_separator"] + frac

    def date(self, value: date) -> str:
        return value.strftime(self.data["format"]["date"])

    # --- testi ---------------------------------------------------------------------------

    def common(self, key: str) -> Any:
        return self.data["common"][key]

    def template(self, name: str) -> dict[str, Any]:
        try:
            return self.data["templates"][name]
        except KeyError as exc:
            raise ConfigError(f"modello {name!r} mancante per la lingua {self.code}") from exc

    def fixed_opening(self, name: str, customer_class: str) -> str:
        opening = self.template(name).get("opening") or {}
        if isinstance(opening, str):
            return opening
        return str(opening.get(customer_class) or opening.get("default") or "")

    @property
    def forbidden_words(self) -> tuple[str, ...]:
        return tuple(str(w).lower() for w in self.data.get("forbidden_words") or ())


def render(text: str, values: dict[str, str]) -> str:
    """Sostituisce i segnaposti; un segnaposto senza valore è un errore, non testo vuoto."""
    try:
        return Template(text).substitute(values)
    except (KeyError, ValueError) as exc:
        raise ConfigError(f"segnaposto non valido o mancante nel modello: {exc}") from exc


@cache
def load_language(slug: str, code: str, config_dir: Path = CONFIG_DIR) -> Language:
    base_path = DEFAULT_DIR / f"{code}.yaml"
    if not base_path.exists():
        raise ConfigError(f"lingua {code!r} senza modelli ({base_path})")
    data = yaml.safe_load(base_path.read_text(encoding="utf-8")) or {}
    override = config_dir / slug / "templates" / f"{code}.yaml"
    if override.exists():
        data = _merge(data, yaml.safe_load(override.read_text(encoding="utf-8")) or {})
    for key in ("format", "common", "templates"):
        if key not in data:
            raise ConfigError(f"{base_path.name}: manca la sezione {key}")
    return Language(code, data)
