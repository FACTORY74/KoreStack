"""Compatibility import. KoreFile.documents owns this implementation."""
import sys

from KoreFile import documents as _implementation

sys.modules[__name__] = _implementation
