"""Controllo dei record DNS per l'invio con Brevo (`valida SLUG --dns`), con un DNS finto."""

from tests.messaging.test_real_sending import load

DOMAIN_OK = {
    ("lorvani.example", "TXT"): ["brevo-code:0123456789abcdef", "v=spf1 include:_spf.x ~all"],
    ("brevo1._domainkey.lorvani.example", "CNAME"): ["b1.lorvani-example.dkim.brevo.com"],
    ("brevo2._domainkey.lorvani.example", "CNAME"): ["b2.lorvani-example.dkim.brevo.com"],
    ("_dmarc.lorvani.example", "TXT"): ["v=DMARC1; p=none; rua=mailto:rua@dmarc.brevo.com"],
}  # fmt: skip


def fake(records):
    return lambda name, rtype: records.get((name, rtype), [])


def checks(tmp_path, records):
    from app.config.dns_check import check_dns

    cfg = load(tmp_path)
    reply = cfg.messaging.reply_domain
    return {c.record: c for c in check_dns(cfg, fake(records))}, reply


def test_tutto_a_posto(tmp_path):
    from app.config.dns_check import OK

    cfg = load(tmp_path)
    assert cfg.messaging.from_address.endswith("@lorvani.example")  # dominio del file di prova
    records = DOMAIN_OK | {(cfg.messaging.reply_domain, "MX"): ["inbound1.brevo.com"]}
    got, _ = checks(tmp_path, records)
    assert {k: c.status for k, c in got.items()} == dict.fromkeys(
        ("codice Brevo", "DKIM", "DMARC", "SPF", "risposte (MX)"), OK
    )
    assert got["DMARC"].detail == "politica p=none"


def test_dominio_vuoto_tutto_mancante(tmp_path):
    from app.config.dns_check import MISSING, OK

    got, _ = checks(tmp_path, {})
    assert got["codice Brevo"].status == got["DKIM"].status == MISSING
    assert got["DMARC"].status == got["risposte (MX)"].status == MISSING
    assert got["SPF"].status == OK and "non serve" in got["SPF"].detail


def test_errori_frequenti(tmp_path):
    from app.config.dns_check import OK, WARN

    _, reply = checks(tmp_path, {})
    records = DOMAIN_OK | {
        ("lorvani.example", "TXT"): ["v=spf1 include:a ~all", "v=spf1 include:b ~all"],
        ("brevo2._domainkey.lorvani.example", "CNAME"): [],
        ("_dmarc.lorvani.example", "TXT"): ["v=DMARC1; p=none", "v=DMARC1; p=reject"],
        (reply, "MX"): ["mx.aruba.it"],
    }
    got, _ = checks(tmp_path, records)
    assert got["SPF"].status == WARN and "uniti" in got["SPF"].detail
    assert got["DKIM"].status == WARN and "(manca)" in got["DKIM"].detail
    assert got["DMARC"].status == WARN and "uno solo" in got["DMARC"].detail
    assert got["risposte (MX)"].status == WARN and "aruba" in got["risposte (MX)"].detail
    legacy = {("mail._domainkey.lorvani.example", "TXT"): ["k=rsa; p=MIGfMA0GCSq"]}
    got, _ = checks(tmp_path, legacy)
    assert got["DKIM"].status == OK


def test_dns_lento(tmp_path):
    from app.config.dns_check import WARN, check_dns

    got = check_dns(load(tmp_path), lambda name, rtype: ["?timeout"])
    assert got[-1].status == WARN and "in tempo" in got[-1].detail


def test_valida_con_dns(tmp_path, capsys):
    from app.config import load_tenant_config
    from app.config.check import print_dns

    assert print_dns(load_tenant_config("lorvani")) is False
    assert "Mailpit" in capsys.readouterr().out
    assert print_dns(load(tmp_path), fake({})) is True  # mancano record
    out = capsys.readouterr().out
    assert "[manca] codice Brevo (lorvani.example)" in out


def test_dkim_dietro_il_proxy_di_cloudflare(tmp_path):
    """CNAME «Con proxy» (nuvoletta arancione): da fuori solo indirizzi di Cloudflare."""
    from app.config.dns_check import MISSING, OK, cloudflare

    assert cloudflare(["104.21.32.1"]) and cloudflare(["2606:4700:3030::6815:2001"])
    assert not cloudflare(["1.2.3.4", "?timeout", ""])
    dkim = "brevo{}._domainkey.lorvani.example"
    proxied = {
        (dkim.format(1), "CNAME"): [], (dkim.format(1), "A"): ["104.21.32.1", "172.67.150.2"],
        (dkim.format(2), "CNAME"): [], (dkim.format(2), "AAAA"): ["2606:4700:3030::6815:2001"],
    }  # fmt: skip
    got, _ = checks(tmp_path, DOMAIN_OK | proxied)
    assert got["DKIM"].status == MISSING
    assert "brevo1 e brevo2 dietro il proxy di Cloudflare" in got["DKIM"].detail
    assert "Solo DNS" in got["DKIM"].detail

    only_two = {(dkim.format(2), "CNAME"): [], (dkim.format(2), "A"): ["104.21.32.1"]}
    got, _ = checks(tmp_path, DOMAIN_OK | only_two)
    assert got["DKIM"].status == MISSING and got["DKIM"].detail.startswith("brevo2 dietro")

    elsewhere = {(dkim.format(n), "A"): ["93.184.215.14"] for n in (1, 2)}
    got, _ = checks(tmp_path, elsewhere)
    assert got["DKIM"].detail == "nessun record DKIM (pannello Brevo)"
    got, _ = checks(tmp_path, DOMAIN_OK | elsewhere)  # CNAME visibili: «Solo DNS», tutto bene
    assert got["DKIM"].status == OK
