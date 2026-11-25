"""Controllo dei record DNS dell'azienda per l'invio con Brevo (`valida SLUG --dns`).

Guarda il dominio del mittente (`messaging.from_address`) e quello delle risposte
(`messaging.reply_to`):
- codice Brevo: TXT `brevo-code:...` sul dominio (prova che il dominio è dell'azienda);
- DKIM: CNAME `brevo1._domainkey` e `brevo2._domainkey` verso `...dkim.brevo.com`, oppure il
  vecchio TXT `mail._domainkey` con la chiave (`p=`); se il dominio è su Cloudflare e i CNAME
  sono «Con proxy» (nuvoletta arancione), dall'esterno il CNAME sparisce e al suo posto ci sono
  indirizzi di Cloudflare: la firma non si verifica, vanno messi su «Solo DNS»;
- DMARC: uno e un solo TXT `v=DMARC1` su `_dmarc`, con la politica (`p=`);
- SPF: facoltativo per Brevo, ma se ce n'è più di uno è un errore (i destinatari lo ignorano);
- risposte: un MX sul sottodominio delle risposte, verso Brevo.
I valori esatti li genera il pannello di Brevo per ogni account: qui si controlla che ci siano
e che abbiano la forma giusta. Con dnspython; nei test il resolver è sostituito.
"""

import ipaddress
from collections.abc import Callable
from dataclasses import dataclass

from app.config.model import TenantConfig

OK, WARN, MISSING = "ok", "da guardare", "manca"
Resolver = Callable[[str, str], list[str]]

# Indirizzi del proxy di Cloudflare (https://www.cloudflare.com/ips/).
CLOUDFLARE_NETS = tuple(ipaddress.ip_network(n) for n in (
    "173.245.48.0/20", "103.21.244.0/22", "103.22.200.0/22", "103.31.4.0/22",
    "141.101.64.0/18", "108.162.192.0/18", "190.93.240.0/20", "188.114.96.0/20",
    "197.234.240.0/22", "198.41.128.0/17", "162.158.0.0/15", "104.16.0.0/13",
    "104.24.0.0/14", "172.64.0.0/13", "131.0.72.0/22",
    "2400:cb00::/32", "2606:4700::/32", "2803:f800::/32", "2405:b500::/32",
    "2405:8100::/32", "2a06:98c0::/29", "2c0f:f248::/32",
))  # fmt: skip


def cloudflare(addresses: list[str]) -> bool:
    """True se almeno un indirizzo è del proxy di Cloudflare."""
    for a in addresses:
        try:
            ip = ipaddress.ip_address(a)
        except ValueError:
            continue
        if any(ip in net for net in CLOUDFLARE_NETS):
            return True
    return False


@dataclass(frozen=True)
class DnsCheck:
    record: str
    name: str
    status: str
    detail: str

    def line(self) -> str:
        return f"[{self.status}] {self.record} ({self.name}): {self.detail}"


def dns_resolver(name: str, rtype: str) -> list[str]:
    """Valori dei record (testi uniti, nomi senza il punto finale); [] se non ci sono."""
    import dns.exception
    import dns.resolver

    try:
        answer = dns.resolver.resolve(name, rtype, lifetime=5)
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer, dns.resolver.NoNameservers):
        return []
    except dns.exception.Timeout:
        return ["?timeout"]
    out = []
    for r in answer:
        if rtype == "TXT":
            out.append(b"".join(r.strings).decode(errors="replace"))
        elif rtype == "MX":
            out.append(str(r.exchange).rstrip(".").lower())
        else:
            out.append(r.to_text().rstrip(".").lower())
    return out


