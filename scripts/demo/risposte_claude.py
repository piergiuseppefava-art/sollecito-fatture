"""Demo della Fase 9: risposte dei clienti classificate da Claude e azioni conseguenti.

    mailpit                                   # in un altro terminale (o brew services)
    uv run python -m scripts.demo.risposte_claude [--giorno 2026-03-12] [--svuota-mailpit]

Lavora SOLO sul database della demo (DEMO_DATABASE_URL, nome *_demo), che rifà da zero:
1-3. come la demo della Fase 8: dati, solleciti fino al giorno, invio del giorno a Mailpit;
4. otto risposte simulate dei clienti ai solleciti appena inviati (pagamento già fatto,
   promessa, contestazione, richiesta di copia della fattura, dilazione, fuori ufficio,
   contatto sbagliato, mittente sconosciuto) lette da Mailpit;
5. classificazione con Claude (serve ANTHROPIC_API_KEY e credito) e azioni: blocchi,
   promesse, inoltro della contestazione, invio di documenti in approvazione, coda manuale;
6. il giorno lavorativo dopo, il motore: chi è sospeso e perché.
Poi: SOLLECITO_DB=demo uv run python -m app.replies.cli coda --tenant lorvani

--senza-api usa un classificatore finto con le categorie scritte qui sotto: solo per provare
la demo senza chiamare il modello (non mostra la classificazione vera).
"""

import argparse
import sys
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import sync_tenant
from app.dunning.engine import DunningEngine, run_day
from app.messaging.cli import receive_from_mailpit, simulated_reply
from app.models import Customer, Message
from app.models.enums import MessageDirection
from app.replies.actions import add_business_days, classifier_from_config, classify_pending
from app.replies.classifier import ModelAnswer
from scripts.demo.posta_12_marzo import check_mailpit, prepare, sent_reminders

# (sollecito a cui rispondere, testo, mittente diverso, categoria per --senza-api)
REPLIES = [
    (0, "Buongiorno, il bonifico è partito ieri dalla nostra banca, dovreste vederlo a "
        "breve.\nCordiali saluti", None, "gia_pagato"),
    (1, "Buongiorno, abbiamo avuto un problema di liquidità: pagheremo entro fine mese.\n"
        "Grazie per la pazienza", None, "promessa"),
    (2, "Buongiorno, non paghiamo la fattura {fattura}: metà del materiale è arrivato "
        "danneggiato, abbiamo fatto riserva al trasportatore. Aspettiamo indicazioni.",
     None, "contestazione"),
    (3, "Buongiorno, potete mandarci copia della fattura {fattura}? Non la troviamo nel "
        "cassetto fiscale.\nGrazie", None, "richiesta_documenti"),
    (4, "Buongiorno, è un periodo difficile: possiamo pagare lo scaduto in tre rate mensili?"
        "\nAttendo vostra conferma", None, "dilazione"),
    (0, "Sono fuori ufficio fino a lunedì con accesso limitato alla posta.", None,
     "risposta_automatica"),
    (1, "Buongiorno, non mi occupo più dei pagamenti fornitori: scrivete a "
        "contabilita@nuovo-indirizzo.example\nSaluti", None, "contatto_errato"),
    (2, "Vorrei informazioni sui vostri prodotti.", "info@sconosciuto.example", "altro"),
]  # fmt: skip


class ScriptedClassifier:
    """Solo per --senza-api: restituisce la categoria scritta nella demo."""

    def __init__(self, by_text: dict[str, str]):
        self.by_text = by_text

    def __call__(self, subject, text) -> ModelAnswer:
        category = next((c for t, c in self.by_text.items() if t[:30] in text), "altro")
        return ModelAnswer({
            "categoria": category, "altre_categorie": [], "confidenza": 0.95,
            "data_promessa": "entro fine mese" if category == "promessa" else None,
            "importo_promesso": None, "fatture": [],
            "nuovo_contatto": "contabilita@nuovo-indirizzo.example"
            if category == "contatto_errato" else None,
            "documenti_richiesti": ["fatture"] if category == "richiesta_documenti" else [],
            "riassunto": "(classificatore finto)",
        }, model="finto")  # fmt: skip


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Demo della Fase 9")
    parser.add_argument("--giorno", type=date.fromisoformat, default=date(2026, 3, 12))
    parser.add_argument("--svuota-mailpit", action="store_true")
    parser.add_argument("--senza-api", action="store_true",
                        help="classificatore finto (solo per provare la demo)")  # fmt: skip
    args = parser.parse_args(argv)
    day = args.giorno
    check_mailpit(args.svuota_mailpit)
    engine, cfg, sender = prepare(day)
    with Session(engine) as session:
        tenant = sync_tenant(session, cfg)
        reminders = sent_reminders(session)
        if len(reminders) < 5:
            sys.exit("Troppi pochi solleciti inviati per simulare le risposte: cambiare --giorno")

        print("4. Risposte simulate dei clienti")
        texts = {}
        for index, body, from_address, category in REPLIES:
            msg = reminders[index]
            number = (msg.attachments or [{}])[0].get("fattura", "")
            text = body.format(fattura=number)
            texts[text] = category
            sender.send(simulated_reply(cfg, msg, text, from_address, no_refs=bool(from_address)))
        receive_from_mailpit(session, sender)
        session.commit()

        print("5. Classificazione e azioni" + (" (CLASSIFICATORE FINTO)" if args.senza_api else
                                               f" ({cfg.replies.model}, effort "
                                               f"{cfg.replies.effort})"))  # fmt: skip
        classifier = ScriptedClassifier(texts) if args.senza_api else classifier_from_config(cfg)
        results = classify_pending(session, cfg, tenant, classifier, day, sender)
        session.commit()
        for r in results:
            msg = session.get(Message, r.message_id)
            customer = session.get(Customer, msg.customer_id) if msg.customer_id else None
            first_line = (msg.body_text or "").strip().splitlines()[0][:70]
            print(f"\n   «{first_line}»")
            print(
                f"   da {msg.from_address} — {customer.legal_name if customer else 'NON collegata'}"
            )
            print(f"   -> {r.category or 'non classificata'}"
                  f" (confidenza {msg.classification_confidence}), {r.status}")  # fmt: skip
            for a in r.actions:
                print(f"      fatto:   {a}")
            for t in r.todo:
                print(f"      da fare: {t}")

        nxt = add_business_days(cfg, day, 1)
        print(f"\n6. Motore del {nxt}: clienti che hanno risposto")
        run_day(session, cfg, tenant, nxt, approver="demo")
        session.commit()
        eng = DunningEngine(session, cfg, tenant, nxt)
        customers = {
            m.customer_id
            for m in session.scalars(
                select(Message).where(Message.direction == MessageDirection.INBOUND)
            )
            if m.customer_id
        }
        for cid in sorted(customers):
            blocker = eng.blocker_for(cid)
            name = session.get(Customer, cid).legal_name
            print(f"   {name:<45} {blocker[1] if blocker else 'sollecito normale'}")
        print("\nCoda manuale: SOLLECITO_DB=demo uv run python -m app.replies.cli coda "
              "--tenant lorvani")  # fmt: skip


if __name__ == "__main__":
    main()
