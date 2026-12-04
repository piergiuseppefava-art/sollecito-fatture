"""Pezzi grafici della dashboard: intestazioni, riquadri dei numeri, liste, formati compatti.

Lo stile è in `style.css` (classi `sl-*`) e nel tema di `.streamlit/config.toml`.
Ogni testo passa da `html.escape`: nomi dei clienti e causali vengono da file esterni.
Il testo scritto dai clienti (email) non passa mai da qui: resta in `common.untrusted`.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from html import escape
from pathlib import Path

import streamlit as st

STYLE = Path(__file__).with_name("style.css")
MONTHS = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto",
          "settembre", "ottobre", "novembre", "dicembre"]  # fmt: skip
WEEKDAYS = ["lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato", "domenica"]
TONES = {"warn": "#F0894A", "ok": "#4CC38A", "info": "#5B7BFF", "muted": "#5E6576"}
# Dal blu degli incassi all'arancio di ciò che chiede attenzione (fasce di anzianità).
RAMP = ["#5B7BFF", "#8A7FE0", "#C783A6", "#F0894A"]


def inject_style() -> None:
    """Il foglio di stile, una volta per pagina (solo <style>: non occupa spazio)."""
    st.html(f"<style>{STYLE.read_text(encoding='utf-8')}</style>")


# --- formati --------------------------------------------------------------------------------


def num(value: Decimal | int, decimals: int = 0) -> str:
    """Numero all'italiana: 743.389 · 80,7."""
    q = Decimal(1).scaleb(-decimals)
    text = f"{Decimal(value).quantize(q, ROUND_HALF_UP):,.{decimals}f}"
    return text.replace(",", "X").replace(".", ",").replace("X", ".")


def short_eur(value: Decimal | int, word: bool = False) -> str:
    """Importo compatto: 820 € · 8.450 € · 743 mila € · 3,32 mln € (`word`: «euro»)."""
    v = Decimal(value)
    unit = "euro" if word else "€"
    thousands = (v / 1000).quantize(Decimal(1), ROUND_HALF_UP)
    if abs(thousands) >= 1000:
        return f"{num(v / 1_000_000, 2)} mln {unit}"
    if abs(v) >= 10_000:
        return f"{num(thousands)} mila {unit}"
    return f"{num(v)} {unit}"


def money(value: Decimal | int) -> tuple[str, str]:
    """Importo per un riquadro: cifra e unità (743.389 €, 3,32 mln €)."""
    v = Decimal(value)
    if abs(v) >= 1_000_000:
        return num(v / 1_000_000, 2), "mln €"
    return num(v), "€"


def long_date(day) -> str:
    return f"{WEEKDAYS[day.weekday()]} {day.day} {MONTHS[day.month - 1]} {day.year}"


def greeting(now: datetime | None = None) -> str:
    hour = (now or datetime.now()).hour
    return "Buongiorno." if hour < 13 else "Buon pomeriggio." if hour < 18 else "Buonasera."


# --- pezzi ----------------------------------------------------------------------------------


@dataclass
class Kpi:
    label: str
    value: str
    unit: str = ""
    note: str = ""
    pill: str = ""
    tone: str = ""  # "" | "warn" | "ok"
    help: str = ""


@dataclass
class Todo:
    strong: str
    text: str
    tone: str = "info"  # warn | ok | info | muted


def _two_tone(title: str, rest: str) -> str:
    return escape(title) + (f" <span>{escape(rest)}</span>" if rest else "")


def header_html(eyebrow: str, title: str, rest: str = "") -> str:
    return (f'<div class="sl-head sl-fade"><div class="sl-eyebrow">{escape(eyebrow)}</div>'
            f'<h1 class="sl-h1">{_two_tone(title, rest)}</h1></div>')  # fmt: skip


def header(eyebrow: str, title: str, rest: str = "") -> None:
    """Intestazione della pagina: «+ PAGINA · data» e titolo in due toni."""
    st.html(header_html(eyebrow, title, rest))


def need_name(c) -> None:
    """Sulle pagine con azioni: perché i bottoni sono spenti, finché manca il nome."""
    if not c.can_act:
        st.html(
            '<div class="sl-hint">Per fare le azioni scrivi il tuo nome nella barra a '
            "sinistra, in basso: ogni azione resta registrata con il tuo nome.</div>"
        )


