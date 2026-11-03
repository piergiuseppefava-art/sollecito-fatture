# Schemi XSD FatturaPA

Copie non modificate degli schemi ufficiali, così la validazione funziona offline.

| File | Fonte | Versione | sha256 |
| --- | --- | --- | --- |
| `Schema_VFPR12_v1.2.3.xsd` | https://www.fatturapa.gov.it/export/documenti/fatturapa/v1.4/Schema_VFPR12_v1.2.3.xsd | 1.2.3 (specifiche 1.9, in vigore dal 1/4/2025) | `152944f6eef9f5d69ef6e955ee173b32142b00a8c1c5222fc97dfab5910e8a8c` |
| `xmldsig-core-schema.xsd` | https://www.w3.org/TR/2002/REC-xmldsig-core-20020212/xmldsig-core-schema.xsd | REC 2002-02-12 | `35cf8197da812c85e40d57891b35c94187569ed474a2dac813ce5090dafcd35c` |

Scaricati il 2026-11-03. Lo schema FatturaPA importa xmldsig da un URL del W3C:
`app/importers/fatturapa_schema.py` reindirizza quell'URL alla copia locale (nessun accesso
alla rete durante la validazione). Quando l'Agenzia delle Entrate pubblica una nuova versione,
sostituire il file, aggiornare questa tabella e la costante in `fatturapa_schema.py`.
