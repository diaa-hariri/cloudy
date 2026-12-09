"""Duplicate review: tables, and a fresh smart-search pass so that every item gets the pixel signature
duplicate detection needs (clip worker contract 2). Detection follows each new embedding."""

from cloudy_lens import clip, dupes


def execute():
	clip.ensure_table()
	dupes.ensure_table()
	clip.queue_missing_signatures()