def section_html(title: str, rest: str = "") -> str:
    return f'<h2 class="sl-h2">{_two_tone(title, rest)}</h2>'


def section(title: str, rest: str = "") -> None:
    st.html(section_html(title, rest))


def kpis_html(items: Sequence[Kpi]) -> str:
    cards = []
    for k in items:
        pill = f'<span class="sl-pill {escape(k.tone)}">{escape(k.pill)}</span>' if k.pill else ""
        unit = f"<small>{escape(k.unit)}</small>" if k.unit else ""
        note = f'<div class="sl-note">{escape(k.note)}</div>' if k.note else ""
        tip = f' title="{escape(k.help)}"' if k.help else ""
        value = f'<div class="sl-value">{escape(k.value)}{unit}</div>'
        cards.append(f'<div class="sl-card sl-kpi"{tip}><div class="sl-label">'
                     f"<span>{escape(k.label)}</span>{pill}</div>{value}{note}</div>")  # fmt: skip
    return (f'<div class="sl-grid sl-fade" style="--cols:{len(items)}">'
            f'{"".join(cards)}</div>')  # fmt: skip


def kpis(items: Sequence[Kpi]) -> None:
    """Fila di riquadri con i numeri (al posto di `st.metric`)."""
    st.html(kpis_html(items))


def todo_html(items: Sequence[Todo]) -> str:
    rows = "".join(
        f'<div><span class="sl-dot" style="background:{TONES.get(t.tone, TONES["info"])}"></span>'
        f"<span><b>{escape(t.strong)}</b> {escape(t.text)}</span></div>"
        for t in items
    )
    return f'<div class="sl-todo sl-fade" style="--cols:{len(items)}">{rows}</div>'


def todo(items: Sequence[Todo]) -> None:
    """Le cose da fare oggi, in una fila."""
    st.html(todo_html(items))


def bars_html(rows: Sequence[tuple[str, Decimal]]) -> str:
    """Barre orizzontali con l'importo a destra (anzianità dello scaduto)."""
    top = max((v for _, v in rows), default=Decimal(0))
    out = []
    for i, (label, value) in enumerate(rows):
        color = RAMP[round(i * (len(RAMP) - 1) / max(len(rows) - 1, 1))]
        width = num(value / top * 100, 1).replace(",", ".") if top > 0 else "0"
        out.append(f'<div class="sl-bar"><span class="n">{escape(label)}</span>'
                   f'<div class="track"><div class="fill" style="width:{width}%;'
                   f'background:{color}"></div></div><span class="v">{short_eur(value)}</span>'
                   "</div>")  # fmt: skip
    return f'<div class="sl-bars">{"".join(out)}</div>'


def stack_html(title: str, total: str, rows: Sequence[tuple[str, Decimal]]) -> str:
    """Una barra sola divisa per fasce (anzianità dello scaduto), con la legenda sotto."""
    colors = [RAMP[round(i * (len(RAMP) - 1) / max(len(rows) - 1, 1))] for i in range(len(rows))]
    parts = "".join(f'<i style="flex:{int(v)};background:{c}"></i>'
                    for (_, v), c in zip(rows, colors, strict=True))  # fmt: skip
    legend = "".join(f'<span><i style="background:{c}"></i>{escape(label)}<b>{short_eur(v)}</b>'
                     "</span>" for (label, v), c in zip(rows, colors, strict=True))  # fmt: skip
    return (f'<div class="sl-card sl-stack"><div class="sl-stack-head"><span>{escape(title)}'
            f'</span><span>{escape(total)}</span></div><div class="sl-stack-bar">{parts}</div>'
            f'<div class="sl-stack-legend">{legend}</div></div>')  # fmt: skip


def ranking_html(rows: Sequence[tuple[str, str, Decimal, int]]) -> str:
    """Classifica dei clienti: nome, codice, scaduto con barretta, ritardo massimo."""
    top = max((r[2] for r in rows), default=Decimal(0))
    body = []
    for name, code, amount, days in rows:
        width = num(amount / top * 100, 1).replace(",", ".") if top > 0 else "0"
        body.append(f'<tr><td>{escape(name)}<span class="code">{escape(code)}</span></td>'
                    f'<td class="r">{num(amount)} €<span class="mini"><i style="width:{width}%">'
                    f'</i></span></td><td class="r">{days} gg</td></tr>')  # fmt: skip
    return (
        '<table class="sl-rank"><thead><tr><th>Cliente</th><th class="r">Scaduto</th>'
        f'<th class="r">Ritardo max</th></tr></thead><tbody>{"".join(body)}</tbody></table>'
    )


