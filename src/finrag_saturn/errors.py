"""Typed exceptions raised by FinRAG Saturn."""


class FinRAGError(Exception):
    """Base class for all FinRAG Saturn errors."""


class ConfigurationError(FinRAGError):
    """Raised when required configuration is missing or invalid."""


class IngestionError(FinRAGError):
    """Raised when a document cannot be parsed, chunked, or indexed."""


class UnsupportedFormatError(IngestionError):
    """Raised when no loader is registered for a file extension."""


class StorageError(FinRAGError):
    """Raised when the local SQLite store cannot fulfil a request."""


class ProviderError(FinRAGError):
    """Raised when a chat or embedding provider request fails."""
