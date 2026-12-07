"""TF-IDF retrieval, used two different ways on purpose.

Relevance retrieval (small k, higher floor) answers "what is this query about."
Topical recall (large k, low floor) answers "which docs could plausibly bear on
this topic at all" -- and that second set, not the top-k, is what the resolver
scans for claims. See engine.py for why that distinction is the whole point.

TF-IDF + cosine is the right tool at this corpus size: deterministic, no model
to warm, and operational vocabulary (rate limit, retention, rollout) is
distinctive enough that lexical overlap is strong signal. It sits behind this
class so an embedding retriever can replace it when paraphrase recall starts to
matter -- but the two-tier usage below would still apply.
"""
from __future__ import annotations

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from .models import Doc


class Retriever:
    def __init__(self, docs: list[Doc]):
        self.docs = docs
        corpus = [f"{d.title}. {d.title}. {d.body}" for d in docs]  # title weighted 2x
        self._vectorizer = TfidfVectorizer(stop_words="english", ngram_range=(1, 2))
        self._matrix = self._vectorizer.fit_transform(corpus)

    def _scored(self, query: str):
        q = self._vectorizer.transform([query])
        sims = cosine_similarity(q, self._matrix).ravel()
        order = sorted(range(len(self.docs)), key=lambda i: sims[i], reverse=True)
        return [(self.docs[i], float(sims[i])) for i in order]

    def relevant(self, query: str, top_k: int = 5, min_score: float = 0.05) -> list[Doc]:
        return [d for d, s in self._scored(query) if s >= min_score][:top_k]

    def topical(self, query: str, min_score: float = 0.03, max_docs: int = 50) -> list[Doc]:
        """Generous recall set used to bound conflict search to the topic.

        The low floor is intentional: a contradicting doc often shares little
        surface vocabulary with the query ('we keep customer data ninety days'
        vs 'PII retention window'), so a strict cutoff is exactly how you miss
        the contradiction. We'd rather over-include here and let the claim
        extractor (which only fires on real assertions) prune.
        """
        return [d for d, s in self._scored(query) if s >= min_score][:max_docs]