def brand_html(demo: bool) -> str:
    tag = '<span class="sl-pill warn">DEMO</span>' if demo else ""
    return f'<div class="sl-brand"><span class="sl-mark"></span>Sollecito{tag}</div>'


def company_html(name: str) -> str:
    return f'<div class="sl-company"><small>Azienda</small><b>{escape(name)}</b></div>'


# --- passi, contatori, email, tabelle ---------------------------------------------------------

STEP_STATUS = {  # stato di un passo della Giornata: etichetta e tono
    "done": ("Fatto", "ok"),
    "todo": ("Da fare", "warn"),
    "wait": ("Dopo il passo prima", ""),
    "any": ("Quando vuoi", "info"),
}


def pill_html(text: str, tone: str = "") -> str:
    return f'<span class="sl-pill {escape(tone)}">{escape(text)}</span>'


def step_html(n: int, title: str, text: str, status: str) -> str:
    """Intestazione di un passo: numero (o spunta), titolo, stato e una riga di spiegazione."""
    label, tone = STEP_STATUS[status]
    mark = "✓" if status == "done" else str(n)
    return (f'<div class="sl-step {escape(status)}"><span class="sl-num">{mark}</span>'
            f'<div class="sl-step-body"><div class="sl-step-title"><span>{escape(title)}</span>'
            f'{pill_html(label, tone)}</div><div class="sl-step-text">{escape(text)}</div>'
            "</div></div>")  # fmt: skip


def chips_html(items: Sequence[tuple[str, str, str]]) -> str:
    """Contatori compatti: (numero, etichetta, tono)."""
    return (
        '<div class="sl-chips">'
        + "".join(
            f'<div class="sl-chip {escape(t)}"><b>{escape(v)}</b><span>{escape(label)}</span></div>'
            for v, label, t in items
        )
        + "</div>"
    )


def table_html(headers: Sequence[str], rows: Sequence[Sequence[str]], right: int = 0) -> str:
    """Tabella semplice; le ultime `right` colonne allineate a destra (importi, giorni)."""
    n = len(headers)

    def cell(tag: str, i: int, v: str) -> str:
        cls = ' class="r"' if i >= n - right else ""
        return f"<{tag}{cls}>{escape(v)}</{tag}>"

    head = "".join(cell("th", i, h) for i, h in enumerate(headers))
    body = "".join("<tr>" + "".join(cell("td", i, v) for i, v in enumerate(r)) + "</tr>"
                   for r in rows)  # fmt: skip
    return f'<table class="sl-table"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>'


def mail_html(to: str, subject: str, body: str, cc: str = "",
              attachments: Sequence[str] = ()) -> str:  # fmt: skip
    """Anteprima di un'email: destinatari, oggetto, allegati e testo (tutto come testo)."""
    cc_row = f"<div><span>Cc</span>{escape(cc)}</div>" if cc else ""
    files = "".join(f'<span class="sl-file">PDF · {escape(a)}</span>' for a in attachments)
    files_row = f'<div class="sl-files">{files}</div>' if files else ""
    return (f'<div class="sl-mail"><div class="sl-mail-head"><div><span>A</span>{escape(to)}</div>'
            f'{cc_row}<div><span>Oggetto</span><b>{escape(subject)}</b></div></div>'
            f'<div class="sl-mail-body">{escape(body)}</div>{files_row}</div>')  # fmt: skip


def item_head_html(eyebrow: str, title: str, pills: Sequence[tuple[str, str]], amount: str,
                   meta: str = "") -> str:  # fmt: skip
    """Testa di una scheda (azione da approvare, movimento): chi, stato, importo."""
    tags = "".join(pill_html(t, tone) for t, tone in pills)
    sub = f'<div class="sl-item-meta">{escape(meta)}</div>' if meta else ""
    return (f'<div class="sl-item"><div><div class="sl-eyebrow">{escape(eyebrow)}</div>'
            f'<div class="sl-item-title">{escape(title)}</div><div class="sl-tags">{tags}</div>'
            f'</div><div class="sl-item-amount">{escape(amount)}{sub}</div></div>')  # fmt: skip
