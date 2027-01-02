"""Compatibility import. KoreFile.filesystem owns this implementation."""
import sys

from KoreFile import filesystem as _implementation

sys.modules[__name__] = _implementation
