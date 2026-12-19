"""The interface services use to turn text into vectors.

Implementations live in ragolex.embeddings; tests use a deterministic fake.
"""

from collections.abc import Sequence
from typing import Protocol


class Embedder(Protocol):

    model: str
    dimensions: int
    # Task prefixes, put before the text embedded: some models (nomic-embed-text,
    # e5, bge) are trained to embed questions and passages differently.
    query_prefix: str
    document_prefix: str

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """One vector per text, in the same order, each ``dimensions`` long."""
        ...


def embedding_version(embedder: Embedder) -> str:
    """What a stored vector was made with: model, length and document prefix.

    Stored next to each vector; vectors with another version are stale and
    `ragolex reembed` makes them again.
    """
    return f"{embedder.model}|{embedder.dimensions}|{embedder.document_prefix}"
