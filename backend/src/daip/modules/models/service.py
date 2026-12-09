"""Explicit composition of model configuration, catalog and execution owners."""

from daip.infrastructure.credentials import CredentialCipher
from daip.modules.models.bindings import ModelBindings
from daip.modules.models.catalog import ModelCatalog
from daip.modules.models.configuration import ModelConfigurationCommands
from daip.modules.models.connections import ModelConnections
from daip.modules.models.contracts import ProviderFactory
from daip.modules.models.rates import ModelRates


class ModelService:
    def __init__(self, cipher: CredentialCipher, timeout_seconds: float, *, provider_factory: ProviderFactory) -> None:
        self.connections = ModelConnections(cipher)
        self.catalog = ModelCatalog()
        self.bindings = ModelBindings(cipher, timeout_seconds, provider_factory=provider_factory)
        self.configuration = ModelConfigurationCommands(self.catalog, self.bindings)
        self.rates = ModelRates()
