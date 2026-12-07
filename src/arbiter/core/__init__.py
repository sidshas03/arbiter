"""Arbiter 2.0 reasoning core.

A modular monolith on purpose. The hard, differentiating work is the reasoning
layer -- typed claims, SMT-backed consistency, defeasible authority, bitemporal
validity, proof-carrying decisions. Distributed ingestion and persistence
(Kafka/Postgres/Neo4j/OpenSearch) are deliberately NOT here: they are added when
a measured throughput/latency requirement justifies them, not before. Everything
below runs in-process and deterministically so it can be tested and reproduced.
"""
