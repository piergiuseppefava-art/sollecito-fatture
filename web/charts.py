"""Grafici disegnati dal codice in SVG: nessuna libreria, colori della palette.

Regole (skill dataviz): una sola serie per grafico, quindi niente legenda (il titolo la dice);
colonne al massimo 24 px con l'estremo arrotondato di 4 px e la base dritta; linea di 2 px con
area al 10%; griglia sottile e continua; etichette solo sugli assi. Ogni colonna o mese ha
un'area di passaggio più grande del segno, con i dati per il suggerimento (`data-tt-*`, letti
da `app.js` con textContent) e per la tastiera (tabindex, aria-label). Sotto ogni grafico la
tabella con gli stessi numeri (`table_view` nel modello).

I valori arrivano come Decimal o interi; si convertono in float solo per la geometria.
"""

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal

from markupsafe import Markup, escape

from web.formats import num

H = 220
LEFT, RIGHT, TOP, BOTTOM = 48, 8, 14, 28
SIZES = {"wide": 640, "half": 460, "compact": 340}  # larghezza del disegno per lo spazio


@dataclass
class Point:
    label: str  # sotto l'asse: «set 26»
    value: Decimal | int
    title: str  # nel suggerimento: «settembre 2026»
    shown: str  # valore scritto: «240.178 €»
    note: str = ""  # riga in più nel suggerimento: «fino al 07/09»
    muted: bool = False  # mese in corso: colore più chiaro


def axis_eur(v: float) -> str:
    if v == 0:
        return "0"
    if abs(v) >= 1_000_000:
        return f"{num(Decimal(str(v)) / 1_000_000, 1 if v % 1_000_000 else 0)} mln"
    if abs(v) >= 1000:
        return f"{num(Decimal(str(v)) / 1000)}k"
    return num(Decimal(str(v)))


def axis_int(v: float) -> str:
    return num(Decimal(str(round(v))))


def nice_ticks(top: float, count: int = 4) -> list[float]:
    """Valori puliti dell'asse da 0 a sopra il massimo: 0, 500k, 1 mln, 1,5 mln…"""
    if top <= 0:
        return [0.0, 1.0]
    raw = top / count
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    n = math.ceil(top / step)
    return [i * step for i in range(n + 1)]


def _y(v: float, top: float) -> float:
    return TOP + (H - TOP - BOTTOM) * (1 - v / top)


def _frame(ticks: list[float], fmt: Callable[[float], str], w: int) -> list[str]:
    parts = []
    for t in ticks:
        y = _y(t, ticks[-1])
        parts.append(f'<line class="gridline" x1="{LEFT}" x2="{w - RIGHT}" y1="{y:.1f}" '
                     f'y2="{y:.1f}"/>')  # fmt: skip
        parts.append(f'<text class="tick" x="{LEFT - 8}" y="{y + 4:.1f}" '
                     f'text-anchor="end">{escape(fmt(t))}</text>')  # fmt: skip
    return parts


def _hit(x: float, band: float, p: Point, inner: str = "") -> str:
    """Area di passaggio della colonna o del mese: dati del suggerimento e tastiera."""
    label = f"{p.title}: {p.shown}" + (f", {p.note}" if p.note else "")
    return (
        f'<g class="hit" tabindex="0" role="img" aria-label="{escape(label)}" '
        f'data-tt-title="{escape(p.title)}" data-tt-value="{escape(p.shown)}" '
        f'data-tt-note="{escape(p.note)}">{inner}'
        f'<rect class="hit-area" x="{x - band / 2:.1f}" y="{TOP}" width="{band:.1f}" '
        f'height="{H - TOP - BOTTOM}"/></g>'
    )


