"""Apertura personalizzata dei solleciti scritta da Claude (Fase 7).

Il modello riceve solo dati di categoria calcolati dal codice: livello, tono richiesto,
lingua, tipo di cliente (buon pagatore / ritardi occasionali / frequenti), se c'è stato un
pagamento parziale, se una promessa non è stata mantenuta. Nessun nome, importo, data o
numero di fattura: non può sbagliarli e non li può riportare. Restituisce in JSON una sola
apertura di 1-3 frasi, che il codice controlla (cifre, date, parole legali, lunghezza)
prima di usarla; se non passa, si usa la frase fissa del modello.

Spento per default (messaging.opening_llm.enabled). Serve una credenziale Anthropic
(ANTHROPIC_API_KEY in .env, o un profilo `ant auth login`).
"""

import json
import logging
from typing import Any

from app.config import TenantConfig

log = logging.getLogger(__name__)

SYSTEM = """Scrivi l'apertura di un'email di un ufficio amministrazione di un'azienda
manifatturiera italiana a un cliente (un'altra azienda), riguardo a fatture da pagare.
Ricevi in JSON il tipo di messaggio, il tono richiesto, la lingua e alcune informazioni sul
cliente. Scrivi solo l'apertura: 1-3 frasi, nella lingua indicata, che introducono la
tabella delle fatture e i dati per il pagamento (li aggiunge il programma).

Regole:
- Niente cifre, importi, date, nomi di mesi o giorni, numeri di fattura, IBAN, nomi di
  persone o di aziende, indirizzi: il programma li inserisce altrove.
- Niente saluto iniziale ("Gentili signori" c'è già) e niente firma.
- Rispetta il tono richiesto. Niente minacce, riferimenti legali, interessi o conseguenze.
- Se "pagamento_parziale" o "promessa_non_mantenuta" sono veri, il programma aggiunge già
  una frase su questo: non ripeterla, adatta solo il tono.
- Scrivi in modo naturale e professionale, senza formule enfatiche."""

SCHEMA = {
    "type": "object",
    "properties": {"apertura": {"type": "string"}},
    "required": ["apertura"],
    "additionalProperties": False,
}


def parse_answer(text: str) -> str | None:
    try:
        value = json.loads(text)["apertura"]
    except (ValueError, KeyError, TypeError):
        return None
    return value.strip() if isinstance(value, str) else None


class ClaudeOpening:
    """Chiamabile: richiesta (dati di categoria) -> testo dell'apertura, o None."""

    def __init__(self, model: str, effort: str, max_calls: int = 100, client: Any = None):
        if client is None:
            import anthropic

            client = anthropic.Anthropic()
        self.client, self.model, self.effort = client, model, effort
        self.max_calls, self.calls = max_calls, 0

    def __call__(self, request: dict[str, Any]) -> str | None:
        import anthropic

        if self.calls >= self.max_calls:
            return None
        self.calls += 1
        try:
            response = self.client.beta.messages.create(
                model=self.model,
                max_tokens=16000,
                system=SYSTEM,
                messages=[{"role": "user", "content": json.dumps(request, ensure_ascii=False)}],
                output_config={
                    "effort": self.effort,
                    "format": {"type": "json_schema", "schema": SCHEMA},
                },
                # Se il modello rifiuta, il servizio riprova con il modello di riserva.
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except (anthropic.RateLimitError, anthropic.APIConnectionError) as exc:
            log.warning("LLM non disponibile: %s", exc)
            return None
        except anthropic.APIStatusError as exc:
            log.warning("LLM: errore %s (%s)", exc.status_code, exc.message)
            return None
        if response.stop_reason in ("refusal", "max_tokens"):
            log.warning("LLM: risposta interrotta (%s)", response.stop_reason)
            return None
        text = next((b.text for b in response.content if b.type == "text"), "")
        return parse_answer(text)


def opening_from_config(cfg: TenantConfig) -> ClaudeOpening | None:
    llm = cfg.messaging.opening_llm
    if not llm.enabled:
        return None
    return ClaudeOpening(llm.model, llm.effort, llm.max_calls)
