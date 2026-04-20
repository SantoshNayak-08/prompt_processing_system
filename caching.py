"""
Semantic caching module.

This module implements a simple in‑memory semantic cache.  It stores
prompts and their responses along with vector embeddings computed using
scikit‑learn's ``HashingVectorizer``.  When a new prompt is received,
the cache computes its embedding and measures cosine similarity against
previously cached prompts.  If the similarity exceeds a configurable
threshold, the cached response is returned instead of calling the
provider.  This approach leverages the fact that users often ask the
same question in different words【87830182997466†L231-L345】.

In production you may wish to replace this implementation with a more
robust vector store (e.g. FAISS, Chroma, or Redis vector similarity)
that supports persistence and efficient approximate nearest neighbour
search【87830182997466†L360-L379】.
"""

from sklearn.feature_extraction.text import HashingVectorizer
from sklearn.metrics.pairwise import cosine_similarity
import numpy as np
from threading import Lock
import os
import pickle
from typing import Optional, Tuple


class SemanticCache:
    """In‑memory semantic cache using hashing vectorizer and cosine similarity."""

    def __init__(self, threshold: float = 0.85, n_features: int = 1024, persist_path: Optional[str] = None) -> None:
        """
        Args:
            threshold: Minimum cosine similarity required to consider two prompts
                equivalent.
            n_features: Number of features used by the HashingVectorizer.  Larger
                values improve discrimination at the cost of memory.
            persist_path: Optional path to a pickle file where cached data is
                persisted between runs.  If provided and the file exists, the
                cache will be loaded from it on startup and written to it when
                modified.
        """
        self.threshold = threshold
        self.vectorizer = HashingVectorizer(
            n_features=n_features,
            alternate_sign=False,
            stop_words="english",
        )
        # Stored embeddings as dense numpy arrays and their corresponding responses
        self._vectors: list[np.ndarray] = []
        self._responses: list[str] = []
        self._lock = Lock()
        self.persist_path = persist_path
        if persist_path and os.path.exists(persist_path):
            self._load()

    def _load(self) -> None:
        """Load cached embeddings and responses from disk."""
        try:
            with open(self.persist_path, "rb") as f:
                data = pickle.load(f)
                self._vectors = data.get("vectors", [])
                self._responses = data.get("responses", [])
        except Exception:
            # If loading fails, start with an empty cache
            self._vectors = []
            self._responses = []

    def _save(self) -> None:
        """Persist the cache to disk if a persistence path is configured."""
        if not self.persist_path:
            return
        data = {
            "vectors": self._vectors,
            "responses": self._responses,
        }
        try:
            with open(self.persist_path, "wb") as f:
                pickle.dump(data, f)
        except Exception:
            # Ignore persistence errors; cache will rebuild on next run
            pass

    def _embed(self, text: str) -> np.ndarray:
        """Compute a dense vector embedding for a given prompt."""
        sparse_vec = self.vectorizer.transform([text])
        # Convert sparse row matrix to dense 1D vector
        return sparse_vec.toarray()[0]

    def get(self, prompt: str) -> Tuple[Optional[str], Optional[float]]:
        """Retrieve a cached response if the prompt is semantically similar.

        Args:
            prompt: The incoming natural language prompt.

        Returns:
            A tuple ``(response, similarity)`` if a cached entry exceeds the
            similarity threshold, or ``(None, None)`` otherwise.
        """
        vector = self._embed(prompt)
        with self._lock:
            if not self._vectors:
                return None, None
            # Stack stored vectors into a matrix for similarity computation
            matrix = np.vstack(self._vectors)
            sims = cosine_similarity([vector], matrix)[0]
            # Find the index of the most similar existing vector
            idx = sims.argmax()
            max_sim = sims[idx]
            if max_sim >= self.threshold:
                return self._responses[idx], float(max_sim)
            return None, None

    def add(self, prompt: str, response: str) -> None:
        """Add a new prompt/response pair to the cache.

        Args:
            prompt: The prompt text.
            response: The resulting answer from the provider.
        """
        vector = self._embed(prompt)
        with self._lock:
            self._vectors.append(vector)
            self._responses.append(response)
            self._save()


# Initialise global cache
_threshold = float(os.getenv("CACHE_THRESHOLD", "0.85"))
_persist_path = os.getenv("CACHE_PERSIST", "")
cache = SemanticCache(threshold=_threshold, persist_path=_persist_path or None)