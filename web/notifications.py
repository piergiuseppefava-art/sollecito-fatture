"""Centro notifiche: le cose che aspettano una persona, dalla più urgente.

Prima ciò che ferma il lavoro (estratto non coerente, invii sospesi o interrotti, email non
consegnate), poi la giornata (estratto, incassi incerti, solleciti da preparare e approvare,
risposte), poi le anomalie dei file importati. Gli stessi conteggi della pagina Oggi.
"""

from dataclasses import dataclass

from app.reconciliation.bank_data import bank_data_status, open_blocks
from app.reporting.pending import last_engine_day, pending, stale_accounts
from app.sending.delivery import delivery_warnings
from app.sending.dispatcher import pause_reason, unverified_sends
from web.context import Ctx
from web.formats import plural


@dataclass
class Notice:
    title: str
    text: str
    href: str
    icon: str
    tone: str  # critical · warning · info


def notices(c: Ctx) -> list[Notice]:
    s, cfg, tenant, day = c.db, c.cfg, c.tenant, c.day
    out: list[Notice] = []

    if paused := pause_reason(s, tenant):
        out.append(Notice("Invii sospesi", f"{paused}. Non parte nulla finché non si riprendono.",
                          "/solleciti", "circle-x", "critical"))  # fmt: skip
    for block in open_blocks(s, tenant):
        out.append(Notice("Estratto conto non coerente",
                          f"{block.payload.get('conto', '')}: {block.reason}.",
                          "/incassi?scheda=estratti",
                          "circle-alert", "critical"))  # fmt: skip
    if n := len(unverified_sends(s, tenant)):
        out.append(Notice("Invio da verificare",
                          f"{plural(n, 'email', 'email')} con l'invio interrotto: controlla se "
                          "sono partite.", "/solleciti", "circle-alert", "critical"))  # fmt: skip
    w = delivery_warnings(s, tenant, day)
    if w.alarms or w.complaints or w.bounced:
        n = len(w.bounced) + len(w.complaints)
        out.append(Notice("Email non consegnate",
                          f"{plural(n, 'sollecito non consegnato', 'solleciti non consegnati')}"
                          " o segnalato come spam.", "/solleciti", "mail", "critical"))  # fmt: skip

    p = pending(s, cfg, tenant, day)
    late = stale_accounts(s, cfg, tenant, day)
    if late:
        names = ", ".join(f"{a.bank_name} …{a.iban[-4:]}" for a in late)
        out.append(Notice("Carica l'estratto conto di oggi", f"Mancano: {names}.",
                          "/incassi?scheda=estratti",
                          "landmark", "warning"))  # fmt: skip
    else:
        status = bank_data_status(s, cfg, tenant, day)
        if status.problem:
            out.append(Notice("Dati della banca", f"{status.problem}.", "/incassi?scheda=estratti",
                              "landmark", "critical"))  # fmt: skip
    if p.reconciliation:
        out.append(Notice(
            "Incassi da verificare",
            f"{plural(p.reconciliation, 'movimento', 'movimenti')} che il sistema non abbina "
            "da solo.", "/incassi", "wallet", "warning"))  # fmt: skip
    if last_engine_day(s, tenant) != day.isoformat():
        out.append(Notice("Prepara i solleciti di oggi",
                          "Il sistema guarda chi è in ritardo e propone il passo giusto.",
                          "/solleciti", "send", "info"))  # fmt: skip
    if p.approvals:
        out.append(Notice("Solleciti da approvare",
                          f"{plural(p.approvals, 'sollecito aspetta', 'solleciti aspettano')} "
                          "il tuo via libera.", "/solleciti", "circle-check",
                          "warning"))  # fmt: skip
    if p.replies:
        out.append(Notice("Risposte dei clienti",
                          f"{plural(p.replies, 'risposta da gestire', 'risposte da gestire')}.",
                          "/solleciti?scheda=risposte", "inbox", "warning"))  # fmt: skip
    if p.anomalies:
        out.append(Notice("Anomalie nei file importati",
                          f"{plural(p.anomalies, 'dato da verificare', 'dati da verificare')} "
                          "nelle fatture o nell'anagrafica.", "/fatture/anomalie", "triangle-alert",
                          "info"))  # fmt: skip
    return out
