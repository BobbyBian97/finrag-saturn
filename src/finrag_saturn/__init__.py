"""FinRAG Saturn — a retrieval-augmented knowledge base for finance."""

from .config import Settings
from .engine import FinRAGSaturn
from .errors import (
    ConfigurationError,
    FinRAGError,
    IngestionError,
    ProviderError,
    StorageError,
    UnsupportedFormatError,
)
from .models import Answer, Citation, Document, SearchHit

__version__ = "0.1.0"

__all__ = [
    "Answer",
    "Citation",
    "ConfigurationError",
    "Document",
    "FinRAGError",
    "FinRAGSaturn",
    "IngestionError",
    "ProviderError",
    "SearchHit",
    "Settings",
    "StorageError",
    "UnsupportedFormatError",
    "__version__",
]
