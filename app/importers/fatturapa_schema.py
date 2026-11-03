"""Validazione degli XML FatturaPA contro lo schema XSD ufficiale (copia locale)."""

from functools import cache
from pathlib import Path

from lxml import etree

SCHEMA_DIR = Path(__file__).resolve().parents[2] / "schemas" / "fatturapa"
SCHEMA_FILE = SCHEMA_DIR / "Schema_VFPR12_v1.2.3.xsd"
_XMLDSIG_URL = "http://www.w3.org/TR/2002/REC-xmldsig-core-20020212/xmldsig-core-schema.xsd"
_LOCAL = {_XMLDSIG_URL: SCHEMA_DIR / "xmldsig-core-schema.xsd"}


class _LocalResolver(etree.Resolver):
    """Risolve gli import dello schema solo verso file locali; nessuna rete."""

    def resolve(self, system_url, public_id, context):
        local = _LOCAL.get(system_url)
        if local is not None:
            return self.resolve_filename(str(local), context)
        return None


def _parser() -> etree.XMLParser:
    parser = etree.XMLParser(no_network=True, resolve_entities=False, load_dtd=False)
    parser.resolvers.add(_LocalResolver())
    return parser


@cache
def fatturapa_schema() -> etree.XMLSchema:
    return etree.XMLSchema(etree.parse(str(SCHEMA_FILE), _parser()))


def validation_errors(xml: bytes | Path) -> list[str]:
    """Errori di validazione XSD (lista vuota se il documento è valido)."""
    data = xml.read_bytes() if isinstance(xml, Path) else xml
    parser = etree.XMLParser(no_network=True, resolve_entities=False, load_dtd=False)
    try:
        doc = etree.fromstring(data, parser)
    except etree.XMLSyntaxError as exc:
        return [f"XML non ben formato: {exc}"]
    schema = fatturapa_schema()
    if schema.validate(doc):
        return []
    return [f"riga {e.line}: {e.message}" for e in schema.error_log]
