import os
import json
import logging
import numpy as np

logger = logging.getLogger(__name__)

class LocalVectorStore:
    """
    Ultra-fast in-memory vector store for pre-indexed scenarios.
    Executes cosine similarity search in ~1-2 milliseconds without network round-trips.
    """
    def __init__(self, cache_path: str = "fraud_scenarios_cache.json", auto_load: bool = True):
        self.cache_path = cache_path
        self.scenarios = []
        self.vectors = None
        self.norms = None
        self.source = "unloaded"
        if auto_load:
            self.load()

    def _index_records(self, records: list, source: str) -> bool:
        raw_vectors = [s["vector"] for s in records if "vector" in s and s["vector"]]
        if not raw_vectors:
            logger.warning(f"No vectors found in {source}; index remains empty.")
            return False

        vectors = np.array(raw_vectors, dtype=np.float32)
        norms = np.linalg.norm(vectors, axis=1)
        norms[norms == 0] = 1e-10

        # Atomic swap
        self.scenarios = [s for s in records if "vector" in s and s["vector"]]
        self.vectors = vectors
        self.norms = norms
        self.source = source
        logger.info(f"Loaded {len(self.scenarios)} scenarios into in-memory vector index ({source}).")
        return True

    def load_from_records(self, records: list, source: str = "Postgres-Hydrated-Memory") -> bool:
        try:
            return self._index_records(records, source=source)
        except Exception as e:
            logger.error(f"Failed to index records from {source}: {e}")
            return False

    def load(self):
        if not os.path.exists(self.cache_path):
            logger.warning(f"Cache file {self.cache_path} not found. In-memory search will be disabled until built.")
            return False

        try:
            with open(self.cache_path, "r", encoding="utf-8") as f:
                records = json.load(f)
            return self._index_records(records, source="Local-In-Memory")
        except Exception as e:
            logger.error(f"Failed to load vector cache from {self.cache_path}: {e}")
            return False

    def is_ready(self) -> bool:
        return self.vectors is not None and len(self.vectors) > 0

    def search(self, query_vector: list, top_k: int = 5) -> list:
        """
        In-memory cosine similarity search.
        Returns results in the exact same format as zilliz_search.
        """
        if not self.is_ready():
            return []

        q = np.array(query_vector, dtype=np.float32)
        q_norm = np.linalg.norm(q)
        if q_norm == 0:
            q_norm = 1e-10

        # Cosine similarity: (A . B) / (||A|| * ||B||)
        scores = np.dot(self.vectors, q) / (self.norms * q_norm)
        
        # Get top-k indices
        top_k = min(top_k, len(scores))
        top_indices = np.argsort(scores)[::-1][:top_k]

        formatted = []
        for idx in top_indices:
            s = self.scenarios[idx]
            sim = round(float(scores[idx]), 4)
            formatted.append({
                "id": str(s.get("id", idx)),
                "rule_id": s.get("rule_id"),
                "rule_code": s.get("rule_code"),
                "similarity": sim,
                "metadata": s.get("metadata", {})
            })

        return formatted

# Global singleton instances
fraud_vector_store = LocalVectorStore("fraud_scenarios_cache.json")
comp_vector_store = LocalVectorStore("compensation_rules_cache.json")

