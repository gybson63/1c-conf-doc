"""Embedding provider abstraction."""

from __future__ import annotations

from typing import Protocol, runtime_checkable


class EmbeddingUnavailableError(RuntimeError):
    """Embedding provider or model cannot be used for semantic search."""


def embedding_unavailable_error(exc: BaseException) -> EmbeddingUnavailableError:
    """Wrap a provider/model failure with a usable search-time reason."""
    if isinstance(exc, EmbeddingUnavailableError):
        return exc
    return EmbeddingUnavailableError(
        f"Embedding model is unavailable: {exc}. "
        "Check the embeddings provider and model on the server."
    )


@runtime_checkable
class EmbeddingProvider(Protocol):
    @property
    def dimension(self) -> int: ...

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...
