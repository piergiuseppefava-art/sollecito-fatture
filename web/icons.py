"""Icone Lucide (ISC) disegnate dentro la pagina come SVG: prendono il colore del testo.

I tracciati di tutte le icone sono in `static/vendor/lucide-<versione>-icon-nodes.json`
(dal pacchetto `lucide-static`): nessuna richiesta a servizi esterni.
"""

import json
from functools import cache
from html import escape
from pathlib import Path

from markupsafe import Markup

NODES = Path(__file__).parent / "static" / "vendor" / "lucide-1.88.0-icon-nodes.json"


@cache
def _nodes() -> dict[str, list]:
    return json.loads(NODES.read_text(encoding="utf-8"))


def icon(name: str, size: int = 18, cls: str = "", stroke: float = 1.75) -> Markup:
    """`{{ icon("bell") }}`: icona decorativa (aria-hidden), il testo accanto la spiega."""
    try:
        nodes = _nodes()[name]
    except KeyError:
        raise KeyError(f"icona Lucide sconosciuta: {name}") from None
    parts = []
    for tag, attrs in nodes:
        attr = " ".join(f'{k}="{escape(str(v))}"' for k, v in attrs.items() if k != "key")
        parts.append(f"<{tag} {attr}/>")
    return Markup(
        f'<svg class="ic {escape(cls)}" xmlns="http://www.w3.org/2000/svg" width="{size}" '
        f'height="{size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        f'stroke-width="{stroke}" stroke-linecap="round" stroke-linejoin="round" '
        f'aria-hidden="true" focusable="false">{"".join(parts)}</svg>'
    )
