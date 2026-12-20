"""Scanned document naming engine (D-174, D-182). Since D-192 it lives in Core's Document Intelligence layer
(cloudy_core.docintel), shared with Agenda, Tempo and Smart Scan; these names are the same module objects."""

from cloudy_core.docintel import naming, titles

__all__ = ["naming", "titles"]
