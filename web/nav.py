"""Voci della barra laterale, in gruppi. Ogni pagina dichiara la sua voce con `slug`."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Item:
    slug: str
    label: str
    href: str
    icon: str
    hint: str  # cosa ci sarà (pagine non ancora pronte) o a cosa serve


GROUPS: list[tuple[str | None, list[Item]]] = [
    (None, [
        Item("dashboard", "Dashboard", "/", "layout-dashboard",
             "Quanto resta da incassare, chi richiede attenzione e cosa fare oggi."),
    ]),
    ("Gestione", [
        Item("fatture", "Fatture", "/fatture", "file-text",
             "Tutte le fatture emesse con residuo, ritardo, stato e ultimo sollecito."),
        Item("scadenzario", "Scadenzario", "/scadenzario", "calendar-days",
             "Le scadenze in calendario e in lista: imminenti, superate, in attesa."),
        Item("solleciti", "Solleciti", "/solleciti", "send",
             "Solleciti da approvare, inviati e in programma, con le risposte dei clienti."),
        Item("clienti", "Clienti", "/clienti", "users",
             "La situazione di ogni cliente: fatture, pagamenti, solleciti, promesse."),
        Item("incassi", "Incassi", "/incassi", "landmark",
             "Estratti conto e movimenti: cosa è stato abbinato da solo e cosa chiede a te."),
    ]),
    ("Analisi", [
        Item("report", "Report e statistiche", "/report", "chart-column",
             "Fatturato, incassato, insoluti, tempi di incasso e recupero."),
    ]),
    ("Sistema", [
        Item("automazioni", "Automazioni", "/automazioni", "workflow",
             "Livelli di sollecito, calendario e regole automatiche, come configurati."),
        Item("impostazioni", "Impostazioni", "/impostazioni", "settings",
             "Azienda, conti, canali di invio e utenti."),
    ]),
]  # fmt: skip

ITEMS = {item.slug: item for _, items in GROUPS for item in items}
GROUP_OF = {item.slug: group for group, items in GROUPS for item in items}
