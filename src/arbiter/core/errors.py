"""Exception taxonomy for Arbiter.

One root, ArbiterError, so a caller can catch everything the engine raises on
purpose with a single `except`, and specific subclasses only where the handling
genuinely differs. The split that matters operationally is: a ParseError or
IntegrityError is the author's fault (bad input, fix the corpus), a ConfigError
is the operator's fault (bad env), a StorageError is the environment failing
under us, and a ConcurrencyError is transient (retry may work).

ParseError and IntegrityError also subclass ValueError. That is deliberate and
load-bearing: the DSL compiler, the CSV importer and the store historically
raised ValueError, and callers (and tests) catch ValueError. Keeping that in the
MRO means tightening the taxonomy does not silently change what those callers
catch.
"""
from __future__ import annotations


class ArbiterError(Exception):
    """Base for every error Arbiter raises deliberately."""


class ConfigError(ArbiterError):
    """Configuration is invalid or internally inconsistent (operator error)."""


class ParseError(ArbiterError, ValueError):
    """Source text (DSL or GRS CSV) could not be compiled into claims."""


class IntegrityError(ArbiterError, ValueError):
    """A knowledge-base invariant was violated.

    Duplicate claim id, an authority override cycle -- states the engine refuses
    to hold because any answer computed over them would be meaningless.
    """


class StorageError(ArbiterError):
    """The durable store could not satisfy a read or write."""


class SchemaVersionError(StorageError):
    """The on-disk schema version is not one this build can read.

    Raised instead of letting a column mismatch surface as an opaque sqlite
    error three calls later. The remedy is a migration, not a retry.
    """


class ConcurrencyError(StorageError):
    """A write lost a race and was not applied; the caller may retry."""
