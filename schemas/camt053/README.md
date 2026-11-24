# Schema XSD camt.053 (ISO 20022)

Copia non modificata dello schema ufficiale, così la validazione funziona offline. Serve a
validare le fixture dei test (`tests/fixtures/estratti/`) e i file generati dal dataset
sintetico; l'importatore legge anche file che non lo rispettano alla lettera (le banche usano
spesso versioni diverse), segnalando l'anomalia.

| File | Fonte | Versione | sha256 |
| --- | --- | --- | --- |
| `camt.053.001.02.xsd` | https://www.iso20022.org/sites/default/files/documents/messages/camt/schemas/camt.053.001.02.zip (archivio ufficiale, un solo file) | camt.053.001.02 (BankToCustomerStatementV02) | `d664afd198d1f36386a14e2bfd0505c80c1291a5357d8132aa6ab5443a6f2f3d` |

Scaricato il 2026-11-24 (sha256 dello zip: `3517789f9007923b9fe7e3651bbee1b34d006e7e92f01ea50e71a6422aad0467`).
Nessun import o include: lo schema è autosufficiente. La versione camt.053.001.08 non è
disponibile allo stesso indirizzo: il lettore la accetta (namespace diverso, stessa struttura
per i campi usati), ma la sua fixture non è validata contro lo schema.
