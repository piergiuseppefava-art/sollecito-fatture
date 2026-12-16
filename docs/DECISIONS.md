# Key design decisions

*A two-minute summary of the decisions that shape Sollecito. The full day-by-day log, in
Italian, is in [`PROGRESSO.md`](PROGRESSO.md).*

Sollecito was built in 12 phases between 31 October and 12 December 2026, each with a
measurable "done when" criterion, followed by three rounds of technical review. One rule drives
almost every decision below: **when the system is not sure, it asks a person.**

## 1. Deterministic code for every number, the LLM only for language

**Decision.** Claude classifies customer replies and can write a reminder's opening sentence.
It never produces an amount, a date or an IBAN. When it reads a promise ("we'll pay €4,200 on
Friday"), it returns the fragments copied word for word; the code checks that they really appear
in the email, then parses them.

**Why.** A wrong figure in a payment reminder costs a customer relationship. Language is where
an LLM helps; arithmetic is where it must not be trusted.

**Trade-off.** Some replies the model understood correctly still go to a person, because the
code could not confirm the fragments.

## 2. Customer emails are untrusted data

**Decision.** Reply text reaches the model as a field inside JSON, with an explicit instruction
not to follow it. Rules in code override the model: if a dispute is present, the reply is a
dispute, never a promise or "already paid". In production a reply has automatic effects only if
the mail service verified the sender (SPF, DKIM or DMARC).

**Why.** Anyone can write to the reply address, and the `From` header can be forged.

## 3. No uncertain automatic match

**Decision.** Bank payments are matched to invoice instalments by a tiered engine (exact
references, amounts, plausible combinations, fuzzy names, IBAN history). A match is confirmed
automatically only if it is unique; anything ambiguous becomes a proposal or goes to a manual
queue, and a pending proposal blocks reminders to that customer.

**Why.** With 30 open instalments, an arbitrary amount often equals some wrong subset to the
cent. The engine therefore searches only plausible combinations, not every subset.

**Result.** 0 wrong automatic matches on 25 generated datasets; 98.5% of payments matched with no
human input on the main one.

## 4. "Paid" is derived, never stored

**Decision.** What is left to pay on an instalment is always computed from payment
allocations, in `Decimal`. Credit notes and returned bank drafts are allocations too (a returned
draft cancels its allocation without deleting it).

**Why.** One formula for the balance means no state that can drift out of sync.

## 5. Re-check right before sending, and send at most once

**Decision.** At send time the balance, blocks, promises and calendar are checked again; a
payment that arrived after approval stops the email. A message moves from draft to "sending"
with a single conditional `UPDATE`, so only one process can deliver it. If the process dies
mid-send, the message is not resent automatically: a person confirms whether it left.

**Why.** At most once, not at least once: a message to verify is better than a duplicate
reminder. A review reproduced a race that sent two emails for one reminder; the conditional
`UPDATE` fixed it, with a test that uses two real connections.

## 6. Tenant isolation enforced by the database

**Decision.** Every table has `tenant_id`, with composite foreign keys so rows of different
companies cannot be linked. The app connects as a dedicated role under PostgreSQL row-level
security: until the code declares the company, it sees no rows at all.

**Why.** Isolation that depends on every query remembering a `WHERE` clause fails silently.
This one fails closed.

**Trade-off.** About 12% slower on a full simulated year (27 s instead of 24 s).

## 7. An append-only audit log

**Decision.** Every action is written to an `events` table that the app's database role can
insert into but not update or delete. Events hold IDs, rules and amounts, not names or bank
descriptions.

**Why.** Who approved what, and why the system acted, must be provable later, without turning
the log into a store of personal data.

## 8. Escalation rules tuned on the data, not copied from the spec

**Decision.** The first reminder is sent 10 days after the due date, not 7. Instalments with
less than €25 left are not chased. Each level counts from the human approval, not from the
proposal.

**Why.** In the dataset, punctual customers' transfers arrive up to 7 days late (weekends,
bank holidays). Without the €25 floor, a punctual customer reached legal recovery over €58 of
bank fees withheld across five instalments.

**Result.** 0 unjustified reminders over 12 months simulated day by day.

## 9. Everything company-specific lives in configuration

**Decision.** Payment terms, escalation levels, templates, sending days and thresholds are in
one YAML file per company, validated with Italian error messages that point to the right key.
Pydantic was considered and not adopted: messages would be in English, and its lax mode
converts values silently, against the "never float" rule.

**Why.** Onboarding a second company must not need a code change. It was tested with a second
fictional company.

## 10. Synthetic data with known ground truth

**Decision.** A deterministic generator (seed 42) produces a year of invoices, bank
statements and replies for a fictional manufacturer, and writes next to them the truth: who
really paid what, and what each reply means. Every engine is measured against it. Customer
emails use reserved `.example` domains, so even a misconfigured mailer cannot reach a real
company.

**Why.** Without real data yet, "it looks right" is not evidence. A measurable truth is.

**Model choice.** The model is set per company. The reply classifier uses Claude Sonnet to
keep costs down: Opus was more accurate on the hard cases (93–97% against 86.7%), and every
automatic action is still guarded by the rules above.

## What is still open before real data

- HTTPS, DNS records for sending, an encrypted off-site copy of the backups, and a data
  processing agreement with the pilot company.
- Sending and lists are synchronous and in memory: fine for a pilot, not for many companies.
- Type checking covers part of the code; the rest is planned after the pilot.

Details are in "Known limitations" in the [README](../README.md).
