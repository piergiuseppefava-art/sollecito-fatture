"""Grafici disegnati dal codice in SVG: nessuna libreria, colori della palette.

I valori arrivano come Decimal o interi; le coordinate sono solo geometria del disegno.
"""

from collections.abc import Sequence
from decimal import Decimal

from markupsafe import Markup


def sparkline(values: Sequence[Decimal | int], width: int = 96, height: int = 32,
              label: str = "") -> Markup:  # fmt: skip
    """Linea dell'andamento con l'area sotto, sfumata; il punto finale evidenziato."""
    points = [float(v) for v in values]  # solo per disegnare: nessun calcolo d'importo
    if len(points) < 2:
        return Markup("")
    lo, hi = min(points), max(points)
    span = (hi - lo) or 1.0
    pad = 3
    step = (width - 2 * pad) / (len(points) - 1)
    xy = [(pad + i * step, pad + (height - 2 * pad) * (1 - (v - lo) / span))
          for i, v in enumerate(points)]  # fmt: skip
    line = " ".join(f"{'M' if i == 0 else 'L'}{x:.1f},{y:.1f}" for i, (x, y) in enumerate(xy))
    area = f"{line} L{xy[-1][0]:.1f},{height} L{xy[0][0]:.1f},{height} Z"
    x_end, y_end = xy[-1]
    title = f"<title>{Markup.escape(label)}</title>" if label else ""
    role = 'role="img"' if label else 'aria-hidden="true"'
    return Markup(
        f'<svg class="spark" viewBox="0 0 {width} {height}" {role} preserveAspectRatio="none">'
        f"{title}"
        f'<path d="{area}" fill="currentColor" opacity="0.10"/>'
        f'<path d="{line}" fill="none" stroke="currentColor" stroke-width="1.75" '
        f'stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke"/>'
        f'<circle cx="{x_end:.1f}" cy="{y_end:.1f}" r="2.5" fill="currentColor"/></svg>'
    )
