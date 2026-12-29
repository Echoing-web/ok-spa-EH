"""Standalone production workshop service for ok-spa.

Run with ``python -m workshop_server serve --host 127.0.0.1 --port 8787``.
The service uses only the Python standard library plus the project's existing
archive/axis validators, persists data in SQLite and serves the same
``/api/v1`` protocol the desktop workshop client already understands.
"""

__version__ = "1.0.0"
API_VERSION = 1
