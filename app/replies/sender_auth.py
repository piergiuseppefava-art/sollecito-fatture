"""Il mittente di una risposta è davvero chi dice di essere? (SPF, DKIM, DMARC)

L'intestazione `From` la scrive chi manda l'email: da sola non prova nulla. Chi conosce
l'indirizzo di un referente potrebbe scrivere «abbiamo già pagato» e fermare i solleciti.
Per questo in produzione una risposta ha effetti automatici solo se il servizio che riceve
la posta ha verificato il mittente; altrimenti è trattata come da mittente sconosciuto e
decide una persona (`app/replies/actions.py`). In sviluppo e nella demo (Mailpit non verifica
nulla) il controllo non si applica.

Due strade, entrambe dal NOSTRO servizio di ricezione, mai da ciò che scrive il mittente:
- email grezza: conta solo la PRIMA intestazione `Authentication-Results` (l'ultima aggiunta,
  quindi dal nostro server) e solo se il suo identificativo (authserv-id) è quello del nostro
  servizio, `messaging.inbound_authserv_id` nel file dell'azienda. Un'intestazione falsa
  scritta dal mittente sta più in basso, o ha un altro identificativo: non conta. Vale solo
  se quel server aggiunge sempre la sua intestazione e cancella quelle con lo stesso
  identificativo arrivate da fuori (RFC 8601): è un requisito da verificare con il servizio
  (config/esempi/modello.yaml, docs/ONBOARDING.md); altrimenti si usano i verdetti JSON.
- webhook JSON: i verdetti già letti dal servizio (`spf`, `dkim`, `dmarc`, per esempio quelli
  di Amazon SES), più facoltativi i domini verificati (`dkim_domain`, `spf_domain`). Il
  webhook è protetto dal token: i campi li scrive il nostro collegamento, non il mittente.

Autenticato se: DMARC «pass»; oppure, senza un DMARC «fail», DKIM o SPF «pass» per un
dominio allineato a quello del `From` (lo stesso, o uno dei due sottodominio dell'altro).
"""

import os
import re
from dataclasses import dataclass, field

PASS = "pass"


def required() -> bool:
    """In produzione le risposte non autenticate non hanno effetti automatici."""
    return os.environ.get("SOLLECITO_AMBIENTE") == "produzione"


@dataclass
class Verdicts:
    """Esiti per metodo; per DKIM e SPF anche il dominio verificato (se noto)."""

    dmarc: str = ""
    dkim: list[tuple[str, str]] = field(default_factory=list)  # (esito, dominio)
    spf: list[tuple[str, str]] = field(default_factory=list)

    def authenticated(self, from_domain: str) -> bool:
        from_domain = from_domain.lower()
        if not from_domain:
            return False
        if self.dmarc == PASS:
            return True
        if self.dmarc == "fail":
            return False
        return any(
            result == PASS and aligned(domain, from_domain)
            for result, domain in self.dkim + self.spf
        )


def aligned(domain: str, from_domain: str) -> bool:
    domain = domain.lower().strip(".")
    return bool(domain) and (
        domain == from_domain
        or from_domain.endswith("." + domain)
        or domain.endswith("." + from_domain)
    )


def _domain(value: str) -> str:
    return value.rpartition("@")[2].strip().strip(";").lower()


_CLAUSE = re.compile(r"^\s*([a-z0-9-]+)\s*=\s*([a-z0-9]+)", re.I)
_PROP = re.compile(r"\b(header\.d|header\.i|smtp\.mailfrom|header\.from)\s*=\s*([^\s;]+)", re.I)


def parse_header(value: str) -> tuple[str, Verdicts]:
    """(authserv-id, esiti) di un'intestazione Authentication-Results (RFC 8601)."""
    value = re.sub(r"\([^)]*\)", " ", value)  # commenti
    head, _, rest = value.partition(";")
    serv_id = (head.split() or [""])[0].lower()
    v = Verdicts()
    for clause in rest.split(";"):
        m = _CLAUSE.match(clause)
        if not m:
            continue
        method, result = m.group(1).lower(), m.group(2).lower()
        props = {k.lower(): val for k, val in _PROP.findall(clause)}
        if method == "dmarc":
            v.dmarc = result
        elif method == "dkim":
            v.dkim.append((result, _domain(props.get("header.d") or props.get("header.i", ""))))
        elif method == "spf":
            v.spf.append((result, _domain(props.get("smtp.mailfrom", ""))))
    return serv_id, v


def from_email(email, from_address: str, authserv_id: str) -> bool:
    """Email grezza: solo la prima Authentication-Results, solo del nostro servizio."""
    if not authserv_id:
        return False
    headers = email.get_all("Authentication-Results") or []
    if not headers:
        return False
    serv_id, verdicts = parse_header(str(headers[0]))
    if serv_id != authserv_id.lower():
        return False
    return verdicts.authenticated(_domain(from_address))


def from_json(data: dict, from_address: str) -> bool:
    """Webhook JSON: verdetti strutturati del servizio di ricezione."""

    def result(key: str) -> str:
        return str(data.get(key) or "").strip().lower()

    v = Verdicts(
        dmarc=result("dmarc"),
        dkim=[(result("dkim"), str(data.get("dkim_domain") or ""))],
        spf=[(result("spf"), str(data.get("spf_domain") or ""))],
    )
    return v.authenticated(_domain(from_address))
