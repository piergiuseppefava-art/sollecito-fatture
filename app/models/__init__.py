"""Modello dati. Importare da qui registra tutte le tabelle su Base.metadata."""

from app.models.banking import Allocation, BankTransaction
from app.models.base import Base
from app.models.customers import Contact, Customer
from app.models.dunning import DunningCase, Hold, Promise
from app.models.events import Event
from app.models.imports import ImportIssue
from app.models.invoices import Installment, Invoice
from app.models.messages import Message
from app.models.tenants import SourceFile, Tenant
from app.models.views import installment_balance

__all__ = [
    "Allocation",
    "BankTransaction",
    "Base",
    "Contact",
    "Customer",
    "DunningCase",
    "Event",
    "Hold",
    "ImportIssue",
    "Installment",
    "Invoice",
    "Message",
    "Promise",
    "SourceFile",
    "Tenant",
    "installment_balance",
]
