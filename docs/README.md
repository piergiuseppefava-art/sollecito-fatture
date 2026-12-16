# Documentazione

| Se vuoi… | Leggi |
| --- | --- |
| capire cosa fa il servizio e come è fatto | [`../README.it.md`](../README.it.md) (in inglese, per chi valuta il progetto: [`../README.md`](../README.md)) |
| vedere cosa è fatto, le decisioni prese e cosa resta aperto | [`PROGRESSO.md`](PROGRESSO.md) (diario per fasi) |
| configurare una nuova azienda (questionario e procedura) | [`ONBOARDING.md`](ONBOARDING.md) |
| sapere quali dati personali tratta e cosa fare prima del pilota | [`GDPR.md`](GDPR.md) |
| mettere il servizio su una VM (Docker, timer, backup, ripristino) | [`DEPLOY.md`](DEPLOY.md) |
| fare la demo dal vivo (15 minuti) | [`DEMO.md`](DEMO.md) |
| capire come è stato costruito, fase per fase | [`GUIDA.md`](GUIDA.md) (la guida in 12 fasi) |

## Cartelle

- **`invio-reale/`**: invio delle email con un servizio vero.
  - [`PROVA_SES.md`](invio-reale/PROVA_SES.md): prova con Amazon SES, il servizio in uso.
  - [`PROVA_INVIO_REALE.md`](invio-reale/PROVA_INVIO_REALE.md): prova precedente con Brevo,
    tenuta come scheda storica.
  - `aws/`: modello CloudFormation per gli esiti di consegna e permessi IAM della prova.
- **`video/`**: copioni dei video.
  - [`VIDEO.md`](video/VIDEO.md): video parlato di 3-4 minuti.
  - [`LINKEDIN.md`](video/LINKEDIN.md): video quadrato per LinkedIn.
