"""Estrazione dell'XML da una busta firmata CAdES (.p7m), in DER o in base64.

La firma non viene verificata: il file è già passato dallo SdI e l'originale resta nella
conservazione dell'azienda. Qui serve solo il contenuto.
"""

import base64
import binascii
import re

from asn1crypto import cms

MAX_NESTING = 3  # buste annidate (file firmato più volte)


class P7mError(ValueError):
    pass


def _looks_like_xml(data: bytes) -> bool:
    return data.lstrip(b"\xef\xbb\xbf \t\r\n")[:1] == b"<"


def _to_der(data: bytes) -> bytes:
    if data[:1] == b"\x30":  # SEQUENCE ASN.1: già DER
        return data
    text = re.sub(rb"-----[^-]+-----|\s", b"", data)
    try:
        return base64.b64decode(text, validate=True)
    except binascii.Error as exc:
        raise P7mError("né DER né base64") from exc


def unwrap_p7m(data: bytes) -> bytes:
    for _ in range(MAX_NESTING):
        try:
            info = cms.ContentInfo.load(_to_der(data))
            if info["content_type"].native != "signed_data":
                raise P7mError(f"contenuto {info['content_type'].native}, atteso signed_data")
            content = info["content"]["encap_content_info"]["content"].native
        except (ValueError, TypeError, KeyError) as exc:
            if isinstance(exc, P7mError):
                raise
            raise P7mError(f"busta p7m non leggibile: {exc}") from exc
        if content is None:
            raise P7mError("firma staccata: la busta non contiene il documento")
        if _looks_like_xml(content):
            return content
        data = content
    raise P7mError("troppe buste annidate o contenuto non XML")
