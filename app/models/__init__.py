"""Modello dati. Importare da qui registra tutte le tabelle su Base.metadata."""

from app.models.banking import Allocation, BankTransaction
from app.models.base import Base
from app.models.customers import Contact, Customer
from app.models.dunning import DunningAction, DunningActionItem, DunningCase, Hold, Promise
from app.models.events import Event
from app.models.imports import ImportIssue
from app.models.invoices import Installment, Invoice
from app.models.messages import Message
from app.models.reconciliation import CustomerBankAccount, ReconciliationResult
from app.models.tenants import SourceFile, Tenant
from app.models.users import LoginAttempt, User, WebSession
from app.models.views import installment_balance

__all__ = [
    "Allocation",
    "BankTransaction",
    "Base",
    "Contact",
    "Customer",
    "CustomerBankAccount",
    "DunningAction",
    "DunningActionItem",
    "DunningCase",
    "Event",
    "Hold",
    "ImportIssue",
    "Installment",
    "Invoice",
    "LoginAttempt",
    "Message",
    "Promise",
    "ReconciliationResult",
    "SourceFile",
    "Tenant",
    "User",
    "WebSession",
    "installment_balance",
]
