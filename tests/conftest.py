"""Shared pytest setup.

Point INDYWATCH_CONFIG at a nonexistent file unless the developer already set
it, so tests never pick up a host's real /data/config/settings.yaml and always
exercise the schema defaults deterministically.
"""

import os

os.environ.setdefault("INDYWATCH_CONFIG", "/nonexistent/indywatch-test-settings.yaml")
