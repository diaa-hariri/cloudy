"""Alias: the naming engine is cloudy_core.docintel.naming (D-192). The same module object, so behaviour is unchanged."""

import sys

from cloudy_core.docintel import naming as _naming

sys.modules[__name__] = _naming
