"""Riconoscimento del cliente che paga: IBAN già visto, poi nome dell'ordinante.

Riconoscimento certo (usabile per confermare):
- "iban": IBAN confermato per un solo cliente (se lo stesso IBAN è legato a più clienti,
  per esempio una holding, da solo non basta);
- "nome": nome normalizzato identico alla ragione sociale (forma societaria compresa) di
  un solo cliente;
- "nome_parziale": l'ordinante non ha forma societaria e il resto del nome è quello di un
  solo cliente;
- "nome_troncato": la banca ha tagliato il nome (almeno N caratteri) e la ragione sociale
  di un solo cliente comincia così.
Solo "nome" basta per imparare l'IBAN in automatico: un nome parziale o troncato può essere
di un'altra società del gruppo (es. "ROSSI IMPIANTI" troncato da "Rossi Impianti Holding").
Per abbinare invece bastano tutti e tre: si confermano solo importi esatti su rate di quel
cliente, quindi anche se paga la holding il pagamento è attribuito alla rata giusta.
Se IBAN e nome indicano clienti diversi il cliente resta sconosciuto.

Riconoscimento incerto (solo per proporre): nome simile secondo rapidfuzz.
"""

from dataclasses import dataclass, field

from rapidfuzz import fuzz, process
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import TenantConfig
from app.models import Customer, CustomerBankAccount
from app.models.enums import BankAccountStatus
from app.reconciliation.text import core_name, normalize_name


@dataclass(frozen=True)
class Identification:
    customer_id: int | None  # riconoscimento certo
    how: str | None  # iban / nome / nome_parziale / nome_troncato
    similar: tuple[tuple[int, float], ...] = ()  # (cliente, punteggio) per le proposte
    conflict: str | None = None  # motivo per cui non si è riconosciuto


@dataclass
class CustomerIndex:
    names: dict[int, str]  # nome normalizzato
    cores: dict[int, str]  # senza forma societaria
    ibans: dict[str, dict[int, str]] = field(default_factory=dict)  # iban -> cliente -> stato
    similarity: int = 90
    truncated_min: int = 20

    @classmethod
    def load(cls, session: Session, cfg: TenantConfig, tenant_id: int) -> "CustomerIndex":
        names, cores = {}, {}
        for cid, legal_name in session.execute(
            select(Customer.id, Customer.legal_name).where(Customer.tenant_id == tenant_id)
        ):
            names[cid] = normalize_name(legal_name)
            cores[cid] = core_name(legal_name)
        index = cls(
            names,
            cores,
            similarity=cfg.reconciliation.name_similarity,
            truncated_min=cfg.reconciliation.truncated_name_min_length,
        )
        for row in session.scalars(
            select(CustomerBankAccount).where(CustomerBankAccount.tenant_id == tenant_id)
        ):
            index.ibans.setdefault(row.iban, {})[row.customer_id] = row.status
        return index

    def by_iban(self, iban: str | None) -> tuple[int | None, str | None]:
        rows = {
            cid: st
            for cid, st in self.ibans.get(iban or "", {}).items()
            if st != BankAccountStatus.REJECTED
        }
        if not rows:
            return None, None
        if len(rows) > 1:
            return None, "IBAN associato a più clienti"
        ((cid, status),) = rows.items()
        return (cid, None) if status == BankAccountStatus.CONFIRMED else (None, None)

    def by_name(self, payer_name: str | None) -> tuple[int | None, str | None]:
        norm, core = normalize_name(payer_name), core_name(payer_name)
        if not norm:
            return None, None
        exact = {cid for cid, n in self.names.items() if n == norm}
        if len(exact) == 1:
            return exact.pop(), "nome"
        if exact:
            return None, None
        prefix: set[int] = set()
        if len(norm) >= self.truncated_min:  # può essere un nome tagliato dalla banca
            prefix = {cid for cid, n in self.names.items() if n.startswith(norm)}
        same_core = set()
        if norm == core:  # l'ordinante non ha forma societaria: omessa o tagliata
            same_core = {cid for cid, c in self.cores.items() if c == core}
        candidates = same_core | prefix
        if len(candidates) == 1:
            cid = candidates.pop()
            return cid, "nome_parziale" if cid in same_core else "nome_troncato"
        return None, None

    def identify(self, payer_name: str | None, payer_iban: str | None) -> Identification:
        iban_cid, iban_note = self.by_iban(payer_iban)
        name_cid, name_how = self.by_name(payer_name)
        if iban_cid and name_cid and iban_cid != name_cid:
            return Identification(None, None, conflict="IBAN e nome indicano clienti diversi")
        if iban_cid:
            return Identification(iban_cid, "iban")
        if name_cid:
            return Identification(name_cid, name_how)
        return Identification(None, None, self.similar(payer_name), conflict=iban_note)

    def similar(self, payer_name: str | None, limit: int = 3) -> tuple[tuple[int, float], ...]:
        core = core_name(payer_name)
        if not core:
            return ()
        hits = process.extract(core, self.cores, scorer=fuzz.WRatio, limit=limit)
        return tuple((cid, score) for _, score, cid in hits if score >= self.similarity)

    def learn(self, iban: str, customer_id: int, status: str) -> None:
        self.ibans.setdefault(iban, {})[customer_id] = status
