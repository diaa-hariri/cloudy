"""Alias: the title engine is cloudy_core.docintel.titles (D-192). The same module object, so behaviour is unchanged."""

import sys

from cloudy_core.docintel import titles as _titles

sys.modules[__name__] = _titles
