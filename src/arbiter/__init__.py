"""arbiter: contradiction- and staleness-aware retrieval.

The job is not "answer the question." It is "tell me whether the corpus actually
agrees, and if it doesn't, whether that's because one doc is stale or because two
current authorities genuinely disagree." Those three cases get confused by naive
RAG, and confusing them is how you ship a confident wrong answer.
"""
__version__ = "0.1.0"