def _x_labels(xs: list[float], points: Sequence[Point], w: int) -> list[str]:
    fit = max(2, (w - LEFT - RIGHT) // 64)  # etichette che stanno senza toccarsi
    every = math.ceil(len(points) / fit)
    out = []
    for i, (x, p) in enumerate(zip(xs, points, strict=True)):
        if (len(points) - 1 - i) % every == 0:
            out.append(f'<text class="tick" x="{x:.1f}" y="{H - 8}" '
                       f'text-anchor="middle">{escape(p.label)}</text>')  # fmt: skip
    return out


def _svg(body: list[str], title: str, w: int, size: str) -> Markup:
    return Markup(
        f'<svg class="chart chart-{size}" viewBox="0 0 {w} {H}" role="group" '
        f'aria-label="{escape(title)}">' + "".join(body) + "</svg>"
    )


def columns(points: Sequence[Point], title: str, fmt: Callable[[float], str] = axis_eur,
            size: str = "wide", top: float | None = None) -> Markup:  # fmt: skip
    """Colonne verticali, una per periodo, dalla stessa base. `top`: massimo comune a più
    grafici da confrontare (stessa scala)."""
    if not points:
        return Markup("")
    w = SIZES[size]
    ticks = nice_ticks(max(float(p.value) for p in points) if top is None else top)
    top = ticks[-1]
    band = (w - LEFT - RIGHT) / len(points)
    bar = min(24.0, band * 0.56)
    body = _frame(ticks, fmt, w)
    xs = []
    base = _y(0, top)
    for i, p in enumerate(points):
        x = LEFT + band * (i + 0.5)
        xs.append(x)
        y = _y(float(p.value), top)
        h = base - y
        r = min(4.0, h / 2, bar / 2)
        x0 = x - bar / 2
        # estremo arrotondato in alto, base dritta
        path = (f"M{x0:.1f},{base:.1f} V{y + r:.1f} Q{x0:.1f},{y:.1f} {x0 + r:.1f},{y:.1f} "
                f"H{x0 + bar - r:.1f} Q{x0 + bar:.1f},{y:.1f} {x0 + bar:.1f},{y + r:.1f} "
                f"V{base:.1f} Z") if h > 0.5 else ""  # fmt: skip
        mark = f'<path class="bar{" is-muted" if p.muted else ""}" d="{path}"/>' if path else ""
        body.append(_hit(x, band, p, mark))
    body.append(f'<line class="axis" x1="{LEFT}" x2="{w - RIGHT}" y1="{base:.1f}" '
                f'y2="{base:.1f}"/>')  # fmt: skip
    body += _x_labels(xs, points, w)
    return _svg(body, title, w, size)


def area(points: Sequence[Point], title: str, fmt: Callable[[float], str] = axis_eur,
         size: str = "wide") -> Markup:  # fmt: skip
    """Linea con l'area sotto; sul mese indicato, linea verticale e punto."""
    if len(points) < 2:
        return columns(points, title, fmt, size)
    w = SIZES[size]
    ticks = nice_ticks(max(float(p.value) for p in points))
    top = ticks[-1]
    band = (w - LEFT - RIGHT) / len(points)
    xs = [LEFT + band * (i + 0.5) for i in range(len(points))]
    ys = [_y(float(p.value), top) for p in points]
    base = _y(0, top)
    line = " ".join(f"{'M' if i == 0 else 'L'}{x:.1f},{y:.1f}"
                    for i, (x, y) in enumerate(zip(xs, ys, strict=True)))  # fmt: skip
    body = _frame(ticks, fmt, w)
    body.append(f'<path class="area" d="{line} L{xs[-1]:.1f},{base:.1f} '
                f'L{xs[0]:.1f},{base:.1f} Z"/>')  # fmt: skip
    body.append(f'<path class="line" d="{line}"/>')
    body.append(f'<circle class="end" cx="{xs[-1]:.1f}" cy="{ys[-1]:.1f}" r="4"/>')
    for x, y, p in zip(xs, ys, points, strict=True):
        inner = (f'<line class="cross" x1="{x:.1f}" x2="{x:.1f}" y1="{TOP}" y2="{base:.1f}"/>'
                 f'<circle class="dot" cx="{x:.1f}" cy="{y:.1f}" r="4"/>')  # fmt: skip
        body.append(_hit(x, band, p, inner))
    body.append(f'<line class="axis" x1="{LEFT}" x2="{w - RIGHT}" y1="{base:.1f}" '
                f'y2="{base:.1f}"/>')  # fmt: skip
    body += _x_labels(xs, points, w)
    return _svg(body, title, w, size)


def responsive(draw: Callable[..., Markup], points: Sequence[Point], title: str,
               fmt: Callable[[float], str] = axis_eur, size: str = "wide",
               **extra) -> Markup:  # fmt: skip
    """Lo stesso grafico in due misure: quella dello spazio e quella per il telefono (il CSS
    mostra l'una o l'altra). Il testo di un SVG cresce con il disegno: così resta leggibile."""
    return (draw(points, title, fmt, size=size, **extra)
            + draw(points, title, fmt, size="compact", **extra))  # fmt: skip


def sparkline(values: Sequence[Decimal | int], width: int = 96, height: int = 32,
              label: str = "") -> Markup:  # fmt: skip
    """Andamento in piccolo nei numeri principali; il punto finale evidenziato."""
    points = [float(v) for v in values]  # solo per disegnare: nessun calcolo d'importo
    if len(points) < 2:
        return Markup("")
    lo, hi = min(points), max(points)
    span = (hi - lo) or 1.0
    pad = 4
    step = (width - 2 * pad) / (len(points) - 1)
    xy = [(pad + i * step, pad + (height - 2 * pad) * (1 - (v - lo) / span))
          for i, v in enumerate(points)]  # fmt: skip
    line = " ".join(f"{'M' if i == 0 else 'L'}{x:.1f},{y:.1f}" for i, (x, y) in enumerate(xy))
    fill = f"{line} L{xy[-1][0]:.1f},{height} L{xy[0][0]:.1f},{height} Z"
    x_end, y_end = xy[-1]
    title = f"<title>{escape(label)}</title>" if label else ""
    role = 'role="img"' if label else 'aria-hidden="true"'
    return Markup(
        f'<svg class="spark" viewBox="0 0 {width} {height}" {role}>{title}'
        f'<path d="{fill}" fill="currentColor" opacity="0.10"/>'
        f'<path d="{line}" fill="none" stroke="currentColor" stroke-width="2" '
        f'stroke-linejoin="round" stroke-linecap="round"/>'
        f'<circle cx="{x_end:.1f}" cy="{y_end:.1f}" r="3" fill="currentColor" '
        f'stroke="#fff" stroke-width="2"/></svg>'
    )
