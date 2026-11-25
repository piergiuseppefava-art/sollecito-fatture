"""Configurazione per azienda (config/tenants/<slug>.yaml): strutture, lettura, schema, verifica.

    uv run python -m app.config valida [<slug>]

Si importa da qui: `from app.config import TenantConfig, load_tenant_config, sync_tenant`.
"""

from app.config.loader import CONFIG_DIR, load_tenant_config, sync_tenant
from app.config.model import (
    WEEKDAYS,
    BankAccount,
    ConfigError,
    ContactMapping,
    CsvFormat,
    DeliveryConfig,
    DunningConfig,
    EscalationLevel,
    LlmConfig,
    MessagingConfig,
    NoticeConfig,
    OpeningLlmConfig,
    OperationRule,
    ReconciliationConfig,
    ReminderConfig,
    RepliesConfig,
    RoutingConfig,
    RoutingRole,
    SchedulingConfig,
    TenantConfig,
    VolumeGuardConfig,
)

__all__ = [
    "CONFIG_DIR",
    "WEEKDAYS",
    "BankAccount",
    "ConfigError",
    "ContactMapping",
    "CsvFormat",
    "DeliveryConfig",
    "DunningConfig",
    "EscalationLevel",
    "LlmConfig",
    "MessagingConfig",
    "NoticeConfig",
    "OpeningLlmConfig",
    "OperationRule",
    "ReconciliationConfig",
    "ReminderConfig",
    "RepliesConfig",
    "RoutingConfig",
    "RoutingRole",
    "SchedulingConfig",
    "TenantConfig",
    "VolumeGuardConfig",
    "load_tenant_config",
    "sync_tenant",
]