def check_dns(cfg: TenantConfig, resolve: Resolver = dns_resolver) -> list[DnsCheck]:
    mc = cfg.messaging
    domain = mc.from_address.rpartition("@")[2].lower()
    out: list[DnsCheck] = []
    slow: list[str] = []
    raw = resolve

    def resolve(name: str, rtype: str) -> list[str]:
        values = raw(name, rtype)
        if "?timeout" in values:
            slow.append(name)
            return []
        return values

    root_txt = resolve(domain, "TXT")

    code = [t for t in root_txt if t.startswith("brevo-code:")]
    out.append(
        DnsCheck(
            "codice Brevo",
            domain,
            OK if code else MISSING,
            "presente" if code else "manca il TXT brevo-code:... (pannello Brevo)",
        )
    )

    cnames = {k: resolve(f"{k}._domainkey.{domain}", "CNAME") for k in ("brevo1", "brevo2")}
    proxied = [
        k
        for k, v in cnames.items()
        if not v
        and cloudflare(resolve(f"{k}._domainkey.{domain}", "A")
                       + resolve(f"{k}._domainkey.{domain}", "AAAA"))
    ]  # fmt: skip
    legacy = [t for t in resolve(f"mail._domainkey.{domain}", "TXT") if "p=" in t]
    if proxied:
        out.append(DnsCheck("DKIM", f"brevo1/brevo2._domainkey.{domain}", MISSING,
                            f"{' e '.join(proxied)} dietro il proxy di Cloudflare: nel pannello "
                            "metti «Solo DNS» (nuvoletta grigia)"))  # fmt: skip
    elif all(v and v[0].endswith(".dkim.brevo.com") for v in cnames.values()):
        out.append(DnsCheck("DKIM", f"brevo1/brevo2._domainkey.{domain}", OK,
                            "due CNAME verso dkim.brevo.com"))  # fmt: skip
    elif legacy:
        out.append(DnsCheck("DKIM", f"mail._domainkey.{domain}", OK, "TXT con la chiave"))
    elif any(cnames.values()):
        found = ", ".join(f"{k} -> {v[0] if v else '(manca)'}" for k, v in cnames.items())
        out.append(DnsCheck("DKIM", f"brevo1/brevo2._domainkey.{domain}", WARN,
                            f"incompleto o non verso dkim.brevo.com: {found}"))  # fmt: skip
    else:
        out.append(DnsCheck("DKIM", f"brevo1/brevo2._domainkey.{domain}", MISSING,
                            "nessun record DKIM (pannello Brevo)"))  # fmt: skip

    dmarc = [t for t in resolve(f"_dmarc.{domain}", "TXT") if t.lower().startswith("v=dmarc1")]
    if not dmarc:
        out.append(DnsCheck("DMARC", f"_dmarc.{domain}", MISSING,
                            "manca il TXT v=DMARC1 (si parte con p=none)"))  # fmt: skip
    elif len(dmarc) > 1:
        out.append(DnsCheck("DMARC", f"_dmarc.{domain}", WARN,
                            f"{len(dmarc)} record DMARC: ne va tenuto uno solo"))  # fmt: skip
    else:
        tags = dict(p.strip().split("=", 1) for p in dmarc[0].split(";") if "=" in p)
        policy = tags.get("p", "?").strip().lower()
        out.append(DnsCheck("DMARC", f"_dmarc.{domain}", OK if policy in ("none", "quarantine",
                            "reject") else WARN, f"politica p={policy}"))  # fmt: skip

    spf = [t for t in root_txt if t.lower().startswith("v=spf1")]
    if len(spf) > 1:
        out.append(DnsCheck("SPF", domain, WARN,
                            f"{len(spf)} record SPF: vanno uniti in uno solo"))  # fmt: skip
    else:
        out.append(DnsCheck("SPF", domain, OK,
                            spf[0] if spf else "assente (per Brevo non serve)"))  # fmt: skip

    reply = mc.reply_domain
    if reply:
        mx = resolve(reply, "MX")
        if not mx:
            out.append(DnsCheck("risposte (MX)", reply, MISSING,
                                "nessun MX: le risposte dei clienti non arrivano"))  # fmt: skip
        elif any("brevo" in m or "sendinblue" in m for m in mx):
            out.append(DnsCheck("risposte (MX)", reply, OK, ", ".join(mx)))
        else:
            out.append(DnsCheck("risposte (MX)", reply, WARN,
                                f"MX non verso Brevo: {', '.join(mx)}"))  # fmt: skip
    if slow:
        out.append(DnsCheck("DNS", ", ".join(slow), WARN, "nessuna risposta in tempo: riprovare"))
    return out
