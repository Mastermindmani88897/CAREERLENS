"""
Lightweight deterministic 384-dimensional embedding provider for memory-constrained hosts.

Uses feature hashing (word unigrams, word bigrams, and character trigrams) with L2
normalization in pure Python stdlib (< 1 MB RAM). Guarantees compatibility with
384-dimensional pgvector columns without loading PyTorch or Transformers.
"""

from __future__ import annotations

import hashlib
import math
import re

from app.services.embeddings.base import BaseEmbeddingProvider

_WORD_RE = re.compile(r"[a-z0-9][a-z0-9+#._-]*")

# Common English words and CareerLens structured prompt prefixes excluded from hashing
# so technical skills, roles, and domain terms dominate cosine similarity.
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "has",
        "have",
        "in",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "was",
        "will",
        "with",
        "you",
        "your",
        "our",
        "we",
        "role",
        "company",
        "type",
        "employment",
        "work",
        "mode",
        "location",
        "experience",
        "education",
        "required",
        "preferred",
        "skills",
        "description",
        "headline",
        "summary",
        "projects",
        "certifications",
        "years",
        "job",
        "fulltime",
        "remote",
        "hybrid",
        "onsite",
        "any",
    }
)


def _segment_boost(segment: str) -> float:
    """Assign higher semantic weight to skill and title headers than generic prose."""
    stripped = segment.strip().lower()
    if stripped.startswith(("required skills:", "preferred skills:", "skills:")):
        return 2.2
    if stripped.startswith(("role:", "title:", "projects:")):
        return 1.7
    if stripped.startswith(("experience:", "education:", "certifications:")):
        return 1.3
    if stripped.startswith(("description:", "summary:")):
        return 0.75
    return 1.0


def _iter_features(text: str) -> list[tuple[str, float]]:
    """Extract section-weighted domain lexical features from normalized text."""
    features: list[tuple[str, float]] = []
    segments = re.split(r"\s*\|\s*|\n+", text)

    for segment in segments:
        if not segment.strip():
            continue
        boost = _segment_boost(segment)
        lowered = segment.lower()
        words = [w for w in _WORD_RE.findall(lowered) if len(w) > 1 and w not in _STOPWORDS]
        for idx, token in enumerate(words):
            features.append((f"w:{token}", 1.5 * boost))
            if idx + 1 < len(words):
                features.append((f"b:{token}_{words[idx + 1]}", 1.2 * boost))
            if len(token) >= 4:
                padded = f"<{token}>"
                for i in range(len(padded) - 2):
                    features.append((f"c:{padded[i : i + 3]}", 0.3 * boost))

    return features


class LightweightHashingEmbeddingProvider(BaseEmbeddingProvider):
    """Zero-ML-runtime deterministic 384-d vector encoder suitable for 512 MB hosts."""

    def __init__(
        self,
        model_name: str = "careerlens/lightweight-hash-384",
        dimension: int = 384,
    ) -> None:
        self._model_name = model_name
        self._dimension = dimension

    @property
    def dimension(self) -> int:
        return self._dimension

    @property
    def model_name(self) -> str:
        return self._model_name

    def embed_text(self, text: str) -> list[float]:
        """Encode single text into a deterministic L2-normalized 384-d unit vector."""
        if not isinstance(text, str):
            raise TypeError(f"Input text must be a string, got {type(text).__name__}")

        cleaned = text.strip()
        if not cleaned:
            return [0.0] * self._dimension

        vec = [0.0] * self._dimension
        for feat, weight in _iter_features(cleaned):
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            raw_int = int.from_bytes(digest, "little")
            bucket = raw_int % self._dimension
            sign = 1.0 if ((raw_int >> 63) & 1) == 0 else -1.0
            vec[bucket] += sign * weight

        norm = math.sqrt(sum(v * v for v in vec))
        if norm <= 0.0:
            return [0.0] * self._dimension
        return [v / norm for v in vec]

    def embed_batch(self, texts: list[str]) -> list[list[float]]:
        """Encode a batch of texts deterministically."""
        if not isinstance(texts, list):
            raise TypeError(f"Input texts must be a list, got {type(texts).__name__}")
        return [self.embed_text(item) for item in texts]
